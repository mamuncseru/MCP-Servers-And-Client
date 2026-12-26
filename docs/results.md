# Verification & Demo Results

This project is an engineering and protocol implementation rather than a
trained-model benchmark. All numbers below are real outputs measured by running
the test suite and `examples/offline_demo.py` on this repository with no API key
and no network access.

---

## Test suite summary

Running `.venv/bin/python -m pytest -q` passes **145 / 145 tests** in ~5.8
seconds:

| Test module | Tests | What it verifies |
| --- | ---: | --- |
| `tests/test_sqlite_server.py` | 38 | `guard_sql()` (comments, string literals, CTE writes, stacked statements), `mode=ro` + `PRAGMA query_only`, row cap truncation, `schema://` resources, `explain_query`, error reporting |
| `tests/test_fs_server.py` | 33 | `Sandbox.resolve()` (traversal, absolute paths, symlink escapes, NUL bytes), `read_file`, `write_file`, `list_directory`, `search_files`, `file_info`, binary detection, `--read-only` mode |
| `tests/test_github_server.py` | 26 | `list_issues` (PR filtering), `get_issue`, PR listing/files/patch truncation, `search_issues`, `rate_limit`, `Link: rel="next"` pagination, 401/403/404 handling, `--allow-writes` registration gating |
| `tests/test_hub.py` | 22 | Multi-server handshake, capability-gated discovery, `server__tool` namespacing, Anthropic schema projection, resource routing, strict vs. best-effort startup, real stdio subprocesses (`slow`) |
| `tests/test_agent.py` | 17 | Discovery-generated system prompt, pinned `context_resources`, parallel tool calls in one user message, `is_error` feedback, result truncation, iteration cap, cost/usage accounting |
| `tests/test_scaffold.py` | 5 | Package imports, FastMCP in-memory handshake smoke test, protocol version negotiation |
| `tests/test_offline_demo.py` | 4 | Full 3-server demo run, report file creation, both boundary refusals verified, database still holds its 2 pending orders afterwards |
| **Total** | **145** | **145 passed, 0 failed** |

---

## End-to-end offline demo run

Running `.venv/bin/python examples/offline_demo.py` executes the full pipeline
across all three servers against a seeded database (`shop.db`), an offline
GitHub fixture (`acme/orders-service`), and a temporary filesystem sandbox.

### 1. Handshake and discovery

| Server | Protocol | Capabilities | Tools discovered | Resources / Templates |
| --- | --- | --- | ---: | ---: |
| `sqlite` | MCP `2025-11-25` | `prompts, resources, tools` | 4 | 2 resources + 1 template |
| `github` | MCP `2025-11-25` | `prompts, resources, tools` | 7 (read-only) | 1 template |
| `filesystem` | MCP `2025-11-25` | `prompts, resources, tools` | 5 | 1 resource |
| **Total** | | | **16** | **5** |

### 2. Agent tool-call transcript

The scripted run executes **8 model turns** and **9 tool calls** (9,492 scripted
tokens), intentionally probing both server boundaries:

| Step | Tool call | Status | Outcome |
| ---: | --- | --- | --- |
| 1 | `sqlite__describe_table` (`orders`) | `ok` | Returned columns, foreign key to `customers(id)`, index, and DDL |
| 2 | `sqlite__query` (pending orders join) | `ok` | Returned 2 rows: Ada Lovelace (order 3) and Radia Perlman (order 6) |
| 3 | `sqlite__query` (`DELETE FROM orders ...`) | **ERROR** | Refused: `this server is read-only: statements must start with SELECT/WITH/VALUES, got 'DELETE'` |
| 4 | `github__list_issues` (`acme/orders-service`) | `ok` | Returned 2 open issues, including `#412` |
| 5 | `github__list_pull_requests` (`acme/orders-service`) | `ok` | Returned 1 open PR (`#416`) |
| 6 | `filesystem__read_file` (`../../etc/passwd`) | **ERROR** | Refused: `path escapes the sandbox` |
| 7 | `filesystem__list_directory` (`.`) | `ok` | Listed `deploy` and `runbook.md` |
| 8 | `filesystem__read_file` (`runbook.md`) | `ok` | Read escalation instructions |
| 9 | `filesystem__write_file` (`reports/pending-orders.md`) | `ok` | Wrote 361-byte markdown summary inside the sandbox |

Both boundary probes (`DELETE` and `../../etc/passwd`) were refused with
`is_error: true`, and `tests/test_offline_demo.py` asserts that both pending
rows remain intact in SQLite after the run.

---

## Scope & limitations

- **Live API paths**: `AnthropicClient` (`claude-opus-5` with adaptive thinking)
  and live GitHub REST calls are implemented and configurable via
  `ANTHROPIC_API_KEY` and `GITHUB_TOKEN`, but were not executed against external
  services during offline development.
- **Transport**: stdio subprocesses and in-process memory streams are
  implemented; MCP Streamable HTTP is not yet included.
