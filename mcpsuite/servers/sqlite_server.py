"""SQLite MCP server: schema as resources, queries as tools, read-only enforced.

Read-only is enforced in three independent layers, because any one of them can be
argued around:

1. **Connection**: opened with the URI form `file:...?mode=ro`, so SQLite itself
   refuses to write through this handle.
2. **`PRAGMA query_only`**: set on every connection; blocks writes even on a handle
   that was somehow opened read-write.
3. **SQL gate** (`guard_sql`): the statement must be a *single* `SELECT` or `WITH`
   query, and no write/DDL/side-effect keyword may appear outside of string literals.

Layer 3 exists so the model gets a clear "that isn't allowed" message instead of an
opaque `attempt to write a readonly database`; layers 1 and 2 exist so a bug in
layer 3 is not a data-loss bug.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

DEFAULT_MAX_ROWS = 200
DEFAULT_TIMEOUT_S = 5.0

# Statements that may open a read query. `EXPLAIN` is handled by `explain_query`,
# which prefixes the plan itself after guarding the inner statement.
_ALLOWED_PREFIXES = ("select", "with", "values")

# Any of these appearing as a bare word outside a string literal is rejected.
# `WITH ... DELETE FROM t` is legal SQLite, so checking only the first keyword is
# not enough — the whole statement is scanned.
_FORBIDDEN_KEYWORDS = frozenset(
    {
        "alter",
        "analyze",
        "attach",
        "begin",
        "commit",
        "create",
        "delete",
        "detach",
        "drop",
        "end",
        "grant",
        "insert",
        "pragma",
        "reindex",
        "release",
        "rename",
        "replace",
        "rollback",
        "savepoint",
        "truncate",
        "update",
        "vacuum",
    }
)


class UnsafeSQLError(ValueError):
    """Raised when a statement is rejected by the read-only SQL gate."""


@dataclass(frozen=True)
class _Scrubbed:
    """A statement with literals/comments blanked out, plus statement count."""

    text: str
    statement_count: int


def _scrub(sql: str) -> _Scrubbed:
    """Blank out comments and string/identifier literals; count top-level statements.

    Keyword scanning has to happen on text where `'; DROP TABLE t --'` is inert, so
    every quoted run and comment is replaced by spaces of the same length (offsets
    stay usable for error messages).
    """
    out: list[str] = []
    i = 0
    n = len(sql)
    statements = 0
    saw_content = False

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if ch == "-" and nxt == "-":  # line comment
            end = sql.find("\n", i)
            end = n if end == -1 else end
            out.append(" " * (end - i))
            i = end
            continue

        if ch == "/" and nxt == "*":  # block comment
            end = sql.find("*/", i + 2)
            end = n if end == -1 else end + 2
            out.append(" " * (end - i))
            i = end
            continue

        if ch in ("'", '"', "`"):  # string or quoted identifier
            quote = ch
            j = i + 1
            while j < n:
                if sql[j] == quote:
                    if j + 1 < n and sql[j + 1] == quote:  # doubled = escaped
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            else:
                raise UnsafeSQLError("unterminated string literal")
            out.append(" " * (j - i))
            i = j
            continue

        if ch == "[":  # bracketed identifier
            end = sql.find("]", i)
            end = n if end == -1 else end + 1
            out.append(" " * (end - i))
            i = end
            continue

        if ch == ";":
            if saw_content:
                statements += 1
                saw_content = False
            out.append(" ")
            i += 1
            continue

        if not ch.isspace():
            saw_content = True
        out.append(ch)
        i += 1

    if saw_content:
        statements += 1
    return _Scrubbed("".join(out), statements)


def _words(scrubbed: str) -> list[str]:
    word: list[str] = []
    words: list[str] = []
    for ch in scrubbed:
        if ch.isalnum() or ch == "_":
            word.append(ch)
        elif word:
            words.append("".join(word).lower())
            word = []
    if word:
        words.append("".join(word).lower())
    return words


def guard_sql(sql: str) -> str:
    """Return `sql` unchanged if it is a single read-only query, else raise.

    Raises `UnsafeSQLError` with a message aimed at the model — it should be able to
    read the reason and rewrite the query without another round trip.
    """
    if not sql or not sql.strip():
        raise UnsafeSQLError("empty statement")

    scrubbed = _scrub(sql)
    if scrubbed.statement_count == 0:
        raise UnsafeSQLError("statement contains no SQL (only comments?)")
    if scrubbed.statement_count > 1:
        raise UnsafeSQLError(
            f"only one statement per call ({scrubbed.statement_count} found); "
            "split them into separate query calls"
        )

    words = _words(scrubbed.text)
    if not words:
        raise UnsafeSQLError("statement contains no SQL keywords")

    if words[0] not in _ALLOWED_PREFIXES:
        raise UnsafeSQLError(
            f"this server is read-only: statements must start with "
            f"{'/'.join(p.upper() for p in _ALLOWED_PREFIXES)}, got {words[0].upper()!r}"
        )

    hits = sorted({w for w in words if w in _FORBIDDEN_KEYWORDS})
    if hits:
        raise UnsafeSQLError(
            "this server is read-only: disallowed keyword(s) "
            + ", ".join(k.upper() for k in hits)
        )

    return sql


def open_readonly(db_path: Path) -> sqlite3.Connection:
    """Open `db_path` read-only (layers 1 and 2 of the enforcement stack)."""
    if not db_path.exists():
        raise FileNotFoundError(f"database not found: {db_path}")
    conn = sqlite3.connect(
        f"file:{db_path.resolve().as_posix()}?mode=ro",
        uri=True,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _with_deadline(conn: sqlite3.Connection, timeout_s: float):
    """Abort a long-running statement via SQLite's progress handler."""
    deadline = time.monotonic() + timeout_s

    def _handler() -> int:
        return 1 if time.monotonic() > deadline else 0

    conn.set_progress_handler(_handler, 1000)


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def build_server(
    db_path: str | Path,
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    name: str = "sqlite",
) -> FastMCP:
    """Build the SQLite MCP server bound to `db_path` (opened read-only)."""
    path = Path(db_path)
    conn = open_readonly(path)

    server = FastMCP(
        name,
        log_level="WARNING",
        instructions=(
            f"Read-only SQLite access to {path.name}. Read the schema://tables and "
            "schema://table/{name} resources before writing SQL. Only single "
            "SELECT/WITH statements are accepted; writes are rejected."
        ),
    )

    # ---------------------------------------------------------------- helpers

    def _table_names(kinds: tuple[str, ...] = ("table", "view")) -> list[str]:
        placeholders = ",".join("?" for _ in kinds)
        rows = conn.execute(
            f"SELECT name FROM sqlite_master WHERE type IN ({placeholders}) "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name",
            kinds,
        ).fetchall()
        return [row["name"] for row in rows]

    def _require_table(table: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT name, type, sql FROM sqlite_master "
            "WHERE name = ? AND type IN ('table','view')",
            (table,),
        ).fetchone()
        if row is None:
            known = ", ".join(_table_names()) or "(none)"
            raise ValueError(f"no such table or view: {table!r}. Known: {known}")
        return row

    def _describe(table: str) -> dict[str, Any]:
        meta = _require_table(table)
        quoted = _quote_ident(table)
        columns = [
            {
                "name": row["name"],
                "type": row["type"] or "",
                "not_null": bool(row["notnull"]),
                "default": row["dflt_value"],
                "primary_key": bool(row["pk"]),
            }
            for row in conn.execute(f"PRAGMA table_info({quoted})").fetchall()
        ]
        foreign_keys = [
            {
                "column": row["from"],
                "references_table": row["table"],
                "references_column": row["to"],
                "on_delete": row["on_delete"],
            }
            for row in conn.execute(f"PRAGMA foreign_key_list({quoted})").fetchall()
        ]
        indexes = [
            {"name": row["name"], "unique": bool(row["unique"])}
            for row in conn.execute(f"PRAGMA index_list({quoted})").fetchall()
        ]
        return {
            "table": table,
            "kind": meta["type"],
            "create_sql": meta["sql"],
            "columns": columns,
            "foreign_keys": foreign_keys,
            "indexes": indexes,
        }

    def _run_query(sql: str, params: list[Any] | None) -> dict[str, Any]:
        guard_sql(sql)
        _with_deadline(conn, timeout_s)
        started = time.monotonic()
        try:
            cursor = conn.execute(sql, tuple(params or ()))
            fetched = cursor.fetchmany(max_rows + 1)
        except sqlite3.OperationalError as exc:
            # `interrupted` is what the progress handler raises on deadline.
            if "interrupted" in str(exc).lower():
                raise ValueError(
                    f"query exceeded the {timeout_s:g}s time limit; add a LIMIT or "
                    "narrow the filter"
                ) from exc
            raise ValueError(f"SQL error: {exc}") from exc
        finally:
            conn.set_progress_handler(None, 0)

        truncated = len(fetched) > max_rows
        rows = fetched[:max_rows]
        columns = [d[0] for d in cursor.description or []]
        return {
            "columns": columns,
            "rows": [list(row) for row in rows],
            "row_count": len(rows),
            "truncated": truncated,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
        }

    # -------------------------------------------------------------- resources

    @server.resource(
        "schema://database",
        name="database overview",
        description="Database file, table/view inventory and row counts.",
        mime_type="application/json",
    )
    def database_overview() -> str:
        tables = []
        for table in _table_names():
            try:
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {_quote_ident(table)}"
                ).fetchone()[0]
            except sqlite3.Error:
                count = None
            tables.append({"name": table, "row_count": count})
        return json.dumps(
            {
                "database": path.name,
                "path": str(path.resolve()),
                "read_only": True,
                "table_count": len(tables),
                "tables": tables,
            },
            indent=2,
        )

    @server.resource(
        "schema://tables",
        name="table list",
        description="Names of every table and view in the database.",
        mime_type="application/json",
    )
    def table_list() -> str:
        return json.dumps({"tables": _table_names()}, indent=2)

    @server.resource(
        "schema://table/{table}",
        name="table schema",
        description="Columns, keys, indexes and CREATE statement for one table.",
        mime_type="application/json",
    )
    def table_schema(table: str) -> str:
        return json.dumps(_describe(table), indent=2)

    # ------------------------------------------------------------------ tools

    @server.tool()
    def query(sql: str, params: list[Any] | None = None) -> dict[str, Any]:
        """Run a single read-only SQL query (SELECT/WITH) and return the rows.

        Use `?` placeholders and pass values via `params` rather than interpolating
        them into the SQL. Results are capped; check `truncated` in the response.

        Args:
            sql: One SELECT or WITH statement. Writes and DDL are rejected.
            params: Values bound to `?` placeholders, in order.
        """
        return _run_query(sql, params)

    @server.tool()
    def list_tables() -> dict[str, Any]:
        """List every table and view, with row counts."""
        return json.loads(database_overview())

    @server.tool()
    def describe_table(table: str) -> dict[str, Any]:
        """Show columns, primary/foreign keys, indexes and DDL for one table.

        Args:
            table: Name of an existing table or view.
        """
        return _describe(table)

    @server.tool()
    def explain_query(sql: str) -> dict[str, Any]:
        """Return SQLite's query plan for a read-only statement without running it.

        Args:
            sql: The SELECT/WITH statement to explain.
        """
        guard_sql(sql)
        rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
        return {
            "sql": sql,
            "plan": [dict(row) for row in rows],
        }

    server.close_connection = conn.close  # type: ignore[attr-defined]
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Read-only SQLite MCP server")
    parser.add_argument("--db", required=True, help="Path to the SQLite database file")
    parser.add_argument("--max-rows", type=int, default=DEFAULT_MAX_ROWS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    parser.add_argument("--name", default="sqlite")
    args = parser.parse_args(argv)

    server = build_server(
        args.db, max_rows=args.max_rows, timeout_s=args.timeout, name=args.name
    )
    server.run("stdio")


if __name__ == "__main__":
    main()
