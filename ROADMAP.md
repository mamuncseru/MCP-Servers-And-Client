# Roadmap — MCPservers_client (#8 in my_ten_agentic_ai)

Three MCP servers and a minimal MCP client agent that discovers all of their tools at
runtime — the point being to learn the Model Context Protocol from both ends: what a
server actually has to implement, and what a client has to do before it can call
anything.

Core requirements:

- **SQLite server** — database schema exposed as MCP *resources*, query *tools*, with
  read-only enforcement that holds even if the model asks for a `DELETE`.
- **GitHub server** — issues and pull requests over the GitHub REST API.
- **Filesystem server** — file access confined to a sandbox root; traversal, symlink
  escapes, and absolute paths outside the root are all rejected.
- **Client agent** — connects to all three at startup, discovers tools/resources at
  runtime (nothing hard-coded), and hands the union to the model as one tool set.
- **README** — documents the protocol handshake: `initialize` → capability exchange →
  `notifications/initialized` → discovery → invocation, with real captured payloads.

One commit per phase; each phase is checked off in the commit that completes it.

## Phases

- [x] **Phase 0 — Scaffold**: git repo, `.venv` (python3.11), deps (`mcp`, `anthropic`,
  `httpx`, `pytest`), package skeleton, pytest config, and a smoke test that stands up a
  FastMCP server against an in-memory client session and asserts the handshake result.
- [x] **Phase 1 — SQLite server**: schema-as-resources (`schema://tables`,
  `schema://table/{name}`, `schema://database`), tools `query` / `list_tables` /
  `describe_table` / `explain_query`. Read-only enforced in three layers: URI `mode=ro`
  connection, `PRAGMA query_only`, and a SQL gate that rejects anything but a single
  `SELECT`/`WITH` statement. Row and time caps. Offline tests incl. write attempts.
- [x] **Phase 2 — GitHub server**: tools for issues and PRs — `list_issues`, `get_issue`,
  `create_issue`, `comment_on_issue`, `list_pull_requests`, `get_pull_request`,
  `get_pull_request_files`, `search_issues`. `GITHUB_TOKEN` auth, pagination, rate-limit
  surfacing, write tools gated behind an explicit `--allow-writes` flag. Injectable
  `httpx` transport so the whole surface is testable offline against recorded fixtures.
- [ ] **Phase 3 — Filesystem server**: sandbox root enforced by resolving every incoming
  path (`realpath`) and re-checking containment after resolution — defeats `..`,
  symlinks, and absolute paths. Tools `read_file`, `write_file`, `list_directory`,
  `search_files`, `file_info`; `file://` resources for sandboxed reads; `--read-only`
  mode. Tests cover the escape attempts explicitly.
- [ ] **Phase 4 — Client: multi-server discovery**: `ServerHub` launches each server as a
  stdio subprocess, runs the handshake concurrently, and records what came back
  (protocol version, capabilities, serverInfo). Aggregates tools under namespaced names
  (`sqlite.query`), converts MCP JSON Schema → Anthropic tool schema, routes calls back
  to the owning session, and exposes resource listing/reading. Nothing about the servers
  is hard-coded in the client.
- [ ] **Phase 5 — Agent loop**: Anthropic tool-use loop over the discovered tool set —
  adaptive thinking, effort control, per-turn token/cost tracking, iteration cap,
  tool errors fed back as `is_error` results. Injectable model client
  (`AnthropicClient` live vs `ScriptedClient` offline). CLI: `ask`, `tools`, `resources`,
  `handshake`.
- [ ] **Phase 6 — Offline demo**: end-to-end run against all three servers with a scripted
  model and a seeded SQLite DB + fixture GitHub transport + temp sandbox — proves the
  whole pipeline with no API key and no network.
- [ ] **Phase 7 — README + protocol docs**: the handshake documented with real captured
  JSON-RPC frames, server/tool reference, security notes on each enforcement layer,
  final full test pass.

## Environment notes

- No `ANTHROPIC_API_KEY` and no `GITHUB_TOKEN` on this machine — every test and the demo
  run offline (scripted model client, `httpx.MockTransport` for GitHub). Live runs need
  the keys exported.
- Default model: `claude-opus-5` with adaptive thinking.
