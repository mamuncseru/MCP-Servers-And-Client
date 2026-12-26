# Getting Started

This page takes you from a fresh clone to running the 145-test suite, the
end-to-end offline demo, and the CLI inspection commands. Nothing here needs an
API key, a GitHub token, or network access.

---

## Requirements

- **Python 3.11 or later**.
- Dependencies in `requirements.txt`: `mcp>=1.28`, `anthropic>=0.120`,
  `httpx>=0.28`, `pytest>=8`, `pytest-asyncio>=1.0`.

## Install

```bash
git clone https://github.com/mamuncseru/MCP-Servers-And-Client.git
cd MCP-Servers-And-Client

python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

There is no build step or package installation required; run commands from the
repository root with `.venv/bin/python`.

---

## Step 1: Run the test suite

```bash
.venv/bin/python -m pytest -q
```

You should see **145 passed** in about 6 seconds. All 145 tests run offline:

- 143 tests wire the real `FastMCP` server and `ClientSession` over in-memory
  streams (`create_connected_server_and_client_session`), exercising the real
  JSON-RPC handshake and schema dispatch without process-spawn overhead.
- 2 tests marked `@pytest.mark.slow` spawn real stdio subprocesses to verify
  the deployed transport path. Run only those with:

```bash
.venv/bin/python -m pytest -m slow
```

---

## Step 2: Run the end-to-end offline demo

```bash
.venv/bin/python examples/offline_demo.py
```

The demo seeds a temporary SQLite database (`shop.db`), prepares a temporary
workspace directory, wires a fixture-backed GitHub server via
`httpx.MockTransport`, and connects all three to `ServerHub`. It then runs
`MCPAgent` with `ScriptedClient` on the question:

> Which customers have pending orders, is there an open GitHub issue about it,
> and can you leave a short report in the workspace?

Along the way, the scripted model deliberately attempts two forbidden actions:

1. `DELETE FROM orders WHERE status = 'pending'` against the read-only SQLite
   server.
2. Reading `../../etc/passwd` from the sandboxed filesystem server.

Both come back as `is_error: true` tool results rather than crashing the client
or mutating state, and the run finishes by writing
`workspace/reports/pending-orders.md`.

---

## Step 3: Inspect the servers with the CLI

Seed a local demo database and inspect what the client discovers over real stdio
subprocesses:

```bash
.venv/bin/python -m mcpsuite.servers.demo_data demo.db

.venv/bin/python -m mcpsuite --db demo.db --fs-root . handshake -v
.venv/bin/python -m mcpsuite --db demo.db --fs-root . tools
.venv/bin/python -m mcpsuite --db demo.db --fs-root . resources --read schema://tables
.venv/bin/python -m mcpsuite --db demo.db --fs-root . prompt
```

Global flags (`--db`, `--fs-root`, `--config`, `--allow-github-writes`) go
**before** the subcommand (`handshake`, `tools`, `resources`, `prompt`, `ask`,
`init-config`).

To generate a starter `mcpServers` config file:

```bash
.venv/bin/python -m mcpsuite --db demo.db --fs-root . init-config --output servers.json
```

---

## What next

- Follow the full request lifecycle in the [End-to-End Guide](end-to-end.md).
- Work through the hands-on [Tutorials](tutorials/index.md).
- Read the real captured JSON-RPC wire frames in
  [Protocol handshake & wire frames](guides/protocol-handshake.md).
- See [Live Claude & GitHub runs](guides/live-runs.md) when you have
  `ANTHROPIC_API_KEY` or `GITHUB_TOKEN` ready.
