"""SQLite query plan analyzer, index advisor, and database health auditor."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from sqlite_lens.introspect import load_schema, open_readonly
from sqlite_lens.models import DatabaseSchema, DatabaseStats, IndexSchema, TableSchema
from sqlite_lens.sql_lex import quote_ident, split_sql_statements

__all__ = [
    "Severity",
    "AdvisorFinding",
    "QueryPlanStep",
    "QueryPlanResult",
    "AdvisorReport",
    "analyze_database",
    "split_sql_statements",
]

_SCAN_RE = re.compile(
    r'^SCAN\s+(?:TABLE\s+)?(?:"((?:[^"]|"")+)"|([^\s(]+))',
    re.IGNORECASE,
)


class Severity(str, Enum):
    """Advisor finding severity."""

    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True)
class AdvisorFinding:
    """Actionable schema, index, or query-plan finding."""

    code: str
    severity: Severity
    table: str | None
    title: str
    detail: str
    suggestion_sql: str | None = None


@dataclass(frozen=True)
class QueryPlanStep:
    """Single row from SQLite EXPLAIN QUERY PLAN."""

    id: int
    parent: int
    detail: str


@dataclass(frozen=True)
class QueryPlanResult:
    """Analyzed execution plan for one SQL query."""

    sql: str
    steps: tuple[QueryPlanStep, ...]
    has_full_scan: bool
    has_temp_btree: bool
    has_correlated_subquery: bool
    suggested_indexes: tuple[str, ...]
    error: str | None = None


@dataclass(frozen=True)
class AdvisorReport:
    """Complete advisor output combining schema lints and query-plan diagnostics."""

    source: str
    findings: tuple[AdvisorFinding, ...]
    query_plans: tuple[QueryPlanResult, ...]
    stats: DatabaseStats

    @property
    def has_warnings_or_worse(self) -> bool:
        """Return True when at least one WARNING or CRITICAL finding exists."""
        return any(f.severity in (Severity.WARNING, Severity.CRITICAL) for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        """Convert advisor report into a JSON-serializable dictionary."""
        return {
            "source": self.source,
            "stats": asdict(self.stats),
            "findings": [{**asdict(f), "severity": f.severity.value} for f in self.findings],
            "query_plans": [
                {
                    **asdict(qp),
                    "steps": [asdict(s) for s in qp.steps],
                    "suggested_indexes": list(qp.suggested_indexes),
                }
                for qp in self.query_plans
            ],
        }


def _format_create_index(table_name: str, cols: list[str] | tuple[str, ...]) -> str:
    """Build a standard CREATE INDEX statement."""
    cols_sql = ", ".join(quote_ident(c) for c in cols)
    idx_name = f"idx_{table_name}_{'_'.join(cols)}"
    return f"CREATE INDEX {quote_ident(idx_name)} ON {quote_ident(table_name)}({cols_sql});"


def _fk_is_indexed(table: TableSchema, fk_cols: tuple[str, ...]) -> bool:
    """Check whether a table's PK or any non-partial index covers fk_cols as a leading prefix."""
    fk_set = set(fk_cols)
    pk_cols = table.primary_key_columns
    if pk_cols and len(pk_cols) >= len(fk_cols) and set(pk_cols[: len(fk_cols)]) == fk_set:
        return True
    for idx in table.indexes:
        if idx.partial:
            continue
        idx_cols = tuple(c.name for c in idx.columns)
        if len(idx_cols) >= len(fk_cols) and set(idx_cols[: len(fk_cols)]) == fk_set:
            return True
    return False


