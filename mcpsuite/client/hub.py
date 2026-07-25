"""Connect to several MCP servers at once and discover what they offer.

The hub knows *where* servers are (a command to run, or an in-process object) and
nothing about *what* they expose. Tools, resources and templates are all read off
the wire after the handshake, so adding a fourth server is a config change.

Two transports are supported:

* `StdioServerSpec` — spawn the server as a subprocess and speak JSON-RPC over its
  stdin/stdout. This is how MCP servers are normally deployed.
* `InProcessServerSpec` — wire a `FastMCP` object to the client over in-memory
  streams. Same protocol, same handshake, no process spawn; used by the demo and
  the tests.

Tool names are namespaced `server__tool` when handed to the model, because two
servers may both expose a `query` and the Anthropic API needs one flat tool list
with unique names. `__` is used rather than `.` because tool names are restricted
to `[a-zA-Z0-9_-]`.
"""

from __future__ import annotations

import json
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any, Protocol

import anyio
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

NAMESPACE_SEP = "__"


class ConnectionFailed(RuntimeError):
    """A server could not be started or did not complete the handshake."""


# --------------------------------------------------------------------- specs


class ServerSpec(Protocol):
    """Something the hub knows how to open a session against."""

    name: str

    async def open(self, stack: AsyncExitStack) -> ClientSession: ...


@dataclass
class StdioServerSpec:
    """A server launched as a subprocess, speaking MCP over stdio."""

    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None
    cwd: str | None = None

    async def open(self, stack: AsyncExitStack) -> ClientSession:
        params = StdioServerParameters(
            command=self.command, args=self.args, env=self.env, cwd=self.cwd
        )
        read, write = await stack.enter_async_context(stdio_client(params))
        return await stack.enter_async_context(ClientSession(read, write))


@dataclass
class InProcessServerSpec:
    """A `FastMCP` instance connected over in-memory streams."""

    name: str
    server: Any  # FastMCP; typed loosely to keep the import cost off this module

    async def open(self, stack: AsyncExitStack) -> ClientSession:
        from mcp.shared.memory import create_connected_server_and_client_session

        return await stack.enter_async_context(
            create_connected_server_and_client_session(self.server)
        )


# ------------------------------------------------------------------ records


@dataclass
class Handshake:
    """What the server told us during `initialize`."""

    server: str
    protocol_version: str
    server_name: str
    server_version: str
    capabilities: dict[str, Any]
    instructions: str | None

    def summary(self) -> str:
        caps = ", ".join(sorted(k for k, v in self.capabilities.items() if v)) or "none"
        return (
            f"{self.server}: {self.server_name} v{self.server_version} "
            f"(MCP {self.protocol_version}) capabilities=[{caps}]"
        )


@dataclass
class DiscoveredTool:
    """One tool, as advertised by its server."""

    server: str
    name: str
    description: str
    input_schema: dict[str, Any]

    @property
    def qualified_name(self) -> str:
        return f"{self.server}{NAMESPACE_SEP}{self.name}"

    def to_anthropic(self) -> dict[str, Any]:
        """Project onto the Anthropic Messages API tool shape."""
        schema = dict(self.input_schema or {})
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        return {
            "name": self.qualified_name,
            "description": f"[{self.server}] {self.description}".strip(),
            "input_schema": schema,
        }


@dataclass
class DiscoveredResource:
    server: str
    uri: str
    name: str
    description: str
    mime_type: str | None
    is_template: bool = False


@dataclass
class ToolOutcome:
    """A tool call, normalized into something an agent loop can hand back."""

    tool: str
    ok: bool
    text: str
    structured: dict[str, Any] | None = None

    def __str__(self) -> str:  # pragma: no cover - convenience
        return self.text


def _blocks_to_text(blocks: list[Any]) -> str:
    """Flatten tool content blocks or resource contents into plain text.

    Tool results carry `TextContent`/`ImageContent`/`EmbeddedResource`, while
    `read_resource` returns `TextResourceContents`/`BlobResourceContents` — both
    shapes land here, so this matches on the `text` attribute rather than on type.
    """
    parts: list[str] = []
    for block in blocks or []:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
            continue
        if isinstance(block, types.EmbeddedResource):
            resource = block.resource
            nested = getattr(resource, "text", None)
            parts.append(nested if nested is not None else f"<resource {resource.uri}>")
            continue
        uri = getattr(block, "uri", None)
        if uri is not None:  # BlobResourceContents
            parts.append(f"<binary resource {uri}>")
            continue
        parts.append(f"<{getattr(block, 'type', 'content')} block>")
    return "\n".join(p for p in parts if p)


# ---------------------------------------------------------------------- hub


