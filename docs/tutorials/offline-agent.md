# 04 · Running the agent loop offline

`MCPAgent` (`mcpsuite/client/agent.py`) runs the model-to-tool loop against
whatever tools `ServerHub` discovered. Because it speaks to the `ModelClient`
protocol rather than directly to the Anthropic SDK, you can drive the exact
same loop offline with `ScriptedClient`.

## 1. Run a scripted multi-turn session with a deliberate refusal

In this snippet, the client pins `schema://tables` into the system prompt via
`context_resources`, attempts a forbidden `DELETE`, receives `is_error: true`,
then issues a valid `SELECT` and answers:

```python
import asyncio, tempfile
from pathlib import Path
from mcpsuite.client.agent import MCPAgent
from mcpsuite.client.hub import InProcessServerSpec, ServerHub
from mcpsuite.client.models import ScriptedClient, ScriptedStep
from mcpsuite.servers import sqlite_server
from mcpsuite.servers.demo_data import seed_demo_database

async def main():
    with tempfile.TemporaryDirectory() as tmp:
        db = seed_demo_database(Path(tmp) / "demo.db")
        specs = [InProcessServerSpec("sqlite", sqlite_server.build_server(db))]

        async with ServerHub(specs, strict=True) as hub:
            steps = [
                ScriptedStep(
                    tool_calls=[("sqlite__query", {"sql": "DELETE FROM orders"})]
                ),
                ScriptedStep(
                    tool_calls=[
                        (
                            "sqlite__query",
                            {
                                "sql": "SELECT COUNT(*) AS n FROM orders WHERE status = ?",
                                "params": ["pending"],
                            },
                        )
                    ]
                ),
                ScriptedStep(
                    text="There are 2 pending orders; writes are refused by the read-only server."
                ),
            ]
            agent = MCPAgent(
                hub,
                ScriptedClient(steps),
                context_resources=["schema://tables"],
            )
            run = await agent.run("How many pending orders exist?")
            print(run.transcript())
            print(
                f"turns={run.turns}, calls={len(run.invocations)}, "
                f"refused={sum(not c.ok for c in run.invocations)}"
            )

asyncio.run(main())
```

Real output:

```text
Q: How many pending orders exist?

 1. sqlite__query {'sql': 'DELETE FROM orders'} -> [ERROR 0ms] Error executing tool query: this server is read-only: statements must start with SELECT/WITH/VALUES, got 'DELETE'
 2. sqlite__query {'sql': 'SELECT COUNT(*) AS n FROM orders WHERE status = ?', 'params': ['pending']} -> [ok 1ms] { "columns": [ "n" ], "rows": [ [ 2 ] ], "row_count": 1, "truncated": false, "elapsed_ms": 0.05 }

A: There are 2 pending orders; writes are refused by the read-only server.
turns=3, calls=2, refused=1
```

## 2. What `MCPAgent` handles automatically

- **Discovery-generated system prompt**: `build_system_prompt(hub)` lists every
  connected server, its version, its `instructions`, its tools, and its
  resources.
- **Pinned context resources**: any URI in `context_resources` is read once at
  run start and embedded in `<resource uri="...">` blocks.
- **Parallel tool results**: if a turn emits multiple `tool_use` blocks, all
  matching `tool_result` blocks are returned together in one `user` message.
- **Truncation and iteration cap**: tool outputs longer than 20,000 characters
  are truncated; runs stop cleanly after `max_iterations` (default 12) with
  `run.hit_iteration_cap = True`.

## 3. Run the full 3-server offline demo

For the complete multi-server scenario (SQLite + offline GitHub + sandboxed
filesystem), run:

```bash
.venv/bin/python examples/offline_demo.py
```
