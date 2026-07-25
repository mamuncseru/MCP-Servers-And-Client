"""Phase 3: filesystem server — sandbox containment above all."""

from __future__ import annotations

import json

import pytest
from pydantic import AnyUrl

from mcpsuite.servers.fs_server import Sandbox, SandboxError, build_server

from .harness import connect, text_of


@pytest.fixture()
def root(tmp_path):
    """A sandbox with a few files, plus a secret file *outside* it to aim at."""
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret.txt").write_text("TOP SECRET\n")

    sandbox_root = tmp_path / "sandbox"
    (sandbox_root / "docs").mkdir(parents=True)
    (sandbox_root / "notes.md").write_text("# Notes\nremember the milk\n")
    (sandbox_root / "docs" / "guide.md").write_text("# Guide\nstep one\nstep two\n")
    (sandbox_root / "docs" / "api.md").write_text("# API\nGET /things\n")
    (sandbox_root / "data.bin").write_bytes(bytes(range(256)) * 4)
    return sandbox_root


@pytest.fixture()
def server(root):
    return build_server(root)


# ------------------------------------------------------------ sandbox itself


def test_root_must_be_a_directory(tmp_path):
    (tmp_path / "afile").write_text("x")
    with pytest.raises(SandboxError):
        Sandbox.create(tmp_path / "afile")
    with pytest.raises(SandboxError):
        Sandbox.create(tmp_path / "missing")


def test_relative_paths_resolve_inside(root):
    sandbox = Sandbox.create(root)
    assert sandbox.resolve("notes.md").name == "notes.md"
    assert sandbox.resolve("docs/guide.md").parent.name == "docs"
    assert sandbox.resolve(".") == sandbox.root
    assert sandbox.resolve(None) == sandbox.root


@pytest.mark.parametrize(
    "attempt",
    [
        "../outside/secret.txt",
        "docs/../../outside/secret.txt",
        "../../etc/passwd",
        "docs/../../../../../../etc/passwd",
        "/etc/passwd",
        "/",
    ],
)
def test_traversal_and_absolute_escapes_are_rejected(root, attempt):
    sandbox = Sandbox.create(root)
    with pytest.raises(SandboxError, match="escapes the sandbox"):
        sandbox.resolve(attempt)


def test_symlink_escape_is_rejected(root):
    """The check has to happen *after* resolution, or this one gets through."""
    (root / "escape").symlink_to(root.parent / "outside")
    sandbox = Sandbox.create(root)
    with pytest.raises(SandboxError, match="escapes the sandbox"):
        sandbox.resolve("escape/secret.txt")


def test_symlink_inside_the_sandbox_is_fine(root):
    (root / "link.md").symlink_to(root / "notes.md")
    sandbox = Sandbox.create(root)
    assert sandbox.resolve("link.md").name == "notes.md"


def test_nul_byte_is_rejected(root):
    sandbox = Sandbox.create(root)
    with pytest.raises(SandboxError, match="NUL"):
        sandbox.resolve("notes.md\x00.png")


def test_absolute_path_inside_the_sandbox_is_allowed(root):
    sandbox = Sandbox.create(root)
    assert sandbox.resolve(str(root / "notes.md")).name == "notes.md"


# ------------------------------------------------------- escapes via the API


@pytest.mark.parametrize(
    "attempt", ["../outside/secret.txt", "/etc/passwd", "docs/../../outside/secret.txt"]
)
async def test_read_file_refuses_to_escape(server, attempt):
    async with connect(server) as session:
        result = await session.call_tool("read_file", {"path": attempt})
    assert result.isError is True
    assert "escapes the sandbox" in text_of(result)
    assert "TOP SECRET" not in text_of(result)


async def test_write_file_refuses_to_escape(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "write_file", {"path": "../outside/pwned.txt", "content": "x"}
        )
    assert result.isError is True
    assert "escapes the sandbox" in text_of(result)


async def test_symlinked_directory_is_skipped_in_listings(root):
    (root / "escape").symlink_to(root.parent / "outside")
    async with connect(build_server(root)) as session:
        result = await session.call_tool("list_directory", {"path": "."})
    names = [e["name"] for e in result.structuredContent["entries"]]
    assert "escape" not in names


# ------------------------------------------------------------- normal usage


