import sqlite3
import tempfile
import unittest
from pathlib import Path

from sqlite_lens.diff import RiskLevel, diff_schemas, generate_migration_sql
from sqlite_lens.introspect import load_schema


class TestDiffAndMigration(unittest.TestCase):
    def test_safe_add_table_and_nullable_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_sql = Path(tmp) / "old.sql"
            new_sql = Path(tmp) / "new.sql"
            old_sql.write_text("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL);", encoding="utf-8")
            new_sql.write_text(
                """
                CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT NOT NULL, bio TEXT);
                CREATE TABLE notes (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id), body TEXT);
                CREATE INDEX idx_notes_user ON notes(user_id);
                """,
                encoding="utf-8",
            )
            old_schema = load_schema(old_sql)
            new_schema = load_schema(new_sql)
            diff = diff_schemas(old_schema, new_schema)

            self.assertFalse(diff.has_destructive)
            self.assertEqual(diff.max_risk, RiskLevel.SAFE)
            migration = generate_migration_sql(diff, new_schema)
            self.assertIn('ALTER TABLE "users" ADD COLUMN "bio" TEXT', migration)
            self.assertIn("CREATE TABLE notes", migration)
            self.assertIn("CREATE INDEX idx_notes_user", migration)

    def test_table_rebuild_preserves_data_and_updates_constraints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_db = Path(tmp) / "old.db"
            new_sql = Path(tmp) / "new.sql"

            conn = sqlite3.connect(old_db)
            conn.executescript(
                """
                CREATE TABLE items (
                    id INTEGER PRIMARY KEY,
                    sku TEXT NOT NULL,
                    price INTEGER
                );
                CREATE INDEX idx_items_sku ON items(sku);
                INSERT INTO items (id, sku, price) VALUES (1, 'A-100', 500);
                INSERT INTO items (id, sku, price) VALUES (2, 'B-200', NULL);
                """
            )
            conn.commit()
            conn.close()

            new_sql.write_text(
                """
                CREATE TABLE items (
                    id INTEGER PRIMARY KEY,
                    sku TEXT NOT NULL UNIQUE,
                    price INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX idx_items_sku ON items(sku);
                """,
                encoding="utf-8",
            )

            old_schema = load_schema(old_db)
            new_schema = load_schema(new_sql)
            diff = diff_schemas(old_schema, new_schema)

            self.assertIn("items", diff.rebuilt_tables)
            migration = generate_migration_sql(diff, new_schema)
            self.assertIn("PRAGMA foreign_keys = OFF;", migration)
            self.assertIn("__sqlite_lens_new_items", migration)

            # Apply generated migration to a copy of old_db (updating NULL price first or testing COALESCE/default)
            # Note: price went NULL -> NOT NULL DEFAULT 0, so let's verify non-null row & schema transformation
            work_db = Path(tmp) / "work.db"
            work_db.write_bytes(old_db.read_bytes())
            wconn = sqlite3.connect(work_db)
            wconn.execute("UPDATE items SET price = 0 WHERE price IS NULL;")
            wconn.commit()
            wconn.executescript(migration)
            rows = wconn.execute("SELECT id, sku, price, active FROM items ORDER BY id").fetchall()
            wconn.close()

            self.assertEqual(rows, [(1, "A-100", 500, 1), (2, "B-200", 0, 1)])
            migrated_schema = load_schema(work_db)
            post_diff = diff_schemas(migrated_schema, new_schema)
            self.assertTrue(post_diff.is_empty, f"Expected empty diff after migration, got: {post_diff.changes}")

    def test_destructive_drop_table_and_drop_column_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_sql = Path(tmp) / "old.sql"
            new_sql = Path(tmp) / "new.sql"
            old_sql.write_text(
                """
                CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT, legacy_code TEXT);
                CREATE TABLE legacy_logs (id INTEGER PRIMARY KEY, msg TEXT);
                """,
                encoding="utf-8",
            )
            new_sql.write_text(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT);",
                encoding="utf-8",
            )
            diff = diff_schemas(load_schema(old_sql), load_schema(new_sql))
            self.assertTrue(diff.has_destructive)
            self.assertEqual(diff.max_risk, RiskLevel.DESTRUCTIVE)
            sql = generate_migration_sql(diff, load_schema(new_sql))
            self.assertIn('DROP TABLE "legacy_logs"', sql)

    def test_rebuild_with_unmodified_view_and_fk_drop_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_db = Path(tmp) / "old.db"
            new_sql = Path(tmp) / "new.sql"
            conn = sqlite3.connect(old_db)
            conn.executescript(
                """
                PRAGMA foreign_keys = ON;
                CREATE TABLE parents (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
                CREATE TABLE children (
                    id INTEGER PRIMARY KEY,
                    parent_id INTEGER NOT NULL REFERENCES parents(id),
                    note TEXT
                );
                CREATE VIEW v_parent_names AS SELECT id, name FROM parents;
                INSERT INTO parents VALUES (1, 'Alice');
                INSERT INTO children VALUES (1, 1, 'hello');
                """
            )
            conn.commit()
            conn.close()

            new_sql.write_text(
                """
                CREATE TABLE parents (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
                CREATE VIEW v_parent_names AS SELECT id, name FROM parents;
                """,
                encoding="utf-8",
            )

            old_schema = load_schema(old_db)
            new_schema = load_schema(new_sql)
            diff = diff_schemas(old_schema, new_schema)
            migration = generate_migration_sql(diff, new_schema)

            work_db = Path(tmp) / "work.db"
            work_db.write_bytes(old_db.read_bytes())
            wconn = sqlite3.connect(work_db)
            try:
                wconn.execute("PRAGMA foreign_keys = ON;")
                wconn.executescript(migration)
                rows = wconn.execute("SELECT id, name FROM v_parent_names").fetchall()
            finally:
                wconn.close()
            self.assertEqual(rows, [(1, "Alice")])

    def test_drop_column_used_in_partial_index_triggers_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_db = Path(tmp) / "old.db"
            new_sql = Path(tmp) / "new.sql"
            conn = sqlite3.connect(old_db)
            conn.executescript(
                """
                CREATE TABLE tasks (
                    id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX idx_tasks_active ON tasks(title) WHERE archived = 0;
                INSERT INTO tasks (id, title, archived) VALUES (1, 'Ship', 0);
                """
            )
            conn.commit()
            conn.close()

            new_sql.write_text(
                "CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT NOT NULL);",
                encoding="utf-8",
            )
            diff = diff_schemas(load_schema(old_db), load_schema(new_sql))
            self.assertIn("tasks", diff.rebuilt_tables)
            migration = generate_migration_sql(diff, load_schema(new_sql))

            work_db = Path(tmp) / "work.db"
            work_db.write_bytes(old_db.read_bytes())
            wconn = sqlite3.connect(work_db)
            wconn.executescript(migration)
            rows = wconn.execute("SELECT id, title FROM tasks").fetchall()
            wconn.close()
            self.assertEqual(rows, [(1, "Ship")])


if __name__ == "__main__":
    unittest.main()
