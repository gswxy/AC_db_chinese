#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""acparse.py —— 共享 SQL 解析工具（validate.py / coverage.py / tests 复用）。"""
import re


def sql_unquote(s):
    """'...' 字面量 -> 原始字符串（处理 \\\\ 与 \\x 与 '' 转义）。非字符串原样返回 None。"""
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        body = s[1:-1]
        out, i = [], 0
        while i < len(body):
            c = body[i]
            if c == '\\' and i + 1 < len(body):
                nxt = body[i + 1]
                out.append({'n': '\n', 'r': '\r', 't': '\t', '0': '\0'}.get(nxt, nxt))
                i += 2
            else:
                out.append(c)
                i += 1
        return ''.join(out)
    return None


def split_fields(row):
    """按顶层逗号切分一行 VALUES 字段（字符串感知 + 括号深度感知）。"""
    fields, cur, in_str, q = [], [], False, None
    depth = 0
    i, n = 0, len(row)
    while i < n:
        c = row[i]
        if in_str:
            if c == '\\' and q == "'":
                cur.append(c)
                if i + 1 < n:
                    cur.append(row[i + 1])
                i += 2
                continue
            if c == q:
                if i + 1 < n and row[i + 1] == q:
                    cur.append(q)
                    i += 2
                    continue
                in_str = False
            cur.append(c)
        else:
            if c in ("'", '"'):
                in_str, q = True, c
                cur.append(c)
            elif c == ',':
                if depth == 0:
                    fields.append(''.join(cur).strip())
                    cur = []
                else:
                    cur.append(c)
            elif c == '(':
                depth += 1
                cur.append(c)
            elif c == ')':
                depth -= 1
                cur.append(c)
            else:
                cur.append(c)
        i += 1
    fields.append(''.join(cur).strip())
    return fields


def iter_values_rows(sql, table=None):
    """产出 (cols, fields)：INSERT 语句中的列名清单与每个元组（字段字符串列表）。

    只匹配 INSERT INTO `table` [cols] VALUES ... ; 结构，跳过列名括号。
    cols 为 None 表示 INSERT 未带列名清单。
    """
    ins_re = re.compile(r'INSERT INTO `(\w+)`(\s*\([^)]*\))?\s*VALUES', re.I)
    pos = 0
    while True:
        m = ins_re.search(sql, pos)
        if not m:
            return
        if table and m.group(1) != table:
            pos = m.end()
            continue
        cols = None
        if m.group(2):
            cols = [c.strip().strip('`') for c in m.group(2).strip().strip('()').split(',')]
        end = sql.find(';\n', m.end())
        if end == -1:
            end = sql.find(';', m.end())
        if end == -1:
            end = len(sql)
        seg = sql[m.end():end]
        # 截掉 ON DUPLICATE KEY UPDATE 子句（其 VALUES(`col`) 会被误当数据元组）
        cut = re.search(r'ON\s+DUPLICATE\s+KEY', seg, re.I)
        if cut:
            seg = seg[:cut.start()]
        i, L = 0, len(seg)
        while i < L:
            if seg[i] != '(':
                i += 1
                continue
            j = i + 1
            depth = 1
            in_str, q = False, None
            while j < L and depth:
                c = seg[j]
                if in_str:
                    if c == '\\' and q == "'":
                        j += 2
                        continue
                    if c == q:
                        if j + 1 < L and seg[j + 1] == q:
                            j += 2
                            continue
                        in_str = False
                elif c in ("'", '"'):
                    in_str, q = True, c
                elif c == '(':
                    depth += 1
                elif c == ')':
                    depth -= 1
                j += 1
            inner = seg[i + 1:j - 1]
            yield cols, split_fields(inner)
            i = j
        pos = end


def strip_comments(sql):
    """去掉 -- 注释行。"""
    return '\n'.join(l for l in sql.split('\n') if not l.strip().startswith('--'))


def read_string_literal(s, i):
    """从 s[i] 处读一个 '...' 字面量，返回 (字面量原文, 结束位置)。
    反斜杠转义和 '' 都按 MySQL 的规矩走，原文不动。"""
    n = len(s)
    if i >= n or s[i] != "'":
        raise ValueError('第 %d 个字符不是字符串开头' % i)
    j = i + 1
    while j < n:
        c = s[j]
        if c == '\\' and j + 1 < n:
            j += 2
            continue
        if c == "'":
            if j + 1 < n and s[j + 1] == "'":
                j += 2
                continue
            return s[i:j + 1], j + 1
        j += 1
    raise ValueError('字符串没有结尾')


ACORE_STRING_HEAD = "UPDATE `acore_string` SET `locale_zhCN`="
_ACORE_STRING_WHERE = re.compile(r'\s+WHERE\s+`entry`=(\d+)\s+AND\b', re.I)
_ACORE_STRING_GUARD = re.compile(
    r"\s*\(\s*`locale_zhCN`\s+IS\s+NULL\s+OR\s+`locale_zhCN`\s*=\s*''\s*\)\s*;?\s*$", re.I)


def acore_string_to_locale(sql):
    """老写法的 acore_string 汉化（改 locale_zhCN 列）转成往 acore_string_locale 补 zhCN 行。

    新版核心（2026-12 起）把 acore_string 的各语种列拆到了 acore_string_locale 表（entry, locale, content）。
    语义不变：原来「这一列为空才写」，这里是「没有 zhCN 行才补」，已有的行不动。
    只认「列为空才写」这一种守卫，遇到别的写法直接报错，不瞎转。
    """
    out, total = [], 0
    for lineno, line in enumerate(sql.split('\n'), 1):
        if not line.lstrip().startswith(ACORE_STRING_HEAD):
            out.append(line)
            continue
        start = len(line) - len(line.lstrip()) + len(ACORE_STRING_HEAD)
        try:
            literal, pos = read_string_literal(line, start)
        except ValueError as e:
            raise ValueError('第 %d 行：%s' % (lineno, e))
        m = _ACORE_STRING_WHERE.match(line, pos)
        if not m:
            raise ValueError('第 %d 行的 WHERE 看不懂：%s' % (lineno, line[:100]))
        if not _ACORE_STRING_GUARD.match(line[m.end():]):
            raise ValueError('第 %d 行的守卫条件不是「列为空才写」：%s' % (lineno, line[:100]))
        out.append("INSERT INTO `acore_string_locale` (`entry`, `locale`, `content`) "
                   "VALUES (%s, 'zhCN', %s) ON DUPLICATE KEY UPDATE `content`=`content`;"
                   % (m.group(1), literal))
        total += 1
    if total == 0:
        raise ValueError('一条都没转到，源文件不是老写法的 acore_string 汉化')
    return '\n'.join(out)
