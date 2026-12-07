"""Command-line interface for sqlite-lens."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Sequence

from sqlite_lens import __version__
from sqlite_lens.advisor import AdvisorReport, analyze_database, split_sql_statements
from sqlite_lens.diff import SchemaDiff, diff_schemas, generate_migration_sql
from sqlite_lens.html_report import render_html_report
from sqlite_lens.introspect import load_schema
from sqlite_lens.models import DatabaseSchema


def _print_schema_summary(schema: DatabaseSchema) -> None:
    """Print human-readable schema summary to stdout."""
    print(f"Source: {schema.source} (SQLite {schema.stats.sqlite_version})")
    print(
        f"Tables: {len(schema.tables)} | Views: {len(schema.views)} | "
        f"Triggers: {len(schema.triggers)} | Integrity: {'OK' if schema.stats.integrity_ok else 'FAILED'}"
    )
    for tname, tbl in sorted(schema.tables.items()):
        rows_label = f"{tbl.row_count} rows" if tbl.row_count is not None else "DDL"
        print(f"  - {tname} ({len(tbl.columns)} cols, {len(tbl.foreign_keys)} FKs, {len(tbl.indexes)} indexes, {rows_label})")


def _print_diff_summary(diff: SchemaDiff) -> None:
    """Print human-readable diff summary to stdout."""
    if diff.is_empty:
        print("No structural differences detected.")
        return
    print(f"Changes: {len(diff.changes)} | Max Risk: {diff.max_risk.value}")
    for ch in diff.changes:
        print(f"  [{ch.risk.value}] {ch.summary}")


def _print_advisor_summary(report: AdvisorReport) -> None:
    """Print human-readable advisor findings and query plans."""
    if not report.findings and not report.query_plans:
        print("No issues detected.")
        return
    print(f"Advisor Findings: {len(report.findings)} | Query Plans: {len(report.query_plans)}")
    for f in report.findings:
        print(f"  [{f.severity.value}] ({f.code}) {f.title}")
        if f.suggestion_sql:
            print(f"      Suggestion: {f.suggestion_sql}")


def _collect_queries(inline_queries: list[str] | None, queries_file: str | None) -> list[str]:
    """Combine inline --query flags and --queries-file statements."""
    queries: list[str] = []
    if inline_queries:
        for q in inline_queries:
            queries.extend(split_sql_statements(q))
    if queries_file:
        content = Path(queries_file).read_text(encoding="utf-8")
        queries.extend(split_sql_statements(content))
    return queries


def _build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="sqlite-lens",
        description="Zero-dependency SQLite schema diff, 12-step migration planner, query advisor, and offline HTML ERD explorer.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Introspect a SQLite .db or .sql schema.")
    p_inspect.add_argument("source", help="Path to SQLite database or .sql schema file.")
    p_inspect.add_argument("--json", action="store_true", help="Output schema as JSON.")
    p_inspect.add_argument("--no-stats", action="store_true", help="Skip row counts and quick_check.")

    p_diff = sub.add_parser("diff", help="Diff two SQLite schemas and generate safe migration SQL.")
    p_diff.add_argument("old_source", help="Old .db or .sql schema path.")
    p_diff.add_argument("new_source", help="New .db or .sql schema path.")
    p_diff.add_argument("--sql", metavar="FILE", help="Write generated migration SQL to FILE.")
    p_diff.add_argument("--json", action="store_true", help="Output diff report as JSON.")
    p_diff.add_argument("--strict", action="store_true", help="Exit with code 2 if destructive changes exist.")

    p_adv = sub.add_parser("advisor", help="Audit indexes, foreign keys, health, and EXPLAIN QUERY PLAN.")
    p_adv.add_argument("source", help="Path to SQLite database or .sql schema file.")
    p_adv.add_argument("--query", action="append", help="SQL query to run through EXPLAIN QUERY PLAN (repeatable).")
    p_adv.add_argument("--queries-file", help="Path to .sql file containing queries to explain.")
    p_adv.add_argument("--json", action="store_true", help="Output advisor report as JSON.")
    p_adv.add_argument("--strict", action="store_true", help="Exit with code 2 if WARNING/CRITICAL findings exist.")

    p_erd = sub.add_parser("erd", help="Generate a self-contained offline HTML ERD & advisor explorer.")
    p_erd.add_argument("source", help="Path to SQLite database or .sql schema file.")
    p_erd.add_argument("-o", "--output", required=True, help="Output HTML file path.")
    p_erd.add_argument("--query", action="append", help="SQL query to include in advisor tab (repeatable).")
    p_erd.add_argument("--queries-file", help="Path to .sql file containing queries to explain.")
    p_erd.add_argument("--title", help="Custom report title.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run CLI command and return process exit code."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        if args.command == "inspect":
            schema = load_schema(args.source, include_stats=not args.no_stats)
            if args.json:
                print(json.dumps(schema.to_dict(), indent=2))
            else:
                _print_schema_summary(schema)
            return 0

        if args.command == "diff":
            old_schema = load_schema(args.old_source, include_stats=False)
            new_schema = load_schema(args.new_source, include_stats=False)
            diff = diff_schemas(old_schema, new_schema)
            migration_sql = generate_migration_sql(diff, new_schema)

            if args.sql:
                Path(args.sql).write_text(migration_sql, encoding="utf-8")

            if args.json:
                payload = diff.to_dict()
                payload["migration_sql"] = migration_sql
                print(json.dumps(payload, indent=2))
            else:
                _print_diff_summary(diff)
                if not args.sql and not diff.is_empty:
                    print("\n--- Migration SQL ---\n" + migration_sql)

            if args.strict and diff.has_destructive:
                return 2
            return 0

        if args.command == "advisor":
            queries = _collect_queries(args.query, args.queries_file)
            report = analyze_database(args.source, queries=queries or None)
            if args.json:
                print(json.dumps(report.to_dict(), indent=2))
            else:
                _print_advisor_summary(report)
            if args.strict and report.has_warnings_or_worse:
                return 2
            return 0

        if args.command == "erd":
            queries = _collect_queries(args.query, args.queries_file)
            schema = load_schema(args.source, include_stats=True)
            report = analyze_database(args.source, queries=queries or None, schema=schema)
            html_doc = render_html_report(schema, advisor=report, title=args.title)
            Path(args.output).write_text(html_doc, encoding="utf-8")
            print(f"Wrote offline ERD report to {args.output}")
            return 0

    except (FileNotFoundError, ValueError, sqlite3.Error, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


def main_entry() -> None:
    """Console script entry point."""
    raise SystemExit(main())
