# Tutorials

Four hands-on walkthroughs covering the three MCP servers, runtime discovery,
and the agent loop. Every snippet runs offline with `.venv/bin/python` — no API
key, no GitHub token, and no network access required.

| # | Tutorial | You will learn | Time |
| --- | --- | --- | --- |
| 01 | [SQLite server & read-only layers](sqlite-server.md) | `schema://` resources, parameterised `query`, and the 3-layer read-only guard | 10 min |
| 02 | [Sandboxed filesystem & escapes](filesystem-sandbox.md) | `Sandbox.resolve()`, symlink and traversal defenses, and single-segment templates | 10 min |
| 03 | [Multi-server discovery with ServerHub](server-hub.md) | Handshake reports, capability-gated discovery, and Anthropic schema projection | 15 min |
| 04 | [Running the agent loop offline](offline-agent.md) | `MCPAgent` with `ScriptedClient`, pinned resources, and `is_error` feedback | 15 min |

All snippets assume you are at the repository root using `.venv/bin/python`.
