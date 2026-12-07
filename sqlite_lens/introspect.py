"""Read-only SQLite and .sql schema introspection."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlite_lens.models import (
    ColumnSchema,
    DatabaseSchema,
    DatabaseStats,
    ForeignKeySchema,
    IndexColumn,
    IndexSchema,
    TableSchema,
    TriggerSchema,
    ViewSchema,
)
from sqlite_lens.sql_lex import (
    find_balanced_paren_pair,
    quote_ident,
    split_top_level_csv,
    strip_sql_comments,
)

_SQL_EXTENSIONS = {".sql", ".ddl"}
_WHERE_RE = re.compile(r"\bWHERE\b\s+(.+?)\s*;?\s*$", re.IGNORECASE | re.DOTALL)


def _extract_table_options(sql: str) -> tuple[bool, bool]:
    """Parse WITHOUT ROWID and STRICT trailing options from CREATE TABLE SQL."""
    pair = find_balanced_paren_pair(sql)
    if not pair:
        return False, False
    tail = strip_sql_comments(sql[pair[1] + 1 :]).upper()
    without_rowid = bool(re.search(r"\bWITHOUT\s+ROWID\b", tail))
    strict = bool(re.search(r"\bSTRICT\b", tail))
    return without_rowid, strict


def _parse_index_sql_details(sql: str | None) -> tuple[list[str], str | None]:
    """Extract indexed column/expression list and partial WHERE clause from CREATE INDEX SQL."""
    if not sql:
        return [], None
    pair = find_balanced_paren_pair(sql)
    if not pair:
        return [], None
    open_idx, close_idx = pair
    raw_items = split_top_level_csv(sql[open_idx + 1 : close_idx])
    tail = strip_sql_comments(sql[close_idx + 1 :])
    match = _WHERE_RE.search(tail)
    where_clause = match.group(1).strip() if match else None
    return raw_items, where_clause


@contextmanager
def open_readonly(source: str | Path) -> Iterator[tuple[sqlite3.Connection, bool]]:
    """Open a .db file read-only via URI or load a .sql file into read-only :memory:."""
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(f"Database or SQL schema not found: {path}")

    is_sql = path.suffix.lower() in _SQL_EXTENSIONS
    if is_sql:
        sql_text = path.read_text(encoding="utf-8")
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(sql_text)
            conn.execute("PRAGMA query_only = ON;")
            yield conn, True
        finally:
            conn.close()
    else:
        uri = path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            yield conn, False
        finally:
            conn.close()


def _read_columns(conn: sqlite3.Connection, table_name: str) -> tuple[ColumnSchema, ...]:
    """Read table columns using PRAGMA table_xinfo."""
    rows = conn.execute(f"PRAGMA table_xinfo({quote_ident(table_name)})").fetchall()
    return tuple(
        ColumnSchema(
            cid=int(r[0]),
            name=str(r[1]),
            col_type=str(r[2] or ""),
            notnull=bool(r[3]),
            default_value=str(r[4]) if r[4] is not None else None,
            pk=int(r[5]),
            hidden=int(r[6]) if len(r) > 6 else 0,
        )
        for r in rows
    )


def _read_foreign_keys(conn: sqlite3.Connection, table_name: str) -> tuple[ForeignKeySchema, ...]:
    """Read and group composite foreign keys by FK id."""
    rows = conn.execute(f"PRAGMA foreign_key_list({quote_ident(table_name)})").fetchall()
    grouped: dict[int, list[tuple]] = {}
    for r in rows:
        grouped.setdefault(int(r[0]), []).append(r)

    result: list[ForeignKeySchema] = []
    for fk_id in sorted(grouped):
        parts = sorted(grouped[fk_id], key=lambda item: int(item[1]))
        first = parts[0]
        to_cols = tuple(str(p[4]) if p[4] is not None else "" for p in parts)
        result.append(
            ForeignKeySchema(
                id=fk_id,
                from_cols=tuple(str(p[3]) for p in parts),
                to_table=str(first[2]),
                to_cols=to_cols,
                on_update=str(first[5] or "NO ACTION"),
                on_delete=str(first[6] or "NO ACTION"),
                match=str(first[7] or "NONE"),
            )
        )
    return tuple(result)


def _read_indexes(
    conn: sqlite3.Connection,
    table_name: str,
    index_sql_map: dict[str, str | None],
) -> tuple[IndexSchema, ...]:
    """Read indexes and their key columns/expressions for a table."""
    idx_rows = conn.execute(f"PRAGMA index_list({quote_ident(table_name)})").fetchall()
    indexes: list[IndexSchema] = []
    for r in idx_rows:
        idx_name = str(r[1])
        unique = bool(r[2])
        origin = str(r[3])
        partial = bool(r[4])
        raw_sql = index_sql_map.get(idx_name)
        sql_items, parsed_where = _parse_index_sql_details(raw_sql)

        xinfo_rows = conn.execute(f"PRAGMA index_xinfo({quote_ident(idx_name)})").fetchall()
        cols: list[IndexColumn] = []
        key_pos = 0
        for xr in xinfo_rows:
            if int(xr[5]) != 1:
                continue
            if xr[2] is not None:
                col_name = str(xr[2])
            elif key_pos < len(sql_items):
                expr_text = re.sub(r"\s+", " ", sql_items[key_pos]).strip()
                expr_text = re.sub(r"\s+(?:ASC|DESC)\s*$", "", expr_text, flags=re.IGNORECASE)
                col_name = f"expr:{expr_text}"
            else:
                col_name = f"<expr:{xr[1]}:{key_pos}>"
            key_pos += 1
            cols.append(
                IndexColumn(
                    name=col_name,
                    desc=bool(xr[3]),
                    collate=str(xr[4] or "BINARY"),
                )
            )
        where_clause = parsed_where if partial else None
        indexes.append(
            IndexSchema(
                name=idx_name,
                unique=unique,
                origin=origin,
                partial=partial,
                columns=tuple(cols),
                sql=raw_sql,
                where_clause=where_clause,
            )
        )
    indexes.sort(key=lambda idx: idx.name)
    return tuple(indexes)


def _read_stats(
    conn: sqlite3.Connection,
    path: Path,
    is_sql: bool,
    include_stats: bool,
) -> DatabaseStats:
    """Collect SQLite PRAGMA health and storage metrics."""
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    freelist_count = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
    journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0])
    fk_enabled = bool(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    sqlite_ver = str(conn.execute("SELECT sqlite_version()").fetchone()[0])
    file_size = 0 if is_sql else path.stat().st_size

    integrity_ok = True
    if include_stats and not is_sql:
        check_row = conn.execute("PRAGMA quick_check(1)").fetchone()
        integrity_ok = bool(check_row and str(check_row[0]).lower() == "ok")

    return DatabaseStats(
        page_size=page_size,
        page_count=page_count,
        freelist_count=freelist_count,
        journal_mode=journal_mode,
        foreign_keys_enabled=fk_enabled,
        sqlite_version=sqlite_ver,
        file_size_bytes=file_size,
        integrity_ok=integrity_ok,
    )


def load_schema(source: str | Path, include_stats: bool = True) -> DatabaseSchema:
    """Introspect a SQLite database file or .sql DDL script into a DatabaseSchema."""
    path = Path(source)
    with open_readonly(path) as (conn, is_sql):
        master_rows = conn.execute(
            """
            SELECT type, name, tbl_name, sql
            FROM sqlite_master
            WHERE name NOT LIKE 'sqlite_%'
            ORDER BY type, name
            """
        ).fetchall()

        table_sql: dict[str, str] = {}
        index_sql: dict[str, str | None] = {}
        views: dict[str, ViewSchema] = {}
        triggers: dict[str, TriggerSchema] = {}

        for obj_type, name, tbl_name, sql in master_rows:
            if obj_type == "table" and sql:
                table_sql[str(name)] = str(sql)
            elif obj_type == "index":
                index_sql[str(name)] = str(sql) if sql else None
            elif obj_type == "view" and sql:
                views[str(name)] = ViewSchema(name=str(name), sql=str(sql))
            elif obj_type == "trigger" and sql:
                triggers[str(name)] = TriggerSchema(
                    name=str(name),
                    table_name=str(tbl_name),
                    sql=str(sql),
                )

        tables: dict[str, TableSchema] = {}
        for tname, raw_sql in table_sql.items():
            cols = _read_columns(conn, tname)
            fks = _read_foreign_keys(conn, tname)
            idxs = _read_indexes(conn, tname, index_sql)
            without_rowid, strict = _extract_table_options(raw_sql)

            row_count: int | None = None
            if include_stats:
                row_count = int(
                    conn.execute(f"SELECT COUNT(*) FROM {quote_ident(tname)}").fetchone()[0]
                )

            tables[tname] = TableSchema(
                name=tname,
                sql=raw_sql,
                columns=cols,
                foreign_keys=fks,
                indexes=idxs,
                without_rowid=without_rowid,
                strict=strict,
                row_count=row_count,
            )

        stats = _read_stats(conn, path, is_sql, include_stats)
        return DatabaseSchema(
            source=str(path),
            is_sql_source=is_sql,
            tables=tables,
            views=views,
            triggers=triggers,
            stats=stats,
        )