class ServerHub:
    """Owns the sessions to every configured server and the discovered catalog."""

    def __init__(
        self,
        specs: list[ServerSpec],
        *,
        strict: bool = False,
        handshake_timeout: float = 20.0,
    ) -> None:
        self.specs = specs
        self.strict = strict
        self.handshake_timeout = handshake_timeout
        self.sessions: dict[str, ClientSession] = {}
        self.handshakes: dict[str, Handshake] = {}
        self.failures: dict[str, str] = {}
        self.tools: list[DiscoveredTool] = []
        self.resources: list[DiscoveredResource] = []
        self._stack = AsyncExitStack()
        self._by_qualified: dict[str, DiscoveredTool] = {}

    # ------------------------------------------------------------ lifecycle

    async def __aenter__(self) -> "ServerHub":
        await self._stack.__aenter__()
        try:
            await self.connect()
            await self.discover()
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self._stack.aclose()

    async def connect(self) -> None:
        """Open a session per spec and run the MCP handshake on each.

        Servers are connected sequentially: a stdio server that fails to start
        should name itself in the error, and interleaving spawn failures across a
        task group makes that harder to attribute than it is worth here.
        """
        for spec in self.specs:
            try:
                # The timeout wraps only `initialize()`. Wrapping `spec.open()` too
                # would push the session's context onto the exit stack from inside a
                # cancel scope that is long gone by the time the stack unwinds —
                # anyio rejects that with "cancel scope that isn't the current
                # task's current cancel scope".
                session = await spec.open(self._stack)
                with anyio.fail_after(self.handshake_timeout):
                    result = await session.initialize()
            except Exception as exc:  # noqa: BLE001 - reported per server
                self.failures[spec.name] = f"{type(exc).__name__}: {exc}"
                if self.strict:
                    raise ConnectionFailed(
                        f"server {spec.name!r} failed to start: {exc}"
                    ) from exc
                continue

            self.sessions[spec.name] = session
            self.handshakes[spec.name] = Handshake(
                server=spec.name,
                protocol_version=result.protocolVersion,
                server_name=result.serverInfo.name,
                server_version=result.serverInfo.version,
                capabilities=json.loads(
                    result.capabilities.model_dump_json(exclude_none=True)
                ),
                instructions=result.instructions,
            )

    async def discover(self) -> None:
        """Read the tool/resource catalog from every connected server."""
        self.tools = []
        self.resources = []

        for name, session in self.sessions.items():
            caps = self.handshakes[name].capabilities

            if caps.get("tools") is not None:
                listed = await session.list_tools()
                for tool in listed.tools:
                    self.tools.append(
                        DiscoveredTool(
                            server=name,
                            name=tool.name,
                            description=tool.description or "",
                            input_schema=tool.inputSchema or {},
                        )
                    )

            if caps.get("resources") is not None:
                resources = await session.list_resources()
                for res in resources.resources:
                    self.resources.append(
                        DiscoveredResource(
                            server=name,
                            uri=str(res.uri),
                            name=res.name or "",
                            description=res.description or "",
                            mime_type=res.mimeType,
                        )
                    )
                templates = await session.list_resource_templates()
                for tmpl in templates.resourceTemplates:
                    self.resources.append(
                        DiscoveredResource(
                            server=name,
                            uri=tmpl.uriTemplate,
                            name=tmpl.name or "",
                            description=tmpl.description or "",
                            mime_type=tmpl.mimeType,
                            is_template=True,
                        )
                    )

        self._by_qualified = {tool.qualified_name: tool for tool in self.tools}

    # -------------------------------------------------------------- catalog

    def anthropic_tools(self) -> list[dict[str, Any]]:
        """The whole discovered tool set, in Messages API form."""
        return [tool.to_anthropic() for tool in self.tools]

    def find(self, qualified_name: str) -> DiscoveredTool | None:
        return self._by_qualified.get(qualified_name)

    def handshake_report(self) -> str:
        lines = [hs.summary() for hs in self.handshakes.values()]
        lines += [f"{name}: FAILED ({why})" for name, why in self.failures.items()]
        return "\n".join(lines)

    # ------------------------------------------------------------ invocation

    async def call_tool(
        self, qualified_name: str, arguments: dict[str, Any] | None = None
    ) -> ToolOutcome:
        """Route a namespaced tool call back to the server that advertised it."""
        tool = self._by_qualified.get(qualified_name)
        if tool is None:
            known = ", ".join(sorted(self._by_qualified)) or "(none discovered)"
            return ToolOutcome(
                tool=qualified_name,
                ok=False,
                text=f"unknown tool {qualified_name!r}. Available tools: {known}",
            )

        session = self.sessions[tool.server]
        try:
            result = await session.call_tool(tool.name, arguments or {})
        except Exception as exc:  # noqa: BLE001 - surfaced to the model
            return ToolOutcome(
                tool=qualified_name,
                ok=False,
                text=f"transport error calling {qualified_name}: {exc}",
            )

        text = _blocks_to_text(result.content)
        if not text and result.structuredContent is not None:
            text = json.dumps(result.structuredContent, indent=2)
        return ToolOutcome(
            tool=qualified_name,
            ok=not result.isError,
            text=text or "(empty result)",
            structured=result.structuredContent,
        )

    async def read_resource(self, uri: str, server: str | None = None) -> ToolOutcome:
        """Read a resource by URI, inferring the owning server when possible."""
        candidates = [server] if server else self._servers_for_uri(uri)
        if not candidates:
            return ToolOutcome(
                tool=uri,
                ok=False,
                text=f"no connected server advertises a resource matching {uri!r}",
            )

        errors = []
        for name in candidates:
            session = self.sessions.get(name)
            if session is None:
                errors.append(f"{name}: not connected")
                continue
            try:
                result = await session.read_resource(uri)  # type: ignore[arg-type]
            except Exception as exc:  # noqa: BLE001 - try the next candidate
                errors.append(f"{name}: {exc}")
                continue
            return ToolOutcome(tool=uri, ok=True, text=_blocks_to_text(result.contents))

        return ToolOutcome(tool=uri, ok=False, text="; ".join(errors))

    def _servers_for_uri(self, uri: str) -> list[str]:
        exact = [r.server for r in self.resources if r.uri == uri]
        if exact:
            return exact
        scheme = uri.split("://", 1)[0]
        return sorted(
            {r.server for r in self.resources if r.uri.split("://", 1)[0] == scheme}
        )
