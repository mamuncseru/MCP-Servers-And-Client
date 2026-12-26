# Roadmap

All eight planned phases (Phases 0 through 7) are complete. Each phase landed in
its own commit and is tracked in
[`ROADMAP.md`](https://github.com/mamuncseru/MCP-Servers-And-Client/blob/main/ROADMAP.md)
in the repository.

| Phase | Scope | Status |
| --- | --- | --- |
| 0 | Scaffold: repo, `.venv` (Python 3.11), deps (`mcp`, `anthropic`, `httpx`, `pytest`), FastMCP handshake smoke test | ✅ Done |
| 1 | SQLite server: `schema://` resources, 4 query tools, 3-layer read-only enforcement, row/time caps | ✅ Done |
| 2 | GitHub server: issues/PRs tools, pagination, rate-limit surfacing, `--allow-writes` gating, injectable `httpx` transport | ✅ Done |
| 3 | Filesystem server: `Sandbox.resolve()` post-resolution containment, 5 tools, `fs://sandbox` resource, `--read-only` mode | ✅ Done |
| 4 | Client `ServerHub`: multi-server handshake, capability-gated discovery, `server__tool` namespacing, Anthropic schema projection | ✅ Done |
| 5 | Agent loop & CLI: `MCPAgent`, `AnthropicClient` (adaptive thinking) + `ScriptedClient`, CLI (`handshake`, `tools`, `resources`, `prompt`, `ask`, `init-config`) | ✅ Done |
| 6 | Offline demo: end-to-end 3-server run with scripted model and deliberate boundary probes | ✅ Done |
| 7 | Protocol documentation: real captured JSON-RPC 2.0 frames covering all 4 session phases | ✅ Done |

## Possible future extensions

- **Streamable HTTP transport**: add an HTTP `ServerSpec` implementation
  alongside `StdioServerSpec` and `InProcessServerSpec`.
- **MCP Prompts primitive**: expose reusable server-defined prompt templates
  alongside tools and resources.
- **Live evaluation runs**: exercise `ask` against live Claude and GitHub
  repositories once API credentials are configured.
