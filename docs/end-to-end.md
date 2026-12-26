# End-to-End Guide

This page traces the full lifecycle of a session in `mcpsuite`, from launching
servers through handshake, discovery, prompt generation, and tool-use turns.

```mermaid
flowchart LR
  A["ServerSpec<br/>Stdio or InProcess"] --> B["ServerHub.connect()<br/>initialize + capabilities"]
  B --> C["ServerHub.discover()<br/>tools/list + resources/list"]
  C --> D["Catalog<br/>server__tool + URIs"]
  D --> E["build_system_prompt()<br/>+ anthropic_tools()"]
  E --> F["MCPAgent.run()<br/>ModelClient turn"]
  F -->|"tool_use"| G["ServerHub.call_tool()<br/>route to owning session"]
  G -->|"tool_result (ok / is_error)"| F
  F -->|"end_turn"| H["AgentRun<br/>answer + transcript + usage"]
```

| Stage | Module / Entry Point | What happens |
| --- | --- | --- |
| 1. Configure | `mcpsuite/client/config.py` | Loads `mcpServers` JSON (expanding `${VAR}`) or builds the default trio (`sqlite`, `github`, `filesystem`) |
| 2. Connect & handshake | `mcpsuite/client/hub.py` (`ServerHub.connect`) | Opens each `ServerSpec`, runs `session.initialize()`, records `protocol_version`, `capabilities`, `serverInfo`, and `instructions` |
| 3. Discover | `mcpsuite/client/hub.py` (`ServerHub.discover`) | Checks capabilities, calls `list_tools`, `list_resources`, and `list_resource_templates`, namespaces tools as `server__tool` |
| 4. Build context | `mcpsuite/client/agent.py` (`build_system_prompt`) | Generates the system prompt purely from discovered servers, instructions, tools, and any client-pinned `--context-resource` URIs |
| 5. Agent loop | `mcpsuite/client/agent.py` (`MCPAgent.run`) | Sends messages + `anthropic_tools()` to `ModelClient` (`AnthropicClient` or `ScriptedClient`), executes tool calls via `hub.call_tool()`, returns all results in one user message |
| 6. Servers enforce boundaries | `mcpsuite/servers/{sqlite,github,fs}_server.py` | Execute read-only SQL, trimmed GitHub REST calls, or sandboxed filesystem operations; refusals return `isError: true` |

---

## 1. Launch and handshake

`ServerHub` accepts any list of `ServerSpec` objects:

- `StdioServerSpec`: spawns a subprocess and speaks newline-delimited JSON-RPC
  2.0 over stdin/stdout (used by the CLI).
- `InProcessServerSpec`: connects a `FastMCP` server instance to `ClientSession`
  over in-memory streams via `create_connected_server_and_client_session` (used
  by the offline demo and tests).

Servers are connected sequentially so a spawn failure clearly attributes itself
to the failing server. Each `initialize()` call is bounded by
`handshake_timeout` (default 20 seconds). If `strict=False` (the default), a
server that fails to start is recorded in `hub.failures` rather than aborting
the remaining servers.

## 2. Capability-gated discovery

During `discover()`, `ServerHub` inspects the `capabilities` dictionary returned
during `initialize()`:

- If `capabilities.get("tools")` is present, it calls `session.list_tools()`.
- If `capabilities.get("resources")` is present, it calls both
  `session.list_resources()` (concrete URIs like `schema://tables`) and
  `session.list_resource_templates()` (parameterised URIs like
  `schema://table/{table}`).

Every discovered tool is qualified as `server__tool` (using `__` instead of `.`
because Anthropic tool names must match `[a-zA-Z0-9_-]`) and projected onto the
Messages API format by `DiscoveredTool.to_anthropic()`.

## 3. Discovery-driven system prompt and pinned resources

`build_system_prompt(hub)` builds the agent's instructions solely from what the
handshake and discovery returned:

- Each connected server's name, version, tool list, and server-supplied
  `instructions`.
- Every discovered resource and resource template.
- Working rules (inspect schema first, treat `is_error` tool results as real
  failures, respect read-only and sandbox boundaries).

Because MCP resources are **application-controlled** (unlike tools, which are
model-controlled), the model never invokes `resources/read` directly. Instead,
the client decides which URIs to pin into the system prompt via
`context_resources` (or `--context-resource URI` on the CLI).

## 4. Tool dispatch and error feedback

On each turn of `MCPAgent.run()` (up to `max_iterations`, default 12):

1. `ModelClient.complete(system=..., messages=..., tools=...)` returns a
   `ModelTurn` containing text, optional `tool_calls`, `stop_reason`, verbatim
   `assistant_content` (preserving thinking blocks for live Claude), and token
   `Usage`.
2. If `turn.tool_calls` is empty, the loop returns `AgentRun`.
3. Otherwise, each call is routed by `hub.call_tool(name, arguments)` to the
   owning server session. Tool outputs over 20,000 characters are truncated.
4. All `tool_result` blocks for that assistant turn are appended in a **single**
   user message so parallel tool calling is preserved.
5. Any server-side refusal (`UnsafeSQLError`, `SandboxError`, `GitHubError`)
   arrives with `isError: true` and is forwarded with `"is_error": True` so the
   model can adjust its plan rather than reading an error string as data.

## 5. Run it yourself

- **Offline (no keys):** `.venv/bin/python examples/offline_demo.py`
- **Inspect over stdio:** `.venv/bin/python -m mcpsuite --db demo.db --fs-root . handshake`
- **Live Claude run:** `.venv/bin/python -m mcpsuite --db demo.db --fs-root . ask "Which customers have pending orders?" -v`
  (requires `ANTHROPIC_API_KEY`; see [Live Claude & GitHub runs](guides/live-runs.md)).
