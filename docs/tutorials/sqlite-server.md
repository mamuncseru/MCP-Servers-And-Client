# 01 · SQLite server & read-only layers

The SQLite server (`mcpsuite/servers/sqlite_server.py`) exposes database schema
metadata as MCP **resources** and read-only SQL operations as MCP **tools**.

## 1. Test `guard_sql()` directly

`guard_sql()` is Layer 3 of the read-only stack. It scrubs SQL comments and
quoted strings first, then verifies there is only one statement, that it begins
with `SELECT`, `WITH`, or `VALUES`, and that no write/DDL keyword appears
anywhere in the scrubbed text.

```python
from mcpsuite.servers.sqlite_server import guard_sql, UnsafeSQLError

for sql in [
    "SELECT name FROM customers WHERE country = 'UK'",
    "SELECT 'delete from orders'",
    "DELETE FROM orders WHERE status = 'pending'",
    "WITH cte AS (SELECT 1) DELETE FROM orders",
    "SELECT 1; DROP TABLE orders",
]:
    try:
        guard_sql(sql)
        print("ALLOW:", sql)
    except UnsafeSQLError as exc:
        print("BLOCK:", sql, "->", exc)
```

Real output:

```text
ALLOW: SELECT name FROM customers WHERE country = 'UK'
ALLOW: SELECT 'delete from orders'
BLOCK: DELETE FROM orders WHERE status = 'pending' -> this server is read-only: statements must start with SELECT/WITH/VALUES, got 'DELETE'
BLOCK: WITH cte AS (SELECT 1) DELETE FROM orders -> this server is read-only: disallowed keyword(s) DELETE
BLOCK: SELECT 1; DROP TABLE orders -> only one statement per call (2 found); split them into separate query calls
```

Notice two subtle cases:

- `SELECT 'delete from orders'` is **allowed** because `'delete from orders'` is
  a string literal, blanked out by `_scrub()` before keyword scanning.
- `WITH cte AS (SELECT 1) DELETE FROM orders` is **blocked** even though it
  starts with `WITH`.

## 2. Query and read resources over MCP

Now seed the demo database (`customers`, `products`, `orders`, `order_items`,
and the `order_totals` view), connect over in-memory MCP streams, read
`schema://tables`, run a parameterised query, and observe a rejected `DELETE`:

```python
import asyncio, tempfile
from pathlib import Path
from mcpsuite.servers.demo_data import seed_demo_database
from mcpsuite.servers.sqlite_server import build_server
from mcpsuite.client.hub import InProcessServerSpec, ServerHub

async def main():
    with tempfile.TemporaryDirectory() as tmp:
        db = seed_demo_database(Path(tmp) / "demo.db")
        spec = InProcessServerSpec("sqlite", build_server(db))
        async with ServerHub([spec], strict=True) as hub:
            res = await hub.read_resource("schema://tables")
            print("schema://tables:", res.text)

            q = await hub.call_tool(
                "sqlite__query",
                {
                    "sql": "SELECT name, country FROM customers WHERE country = ?",
                    "params": ["UK"],
                },
            )
            print("query ok:", q.ok, "rows:", q.structured["rows"])

            bad = await hub.call_tool("sqlite__query", {"sql": "DELETE FROM orders"})
            print("delete ok:", bad.ok, "msg:", bad.text)

asyncio.run(main())
```

Real output:

```text
schema://tables: {
  "tables": [
    "customers",
    "order_items",
    "order_totals",
    "orders",
    "products"
  ]
}
query ok: True rows: [['Ada Lovelace', 'UK'], ['Alan Turing', 'UK']]
delete ok: False msg: Error executing tool query: this server is read-only: statements must start with SELECT/WITH/VALUES, got 'DELETE'
```

Even if Layer 3 (`guard_sql`) were bypassed, Layer 1 (`file:<path>?mode=ro`)
and Layer 2 (`PRAGMA query_only = ON`) independently prevent SQLite from
writing to disk.

## 3. Running standalone over stdio

```bash
.venv/bin/python -m mcpsuite.servers.demo_data demo.db
.venv/bin/python -m mcpsuite.servers.sqlite_server --db demo.db --max-rows 200 --timeout 5.0
```
