"""Server configuration: where the servers are, never what they expose.

The file format follows the `mcpServers` convention used by MCP hosts:

```json
{
  "mcpServers": {
    "sqlite": {
      "command": "python",
      "args": ["-m", "mcpsuite.servers.sqlite_server", "--db", "demo.db"]
    },
    "github": {
      "command": "python",
      "args": ["-m", "mcpsuite.servers.github_server"],
      "env": {"GITHUB_TOKEN": "${GITHUB_TOKEN}"}
    }
  }
}
```

`${VAR}` in `args` and `env` values is expanded from the environment, so tokens live
in the environment rather than in a checked-in config file.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .hub import StdioServerSpec


class ConfigError(ValueError):
    """The config file is missing required fields or is malformed."""


def _expand(value: str) -> str:
    return os.path.expandvars(value)


def load_specs(path: str | Path) -> list[StdioServerSpec]:
    """Parse a config file into stdio server specs."""
    config_path = Path(path)
    if not config_path.exists():
        raise ConfigError(f"config file not found: {config_path}")

    try:
        data = json.loads(config_path.read_text())
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{config_path} is not valid JSON: {exc}") from exc

    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        raise ConfigError(f"{config_path} has no 'mcpServers' object")

    specs: list[StdioServerSpec] = []
    for name, entry in servers.items():
        if entry.get("disabled"):
            continue
        command = entry.get("command")
        if not command:
            raise ConfigError(f"server {name!r} has no 'command'")
        env = {k: _expand(str(v)) for k, v in (entry.get("env") or {}).items()}
        specs.append(
            StdioServerSpec(
                name=name,
                command=_expand(command),
                args=[_expand(str(a)) for a in entry.get("args") or []],
                # Inherit the parent environment; a bare env dict would strip PATH
                # and the child would fail to find its interpreter.
                env={**os.environ, **env} if env else None,
                cwd=entry.get("cwd"),
            )
        )
    return specs


def default_specs(
    *,
    db_path: str | Path,
    fs_root: str | Path,
    python: str | None = None,
    allow_github_writes: bool = False,
) -> list[StdioServerSpec]:
    """The three servers in this repo, launched with the current interpreter."""
    exe = python or sys.executable
    github_args = ["-m", "mcpsuite.servers.github_server"]
    if allow_github_writes:
        github_args.append("--allow-writes")

    return [
        StdioServerSpec(
            name="sqlite",
            command=exe,
            args=["-m", "mcpsuite.servers.sqlite_server", "--db", str(db_path)],
        ),
        StdioServerSpec(name="github", command=exe, args=github_args),
        StdioServerSpec(
            name="filesystem",
            command=exe,
            args=["-m", "mcpsuite.servers.fs_server", "--root", str(fs_root)],
        ),
    ]


def write_example_config(
    path: str | Path, *, db_path: str | Path, fs_root: str | Path
) -> Path:
    """Write a config file describing the three servers in this repo."""
    target = Path(path)
    payload = {
        "mcpServers": {
            spec.name: {"command": spec.command, "args": spec.args}
            for spec in default_specs(db_path=db_path, fs_root=fs_root)
        }
    }
    payload["mcpServers"]["github"]["env"] = {"GITHUB_TOKEN": "${GITHUB_TOKEN}"}
    target.write_text(json.dumps(payload, indent=2) + "\n")
    return target
