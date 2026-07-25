"""Phase 4: multi-server discovery — including a real stdio subprocess run."""

from __future__ import annotations

import json
import sys

import pytest

from mcpsuite.client.config import ConfigError, load_specs, write_example_config
from mcpsuite.client.hub import (
    ConnectionFailed,
    DiscoveredTool,
    InProcessServerSpec,
    ServerHub,
    StdioServerSpec,
)
from mcpsuite.servers import fs_server, github_server, sqlite_server
from mcpsuite.servers.demo_data import seed_demo_database

from .github_fixtures import mock_transport


@pytest.fixture()
def sandbox_root(tmp_path):
    root = tmp_path / "workspace"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "runbook.md").write_text("# Runbook\nrestart the thing\n")
    return root


@pytest.fixture()
def specs(tmp_path, sandbox_root):
    db = seed_demo_database(tmp_path / "demo.db")
    return [
        InProcessServerSpec("sqlite", sqlite_server.build_server(db)),
        InProcessServerSpec(
            "github", github_server.build_server(transport=mock_transport())
        ),
        InProcessServerSpec("filesystem", fs_server.build_server(sandbox_root)),
    ]


# ------------------------------------------------------------------ handshake


async def test_handshake_recorded_for_every_server(specs):
    async with ServerHub(specs) as hub:
        assert set(hub.handshakes) == {"sqlite", "github", "filesystem"}
        for handshake in hub.handshakes.values():
            assert handshake.protocol_version
            assert handshake.capabilities.get("tools") is not None
            assert handshake.instructions  # all three set instructions
        assert hub.failures == {}


async def test_handshake_report_is_human_readable(specs):
    async with ServerHub(specs) as hub:
        report = hub.handshake_report()
    assert "sqlite" in report and "capabilities=" in report
    assert "MCP " in report


# ------------------------------------------------------------------ discovery


async def test_tools_from_all_servers_are_namespaced(specs):
    async with ServerHub(specs) as hub:
        names = {tool.qualified_name for tool in hub.tools}

    assert "sqlite__query" in names
    assert "github__list_issues" in names
    assert "filesystem__read_file" in names
    # Namespacing is what keeps same-named tools apart across servers.
    assert all(name.count("__") >= 1 for name in names)


async def test_nothing_about_the_servers_is_hard_coded(specs):
    """The catalog must come off the wire — drop a tool, the client stops seeing it."""
    specs[2].server.remove_tool("write_file")
    async with ServerHub(specs) as hub:
        names = {tool.qualified_name for tool in hub.tools}
    assert "filesystem__write_file" not in names
    assert "filesystem__read_file" in names


async def test_resources_and_templates_are_discovered(specs):
    async with ServerHub(specs) as hub:
        uris = {(r.server, r.uri, r.is_template) for r in hub.resources}

    assert ("sqlite", "schema://tables", False) in uris
    assert ("sqlite", "schema://table/{table}", True) in uris
    assert ("filesystem", "fs://sandbox", False) in uris
    assert ("github", "github://{owner}/{repo}", True) in uris


async def test_anthropic_tool_projection(specs):
    async with ServerHub(specs) as hub:
        tools = {t["name"]: t for t in hub.anthropic_tools()}

    query = tools["sqlite__query"]
    assert query["input_schema"]["type"] == "object"
    assert "sql" in query["input_schema"]["properties"]
    assert query["description"].startswith("[sqlite]")
    # Anthropic tool names may only contain [a-zA-Z0-9_-].
    assert all(
        c.isalnum() or c in "_-" for name in tools for c in name
    ), "tool names must be API-safe"


def test_tool_projection_fills_in_a_missing_schema():
    tool = DiscoveredTool(server="x", name="y", description="d", input_schema={})
    projected = tool.to_anthropic()
    assert projected["input_schema"] == {"type": "object", "properties": {}}


# ----------------------------------------------------------------- invocation


async def test_call_routes_to_the_owning_server(specs):
    async with ServerHub(specs) as hub:
        sql = await hub.call_tool(
            "sqlite__query", {"sql": "SELECT COUNT(*) AS n FROM customers"}
        )
        gh = await hub.call_tool("github__list_issues", {"repo": "octocat/hello-world"})
        fs = await hub.call_tool("filesystem__read_file", {"path": "docs/runbook.md"})

    assert sql.ok and sql.structured["rows"] == [[5]]
    assert gh.ok and gh.structured["count"] == 3
    assert fs.ok and "restart the thing" in fs.text


