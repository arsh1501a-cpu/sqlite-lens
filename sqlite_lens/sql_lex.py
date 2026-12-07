"""Shared lightweight SQLite lexical helpers (comment- and quote-aware)."""

from __future__ import annotations

import re


def quote_ident(name: str) -> str:
    """Safely double-quote a SQLite identifier."""
    return '"' + name.replace('"', '""') + '"'


def _advance_quoted(sql: str, i: int, quote: str) -> int:
    """Return index immediately after a quoted token starting at i."""
    n = len(sql)
    i += 1
    if quote == "[":
        while i < n and sql[i] != "]":
            i += 1
        return min(i + 1, n)
    while i < n:
        if sql[i] == quote:
            if i + 1 < n and sql[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    return n


def strip_sql_comments(sql: str) -> str:
    """Replace SQL comments with single spaces while preserving literals and identifiers."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch in ("'", '"', "`", "["):
            end = _advance_quoted(sql, i, ch)
            out.append(sql[i:end])
            i = end
        elif ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            out.append(" ")
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def find_balanced_paren_pair(sql: str, start_at: int = 0) -> tuple[int, int] | None:
    """Find the first top-level '(' at or after start_at and its matching ')'."""
    i = start_at
    n = len(sql)
    depth = 0
    open_pos = -1

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch in ("'", '"', "`", "["):
            i = _advance_quoted(sql, i, ch)
            continue
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            continue
        if ch == "(":
            if depth == 0:
                open_pos = i
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
            if depth == 0:
                return open_pos, i
        i += 1
    return None


def split_top_level_csv(text: str) -> list[str]:
    """Split comma-separated SQL expressions ignoring commas inside parens or quotes."""
    parts: list[str] = []
    start = 0
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in ("'", '"', "`", "["):
            i = _advance_quoted(text, i, ch)
            continue
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
        i += 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def split_sql_statements(sql_text: str) -> list[str]:
    """Split SQL text on semicolons outside string literals, identifiers, and comments."""
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql_text)

    while i < n:
        ch = sql_text[i]
        nxt = sql_text[i + 1] if i + 1 < n else ""
        if ch in ("'", '"', "`", "["):
            end = _advance_quoted(sql_text, i, ch)
            buf.append(sql_text[i:end])
            i = end
        elif ch == "-" and nxt == "-":
            i += 2
            while i < n and sql_text[i] != "\n":
                i += 1
            buf.append(" ")
        elif ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (sql_text[i] == "*" and sql_text[i + 1] == "/"):
                i += 1
            i = min(i + 2, n)
            buf.append(" ")
        elif ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf.clear()
            i += 1
        else:
            buf.append(ch)
            i += 1

    tail = "".join(buf).strip()
    if tail:
        statements.append(tail)
    return statements


def contains_identifier(sql_text: str, ident: str) -> bool:
    """Check whether ident appears as a SQL identifier token in comment-stripped SQL."""
    cleaned = strip_sql_comments(sql_text)
    escaped = re.escape(ident)
    pattern = rf'(?:(?<![A-Za-z0-9_$]){escaped}(?![A-Za-z0-9_$])|"{re.escape(ident.replace(chr(34), chr(34)*2))}"|`{re.escape(ident)}`|\[{escaped}\])'
    return bool(re.search(pattern, cleaned, re.IGNORECASE))
