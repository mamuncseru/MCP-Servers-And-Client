# MCP servers + client

Three [Model Context Protocol](https://modelcontextprotocol.io) servers and a client
agent that discovers all of their tools at run time.

| Server | What it exposes | The interesting part |
|---|---|---|
| **sqlite** | Schema as *resources*, queries as *tools* | Read-only enforced in three independent layers |
| **github** | Issues and pull requests | Trimmed responses; writes only exist when explicitly enabled |
| **filesystem** | Files under one root | Containment checked *after* symlink resolution |
| **client** | Connects to all three | Knows where servers are, never what they expose |

Everything runs offline: the test suite and the demo need no API key, no GitHub
token, and no network.

```bash
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt

.venv/bin/python examples/offline_demo.py          # full pipeline, scripted model
.venv/bin/python -m pytest -q                      # 145 tests
```

The demo prints the handshake, the discovered catalog, and an agent run that
deliberately trips both safety boundaries so you can see what a refusal looks like
from the model's side.

---

## The protocol handshake

MCP is JSON-RPC 2.0. Over stdio each message is one line of JSON on the server's
stdin/stdout — no `Content-Length` framing, just newline-delimited objects. Every
frame below is real output captured from `mcpsuite.servers.sqlite_server`
(long fields trimmed with `…`); reproduce them by piping JSON into the module.

A session has four phases. The first two are the handshake proper; nothing else may
happen until they complete.

### 1. `initialize` — the only request allowed before the handshake finishes

The client opens with its own protocol version, its capabilities, and its identity:

```json
{"jsonrpc": "2.0", "id": 1, "method": "initialize",
 "params": {
   "protocolVersion": "2025-11-25",
   "capabilities": {"roots": {"listChanged": true}, "sampling": {}},
   "clientInfo": {"name": "mcpsuite-client", "version": "0.1.0"}}}
```

The server replies with **its** choice of version, what it can do, and who it is:

```json
{"jsonrpc": "2.0", "id": 1,
 "result": {
   "protocolVersion": "2025-11-25",
   "capabilities": {
     "experimental": {},
     "prompts":   {"listChanged": false},
     "resources": {"subscribe": false, "listChanged": false},
     "tools":     {"listChanged": false}},
   "serverInfo": {"name": "sqlite", "version": "1.28.1"},
   "instructions": "Read-only SQLite access to demo.db. Read the schema://tables …"}}
```

Three things in that response drive everything after it:

**Version negotiation is the server's call.** The client proposes; the server
answers with a version it actually supports. Asking for `2025-06-18` gets
`2025-06-18` back; asking for `2099-01-01` gets `2025-11-25`, the newest this
server speaks. The client must be willing to accept a version it did not ask for —
or disconnect if it cannot live with the answer.

**Capabilities gate later requests.** `resources/list` is only legal because the
server advertised `resources`. `ServerHub` respects this: it checks the capability
before each discovery call rather than issuing requests and catching errors
([`hub.py`](mcpsuite/client/hub.py), `discover()`). A server that advertises no
`resources` key is never asked for any.

**`instructions` is free prompt text from the server.** It goes straight into the
agent's system prompt, so a server can tell the model how it wants to be used
(*"read the schema resources before writing SQL"*) without the client knowing
anything about SQL.

### 2. `notifications/initialized` — a notification, not a request

```json
{"jsonrpc": "2.0", "method": "notifications/initialized"}
```

No `id`, therefore no response, ever. The client sends this to say the handshake is
complete and normal traffic may begin. Waiting for a reply here is the classic way
to hang a first MCP integration.

### 3. Discovery — the client learns what exists

```json
{"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
```

```json
{"jsonrpc": "2.0", "id": 2,
 "result": {"tools": [
   {"name": "query",
    "description": "Run a single read-only SQL query (SELECT/WITH) and return the rows.…",
    "inputSchema": {
      "type": "object",
      "properties": {
        "sql":    {"title": "Sql", "type": "string"},
        "params": {"anyOf": [{"items": {}, "type": "array"}, {"type": "null"}],
                   "default": null, "title": "Params"}},
      "required": ["sql"],
      "title": "queryArguments"},
    "outputSchema": {"type": "object", "additionalProperties": true, …}},
   {"name": "list_tables", …}, {"name": "describe_table", …}, {"name": "explain_query", …}]}}
```

`inputSchema` is JSON Schema, which is why an MCP tool can be handed to the
Anthropic Messages API almost unchanged — see `DiscoveredTool.to_anthropic()`.

Resources come in two flavours, listed by two different methods:

```json
{"jsonrpc": "2.0", "id": 3, "method": "resources/list"}
{"jsonrpc": "2.0", "id": 4, "method": "resources/templates/list"}
```

Concrete resources (`schema://tables`) are enumerable; templates
(`schema://table/{table}`) are patterns the client fills in. **A template parameter
matches a single path segment**, so `fs://file/{path}` cannot address
`sub/dir/file.txt` — the server returns `Unknown resource`. That is why the
filesystem server reads files through a tool rather than a resource template.

### 4. Invocation

```json
{"jsonrpc": "2.0", "id": 6, "method": "tools/call",
 "params": {"name": "query",
            "arguments": {"sql": "SELECT name FROM customers WHERE country = ?",
                          "params": ["UK"]}}}
```

```json
{"jsonrpc": "2.0", "id": 6,
 "result": {
   "content": [{"type": "text", "text": "{\n  \"columns\": [\"name\"], …}"}],
   "structuredContent": {"columns": ["name"],
                         "rows": [["Ada Lovelace"], ["Alan Turing"]],
                         "row_count": 2, "truncated": false, "elapsed_ms": 0.05},
   "isError": false}}
```

Results arrive twice over: `content` for the model to read, `structuredContent` for
the client to parse. Reading a resource is the same idea under `resources/read`,
which returns `contents` (note the different key) with a `text` or `blob` payload.

### Two kinds of failure

This distinction is the one worth internalising:

```json
{"jsonrpc": "2.0", "id": 7,
 "result": {
   "content": [{"type": "text",
     "text": "Error executing tool query: this server is read-only: statements must start with SELECT/WITH/VALUES, got 'DELETE'"}],
   "isError": true}}
```

A rejected `DELETE` is a **successful JSON-RPC call** carrying `isError: true`. It
is not a protocol error, because nothing about the protocol went wrong — the tool
ran and declined. That result belongs in the conversation: the agent forwards it as
a `tool_result` with `is_error: true` so the model can correct itself rather than
reading the message as data.

A JSON-RPC `error` object is different — an unknown method, a malformed request, an
unknown resource URI. Those mean the client is broken, not the model, and the hub
surfaces them as transport errors.

### What the client does with all of it

```
initialize ──▶ capabilities ──▶ tools/list, resources/list, resources/templates/list
                                            │
                              namespaced as server__tool
                                            │
                       system prompt + Messages API tool list
                                            │
                    model picks a tool ──▶ routed back to its own session
```

Namespacing exists because two servers may both expose a `query`, and the Messages
API needs one flat list of unique names matching `[a-zA-Z0-9_-]` — which is why the
separator is `__` rather than a dot.

---

## The servers

### sqlite — `python -m mcpsuite.servers.sqlite_server --db demo.db`

| | |
|---|---|
| Resources | `schema://database`, `schema://tables`, `schema://table/{table}` |
| Tools | `query`, `list_tables`, `describe_table`, `explain_query` |
| Flags | `--max-rows` (default 200), `--timeout` (default 5s) |

Read-only holds in three independent layers, so a bug in one is not a data-loss bug:

1. the connection is opened `file:…?mode=ro`, so SQLite refuses writes through it;
2. `PRAGMA query_only = ON`;
3. `guard_sql()` — one statement only, must start `SELECT`/`WITH`/`VALUES`, and no
   write or DDL keyword anywhere outside a string literal.

Layer 3 exists for the *message*: the model gets "this server is read-only" instead
of `attempt to write a readonly database`. It first blanks comments and quoted runs,
so `SELECT 'delete from t'` passes while `WITH x AS (…) DELETE FROM t` — legal
SQLite, and invisible to a check that only looks at the first keyword — does not.
Stacked statements (`SELECT 1; DROP TABLE t`) are rejected by counting statements on
the scrubbed text.

### github — `python -m mcpsuite.servers.github_server [--allow-writes]`

| | |
|---|---|
| Resources | `github://{owner}/{repo}` |
| Read tools | `list_issues`, `get_issue`, `list_pull_requests`, `get_pull_request`, `get_pull_request_files`, `search_issues`, `rate_limit` |
| Write tools | `create_issue`, `comment_on_issue` — **only registered with `--allow-writes`** |
| Auth | `GITHUB_TOKEN` (works unauthenticated at 60 requests/hour) |

Responses are projected to summaries; a raw GitHub issue is ~100 fields and would
cost thousands of tokens per call for information the model will not use. Bodies
come back only from `get_issue`/`get_pull_request`, and PR patches are truncated at
2000 characters per file.

Gating writes by *registration* rather than by a runtime check is deliberate: a tool
that is never advertised cannot be discovered, so a read-only deployment gives the
model no write surface to reason its way into.

Two GitHub quirks worth knowing: `/issues` also returns pull requests (filtered on
the `pull_request` key), and paging happens through `Link: rel="next"` headers rather
than a page count.

### filesystem — `python -m mcpsuite.servers.fs_server --root ./workspace [--read-only]`

| | |
|---|---|
| Resources | `fs://sandbox` |
| Tools | `read_file`, `list_directory`, `search_files`, `file_info`, `write_file` |
| Flags | `--read-only` (drops `write_file`), `--max-read-bytes` (default 256 KiB) |

Every path goes through `Sandbox.resolve()`, which rejects NUL bytes, handles
absolute paths explicitly (`root / "/etc/passwd"` is `/etc/passwd` — joining is not
enough), calls `Path.resolve()`, and **then** checks containment. Order matters:
checking before resolution catches `..` but not a symlink inside the sandbox
pointing at `/etc`; checking after catches both. Directory listings skip entries
that resolve outside, and `write_file` re-resolves the parent so a symlinked parent
cannot redirect a write.

---

## The client

```bash
python -m mcpsuite --db demo.db --fs-root ./workspace handshake   # protocol report
python -m mcpsuite --db demo.db --fs-root ./workspace tools       # what was discovered
python -m mcpsuite --db demo.db --fs-root ./workspace resources --read schema://tables
python -m mcpsuite --db demo.db --fs-root ./workspace prompt      # generated system prompt
python -m mcpsuite --db demo.db --fs-root ./workspace ask "…" -v  # needs ANTHROPIC_API_KEY
python -m mcpsuite init-config --output servers.json
```

Global flags come before the subcommand. `--config servers.json` replaces the
built-in trio with whatever the file lists:

```json
{
  "mcpServers": {
    "sqlite": {"command": "python",
               "args": ["-m", "mcpsuite.servers.sqlite_server", "--db", "demo.db"]},
    "github": {"command": "python",
               "args": ["-m", "mcpsuite.servers.github_server"],
               "env": {"GITHUB_TOKEN": "${GITHUB_TOKEN}"}}
  }
}
```

`${VAR}` is expanded from the environment, and the child inherits the parent
environment (a bare `env` dict would strip `PATH` and the server would not start).

**The agent loop** ([`agent.py`](mcpsuite/client/agent.py)) builds its system prompt
*from discovery* — servers, their `instructions`, their tools, their resource URIs.
Connect one fewer server and the prompt shrinks; add a fourth and it appears. Model
turns run until the model stops asking for tools or the iteration cap trips. All
tool results for one assistant turn go back in a single user message, because
splitting them teaches the model to stop calling tools in parallel.

Resources are handled differently from tools on purpose. In MCP, tools are
model-controlled and resources are *application*-controlled — so the model never
"reads a resource"; the client decides, via `--context-resource URI`, which resource
contents get pinned into the system prompt.

The live model client uses `claude-opus-5` with adaptive thinking, streams every
request, and echoes assistant content back verbatim so thinking blocks stay
replayable. Swap in `ScriptedClient` and the identical loop runs with no API key —
which is how the loop is tested.

---

## Testing

```bash
.venv/bin/python -m pytest -q                 # 145 tests, ~4s
.venv/bin/python -m pytest -m slow            # only the real-subprocess ones
```

Tests talk to the servers over the real protocol via
`create_connected_server_and_client_session`, which wires client and server over
in-memory streams — same handshake, same JSON-RPC, no process spawn. Two tests do
spawn real subprocesses so the deployed stdio path is covered too.

Notable cases: every traversal and symlink escape by name, `WITH … DELETE` and
stacked statements against the SQL gate, GitHub 401/404/rate-limit handling against
`httpx.MockTransport`, a model that never stops calling tools, and the demo's
assertion that the database still holds its two pending rows afterwards.

## Layout

```
mcpsuite/
  servers/   sqlite_server.py  github_server.py  fs_server.py  demo_data.py
  client/    hub.py  agent.py  models.py  config.py  cli.py
examples/    offline_demo.py  github_offline.py
tests/       145 tests, all offline
```

## Notes

- No `ANTHROPIC_API_KEY` or `GITHUB_TOKEN` was available while this was built, so
  the live paths (`ask`, real GitHub calls) are written but unexercised; everything
  else is covered offline.
- Only the stdio transport is implemented. MCP also defines Streamable HTTP, which
  the same `ServerSpec` protocol could accommodate with one more spec type.
- Prompts (the third MCP primitive, alongside tools and resources) are not used
  here; the servers advertise the capability because FastMCP registers it by default.
