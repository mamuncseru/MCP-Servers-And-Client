# Concepts

This project was built to study the Model Context Protocol from both sides of
the wire. Four architectural decisions shape the implementation.

---

## 1. Tools vs. Resources in MCP

MCP separates capabilities into distinct primitives with different control
models:

| Primitive | Who controls it | How it is used in `mcpsuite` |
| --- | --- | --- |
| **Tools** | Model-controlled | Discovered via `tools/list`, namespaced as `server__tool`, passed to the Messages API `tools` parameter, invoked when the model emits `tool_use`. |
| **Resources** | Application-controlled | Discovered via `resources/list` and `resources/templates/list`. The client decides which URIs to read and pin into the system prompt (`--context-resource`). |
| **Prompts** | User-controlled | Not used in this repo (FastMCP advertises the capability by default). |

### Why filesystem reads are tools, not resource templates

In MCP, a resource template parameter such as `{path}` matches a **single path
segment**. A template `fs://file/{path}` cannot address `sub/dir/file.txt` —
the server responds with `Unknown resource`. Therefore the filesystem server
exposes only `fs://sandbox` as a concrete resource (returning the root config
and top-level listing) and handles all file reads through the `read_file` tool.

---

## 2. Two kinds of failure

Understanding the difference between a **tool error** and a **protocol error**
is central to building reliable MCP clients:

- **Tool execution error (`isError: true` inside a JSON-RPC `result`)**: the
  protocol worked fine, the tool ran, and the server declined the request (for
  example, `DELETE FROM orders` on the read-only SQLite server, or
  `../../etc/passwd` on the filesystem server). `ServerHub.call_tool()` returns
  `ToolOutcome(ok=False, text=...)`, and `MCPAgent` sends it back to the model
  as a `tool_result` with `"is_error": True` so the model can correct itself.
- **JSON-RPC protocol error (`error` object instead of `result`)**: an unknown
  method, malformed request, or unknown resource URI. That indicates a client
  or transport bug; `ServerHub` surfaces it as a transport error rather than
  pretending the tool executed.

---

## 3. Defense-in-depth server boundaries

Each of the three servers enforces its boundary in a way that matches its
failure mode:

### SQLite: three independent read-only layers

A bug in one layer must not become a data-loss bug:

1. **URI connection mode**: `sqlite3.connect("file:<path>?mode=ro", uri=True)`
   makes SQLite itself refuse writes at the file handle level.
2. **Database pragma**: `PRAGMA query_only = ON` blocks writes even if a
   connection were somehow opened read-write.
3. **SQL gate (`guard_sql`)**: scrubs comments (`--`, `/* */`), string literals
   (`'...'`, `"..."`, `` `...` ``), and bracketed identifiers (`[...]`) into
   equal-length spaces, counts top-level statements, verifies the first word is
   `SELECT`, `WITH`, or `VALUES`, and rejects any forbidden keyword (`ALTER`,
   `ATTACH`, `CREATE`, `DELETE`, `DROP`, `INSERT`, `PRAGMA`, `UPDATE`,
   `VACUUM`, etc.) anywhere in the scrubbed text.

Layer 3 exists so the model gets an actionable error message (*"this server is
read-only: disallowed keyword(s) DELETE"*) instead of an opaque SQLite error.
Because scrubbing happens first, `SELECT 'delete from t'` passes while
`WITH x AS (SELECT 1) DELETE FROM t` and `SELECT 1; DROP TABLE t` are both
caught. Queries are also bounded by `max_rows` (default 200) and a progress
handler deadline (`timeout_s`, default 5.0s).

### Filesystem: post-resolution containment

Every path passes through `Sandbox.resolve()`:

1. Reject NUL bytes (`\x00`).
2. Handle absolute paths explicitly (in Python, `root / "/etc/passwd"` evaluates
   to `Path("/etc/passwd")`, silently discarding `root`).
3. Call `Path.resolve()`, collapsing `..` and **following symlinks**.
4. Check `resolved == self.root or self.root in resolved.parents` **after**
   resolution.

Checking containment *before* resolution would catch `../` traversal but fail
against a symlink inside the sandbox pointing to `/etc/passwd`. Checking *after*
resolution defeats both. Directory listings (`list_directory`) and search
(`search_files`) skip entries that resolve outside the root, and `write_file`
re-resolves the parent directory before writing.

### GitHub: write-gating by registration and payload trimming

- **Write-gating by registration**: `create_issue` and `comment_on_issue` are
  only registered on the `FastMCP` server when `--allow-writes` is passed. A
  tool that is never advertised cannot be discovered or called.
- **Payload trimming**: raw GitHub issue and PR JSON objects contain ~100
  fields. Every tool projects responses to compact summaries; full bodies are
  fetched only on `get_issue` / `get_pull_request`, and unified diffs in
  `get_pull_request_files` are truncated at 2000 characters per file.
- **API quirks handled**: `/issues` returns PRs as well (filtered out on the
  `"pull_request"` key), and pagination follows `Link: rel="next"` headers.

---

## 4. Runtime discovery and `ModelClient` abstraction

`ServerHub` holds no hard-coded knowledge of SQLite, GitHub, or the filesystem.
Adding a fourth server requires only adding an entry to `servers.json`.

Similarly, `MCPAgent` talks to a minimal `ModelClient` protocol (`complete()`
returning a `ModelTurn`). `AnthropicClient` calls Claude with adaptive thinking
and streaming, replaying `response.content` verbatim so thinking blocks remain
valid across turns. `ScriptedClient` implements the exact same interface so the
entire agent loop — tool dispatch, parallel results, `is_error` feedback, token
accounting, and iteration cap — is tested offline without mocking the loop
itself.