async def test_tool_error_is_reported_not_raised(specs):
    async with ServerHub(specs) as hub:
        outcome = await hub.call_tool("sqlite__query", {"sql": "DROP TABLE customers"})
    assert outcome.ok is False
    assert "read-only" in outcome.text.lower()


async def test_unknown_tool_lists_what_is_available(specs):
    async with ServerHub(specs) as hub:
        outcome = await hub.call_tool("sqlite__delete_everything", {})
    assert outcome.ok is False
    assert "unknown tool" in outcome.text
    assert "sqlite__query" in outcome.text


# ------------------------------------------------------------------ resources


async def test_read_resource_infers_the_owning_server(specs):
    async with ServerHub(specs) as hub:
        tables = await hub.read_resource("schema://tables")
        sandbox = await hub.read_resource("fs://sandbox")

    assert tables.ok and "customers" in json.loads(tables.text)["tables"]
    assert sandbox.ok and "read_only" in sandbox.text


async def test_read_templated_resource_by_scheme(specs):
    async with ServerHub(specs) as hub:
        outcome = await hub.read_resource("schema://table/orders")
    assert outcome.ok
    assert json.loads(outcome.text)["table"] == "orders"


async def test_read_unknown_resource_scheme(specs):
    async with ServerHub(specs) as hub:
        outcome = await hub.read_resource("weird://thing")
    assert outcome.ok is False
    assert "no connected server" in outcome.text


# -------------------------------------------------------- failure behaviour


async def test_a_broken_server_is_isolated_by_default(specs):
    broken = StdioServerSpec(name="broken", command=sys.executable, args=["-c", "raise SystemExit(3)"])
    async with ServerHub([*specs, broken]) as hub:
        assert "broken" in hub.failures
        # The healthy servers still work.
        assert "sqlite__query" in {t.qualified_name for t in hub.tools}


async def test_strict_mode_raises_on_a_broken_server(specs):
    broken = StdioServerSpec(name="broken", command=sys.executable, args=["-c", "raise SystemExit(3)"])
    with pytest.raises(ConnectionFailed, match="broken"):
        async with ServerHub([broken, *specs], strict=True):
            pass


# ------------------------------------------------------- real stdio subprocess


@pytest.mark.slow
async def test_stdio_subprocess_end_to_end(tmp_path, sandbox_root):
    """Prove the deployed path works: real subprocesses, real pipes, real JSON-RPC."""
    db = seed_demo_database(tmp_path / "demo.db")
    specs = [
        StdioServerSpec(
            name="sqlite",
            command=sys.executable,
            args=["-m", "mcpsuite.servers.sqlite_server", "--db", str(db)],
        ),
        StdioServerSpec(
            name="filesystem",
            command=sys.executable,
            args=["-m", "mcpsuite.servers.fs_server", "--root", str(sandbox_root)],
        ),
    ]

    async with ServerHub(specs, strict=True) as hub:
        assert hub.handshakes["sqlite"].server_name == "sqlite"
        result = await hub.call_tool(
            "sqlite__query", {"sql": "SELECT name FROM customers ORDER BY id LIMIT 1"}
        )
        assert result.structured["rows"] == [["Ada Lovelace"]]

        listing = await hub.call_tool("filesystem__list_directory", {"path": "."})
        assert listing.ok


# ---------------------------------------------------------------- config file


def test_load_specs_from_config(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_from_env")
    config = tmp_path / "servers.json"
    config.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "sqlite": {"command": "python", "args": ["-m", "s", "--db", "x.db"]},
                    "github": {
                        "command": "python",
                        "args": ["-m", "g"],
                        "env": {"GITHUB_TOKEN": "${GITHUB_TOKEN}"},
                    },
                    "off": {"command": "python", "disabled": True},
                }
            }
        )
    )

    specs = load_specs(config)
    assert [s.name for s in specs] == ["sqlite", "github"]  # 'off' is skipped
    assert specs[1].env["GITHUB_TOKEN"] == "ghp_from_env"
    assert "PATH" in specs[1].env  # parent env is inherited, not replaced


@pytest.mark.parametrize(
    "payload", ["{not json", json.dumps({}), json.dumps({"mcpServers": {}})]
)
def test_bad_config_files_are_rejected(tmp_path, payload):
    config = tmp_path / "bad.json"
    config.write_text(payload)
    with pytest.raises(ConfigError):
        load_specs(config)


def test_missing_config_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_specs(tmp_path / "nope.json")


def test_write_example_config_round_trips(tmp_path):
    path = write_example_config(
        tmp_path / "servers.json", db_path="demo.db", fs_root="workspace"
    )
    specs = load_specs(path)
    assert {s.name for s in specs} == {"sqlite", "github", "filesystem"}
