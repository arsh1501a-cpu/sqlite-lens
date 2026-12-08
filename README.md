# sqlite-lens


[![Cross-OS CI](https://github.com/arsh1501a-cpu/sqlite-lens/actions/workflows/ci.yml/badge.svg)](https://github.com/arsh1501a-cpu/sqlite-lens/actions/workflows/ci.yml) [![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/arsh1501a-cpu/sqlite-lens)

**Zero-dependency SQLite schema diff, 12-step migration planner, `EXPLAIN QUERY PLAN` index advisor, and offline HTML ERD explorer.**

Built in pure Python 3.11+ standard library (`sqlite3`, `argparse`, `json`, `html`) — runs completely offline on CPU with sub-megabyte memory overhead and zero external packages.

---

## Features

- **Read-Only Introspection (`inspect`)**: Inspect live `.db`/`.sqlite` files (opened via `?mode=ro` URI) or `.sql` DDL scripts into structured JSON or terminal summaries — covering tables, columns, composite foreign keys, partial & expression indexes, `WITHOUT ROWID`/`STRICT` flags, views, triggers, page stats, and `PRAGMA quick_check`.
- **Structural Schema Diff & Safe Migrations (`diff`)**: Compare `.db` or `.sql` schemas, classify every change (`SAFE`, `REBUILD`, `DESTRUCTIVE`), and generate transactional SQLite migrations. Automatically emits SQLite's 12-step table rebuild pattern (`PRAGMA foreign_keys = OFF`, temp table copy, drop/recreate dependent views & triggers, `PRAGMA foreign_key_check`) whenever column types, nullability, defaults, foreign keys, or referenced columns change.
- **Query Plan & Index Advisor (`advisor`)**: Audits unindexed foreign keys, duplicate indexes, leftmost-prefix redundant indexes, tables without primary keys, and freelist bloat. Runs `EXPLAIN QUERY PLAN` on supplied SQL queries to flag full table scans (`SCAN`), temporary B-tree sorts (`USE TEMP B-TREE`), and correlated scalar subqueries, with concrete `CREATE INDEX` suggestions.
- **Offline Interactive HTML ERD (`erd`)**: Generates a single self-contained `.html` file (`file://` compatible, zero CDN requests) with a topological auto-layout SVG Entity-Relationship Diagram, draggable table cards, pan/zoom controls, live table/column search, DDL inspector, Advisor findings, and storage health metrics.

---

## Installation

Requires **Python 3.11+** (zero third-party runtime dependencies).

```bash
git clone https://github.com/arsh1501a-cpu/sqlite-lens.git
cd sqlite-lens
pip install -e .
```

Or run directly without installing:

```bash
python -m sqlite_lens --help
```

---

## Quick Start

### 1. Inspect a database or `.sql` schema
```bash
sqlite-lens inspect app.db
sqlite-lens inspect schema.sql --json
```

### 2. Diff two schemas & generate migration SQL
```bash
sqlite-lens diff v1.db v2.sql --sql migration.sql
# Fail CI (exit code 2) if destructive drops are detected:
sqlite-lens diff v1.db v2.sql --strict
```

### 3. Audit indexes & explain slow queries
```bash
sqlite-lens advisor app.db --query "SELECT id FROM orders WHERE user_id = 42 ORDER BY created_at DESC"
sqlite-lens advisor app.db --queries-file queries.sql --strict
```

### 4. Generate an offline HTML ERD & advisor report
```bash
sqlite-lens erd app.db -o erd.html --queries-file queries.sql
```

---

## Migration Risk Levels

| Risk | Meaning |
| :--- | :--- |
| `SAFE` | Additive tables, nullable/defaulted columns, indexes, views, or triggers. |
| `REBUILD` | Changes requiring SQLite's 12-step table rebuild (constraint/type/FK/referenced-column changes). |
| `DESTRUCTIVE` | Dropped tables or dropped columns that permanently remove data. |

---

## Limitations & No-Warranty Disclaimer

`sqlite-lens` is a static and heuristic developer utility and **can make mistakes** (for example, heuristic `CREATE INDEX` query-plan suggestions do not replace workload benchmarking, and complex custom triggers, virtual tables, or `CHECK` constraints may require manual migration adjustments). **Always back up your database and test generated migration SQL on a staging copy before running it in production.**

THIS SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE. See [LICENSE](LICENSE) for full terms.

---

## Try It Safely in 15 Seconds (Cloud Sandbox & Honest Feedback)

- **Free Browser Sandbox:** Click [**Open in GitHub Codespaces**](https://codespaces.new/arsh1501a-cpu/sqlite-lens) to spin up a clean container with dependencies pre-installed (uses free monthly GitHub quota, zero local changes).
- **Read-Only / Isolated Local Check:**
```bash
git clone https://github.com/arsh1501a-cpu/sqlite-lens.git && cd sqlite-lens
python -B -m unittest discover -s tests -v
python -B -m sqlite_lens --help
```
- **Leave Independent Feedback:** Submit a [**Tester Review**](https://github.com/arsh1501a-cpu/sqlite-lens/issues/new?template=tester-review.yml) or join [**GitHub Discussions**](https://github.com/arsh1501a-cpu/sqlite-lens/discussions).
