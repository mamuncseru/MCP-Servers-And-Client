# 03 · Multi-server discovery with ServerHub

`ServerHub` (`mcpsuite/client/hub.py`) connects to any list of `ServerSpec`
objects, runs the MCP handshake on each, discovers every advertised tool and
resource, namespaces tools as `server__tool`, and projects them onto the
Anthropic Messages API format.

## 1. Connect all three servers in-process

```python
import asyncio, json, tempfile
from pathlib import Path
from examples.github_offline import offline_transport
from mcpsuite.client.hub import InProcessServerSpec, ServerHub
from mcpsuite.servers import fs_server, github_server, sqlite_server
from mcpsuite.servers.demo_data import seed_demo_database

async def main():
    with tempfile.TemporaryDirectory() as tmp:
        db = seed_demo_database(Path(tmp) / "demo.db")
        root = Path(tmp) / "workspace"
        root.mkdir()

        specs = [
            InProcessServerSpec("sqlite", sqlite_server.build_server(db)),
            InProcessServerSpec(
                "github", github_server.build_server(transport=offline_transport())
            ),
            InProcessServerSpec("filesystem", fs_server.build_server(root)),
        ]

        async with ServerHub(specs, strict=True) as hub:
            print(hub.handshake_report())
            print("tools:", len(hub.tools), "resources:", len(hub.resources))
            print("sample anthropic tool:", json.dumps(hub.anthropic_tools()[0], indent=2))

asyncio.run(main())
```

Real output:

```text
sqlite: sqlite v1.28.1 (MCP 2025-11-25) capabilities=[prompts, resources, tools]
github: github v1.28.1 (MCP 2025-11-25) capabilities=[prompts, resources, tools]
filesystem: filesystem v1.28.1 (MCP 2025-11-25) capabilities=[prompts, resources, tools]
tools: 16 resources: 5
sample anthropic tool: {
  "name": "sqlite__query",
  "description": "[sqlite] Run a single read-only SQL query (SELECT/WITH) and return the rows.\n\n        Use `?` placeholders and pass values via `params` rather than interpolating\n        them into the SQL. Results are capped; check `truncated` in the response.\n\n        Args:\n            sql: One SELECT or WITH statement. Writes and DDL are rejected.\n            params: Values bound to `?` placeholders, in order.",
  "input_schema": {
    "properties": {
      "sql": {
        "title": "Sql",
        "type": "string"
      },
      "params": {
        "anyOf": [
          {
            "items": {},
            "type": "array"
          },
          {
            "default": null,
            "type": "null"
          }
        ],
        "default": null,
        "title": "Params"
      }
    },
    "required": [
      "sql"
    ],
    "title": "queryArguments",
    "type": "object"
  }
}
```

## 2. Why `__` is the namespace separator

Two servers can advertise a tool with the same short name (e.g. `query`). The
Anthropic Messages API requires one flat list of unique tool names matching
`[a-zA-Z0-9_-]`. Because dots are disallowed in tool names, `ServerHub` joins
the server name and tool name with `NAMESPACE_SEP = "__"` (`sqlite__query`), and
routes calls back to the owning `ClientSession` via `hub.call_tool()`.

## 3. Inspecting over real stdio subprocesses

The CLI runs the exact same `ServerHub` against `StdioServerSpec` subprocesses:

```bash
.venv/bin/python -m mcpsuite.servers.demo_data demo.db
.venv/bin/python -m mcpsuite --db demo.db --fs-root . tools --json
```
