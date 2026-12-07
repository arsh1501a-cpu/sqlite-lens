import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from sqlite_lens.cli import main


class TestCliAndHtml(unittest.TestCase):
    def test_cli_inspect_diff_advisor_and_erd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            old_db = tmp_path / "v1.db"
            new_sql = tmp_path / "v2.sql"
            mig_sql = tmp_path / "migration.sql"
            erd_html = tmp_path / "erd.html"
            queries_sql = tmp_path / "queries.sql"

            conn = sqlite3.connect(old_db)
            conn.executescript(
                """
                CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
                CREATE TABLE books (
                    id INTEGER PRIMARY KEY,
                    author_id INTEGER NOT NULL REFERENCES authors(id),
                    title TEXT NOT NULL
                );
                INSERT INTO authors (name) VALUES ('Ursula');
                INSERT INTO books (author_id, title) VALUES (1, 'Earthsea');
                """
            )
            conn.commit()
            conn.close()

            new_sql.write_text(
                """
                CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT NOT NULL, country TEXT);
                CREATE TABLE books (
                    id INTEGER PRIMARY KEY,
                    author_id INTEGER NOT NULL REFERENCES authors(id),
                    title TEXT NOT NULL
                );
                CREATE INDEX idx_books_author ON books(author_id);
                """,
                encoding="utf-8",
            )
            queries_sql.write_text(
                "SELECT title FROM books WHERE author_id = 1;",
                encoding="utf-8",
            )

            # inspect --json
            with redirect_stdout(io.StringIO()) as buf:
                rc_inspect = main(["inspect", str(old_db), "--json"])
            self.assertEqual(rc_inspect, 0)
            self.assertIn("authors", json.loads(buf.getvalue())["tables"])

            # diff --sql
            with redirect_stdout(io.StringIO()):
                rc_diff = main(["diff", str(old_db), str(new_sql), "--sql", str(mig_sql), "--strict"])
            self.assertEqual(rc_diff, 0)
            self.assertTrue(mig_sql.exists())

            # advisor --strict should return exit code 2 because author_id is unindexed in old_db
            with redirect_stdout(io.StringIO()):
                rc_advisor = main(["advisor", str(old_db), "--queries-file", str(queries_sql), "--strict"])
            self.assertEqual(rc_advisor, 2)

            # erd -o
            with redirect_stdout(io.StringIO()):
                rc_erd = main(["erd", str(old_db), "-o", str(erd_html), "--queries-file", str(queries_sql)])
            self.assertEqual(rc_erd, 0)
            html_content = erd_html.read_text(encoding="utf-8")
            self.assertIn("authors", html_content)
            self.assertIn("books", html_content)
            self.assertNotIn("https://cdn", html_content)
            self.assertIn("<svg", html_content)

    def test_html_escapes_malicious_script_tags_in_identifiers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "xss.db"
            erd_html = tmp_path / "erd.html"
            conn = sqlite3.connect(db_path)
            conn.execute('CREATE TABLE "bad</script><script>alert(1)" (id INTEGER PRIMARY KEY);')
            conn.commit()
            conn.close()

            with redirect_stdout(io.StringIO()):
                rc = main(["erd", str(db_path), "-o", str(erd_html)])
            self.assertEqual(rc, 0)
            html_content = erd_html.read_text(encoding="utf-8")
            self.assertNotIn("<script>alert(1)", html_content)

    def test_cli_handles_corrupt_or_invalid_sql_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_sql = Path(tmp) / "bad.sql"
            bad_sql.write_text("CREATE TABLE broken (;", encoding="utf-8")
            with redirect_stderr(io.StringIO()) as err_buf:
                rc = main(["inspect", str(bad_sql)])
            self.assertEqual(rc, 1)
            self.assertIn("Error:", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