def _audit_table_indexes(tname: str, table: TableSchema) -> list[AdvisorFinding]:
    """Detect duplicate and redundant indexes on a single table."""
    findings: list[AdvisorFinding] = []
    explicit_idxs: list[IndexSchema] = [i for i in table.indexes if i.origin == "c" and i.columns]

    seen_signatures: dict[tuple[Any, ...], str] = {}
    duplicate_names: set[str] = set()
    for idx in explicit_idxs:
        sig = (tuple((c.name, c.desc, c.collate) for c in idx.columns), idx.where_clause)
        if sig in seen_signatures:
            duplicate_names.add(idx.name)
            findings.append(
                AdvisorFinding(
                    code="DUPLICATE_INDEX",
                    severity=Severity.WARNING,
                    table=tname,
                    title=f"Duplicate index '{idx.name}' matches '{seen_signatures[sig]}' on {tname}",
                    detail="Both indexes cover identical columns and filter predicate, doubling write overhead.",
                    suggestion_sql=f"DROP INDEX {quote_ident(idx.name)};",
                )
            )
        else:
            seen_signatures[sig] = idx.name

    for idx_a in explicit_idxs:
        if idx_a.unique or idx_a.name in duplicate_names:
            continue
        cols_a = tuple((c.name, c.desc, c.collate) for c in idx_a.columns)
        for idx_b in explicit_idxs:
            if idx_a.name == idx_b.name or idx_b.name in duplicate_names:
                continue
            cols_b = tuple((c.name, c.desc, c.collate) for c in idx_b.columns)
            if (
                len(cols_a) < len(cols_b)
                and cols_b[: len(cols_a)] == cols_a
                and idx_a.where_clause == idx_b.where_clause
            ):
                findings.append(
                    AdvisorFinding(
                        code="REDUNDANT_INDEX",
                        severity=Severity.INFO,
                        table=tname,
                        title=f"Redundant prefix index '{idx_a.name}' covered by '{idx_b.name}'",
                        detail=f"Index '{idx_a.name}' is a strict leftmost prefix of '{idx_b.name}' on {tname}.",
                        suggestion_sql=f"DROP INDEX {quote_ident(idx_a.name)};",
                    )
                )
                break

    return findings


def _audit_schema_lints(schema: DatabaseSchema) -> list[AdvisorFinding]:
    """Run static schema, foreign-key, index-redundancy, and storage checks."""
    findings: list[AdvisorFinding] = []

    for tname, table in sorted(schema.tables.items()):
        if not table.primary_key_columns:
            findings.append(
                AdvisorFinding(
                    code="NO_PRIMARY_KEY",
                    severity=Severity.WARNING,
                    table=tname,
                    title=f"Table '{tname}' has no explicit PRIMARY KEY",
                    detail="Tables without an explicit PRIMARY KEY rely on implicit rowid and complicate safe diffs/replication.",
                )
            )

        for fk in table.foreign_keys:
            if not _fk_is_indexed(table, fk.from_cols):
                findings.append(
                    AdvisorFinding(
                        code="UNINDEXED_FK",
                        severity=Severity.WARNING,
                        table=tname,
                        title=f"Unindexed foreign key on {tname}({', '.join(fk.from_cols)})",
                        detail=f"Deletes/updates on '{fk.to_table}' or joins on {tname}({', '.join(fk.from_cols)}) trigger full table scans.",
                        suggestion_sql=_format_create_index(tname, fk.from_cols),
                    )
                )

        findings.extend(_audit_table_indexes(tname, table))

    stats = schema.stats
    if stats.page_count > 0 and (stats.freelist_count / stats.page_count) >= 0.20:
        pct = round((stats.freelist_count / stats.page_count) * 100, 1)
        findings.append(
            AdvisorFinding(
                code="HIGH_FREELIST",
                severity=Severity.INFO,
                table=None,
                title=f"High free-page ratio ({pct}%)",
                detail=f"{stats.freelist_count} of {stats.page_count} pages are on the freelist.",
                suggestion_sql="VACUUM;",
            )
        )

    if not stats.integrity_ok:
        findings.append(
            AdvisorFinding(
                code="INTEGRITY_FAILURE",
                severity=Severity.CRITICAL,
                table=None,
                title="PRAGMA quick_check failed",
                detail="Database reported integrity issues.",
            )
        )

    return findings


