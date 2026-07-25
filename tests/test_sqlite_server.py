"""Phase 1: SQLite server — schema resources, query tools, read-only enforcement."""

from __future__ import annotations

import json
import sqlite3

import pytest
from pydantic import AnyUrl

from mcpsuite.servers.demo_data import seed_demo_database
from mcpsuite.servers.sqlite_server import (
    UnsafeSQLError,
    build_server,
    guard_sql,
    open_readonly,
)

from .harness import connect, text_of


@pytest.fixture()
def db(tmp_path):
    return seed_demo_database(tmp_path / "demo.db")


@pytest.fixture()
def server(db):
    return build_server(db)


# --------------------------------------------------------------- the SQL gate


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "select * from customers where country = ?",
        "  \n WITH x AS (SELECT 1 AS n) SELECT n FROM x",
        "SELECT 'delete from customers' AS not_a_keyword",
        "SELECT * FROM orders -- drop table orders",
        "SELECT * FROM orders;",  # trailing semicolon is still one statement
        'SELECT "drop" FROM (SELECT 1 AS "drop")',
    ],
)
def test_guard_allows_read_only_queries(sql):
    assert guard_sql(sql) == sql


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM customers",
        "INSERT INTO customers VALUES (9,'x','x@x','US','2025-01-01')",
        "UPDATE customers SET name = 'x'",
        "DROP TABLE customers",
        "CREATE TABLE evil (id INTEGER)",
        "ALTER TABLE customers RENAME TO gone",
        "PRAGMA writable_schema = ON",
        "ATTACH DATABASE '/tmp/other.db' AS other",
        "VACUUM",
        "SELECT 1; DROP TABLE customers",  # stacked statements
        "WITH x AS (SELECT 1) DELETE FROM customers",  # CTE-prefixed write
        "SELECT 1 /* comment */ ; INSERT INTO customers VALUES (1)",
        "",
        "-- just a comment",
    ],
)
def test_guard_rejects_writes_and_stacked_statements(sql):
    with pytest.raises(UnsafeSQLError):
        guard_sql(sql)


def test_guard_message_names_the_offending_keyword():
    with pytest.raises(UnsafeSQLError, match="DELETE"):
        guard_sql("WITH x AS (SELECT 1) DELETE FROM customers")


# ------------------------------------------------- connection-level read-only


def test_connection_itself_refuses_writes(db):
    """Layer 1+2: even bypassing the gate, the handle cannot write."""
    conn = open_readonly(db)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM customers")
    conn.close()


def test_open_readonly_rejects_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        open_readonly(tmp_path / "nope.db")


# ------------------------------------------------------------------ resources


async def test_schema_resources_are_listed(server):
    async with connect(server) as session:
        listed = await session.list_resources()
        uris = {str(r.uri) for r in listed.resources}
        assert {"schema://database", "schema://tables"} <= uris

        templates = await session.list_resource_templates()
        assert any(
            "schema://table/" in t.uriTemplate for t in templates.resourceTemplates
        )


async def test_table_list_resource(server):
    async with connect(server) as session:
        result = await session.read_resource(AnyUrl("schema://tables"))
        payload = json.loads(text_of(result))
        assert "customers" in payload["tables"]
        assert "order_totals" in payload["tables"]  # views are included


async def test_database_overview_resource_has_row_counts(server):
    async with connect(server) as session:
        result = await session.read_resource(AnyUrl("schema://database"))
        payload = json.loads(text_of(result))
        assert payload["read_only"] is True
        counts = {t["name"]: t["row_count"] for t in payload["tables"]}
        assert counts["customers"] == 5
        assert counts["orders"] == 7


async def test_per_table_schema_resource(server):
    async with connect(server) as session:
        result = await session.read_resource(AnyUrl("schema://table/orders"))
        payload = json.loads(text_of(result))
        assert payload["table"] == "orders"
        assert [c["name"] for c in payload["columns"]] == [
            "id",
            "customer_id",
            "placed_at",
            "status",
        ]
        assert payload["foreign_keys"][0]["references_table"] == "customers"
        assert "CREATE TABLE" in payload["create_sql"]


# ---------------------------------------------------------------------- tools


async def test_tools_are_discoverable(server):
    async with connect(server) as session:
        listed = await session.list_tools()
        assert {t.name for t in listed.tools} == {
            "query",
            "list_tables",
            "describe_table",
            "explain_query",
        }
        query_tool = next(t for t in listed.tools if t.name == "query")
        assert "sql" in query_tool.inputSchema["properties"]
        assert query_tool.description and "read-only" in query_tool.description.lower()


async def test_query_returns_rows(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "query",
            {
                "sql": "SELECT name, country FROM customers WHERE country = ? "
                "ORDER BY name",
                "params": ["UK"],
            },
        )
        assert result.isError is False
        payload = result.structuredContent
        assert payload["columns"] == ["name", "country"]
        assert payload["rows"] == [["Ada Lovelace", "UK"], ["Alan Turing", "UK"]]
        assert payload["truncated"] is False


async def test_query_against_the_view(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "query",
            {"sql": "SELECT customer, total FROM order_totals ORDER BY total DESC"},
        )
        rows = result.structuredContent["rows"]
        assert rows[0][0] == "Radia Perlman" or rows[0][1] >= rows[-1][1]


async def test_write_attempt_comes_back_as_a_tool_error(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "query", {"sql": "DELETE FROM customers WHERE id = 1"}
        )
        assert result.isError is True
        assert "read-only" in text_of(result).lower()

        # ...and the data is untouched.
        check = await session.call_tool(
            "query", {"sql": "SELECT COUNT(*) AS n FROM customers"}
        )
        assert check.structuredContent["rows"] == [[5]]


async def test_row_cap_sets_truncated(db):
    server = build_server(db, max_rows=2)
    async with connect(server) as session:
        result = await session.call_tool("query", {"sql": "SELECT * FROM customers"})
        payload = result.structuredContent
        assert payload["row_count"] == 2
        assert payload["truncated"] is True


async def test_describe_table_tool_and_unknown_table(server):
    async with connect(server) as session:
        ok = await session.call_tool("describe_table", {"table": "products"})
        assert ok.structuredContent["columns"][1]["name"] == "sku"

        bad = await session.call_tool("describe_table", {"table": "nope"})
        assert bad.isError is True
        assert "no such table" in text_of(bad).lower()


async def test_list_tables_tool(server):
    async with connect(server) as session:
        result = await session.call_tool("list_tables", {})
        names = {t["name"] for t in result.structuredContent["tables"]}
        assert {"customers", "orders", "products", "order_items"} <= names


async def test_explain_query_returns_a_plan(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "explain_query",
            {"sql": "SELECT * FROM orders WHERE customer_id = 1"},
        )
        assert result.isError is False
        assert result.structuredContent["plan"]


async def test_explain_query_is_also_gated(server):
    async with connect(server) as session:
        result = await session.call_tool("explain_query", {"sql": "DROP TABLE orders"})
        assert result.isError is True


async def test_sql_syntax_error_is_reported_not_raised(server):
    async with connect(server) as session:
        result = await session.call_tool("query", {"sql": "SELECT FROM WHERE"})
        assert result.isError is True
        assert "sql error" in text_of(result).lower()
