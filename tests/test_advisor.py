import sqlite3
import tempfile
import unittest
from pathlib import Path

from sqlite_lens.advisor import Severity, analyze_database, split_sql_statements


class TestAdvisor(unittest.TestCase):
    def test_detects_unindexed_fk_redundant_index_and_missing_pk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "sample.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE parents (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE children (
                    id INTEGER PRIMARY KEY,
                    parent_id INTEGER NOT NULL REFERENCES parents(id),
                    tag TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE scratch_log (msg TEXT);
                CREATE INDEX idx_children_tag ON children(tag);
                CREATE INDEX idx_children_tag_created ON children(tag, created_at);
                """
            )
            conn.commit()
            conn.close()

            report = analyze_database(db_path)
            codes = {f.code for f in report.findings}
            self.assertIn("UNINDEXED_FK", codes)
            self.assertIn("REDUNDANT_INDEX", codes)
            self.assertIn("NO_PRIMARY_KEY", codes)

            unindexed = [f for f in report.findings if f.code == "UNINDEXED_FK"]
            self.assertTrue(any("parent_id" in (f.suggestion_sql or "") for f in unindexed))

    def test_query_plan_flags_full_table_scan_and_temp_btree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "queries.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE events (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                INSERT INTO events (user_id, event_type, created_at) VALUES (1, 'click', 100);
                INSERT INTO events (user_id, event_type, created_at) VALUES (2, 'view', 200);
                """
            )
            conn.commit()
            conn.close()

            report = analyze_database(
                db_path,
                queries=[
                    "SELECT id FROM events WHERE user_id = 1 ORDER BY created_at DESC",
                ],
            )
            self.assertEqual(len(report.query_plans), 1)
            qp = report.query_plans[0]
            self.assertTrue(qp.has_full_scan)
            self.assertTrue(qp.has_temp_btree)
            self.assertTrue(any(f.severity == Severity.WARNING for f in report.findings))
            self.assertTrue(any("CREATE INDEX" in s for s in qp.suggested_indexes))

    def test_indexed_fk_does_not_trigger_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "clean.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE orgs (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
                CREATE TABLE members (
                    id INTEGER PRIMARY KEY,
                    org_id INTEGER NOT NULL REFERENCES orgs(id)
                );
                CREATE INDEX idx_members_org_id ON members(org_id);
                """
            )
            conn.commit()
            conn.close()

            report = analyze_database(db_path)
            codes = {f.code for f in report.findings}
            self.assertNotIn("UNINDEXED_FK", codes)
            self.assertNotIn("NO_PRIMARY_KEY", codes)

    def test_split_sql_statements_comments_and_distinct_expression_indexes(self) -> None:
        stmts = split_sql_statements("SELECT id--comment\nFROM t; SELECT [a;b] FROM t2;")
        self.assertEqual(len(stmts), 2)
        self.assertEqual(" ".join(stmts[0].split()), "SELECT id FROM t")
        self.assertIn("[a;b]", stmts[1])

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "expr.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT, name TEXT);
                CREATE INDEX idx_lower_email ON users(lower(email));
                CREATE INDEX idx_upper_name ON users(upper(name));
                """
            )
            conn.commit()
            conn.close()

            report = analyze_database(db_path, queries=["SELECT 1"])
            codes = {f.code for f in report.findings}
            self.assertNotIn("DUPLICATE_INDEX", codes)
            self.assertNotIn("FULL_TABLE_SCAN", codes)


if __name__ == "__main__":
    unittest.main()
