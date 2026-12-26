# Protocol Handshake & Wire Frames

MCP is JSON-RPC 2.0. Over stdio, each message is one line of JSON on the
server's stdin/stdout — no `Content-Length` framing, just newline-delimited
objects. Every frame below is real output captured from
`mcpsuite.servers.sqlite_server` (long fields trimmed with `…`); you can
reproduce them by piping JSON into the module.

A session has four phases. The first two are the handshake proper; nothing else
may happen until they complete.

---

## 1. `initialize` — the only request allowed before the handshake finishes

The client opens with its own protocol version, its capabilities, and its
identity:

```json
{"jsonrpc": "2.0", "id": 1, "method": "initialize",
 "params": {
   "protocolVersion": "2025-11-25",
   "capabilities": {"roots": {"listChanged": true}, "sampling": {}},
   "clientInfo": {"name": "mcpsuite-client", "version": "0.1.0"}}}
```

The server replies with **its** choice of version, what it can do, and who it
is:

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

- **Version negotiation is the server's call.** The client proposes; the server
  answers with a version it actually supports. Asking for `2025-06-18` gets
  `2025-06-18` back; asking for `2099-01-01` gets `2025-11-25`, the newest this
  server speaks. The client must be willing to accept a version it did not ask
  for — or disconnect if it cannot live with the answer.
- **Capabilities gate later requests.** `resources/list` is only legal because
  the server advertised `resources`. `ServerHub` respects this: it checks the
  capability before each discovery call rather than issuing requests and
  catching errors (`mcpsuite/client/hub.py`, `discover()`). A server that
  advertises no `resources` key is never asked for any.
- **`instructions` is free prompt text from the server.** It goes straight into
  the agent's system prompt, so a server can tell the model how it wants to be
  used (*"read the schema resources before writing SQL"*) without the client
  knowing anything about SQL.

---

## 2. `notifications/initialized` — a notification, not a request

```json
{"jsonrpc": "2.0", "method": "notifications/initialized"}
```

No `id`, therefore no response, ever. The client sends this to say the handshake
is complete and normal traffic may begin. Waiting for a reply here is the
classic way to hang a first MCP integration.

---

## 3. Discovery — the client learns what exists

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
(`schema://table/{table}`) are patterns the client fills in. **A template
parameter matches a single path segment**, so `fs://file/{path}` cannot address
`sub/dir/file.txt` — the server returns `Unknown resource`. That is why the
filesystem server reads files through a tool rather than a resource template.

---

## 4. Invocation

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

Results arrive twice over: `content` for the model to read, `structuredContent`
for the client to parse. Reading a resource is the same idea under
`resources/read`, which returns `contents` (note the different key) with a
`text` or `blob` payload.

---

## Two kinds of failure

```json
{"jsonrpc": "2.0", "id": 7,
 "result": {
   "content": [{"type": "text",
     "text": "Error executing tool query: this server is read-only: statements must start with SELECT/WITH/VALUES, got 'DELETE'"}],
   "isError": true}}
```

A rejected `DELETE` is a **successful JSON-RPC call** carrying `isError: true`.
It is not a protocol error, because nothing about the protocol went wrong — the
tool ran and declined. That result belongs in the conversation: the agent
forwards it as a `tool_result` with `is_error: true` so the model can correct
itself rather than reading the message as data.

A JSON-RPC `error` object is different — an unknown method, a malformed request,
an unknown resource URI. Those mean the client is broken, not the model, and the
hub surfaces them as transport errors.
