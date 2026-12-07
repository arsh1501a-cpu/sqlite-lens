import sqlite3
import tempfile
import unittest
from pathlib import Path

from sqlite_lens.introspect import load_schema, quote_ident


class TestIntrospect(unittest.TestCase):
    def test_quote_ident_escapes_double_quotes(self) -> None:
        self.assertEqual(quote_ident("users"), '"users"')
        self.assertEqual(quote_ident('weird"name'), '"weird""name"')

    def test_load_schema_from_db_extracts_tables_fks_indexes_views_triggers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "app.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                PRAGMA foreign_keys = ON;
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY,
                    email TEXT NOT NULL UNIQUE,
                    role TEXT NOT NULL DEFAULT 'member'
                );
                CREATE TABLE orders (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    total_cents INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                );
                CREATE INDEX idx_orders_user_status ON orders(user_id, status);
                CREATE VIEW active_orders AS SELECT id, user_id, total_cents FROM orders WHERE status != 'cancelled';
                CREATE TRIGGER trg_orders_insert AFTER INSERT ON orders
                BEGIN
                    SELECT 1;
                END;
                INSERT INTO users (email) VALUES ('ada@example.com');
                INSERT INTO orders (user_id, total_cents) VALUES (1, 4200);
                """
            )
            conn.commit()
            conn.close()

            schema = load_schema(db_path)
            self.assertIn("users", schema.tables)
            self.assertIn("orders", schema.tables)
            self.assertEqual(schema.tables["users"].row_count, 1)
            self.assertEqual(schema.tables["orders"].row_count, 1)

            order_cols = {c.name: c for c in schema.tables["orders"].columns}
            self.assertEqual(order_cols["user_id"].col_type, "INTEGER")
            self.assertTrue(order_cols["user_id"].notnull)
            self.assertEqual(order_cols["status"].default_value, "'pending'")

            self.assertEqual(len(schema.tables["orders"].foreign_keys), 1)
            fk = schema.tables["orders"].foreign_keys[0]
            self.assertEqual(fk.from_cols, ("user_id",))
            self.assertEqual(fk.to_table, "users")
            self.assertEqual(fk.to_cols, ("id",))
            self.assertEqual(fk.on_delete, "CASCADE")

            idx_names = {idx.name for idx in schema.tables["orders"].indexes}
            self.assertIn("idx_orders_user_status", idx_names)

            self.assertIn("active_orders", schema.views)
            self.assertIn("trg_orders_insert", schema.triggers)
            self.assertGreater(schema.stats.page_size, 0)
            self.assertTrue(schema.stats.integrity_ok)

    def test_load_schema_from_sql_file_and_composite_fk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sql_path = Path(tmp) / "schema.sql"
            sql_path.write_text(
                """
                CREATE TABLE tenants (
                    org_id INTEGER NOT NULL,
                    dept_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    PRIMARY KEY (org_id, dept_id)
                );
                CREATE TABLE memberships (
                    id INTEGER PRIMARY KEY,
                    org_id INTEGER NOT NULL,
                    dept_id INTEGER NOT NULL,
                    FOREIGN KEY (org_id, dept_id) REFERENCES tenants(org_id, dept_id) ON DELETE RESTRICT
                );
                """,
                encoding="utf-8",
            )
            schema = load_schema(sql_path)
            self.assertEqual(len(schema.tables["memberships"].foreign_keys), 1)
            fk = schema.tables["memberships"].foreign_keys[0]
            self.assertEqual(fk.from_cols, ("org_id", "dept_id"))
            self.assertEqual(fk.to_cols, ("org_id", "dept_id"))
            self.assertEqual(fk.on_delete, "RESTRICT")

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_schema("C:/nonexistent/path/missing.db")

    def test_partial_index_with_parens_and_expression_indexes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sql_path = Path(tmp) / "expr.sql"
            sql_path.write_text(
                """
                CREATE TABLE accounts (
                    id INTEGER PRIMARY KEY,
                    email TEXT NOT NULL,
                    username TEXT NOT NULL,
                    status TEXT NOT NULL
                ) STRICT; -- WITHOUT ROWID comment should be ignored
                CREATE INDEX idx_acc_email_lower ON accounts(lower(email)) WHERE status IN ('active', 'pending');
                CREATE INDEX idx_acc_user_upper ON accounts(upper(username));
                """,
                encoding="utf-8",
            )
            schema = load_schema(sql_path)
            tbl = schema.tables["accounts"]
            self.assertTrue(tbl.strict)
            self.assertFalse(tbl.without_rowid)
            idxs = {i.name: i for i in tbl.indexes}
            self.assertEqual(idxs["idx_acc_email_lower"].where_clause, "status IN ('active', 'pending')")
            self.assertNotEqual(
                idxs["idx_acc_email_lower"].columns,
                idxs["idx_acc_user_upper"].columns,
            )


if __name__ == "__main__":
    unittest.main()