def _suggest_index_for_query(sql: str, table_name: str, schema: DatabaseSchema) -> str | None:
    """Heuristically extract WHERE equality/range and ORDER BY columns for an index hint."""
    table = schema.tables.get(table_name)
    if not table:
        return None

    valid_cols = {c.name: c.name for c in table.columns}
    valid_lower = {c.name.lower(): c.name for c in table.columns}
    pk_cols = set(table.primary_key_columns)

    where_match = re.search(
        r"\bWHERE\b(.+?)(?:\bGROUP\s+BY\b|\bORDER\s+BY\b|\bLIMIT\b|$)",
        sql,
        re.IGNORECASE | re.DOTALL,
    )
    order_match = re.search(
        r"\bORDER\s+BY\b(.+?)(?:\bLIMIT\b|$)",
        sql,
        re.IGNORECASE | re.DOTALL,
    )

    eq_cols: list[str] = []
    range_cols: list[str] = []
    order_cols: list[str] = []

    def _resolve_col(raw: str) -> str | None:
        cleaned = raw.strip('"').strip("`").strip("[]")
        return valid_cols.get(cleaned) or valid_lower.get(cleaned.lower())

    if where_match:
        where_clause = where_match.group(1)
        for col_tok, op in re.findall(
            r'(?:\b[A-Za-z_][A-Za-z0-9_]*\.)?("[^"]+"|[A-Za-z_][A-Za-z0-9_]*)\s*(=|IN\b|IS\b|<=|>=|<|>)',
            where_clause,
            re.IGNORECASE,
        ):
            resolved = _resolve_col(col_tok)
            if not resolved or resolved in pk_cols:
                continue
            target = eq_cols if op.upper() in {"=", "IN", "IS"} else range_cols
            if resolved not in eq_cols and resolved not in range_cols:
                target.append(resolved)

    if order_match:
        order_clause = order_match.group(1)
        for col_tok in re.findall(
            r'(?:\b[A-Za-z_][A-Za-z0-9_]*\.)?("[^"]+"|[A-Za-z_][A-Za-z0-9_]*)',
            order_clause,
        ):
            if col_tok.upper() in {"ASC", "DESC", "NULLS", "FIRST", "LAST"}:
                continue
            resolved = _resolve_col(col_tok)
            if resolved and resolved not in pk_cols and resolved not in eq_cols and resolved not in range_cols and resolved not in order_cols:
                order_cols.append(resolved)

    # Equality columns first, then ORDER BY / range columns
    candidate_cols = eq_cols + range_cols + order_cols
    if not candidate_cols:
        return None
    return _format_create_index(table_name, candidate_cols)


def _resolve_scanned_table(step_detail: str, schema: DatabaseSchema) -> str | None:
    """Resolve the scanned table name from an EXPLAIN QUERY PLAN detail line."""
    upper = step_detail.strip().upper()
    if upper.startswith("SCAN CONSTANT") or upper.startswith("SCAN SUBQUERY") or upper.startswith("SCAN (SUBQUERY"):
        return None
    m = _SCAN_RE.match(step_detail.strip())
    if not m:
        return None
    raw_name = (m.group(1).replace('""', '"') if m.group(1) is not None else m.group(2))
    if raw_name in schema.tables:
        return raw_name
    lower_map = {t.lower(): t for t in schema.tables}
    return lower_map.get(raw_name.lower())