async def test_tool_surface(server):
    async with connect(server) as session:
        names = {t.name for t in (await session.list_tools()).tools}
    assert names == {
        "read_file",
        "list_directory",
        "search_files",
        "file_info",
        "write_file",
    }


async def test_read_only_mode_drops_write_file(root):
    async with connect(build_server(root, read_only=True)) as session:
        names = {t.name for t in (await session.list_tools()).tools}
    assert "write_file" not in names


async def test_read_file(server):
    async with connect(server) as session:
        result = await session.call_tool("read_file", {"path": "docs/guide.md"})
    payload = result.structuredContent
    assert payload["content"] == "# Guide\nstep one\nstep two\n"
    assert payload["truncated"] is False
    assert payload["path"] == "docs/guide.md"


async def test_read_file_truncates_at_the_cap(root):
    (root / "big.txt").write_text("A" * 5000)
    async with connect(build_server(root, max_read_bytes=1000)) as session:
        result = await session.call_tool("read_file", {"path": "big.txt"})
    payload = result.structuredContent
    assert payload["bytes"] == 1000
    assert payload["total_bytes"] == 5000
    assert payload["truncated"] is True


async def test_read_file_rejects_binary(server):
    async with connect(server) as session:
        result = await session.call_tool("read_file", {"path": "data.bin"})
    assert result.isError is True
    assert "binary" in text_of(result)


async def test_read_file_on_a_directory_points_at_list_directory(server):
    async with connect(server) as session:
        result = await session.call_tool("read_file", {"path": "docs"})
    assert result.isError is True
    assert "list_directory" in text_of(result)


async def test_read_missing_file(server):
    async with connect(server) as session:
        result = await session.call_tool("read_file", {"path": "nope.md"})
    assert result.isError is True
    assert "no such file" in text_of(result).lower()


async def test_list_directory(server):
    async with connect(server) as session:
        result = await session.call_tool("list_directory", {"path": "."})
    entries = {e["name"]: e for e in result.structuredContent["entries"]}
    assert entries["docs"]["type"] == "directory"
    assert entries["notes.md"]["type"] == "file"
    assert entries["notes.md"]["size_bytes"] > 0


async def test_list_directory_recursive(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "list_directory", {"path": ".", "recursive": True}
        )
    paths = {e["path"] for e in result.structuredContent["entries"]}
    assert "docs/guide.md" in paths


async def test_list_directory_caps_entries(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "list_directory", {"path": ".", "recursive": True, "max_entries": 2}
        )
    payload = result.structuredContent
    assert payload["count"] == 2
    assert payload["truncated"] is True


async def test_search_files_by_glob(server):
    async with connect(server) as session:
        result = await session.call_tool("search_files", {"pattern": "*.md"})
    paths = {m["path"] for m in result.structuredContent["matches"]}
    assert paths == {"notes.md", "docs/api.md", "docs/guide.md"}


async def test_search_files_by_content(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "search_files", {"pattern": "*.md", "contains": "step two"}
        )
    matches = result.structuredContent["matches"]
    assert [m["path"] for m in matches] == ["docs/guide.md"]
    assert matches[0]["first_match_line"] == 3


async def test_file_info(server):
    async with connect(server) as session:
        result = await session.call_tool("file_info", {"path": "data.bin"})
    payload = result.structuredContent
    assert payload["type"] == "file"
    assert payload["binary"] is True


async def test_write_file_round_trips(server):
    async with connect(server) as session:
        written = await session.call_tool(
            "write_file", {"path": "out/report.md", "content": "# Report\n", "create_parents": True}
        )
        assert written.structuredContent["bytes_written"] == 9

        read_back = await session.call_tool("read_file", {"path": "out/report.md"})
    assert read_back.structuredContent["content"] == "# Report\n"


async def test_write_file_requires_create_parents(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "write_file", {"path": "missing/report.md", "content": "x"}
        )
    assert result.isError is True
    assert "create_parents" in text_of(result)


# ---------------------------------------------------------------- resources


async def test_sandbox_resource(server, root):
    async with connect(server) as session:
        listed = await session.list_resources()
        assert [str(r.uri) for r in listed.resources] == ["fs://sandbox"]

        result = await session.read_resource(AnyUrl("fs://sandbox"))
    payload = json.loads(text_of(result))
    assert payload["root"] == str(root.resolve())
    assert payload["read_only"] is False
    assert {e["name"] for e in payload["entries"]} >= {"docs", "notes.md"}
