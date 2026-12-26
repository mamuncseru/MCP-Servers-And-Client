# MCP Servers and Client

[![Docs](https://img.shields.io/badge/docs-mamuncseru.github.io-0284c7)](https://mamuncseru.github.io/MCP-Servers-And-Client/)
![Status](https://img.shields.io/badge/status-complete-22c55e)
![Python](https://img.shields.io/badge/python-3.11%2B-3776ab)

Three [Model Context Protocol](https://modelcontextprotocol.io) servers (SQLite,
GitHub, and a sandboxed filesystem) and a client agent that discovers all of
their tools and resources at runtime — built to demonstrate MCP from both ends
with zero hard-coded tool schemas and full offline verification.

📖 **Documentation:** <https://mamuncseru.github.io/MCP-Servers-And-Client/>

## The question

> What must an MCP server implement so its safety boundaries hold under
> adversarial tool calls, and what must an MCP client do before it can discover
> and route tools across multiple servers without hard-coding anything about
> them?

## Headline summary

| Component | What it exposes | Key guarantee | Verified by |
| --- | --- | --- | --- |
| **sqlite** (`sqlite_server.py`) | 3 schema resources, 4 query tools | Read-only enforced in 3 independent layers (`mode=ro`, `PRAGMA query_only`, `guard_sql`) | 38 tests |
| **github** (`github_server.py`) | 1 repo resource template, 7 read tools (+2 opt-in write tools) | Trimmed summaries; write tools only registered with `--allow-writes` | 26 tests |
| **filesystem** (`fs_server.py`) | 1 sandbox resource, 5 tools (4 with `--read-only`) | Containment checked *after* `Path.resolve()` symlink resolution | 33 tests |
| **client** (`hub.py`, `agent.py`, `cli.py`) | Multi-server discovery, `server__tool` routing, agent loop | Knows where servers are, never what they expose; tool errors return `is_error: true` | 48 tests |

Everything runs offline: the **145-test suite** and the **end-to-end demo**
need no API key, no GitHub token, and no network.

## Quick start

```bash
git clone https://github.com/mamuncseru/MCP-Servers-And-Client.git
cd MCP-Servers-And-Client
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt

.venv/bin/python examples/offline_demo.py          # full pipeline, scripted model
.venv/bin/python -m pytest -q                      # 145 tests (~6s)
```

The demo prints the handshake, the 16 discovered tools and 5 resources, and an
8-turn agent run that deliberately trips both safety boundaries (`DELETE` on the
read-only SQLite server and `../../etc/passwd` on the filesystem sandbox) so you
can see what a refusal looks like from the model's side.

## The protocol handshake

MCP is JSON-RPC 2.0 over newline-delimited stdio (no `Content-Length` framing).
A session has four phases: `initialize` → `notifications/initialized` →
capability-gated discovery (`tools/list`, `resources/list`,
`resources/templates/list`) → invocation (`tools/call`, `resources/read`).

Key protocol mechanics captured from `mcpsuite.servers.sqlite_server`:

- **Version negotiation is the server's call.** The client proposes a
  `protocolVersion` (e.g. `2025-11-25`); the server replies with the version it
  supports.
- **Capabilities gate later requests.** `ServerHub` checks `capabilities` from
  `initialize` before issuing `tools/list` or `resources/list`
  ([`mcpsuite/client/hub.py`](mcpsuite/client/hub.py)).
- **`instructions` flows straight into the system prompt.** Servers tell the
  model how they want to be used (*"read the schema resources before writing
  SQL"*) without the client knowing anything about SQL.
- **`notifications/initialized` has no `id` and receives no response.** Waiting
  for a reply hangs the session.
- **Two kinds of failure.** A rejected `DELETE` is a successful JSON-RPC call
  carrying `isError: true`, forwarded to the model as a `tool_result` with
  `is_error: true`. A JSON-RPC `error` object (unknown method, unknown resource
  URI) is a protocol/transport error.

```
initialize ──▶ capabilities ──▶ tools/list, resources/list, resources/templates/list
                                            │
                              namespaced as server__tool
                                            │
                       system prompt + Messages API tool list
                                            │
                    model picks a tool ──▶ routed back to its own session
```

See the full annotated wire frames in the
[Protocol handshake guide](https://mamuncseru.github.io/MCP-Servers-And-Client/guides/protocol-handshake/).

## The servers

- **sqlite** — `python -m mcpsuite.servers.sqlite_server --db demo.db [--max-rows 200] [--timeout 5.0]`
  - Resources: `schema://database`, `schema://tables`, `schema://table/{table}`
  - Tools: `query`, `list_tables`, `describe_table`, `explain_query`
  - Read-only holds in three independent layers: URI `file:…?mode=ro`,
    `PRAGMA query_only = ON`, and `guard_sql()` (which blanks comments and
    quoted strings before rejecting stacked statements and `WITH … DELETE`).
- **github** — `python -m mcpsuite.servers.github_server [--allow-writes]`
  - Resources: `github://{owner}/{repo}`
  - Read tools: `list_issues`, `get_issue`, `list_pull_requests`,
    `get_pull_request`, `get_pull_request_files`, `search_issues`, `rate_limit`
  - Write tools: `create_issue`, `comment_on_issue` (**only registered with
    `--allow-writes`**)
  - Auth: `GITHUB_TOKEN` (works unauthenticated at 60 requests/hour). Responses
    are trimmed to summaries; PR patches are truncated at 2000 characters per
    file; `/issues` filters out PRs on the `pull_request` key and follows
    `Link: rel="next"` pagination.
- **filesystem** — `python -m mcpsuite.servers.fs_server --root ./workspace [--read-only] [--max-read-bytes 262144]`
  - Resources: `fs://sandbox` (single-segment MCP templates cannot match
    `sub/dir/file.txt`, so file reads go through `read_file`)
  - Tools: `read_file`, `list_directory`, `search_files`, `file_info`,
    `write_file` (omitted under `--read-only`)
  - Every path goes through `Sandbox.resolve()`: rejects NUL bytes, checks
    absolute paths explicitly, calls `Path.resolve()`, and checks containment
    *after* symlink resolution.

## The client CLI

```bash
python -m mcpsuite --db demo.db --fs-root ./workspace handshake   # protocol report
python -m mcpsuite --db demo.db --fs-root ./workspace tools       # what was discovered
python -m mcpsuite --db demo.db --fs-root ./workspace resources --read schema://tables
python -m mcpsuite --db demo.db --fs-root ./workspace prompt      # generated system prompt
python -m mcpsuite --db demo.db --fs-root ./workspace ask "…" -v  # needs ANTHROPIC_API_KEY
python -m mcpsuite init-config --output servers.json
```

Global flags come before the subcommand. `--config servers.json` replaces the
built-in trio with any `mcpServers` JSON file (`${VAR}` values expand from the
environment while inheriting the parent `PATH`). The live model client uses
`claude-opus-5` with adaptive thinking and streaming; swap in `ScriptedClient`
to run the exact same loop offline.

## Status

| Phase | Scope | State |
| --- | --- | --- |
| 0 | Scaffold, deps, MCP handshake smoke test | ✅ Done |
| 1 | SQLite server: schema resources, query tools, 3-layer read-only guard | ✅ Done |
| 2 | GitHub server: issues/PRs, pagination, `--allow-writes`, mock transport | ✅ Done |
| 3 | Filesystem server: post-resolution sandbox, symlink/traversal defense | ✅ Done |
| 4 | Client `ServerHub`: multi-server handshake, discovery, `server__tool` routing | ✅ Done |
| 5 | Agent loop (`MCPAgent`, `AnthropicClient` / `ScriptedClient`) and CLI | ✅ Done |
| 6 | End-to-end offline demo across all three servers | ✅ Done |
| 7 | Protocol handshake documentation with real captured JSON-RPC frames | ✅ Done |

The full phase-by-phase plan is in [ROADMAP.md](ROADMAP.md).

## Testing

```bash
.venv/bin/python -m pytest -q                 # 145 tests, ~6s
.venv/bin/python -m pytest -m slow            # only the real-subprocess stdio tests
```

Tests speak the real MCP protocol over in-memory streams
(`create_connected_server_and_client_session`), plus two `slow` tests that spawn
real stdio subprocesses.

## Layout

```
mcpsuite/
  servers/   sqlite_server.py  github_server.py  fs_server.py  demo_data.py
  client/    hub.py  agent.py  models.py  config.py  cli.py
examples/    offline_demo.py  github_offline.py
tests/       145 tests, all offline
docs/        this project's documentation site
```

## Notes

- No `ANTHROPIC_API_KEY` or `GITHUB_TOKEN` was available during development, so
  the live paths (`ask`, real GitHub calls) are implemented but unexercised
  against external APIs; everything else is covered offline.
- Only the stdio transport (plus in-process memory streams for tests/demos) is
  implemented. MCP's Streamable HTTP transport can be added as another
  `ServerSpec` implementation.
- MCP Prompts (the third primitive alongside tools and resources) are not used
  here; FastMCP advertises the capability by default.

## Documentation site

```bash
pip install -r requirements-docs.txt
mkdocs serve
```

It deploys to GitHub Pages automatically on every push to `main`.
