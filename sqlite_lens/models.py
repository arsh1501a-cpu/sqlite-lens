"""Immutable data models for SQLite schema introspection."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class ColumnSchema:
    """Represents a single column in a SQLite table."""

    cid: int
    name: str
    col_type: str
    notnull: bool
    default_value: str | None
    pk: int
    hidden: int = 0

    def signature(self) -> tuple[str, str, bool, str | None, int, int]:
        """Return structural comparison key ignoring ordinal cid."""
        return (
            self.name,
            self.col_type.upper(),
            self.notnull,
            self.default_value,
            self.pk,
            self.hidden,
        )


@dataclass(frozen=True)
class ForeignKeySchema:
    """Represents a single- or multi-column foreign key constraint."""

    id: int
    from_cols: tuple[str, ...]
    to_table: str
    to_cols: tuple[str, ...]
    on_update: str
    on_delete: str
    match: str

    def signature(self) -> tuple[tuple[str, ...], str, tuple[str, ...], str, str, str]:
        """Return structural comparison key ignoring internal FK id."""
        return (
            self.from_cols,
            self.to_table,
            self.to_cols,
            self.on_update.upper(),
            self.on_delete.upper(),
            self.match.upper(),
        )


@dataclass(frozen=True)
class IndexColumn:
    """Represents a single key column inside a SQLite index."""

    name: str
    desc: bool
    collate: str


@dataclass(frozen=True)
class IndexSchema:
    """Represents a SQLite index on a table."""

    name: str
    unique: bool
    origin: str  # 'c' = CREATE INDEX, 'u' = UNIQUE constraint, 'pk' = PRIMARY KEY
    partial: bool
    columns: tuple[IndexColumn, ...]
    sql: str | None
    where_clause: str | None = None

    def signature(self) -> tuple[bool, tuple[IndexColumn, ...], str | None]:
        """Return structural comparison key."""
        return (self.unique, self.columns, self.where_clause)


@dataclass(frozen=True)
class TableSchema:
    """Represents a SQLite table with columns, keys, and indexes."""

    name: str
    sql: str
    columns: tuple[ColumnSchema, ...]
    foreign_keys: tuple[ForeignKeySchema, ...]
    indexes: tuple[IndexSchema, ...]
    without_rowid: bool = False
    strict: bool = False
    row_count: int | None = None

    @property
    def primary_key_columns(self) -> tuple[str, ...]:
        """Return primary key column names ordered by PK position."""
        pk_cols = [c for c in self.columns if c.pk > 0]
        pk_cols.sort(key=lambda c: c.pk)
        return tuple(c.name for c in pk_cols)


@dataclass(frozen=True)
class ViewSchema:
    """Represents a SQLite view."""

    name: str
    sql: str


@dataclass(frozen=True)
class TriggerSchema:
    """Represents a SQLite trigger."""

    name: str
    table_name: str
    sql: str


@dataclass(frozen=True)
class DatabaseStats:
    """Storage and PRAGMA health metadata for a SQLite database."""

    page_size: int
    page_count: int
    freelist_count: int
    journal_mode: str
    foreign_keys_enabled: bool
    sqlite_version: str
    file_size_bytes: int
    integrity_ok: bool


@dataclass(frozen=True)
class DatabaseSchema:
    """Complete introspected representation of a SQLite database or SQL file."""

    source: str
    is_sql_source: bool
    tables: dict[str, TableSchema]
    views: dict[str, ViewSchema]
    triggers: dict[str, TriggerSchema]
    stats: DatabaseStats

    def to_dict(self) -> dict[str, Any]:
        """Convert the schema into a JSON-serializable dictionary."""
        return asdict(self)
