"""In-memory test harness: connect a client session to a server without a subprocess.

`create_connected_server_and_client_session` wires the server and client to each other
over in-memory streams and runs the full `initialize` handshake, so tests exercise the
real protocol path (JSON-RPC framing, capability negotiation, tool schemas) without
paying for process spawn.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

from mcp import ClientSession
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session


@asynccontextmanager
async def connect(server: FastMCP) -> AsyncIterator[ClientSession]:
    """Yield an initialized `ClientSession` talking to `server` in-process."""
    async with create_connected_server_and_client_session(
        server, raise_exceptions=False
    ) as session:
        yield session


def text_of(result) -> str:
    """Concatenate the text blocks of a `CallToolResult` / `ReadResourceResult`."""
    parts = []
    for block in getattr(result, "content", None) or getattr(result, "contents", []):
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
    return "\n".join(parts)
