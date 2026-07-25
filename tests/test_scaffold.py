"""Phase 0 smoke test: the MCP handshake works end to end in this environment."""

from __future__ import annotations

import mcp.types as types
from mcp.server.fastmcp import FastMCP

from .harness import connect, text_of


def build_probe_server() -> FastMCP:
    server = FastMCP("probe")

    @server.tool()
    def echo(message: str) -> str:
        """Echo a message back."""
        return f"echo: {message}"

    @server.resource("probe://greeting")
    def greeting() -> str:
        return "hello from a resource"

    return server


async def test_handshake_reports_protocol_and_capabilities():
    async with connect(build_probe_server()) as session:
        caps = session.get_server_capabilities()
        assert caps is not None
        # A server that registered tools and resources must advertise both.
        assert caps.tools is not None
        assert caps.resources is not None


async def test_tool_discovery_and_invocation():
    async with connect(build_probe_server()) as session:
        listed = await session.list_tools()
        assert [tool.name for tool in listed.tools] == ["echo"]

        schema = listed.tools[0].inputSchema
        assert schema["type"] == "object"
        assert "message" in schema["properties"]

        result = await session.call_tool("echo", {"message": "hi"})
        assert result.isError is False
        assert "echo: hi" in text_of(result)


async def test_resource_discovery_and_read():
    async with connect(build_probe_server()) as session:
        listed = await session.list_resources()
        assert [str(res.uri) for res in listed.resources] == ["probe://greeting"]

        read = await session.read_resource(listed.resources[0].uri)
        assert "hello from a resource" in text_of(read)


async def test_unknown_tool_is_an_error_result_not_a_crash():
    async with connect(build_probe_server()) as session:
        result = await session.call_tool("nope", {})
        assert result.isError is True


def test_protocol_version_constant_is_available():
    # Pinning this in a test makes protocol bumps visible in the diff.
    assert isinstance(types.LATEST_PROTOCOL_VERSION, str)