def _analyze_query_plans(
    conn: sqlite3.Connection,
    schema: DatabaseSchema,
    queries: list[str],
) -> tuple[list[QueryPlanResult], list[AdvisorFinding]]:
    """Run EXPLAIN QUERY PLAN for each query in read-only mode."""
    plans: list[QueryPlanResult] = []
    findings: list[AdvisorFinding] = []

    expanded_queries: list[str] = []
    for q in queries:
        expanded_queries.extend(split_sql_statements(q))

    for stmt in expanded_queries:
        try:
            rows = conn.execute(f"EXPLAIN QUERY PLAN {stmt}").fetchall()
        except sqlite3.Error as exc:
            plans.append(
                QueryPlanResult(
                    sql=stmt,
                    steps=(),
                    has_full_scan=False,
                    has_temp_btree=False,
                    has_correlated_subquery=False,
                    suggested_indexes=(),
                    error=str(exc),
                )
            )
            findings.append(
                AdvisorFinding(
                    code="QUERY_PLAN_ERROR",
                    severity=Severity.WARNING,
                    table=None,
                    title="Could not explain query",
                    detail=f"{exc} (SQL: {stmt[:120]})",
                )
            )
            continue

        steps = tuple(QueryPlanStep(id=int(r[0]), parent=int(r[1]), detail=str(r[3])) for r in rows)
        has_full_scan = False
        has_temp_btree = False
        has_correlated = False
        suggestions: list[str] = []

        for step in steps:
            d_upper = step.detail.upper()
            if "SCAN " in d_upper and "USING INDEX" not in d_upper and "USING COVERING INDEX" not in d_upper:
                if d_upper.strip().startswith(("SCAN CONSTANT", "SCAN SUBQUERY", "SCAN (SUBQUERY")):
                    continue
                has_full_scan = True
                scanned_table = _resolve_scanned_table(step.detail, schema)
                hint = _suggest_index_for_query(stmt, scanned_table, schema) if scanned_table else None
                if hint and hint not in suggestions:
                    suggestions.append(hint)
                findings.append(
                    AdvisorFinding(
                        code="FULL_TABLE_SCAN",
                        severity=Severity.WARNING,
                        table=scanned_table,
                        title=f"Full table scan detected{f' on {scanned_table}' if scanned_table else ''}",
                        detail=f"Plan step: {step.detail} | Query: {stmt[:120]}",
                        suggestion_sql=hint,
                    )
                )

            if "USE TEMP B-TREE" in d_upper:
                has_temp_btree = True
                findings.append(
                    AdvisorFinding(
                        code="TEMP_BTREE_SORT",
                        severity=Severity.INFO,
                        table=None,
                        title="Temporary B-Tree sort/grouping in query plan",
                        detail=f"Plan step: {step.detail} | Query: {stmt[:120]}",
                    )
                )

            if "CORRELATED SCALAR SUBQUERY" in d_upper:
                has_correlated = True
                findings.append(
                    AdvisorFinding(
                        code="CORRELATED_SUBQUERY",
                        severity=Severity.WARNING,
                        table=None,
                        title="Correlated scalar subquery detected",
                        detail=f"Plan step: {step.detail} | Query: {stmt[:120]}",
                    )
                )

        plans.append(
            QueryPlanResult(
                sql=stmt,
                steps=steps,
                has_full_scan=has_full_scan,
                has_temp_btree=has_temp_btree,
                has_correlated_subquery=has_correlated,
                suggested_indexes=tuple(suggestions),
            )
        )

    return plans, findings


def analyze_database(
    source: str | Path,
    queries: list[str] | None = None,
    schema: DatabaseSchema | None = None,
) -> AdvisorReport:
    """Analyze a SQLite DB or .sql schema for index health and query-plan efficiency."""
    loaded_schema = schema or load_schema(source, include_stats=True)
    findings = _audit_schema_lints(loaded_schema)
    query_plans: list[QueryPlanResult] = []

    if queries:
        with open_readonly(source) as (conn, _is_sql):
            q_plans, q_findings = _analyze_query_plans(conn, loaded_schema, queries)
            query_plans.extend(q_plans)
            findings.extend(q_findings)

    return AdvisorReport(
        source=str(source),
        findings=tuple(findings),
        query_plans=tuple(query_plans),
        stats=loaded_schema.stats,
    )
