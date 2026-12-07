"""Structural schema diffing and safe SQLite migration generation."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any

from sqlite_lens.models import ColumnSchema, DatabaseSchema, IndexSchema, TableSchema
from sqlite_lens.sql_lex import contains_identifier, quote_ident, strip_sql_comments


class RiskLevel(str, Enum):
    """Safety classification for schema changes."""

    SAFE = "SAFE"
    REBUILD = "REBUILD"
    DESTRUCTIVE = "DESTRUCTIVE"


_RISK_ORDER = {
    RiskLevel.SAFE: 0,
    RiskLevel.REBUILD: 1,
    RiskLevel.DESTRUCTIVE: 2,
}

_CREATE_TABLE_RE = re.compile(
    r'^(\s*CREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?)'
    r'(?:(?:"(?:[^"]|"")+"|`(?:[^`]|``)+`|\[[^\]]+\]|\'(?:[^\']|\'\')+\'|[^\s(.]+)\s*\.\s*)?'
    r'(?:"(?:[^"]|"")+"|`(?:[^`]|``)+`|\[[^\]]+\]|\'(?:[^\']|\'\')+\'|[^\s(]+)',
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SchemaChange:
    """Single detected schema difference."""

    kind: str
    object_type: str
    table: str | None
    name: str
    risk: RiskLevel
    summary: str


@dataclass(frozen=True)
class SchemaDiff:
    """Full structural diff between two SQLite schemas."""

    changes: tuple[SchemaChange, ...]
    rebuilt_tables: tuple[str, ...]
    rebuilt_common_columns: dict[str, tuple[str, ...]]
    existing_views: tuple[str, ...]
    existing_triggers: tuple[str, ...]
    added_tables: tuple[str, ...]
    dropped_tables: tuple[str, ...]
    added_columns: dict[str, tuple[ColumnSchema, ...]]
    dropped_columns: dict[str, tuple[str, ...]]
    added_indexes: tuple[tuple[str, IndexSchema], ...]
    dropped_indexes: tuple[tuple[str, str], ...]
    added_views: tuple[str, ...]
    dropped_views: tuple[str, ...]
    modified_views: tuple[str, ...]
    added_triggers: tuple[str, ...]
    dropped_triggers: tuple[str, ...]
    modified_triggers: tuple[str, ...]

    @property
    def is_empty(self) -> bool:
        """Return True if no structural differences exist."""
        return len(self.changes) == 0

    @property
    def has_destructive(self) -> bool:
        """Return True if any change risks data loss."""
        return any(c.risk == RiskLevel.DESTRUCTIVE for c in self.changes)

    @property
    def max_risk(self) -> RiskLevel:
        """Return the highest risk level across all changes."""
        if not self.changes:
            return RiskLevel.SAFE
        return max((c.risk for c in self.changes), key=lambda r: _RISK_ORDER[r])

    def to_dict(self) -> dict[str, Any]:
        """Convert diff into a JSON-serializable dictionary."""
        return {
            "is_empty": self.is_empty,
            "has_destructive": self.has_destructive,
            "max_risk": self.max_risk.value,
            "rebuilt_tables": list(self.rebuilt_tables),
            "added_tables": list(self.added_tables),
            "dropped_tables": list(self.dropped_tables),
            "changes": [
                {**asdict(c), "risk": c.risk.value} for c in self.changes
            ],
        }


def _normalize_sql(sql: str) -> str:
    """Normalize SQL whitespace for view/trigger/DDL equality comparison."""
    return re.sub(r"\s+", " ", strip_sql_comments(sql).strip().rstrip(";"))


def _can_add_column_directly(col: ColumnSchema, table_sql: str) -> bool:
    """Determine if SQLite ALTER TABLE ADD COLUMN can apply cleanly without losing constraints."""
    if col.pk > 0 or col.hidden != 0:
        return False
    if col.notnull and col.default_value is None:
        return False
    if col.default_value is not None:
        trimmed = col.default_value.strip()
        upper_def = trimmed.upper()
        if trimmed.startswith("(") or upper_def in {
            "CURRENT_TIME",
            "CURRENT_DATE",
            "CURRENT_TIMESTAMP",
        }:
            return False
    return True


def _col_requires_rebuild_to_drop(
    table: TableSchema,
    col_name: str,
    old_schema: DatabaseSchema,
) -> bool:
    """Return True if dropping col_name via ALTER TABLE DROP COLUMN could fail in SQLite."""
    for col in table.columns:
        if col.name == col_name and (col.pk > 0 or col.hidden != 0):
            return True
    # Any generated columns on the table might reference this column
    if any(c.hidden != 0 for c in table.columns):
        return True
    for fk in table.foreign_keys:
        if col_name in fk.from_cols:
            return True
    for other_tbl in old_schema.tables.values():
        for fk in other_tbl.foreign_keys:
            if fk.to_table == table.name and col_name in fk.to_cols:
                return True
    for idx in table.indexes:
        if any(ic.name == col_name for ic in idx.columns):
            return True
        if idx.where_clause and contains_identifier(idx.where_clause, col_name):
            return True
        if any(ic.name.startswith("expr:") and contains_identifier(ic.name[5:], col_name) for ic in idx.columns):
            return True
    if re.search(r"\bCHECK\b", strip_sql_comments(table.sql), re.IGNORECASE):
        return True
    for v in old_schema.views.values():
        if contains_identifier(v.sql, col_name):
            return True
    for t in old_schema.triggers.values():
        if contains_identifier(t.sql, col_name):
            return True
    return False


def _table_clauses_changed(old_tbl: TableSchema, new_tbl: TableSchema) -> bool:
    """Detect PK sort order, CHECK, COLLATE, AUTOINCREMENT, or generated-expr changes."""
    old_pks = {i.signature() for i in old_tbl.indexes if i.origin == "pk"}
    new_pks = {i.signature() for i in new_tbl.indexes if i.origin == "pk"}
    if old_pks != new_pks:
        return True
    # Check table-level keywords that PRAGMA table_xinfo doesn't expose directly
    clause_re = re.compile(r"\b(CHECK|COLLATE|AUTOINCREMENT|GENERATED\s+ALWAYS\s+AS|AS\s*\()\b", re.IGNORECASE)
    old_clean = _normalize_sql(old_tbl.sql)
    new_clean = _normalize_sql(new_tbl.sql)
    if (clause_re.search(old_clean) or clause_re.search(new_clean)) and old_clean != new_clean:
        return True
    return False


def _compare_table(
    old_tbl: TableSchema,
    new_tbl: TableSchema,
    old_schema: DatabaseSchema,
    changes: list[SchemaChange],
    added_cols_map: dict[str, tuple[ColumnSchema, ...]],
    dropped_cols_map: dict[str, tuple[str, ...]],
    added_indexes: list[tuple[str, IndexSchema]],
    dropped_indexes: list[tuple[str, str]],
) -> bool:
    """Compare two versions of the same table and return True if rebuild is required."""
    needs_rebuild = False
    old_cols = {c.name: c for c in old_tbl.columns}
    new_cols = {c.name: c for c in new_tbl.columns}

    if old_tbl.without_rowid != new_tbl.without_rowid or old_tbl.strict != new_tbl.strict:
        needs_rebuild = True
        changes.append(
            SchemaChange(
                kind="alter_table_options",
                object_type="table",
                table=old_tbl.name,
                name=old_tbl.name,
                risk=RiskLevel.REBUILD,
                summary=f"Table options changed on {old_tbl.name} (WITHOUT ROWID / STRICT).",
            )
        )

    old_fks = {fk.signature() for fk in old_tbl.foreign_keys}
    new_fks = {fk.signature() for fk in new_tbl.foreign_keys}
    if old_fks != new_fks:
        needs_rebuild = True
        changes.append(
            SchemaChange(
                kind="alter_foreign_keys",
                object_type="foreign_key",
                table=old_tbl.name,
                name=old_tbl.name,
                risk=RiskLevel.REBUILD,
                summary=f"Foreign key definitions changed on {old_tbl.name}; requires 12-step rebuild.",
            )
        )

    old_unique_auto = {i.signature() for i in old_tbl.indexes if i.origin == "u"}
    new_unique_auto = {i.signature() for i in new_tbl.indexes if i.origin == "u"}
    if old_unique_auto != new_unique_auto:
        needs_rebuild = True
        changes.append(
            SchemaChange(
                kind="alter_unique_constraint",
                object_type="constraint",
                table=old_tbl.name,
                name=old_tbl.name,
                risk=RiskLevel.REBUILD,
                summary=f"UNIQUE constraint changed on {old_tbl.name}; requires 12-step rebuild.",
            )
        )

    added_cols: list[ColumnSchema] = []
    dropped_cols: list[str] = []

    for col in new_tbl.columns:
        if col.name not in old_cols:
            direct = _can_add_column_directly(col, new_tbl.sql)
            risk = RiskLevel.SAFE if direct else RiskLevel.REBUILD
            if not direct:
                needs_rebuild = True
            added_cols.append(col)
            changes.append(
                SchemaChange(
                    kind="add_column",
                    object_type="column",
                    table=old_tbl.name,
                    name=col.name,
                    risk=risk,
                    summary=f"Add column {old_tbl.name}.{col.name} ({col.col_type or 'ANY'}).",
                )
            )
        elif old_cols[col.name].signature() != col.signature():
            needs_rebuild = True
            changes.append(
                SchemaChange(
                    kind="alter_column",
                    object_type="column",
                    table=old_tbl.name,
                    name=col.name,
                    risk=RiskLevel.REBUILD,
                    summary=f"Modify column {old_tbl.name}.{col.name}; requires 12-step rebuild.",
                )
            )

    for col in old_tbl.columns:
        if col.name not in new_cols:
            if _col_requires_rebuild_to_drop(old_tbl, col.name, old_schema):
                needs_rebuild = True
            dropped_cols.append(col.name)
            changes.append(
                SchemaChange(
                    kind="drop_column",
                    object_type="column",
                    table=old_tbl.name,
                    name=col.name,
                    risk=RiskLevel.DESTRUCTIVE,
                    summary=f"Drop column {old_tbl.name}.{col.name} (data loss).",
                )
            )

    if not needs_rebuild and _table_clauses_changed(old_tbl, new_tbl):
        needs_rebuild = True
        changes.append(
            SchemaChange(
                kind="alter_table_constraints",
                object_type="table",
                table=old_tbl.name,
                name=old_tbl.name,
                risk=RiskLevel.REBUILD,
                summary=f"Table constraints/clauses changed on {old_tbl.name}; requires 12-step rebuild.",
            )
        )

    if added_cols and not needs_rebuild:
        added_cols_map[old_tbl.name] = tuple(added_cols)
    if dropped_cols and not needs_rebuild:
        dropped_cols_map[old_tbl.name] = tuple(dropped_cols)

    old_explicit = {i.name: i for i in old_tbl.indexes if i.origin == "c"}
    new_explicit = {i.name: i for i in new_tbl.indexes if i.origin == "c"}

    for idx_name, idx in new_explicit.items():
        if idx_name not in old_explicit:
            added_indexes.append((old_tbl.name, idx))
            changes.append(
                SchemaChange("add_index", "index", old_tbl.name, idx_name, RiskLevel.SAFE, f"Create index {idx_name} on {old_tbl.name}.")
            )
        elif old_explicit[idx_name].signature() != idx.signature():
            dropped_indexes.append((old_tbl.name, idx_name))
            added_indexes.append((old_tbl.name, idx))
            changes.append(
                SchemaChange("alter_index", "index", old_tbl.name, idx_name, RiskLevel.SAFE, f"Recreate modified index {idx_name} on {old_tbl.name}.")
            )

    for idx_name in old_explicit:
        if idx_name not in new_explicit:
            dropped_indexes.append((old_tbl.name, idx_name))
            changes.append(
                SchemaChange("drop_index", "index", old_tbl.name, idx_name, RiskLevel.SAFE, f"Drop index {idx_name} from {old_tbl.name}.")
            )

    return needs_rebuild


def _sort_tables_children_first(tables: list[str], schema: DatabaseSchema) -> list[str]:
    """Order tables so FK child tables appear before referenced parent tables."""
    remaining = list(tables)
    ordered: list[str] = []
    visited: set[str] = set()

    def visit(t: str) -> None:
        if t in visited or t not in remaining:
            return
        visited.add(t)
        for other in remaining:
            if other != t and any(fk.to_table == t for fk in schema.tables[other].foreign_keys):
                visit(other)
        ordered.append(t)

    for t in remaining:
        visit(t)
    return ordered


def diff_schemas(old: DatabaseSchema, new: DatabaseSchema) -> SchemaDiff:
    """Compute structural differences between old and new SQLite schemas."""
    changes: list[SchemaChange] = []
    rebuilt_tables: list[str] = []
    rebuilt_common_columns: dict[str, tuple[str, ...]] = {}
    added_tables: list[str] = []
    raw_dropped_tables: list[str] = []
    added_cols_map: dict[str, tuple[ColumnSchema, ...]] = {}
    dropped_cols_map: dict[str, tuple[str, ...]] = {}
    added_indexes: list[tuple[str, IndexSchema]] = []
    dropped_indexes: list[tuple[str, str]] = []

    for tname in sorted(new.tables):
        if tname not in old.tables:
            added_tables.append(tname)
            changes.append(
                SchemaChange("add_table", "table", tname, tname, RiskLevel.SAFE, f"Create table {tname}.")
            )
            for idx in new.tables[tname].indexes:
                if idx.origin == "c":
                    added_indexes.append((tname, idx))
        else:
            if _compare_table(
                old.tables[tname],
                new.tables[tname],
                old,
                changes,
                added_cols_map,
                dropped_cols_map,
                added_indexes,
                dropped_indexes,
            ):
                rebuilt_tables.append(tname)
                old_names = {c.name for c in old.tables[tname].columns if c.hidden == 0}
                rebuilt_common_columns[tname] = tuple(
                    c.name for c in new.tables[tname].columns if c.hidden == 0 and c.name in old_names
                )

    for tname in sorted(old.tables):
        if tname not in new.tables:
            raw_dropped_tables.append(tname)
            changes.append(
                SchemaChange("drop_table", "table", tname, tname, RiskLevel.DESTRUCTIVE, f"Drop table {tname} (data loss).")
            )

    dropped_tables = _sort_tables_children_first(raw_dropped_tables, old)

    added_views = tuple(v for v in sorted(new.views) if v not in old.views)
    dropped_views = tuple(v for v in sorted(old.views) if v not in new.views)
    modified_views = tuple(
        v
        for v in sorted(new.views)
        if v in old.views and _normalize_sql(old.views[v].sql) != _normalize_sql(new.views[v].sql)
    )
    for v in added_views:
        changes.append(SchemaChange("add_view", "view", None, v, RiskLevel.SAFE, f"Create view {v}."))
    for v in dropped_views:
        changes.append(SchemaChange("drop_view", "view", None, v, RiskLevel.SAFE, f"Drop view {v}."))
    for v in modified_views:
        changes.append(SchemaChange("alter_view", "view", None, v, RiskLevel.SAFE, f"Recreate view {v}."))

    added_triggers = tuple(t for t in sorted(new.triggers) if t not in old.triggers)
    dropped_triggers = tuple(t for t in sorted(old.triggers) if t not in new.triggers)
    modified_triggers = tuple(
        t
        for t in sorted(new.triggers)
        if t in old.triggers
        and _normalize_sql(old.triggers[t].sql) != _normalize_sql(new.triggers[t].sql)
    )
    for t in added_triggers:
        changes.append(SchemaChange("add_trigger", "trigger", new.triggers[t].table_name, t, RiskLevel.SAFE, f"Create trigger {t}."))
    for t in dropped_triggers:
        changes.append(SchemaChange("drop_trigger", "trigger", old.triggers[t].table_name, t, RiskLevel.SAFE, f"Drop trigger {t}."))
    for t in modified_triggers:
        changes.append(SchemaChange("alter_trigger", "trigger", new.triggers[t].table_name, t, RiskLevel.SAFE, f"Recreate trigger {t}."))

    return SchemaDiff(
        changes=tuple(changes),
        rebuilt_tables=tuple(rebuilt_tables),
        rebuilt_common_columns=rebuilt_common_columns,
        existing_views=tuple(sorted(old.views)),
        existing_triggers=tuple(sorted(old.triggers)),
        added_tables=tuple(added_tables),
        dropped_tables=tuple(dropped_tables),
        added_columns=added_cols_map,
        dropped_columns=dropped_cols_map,
        added_indexes=tuple(added_indexes),
        dropped_indexes=tuple(dropped_indexes),
        added_views=added_views,
        dropped_views=dropped_views,
        modified_views=modified_views,
        added_triggers=added_triggers,
        dropped_triggers=dropped_triggers,
        modified_triggers=modified_triggers,
    )


def _rewrite_create_table_name(sql: str, new_name: str) -> str:
    """Replace the table name in a CREATE TABLE statement with new_name."""
    if not _CREATE_TABLE_RE.match(sql):
        raise ValueError(f"Cannot rewrite CREATE TABLE statement: {sql[:80]}")
    return _CREATE_TABLE_RE.sub(lambda m: f"{m.group(1)}{quote_ident(new_name)}", sql, count=1)


def _format_add_column(table: str, col: ColumnSchema) -> str:
    """Build an ALTER TABLE ... ADD COLUMN statement."""
    parts = [f"ALTER TABLE {quote_ident(table)} ADD COLUMN {quote_ident(col.name)}"]
    if col.col_type:
        parts.append(col.col_type)
    if col.notnull:
        parts.append("NOT NULL")
    if col.default_value is not None:
        parts.append(f"DEFAULT {col.default_value}")
    return " ".join(parts) + ";"


def _format_table_rebuild(
    table_name: str,
    common_columns: tuple[str, ...],
    new_tbl: TableSchema,
) -> list[str]:
    """Emit SQLite 12-step table rebuild statements (views/triggers handled at transaction level)."""
    safe_label = table_name.replace("\n", " ").replace("\r", " ")
    temp_name = f"__sqlite_lens_new_{table_name}"
    lines = [
        f"-- 12-step rebuild for table {safe_label}",
        _rewrite_create_table_name(new_tbl.sql, temp_name).rstrip(";") + ";",
    ]

    if common_columns:
        cols_sql = ", ".join(quote_ident(c) for c in common_columns)
        lines.append(
            f"INSERT INTO {quote_ident(temp_name)} ({cols_sql}) "
            f"SELECT {cols_sql} FROM {quote_ident(table_name)};"
        )

    lines.append(f"DROP TABLE {quote_ident(table_name)};")
    lines.append(f"ALTER TABLE {quote_ident(temp_name)} RENAME TO {quote_ident(table_name)};")

    for idx in new_tbl.indexes:
        if idx.origin == "c" and idx.sql:
            lines.append(idx.sql.rstrip(";") + ";")

    return lines


def generate_migration_sql(diff: SchemaDiff, new_schema: DatabaseSchema) -> str:
    """Generate a transactional SQLite migration script from a SchemaDiff."""
    if diff.is_empty:
        return "-- No schema changes detected.\n"

    lines: list[str] = [
        "-- Generated by sqlite-lens",
        "-- Review carefully and test on a backup before running in production.",
    ]
    uses_fk_off = bool(diff.rebuilt_tables or diff.dropped_tables)
    if uses_fk_off:
        lines.append("PRAGMA foreign_keys = OFF;")
    lines.append("BEGIN TRANSACTION;")
    lines.append("")

    rebuilt_set = set(diff.rebuilt_tables)

    # 1. Drop views & triggers safely: when rebuilding tables, drop all existing views/triggers
    # so SQLite's RENAME TO re-validation never fails on dangling references.
    if rebuilt_set:
        views_to_drop = diff.existing_views
        triggers_to_drop = diff.existing_triggers
    else:
        views_to_drop = diff.dropped_views + diff.modified_views
        triggers_to_drop = diff.dropped_triggers + diff.modified_triggers

    for v in views_to_drop:
        lines.append(f"DROP VIEW IF EXISTS {quote_ident(v)};")
    for t in triggers_to_drop:
        lines.append(f"DROP TRIGGER IF EXISTS {quote_ident(t)};")

    # 2. Drop explicit indexes removed/modified on non-rebuilt tables
    for tname, idx_name in diff.dropped_indexes:
        if tname not in rebuilt_set:
            lines.append(f"DROP INDEX IF EXISTS {quote_ident(idx_name)};")

    # 3. Drop removed tables (ordered children-first)
    for tname in diff.dropped_tables:
        lines.append(f"DROP TABLE {quote_ident(tname)};")

    # 4. Create newly added tables
    for tname in diff.added_tables:
        lines.append(new_schema.tables[tname].sql.rstrip(";") + ";")

    # 5. Simple ALTER TABLE operations on non-rebuilt tables
    for tname, cols in diff.added_columns.items():
        if tname not in rebuilt_set:
            for col in cols:
                lines.append(_format_add_column(tname, col))
    for tname, col_names in diff.dropped_columns.items():
        if tname not in rebuilt_set:
            for cname in col_names:
                lines.append(f"ALTER TABLE {quote_ident(tname)} DROP COLUMN {quote_ident(cname)};")

    # 6. 12-step rebuilds
    for tname in diff.rebuilt_tables:
        lines.append("")
        common_cols = diff.rebuilt_common_columns.get(tname, ())
        lines.extend(_format_table_rebuild(tname, common_cols, new_schema.tables[tname]))

    # 7. Create added/modified explicit indexes on non-rebuilt tables (and new tables)
    for tname, idx in diff.added_indexes:
        if tname not in rebuilt_set and idx.sql:
            lines.append(idx.sql.rstrip(";") + ";")

    # 8. Recreate views & triggers
    if rebuilt_set:
        views_to_create = sorted(new_schema.views)
        triggers_to_create = sorted(new_schema.triggers)
    else:
        views_to_create = list(diff.added_views + diff.modified_views)
        triggers_to_create = list(diff.added_triggers + diff.modified_triggers)

    for v in views_to_create:
        lines.append(new_schema.views[v].sql.rstrip(";") + ";")
    for t in triggers_to_create:
        lines.append(new_schema.triggers[t].sql.rstrip(";") + ";")

    lines.append("")
    if uses_fk_off:
        lines.append("PRAGMA foreign_key_check;")
    lines.append("COMMIT;")
    if uses_fk_off:
        lines.append("PRAGMA foreign_keys = ON;")

    return "\n".join(lines) + "\n"
