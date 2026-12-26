# Configuration & Custom Servers

`ServerHub` and the `mcpsuite` CLI never hard-code which servers exist or what
they expose. By default the CLI launches the built-in trio (`sqlite`, `github`,
`filesystem`), or you can pass `--config servers.json` to connect any set of
stdio MCP servers.

---

## Generating a starter config

```bash
.venv/bin/python -m mcpsuite --db demo.db --fs-root ./workspace init-config --output servers.json
```

This writes a standard `mcpServers` JSON file:

```json
{
  "mcpServers": {
    "sqlite": {
      "command": "/path/to/.venv/bin/python",
      "args": ["-m", "mcpsuite.servers.sqlite_server", "--db", "demo.db"]
    },
    "github": {
      "command": "/path/to/.venv/bin/python",
      "args": ["-m", "mcpsuite.servers.github_server"],
      "env": {"GITHUB_TOKEN": "${GITHUB_TOKEN}"}
    },
    "filesystem": {
      "command": "/path/to/.venv/bin/python",
      "args": ["-m", "mcpsuite.servers.fs_server", "--root", "./workspace"]
    }
  }
}
```

---

## Config rules (`mcpsuite/client/config.py`)

- **Environment expansion**: `${VAR}` inside `command`, `args`, and `env`
  values is expanded with `os.path.expandvars`, so secrets stay in the
  environment instead of checked-in files.
- **Parent environment inheritance**: when an `env` mapping is specified for a
  server, `load_specs()` merges it onto `os.environ` (`{**os.environ, **env}`).
  A bare `env` dict would strip `PATH` and prevent the child process from
  starting.
- **Disabling an entry**: set `"disabled": true` on any server block to skip it
  without deleting its configuration.
- **Working directory**: optional `"cwd"` sets the subprocess working directory.

---

## Adding a fourth server

Because tools, resources, and server `instructions` are all discovered at
runtime, adding any third-party or custom stdio MCP server requires only adding
a new key under `mcpServers`:

```json
{
  "mcpServers": {
    "sqlite": {
      "command": ".venv/bin/python",
      "args": ["-m", "mcpsuite.servers.sqlite_server", "--db", "demo.db"]
    },
    "custom": {
      "command": "python",
      "args": ["-m", "my_custom_mcp_server"]
    }
  }
}
```

Then inspect what was discovered:

```bash
.venv/bin/python -m mcpsuite --config servers.json handshake -v
.venv/bin/python -m mcpsuite --config servers.json tools
.venv/bin/python -m mcpsuite --config servers.json prompt
```

Every tool from `custom` will automatically appear namespaced as
`custom__<tool_name>` in both `tools` and the generated system prompt.
