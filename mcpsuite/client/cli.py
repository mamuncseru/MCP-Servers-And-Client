"""Command line entry point: `python -m mcpsuite <command>`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .agent import MCPAgent, build_system_prompt
from .config import default_specs, load_specs, write_example_config
from .hub import ServerHub
from .models import DEFAULT_MODEL, AnthropicClient


def _specs_from_args(args) -> list:
    if args.config:
        return load_specs(args.config)
    return default_specs(
        db_path=args.db,
        fs_root=args.fs_root,
        allow_github_writes=args.allow_github_writes,
    )


async def _cmd_handshake(args) -> int:
    async with ServerHub(_specs_from_args(args)) as hub:
        print(hub.handshake_report())
        if args.verbose:
            for name, handshake in hub.handshakes.items():
                print(f"\n--- {name} capabilities ---")
                print(json.dumps(handshake.capabilities, indent=2))
                if handshake.instructions:
                    print(f"instructions: {handshake.instructions}")
    return 0


async def _cmd_tools(args) -> int:
    async with ServerHub(_specs_from_args(args)) as hub:
        if args.json:
            print(json.dumps(hub.anthropic_tools(), indent=2))
        else:
            for tool in hub.tools:
                first_line = (tool.description or "").strip().splitlines()
                summary = first_line[0] if first_line else ""
                print(f"{tool.qualified_name:<34} {summary}")
            print(f"\n{len(hub.tools)} tools from {len(hub.sessions)} servers")
        for name, why in hub.failures.items():
            print(f"! {name} unavailable: {why}", file=sys.stderr)
    return 0


async def _cmd_resources(args) -> int:
    async with ServerHub(_specs_from_args(args)) as hub:
        for resource in hub.resources:
            kind = "template" if resource.is_template else "resource"
            print(f"{resource.uri:<34} [{resource.server}/{kind}] {resource.description}")
        if args.read:
            outcome = await hub.read_resource(args.read)
            print(f"\n--- {args.read} ---")
            print(outcome.text)
            return 0 if outcome.ok else 1
    return 0


async def _cmd_prompt(args) -> int:
    async with ServerHub(_specs_from_args(args)) as hub:
        print(build_system_prompt(hub))
    return 0


async def _cmd_ask(args) -> int:
    async with ServerHub(_specs_from_args(args)) as hub:
        if not hub.sessions:
            print("no servers connected", file=sys.stderr)
            return 1
        agent = MCPAgent(
            hub,
            AnthropicClient(model=args.model, effort=args.effort),
            max_iterations=args.max_iterations,
            context_resources=args.context_resource or None,
        )
        run = await agent.run(args.question)

    print(run.transcript() if args.verbose else run.answer)
    print(
        f"\n[{run.turns} model turns, {len(run.invocations)} tool calls, "
        f"{run.usage.input_tokens + run.usage.output_tokens} tokens, "
        f"${run.cost_usd:.4f}]",
        file=sys.stderr,
    )
    return 1 if run.hit_iteration_cap else 0


def _cmd_init_config(args) -> int:
    path = write_example_config(args.output, db_path=args.db, fs_root=args.fs_root)
    print(f"wrote {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcpsuite", description="MCP client over the sqlite/github/filesystem servers"
    )
    parser.add_argument("--config", help="mcpServers JSON file (default: built-in trio)")
    parser.add_argument("--db", default="demo.db", help="SQLite database for the sqlite server")
    parser.add_argument("--fs-root", default=".", help="sandbox root for the filesystem server")
    parser.add_argument("--allow-github-writes", action="store_true")

    sub = parser.add_subparsers(dest="command", required=True)

    handshake = sub.add_parser("handshake", help="connect and report the MCP handshake")
    handshake.add_argument("-v", "--verbose", action="store_true")
    handshake.set_defaults(func=_cmd_handshake, is_async=True)

    tools = sub.add_parser("tools", help="list tools discovered at runtime")
    tools.add_argument("--json", action="store_true", help="emit Messages API tool schemas")
    tools.set_defaults(func=_cmd_tools, is_async=True)

    resources = sub.add_parser("resources", help="list resources and templates")
    resources.add_argument("--read", metavar="URI", help="also read this resource")
    resources.set_defaults(func=_cmd_resources, is_async=True)

    prompt = sub.add_parser("prompt", help="print the discovery-generated system prompt")
    prompt.set_defaults(func=_cmd_prompt, is_async=True)

    ask = sub.add_parser("ask", help="run the agent against a question (needs an API key)")
    ask.add_argument("question")
    ask.add_argument("--model", default=DEFAULT_MODEL)
    ask.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    ask.add_argument("--max-iterations", type=int, default=12)
    ask.add_argument(
        "--context-resource",
        action="append",
        metavar="URI",
        help="pin a resource into the system prompt (repeatable)",
    )
    ask.add_argument("-v", "--verbose", action="store_true", help="print the tool transcript")
    ask.set_defaults(func=_cmd_ask, is_async=True)

    init = sub.add_parser("init-config", help="write an example servers.json")
    init.add_argument("--output", default="servers.json", type=Path)
    init.set_defaults(func=_cmd_init_config, is_async=False)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.is_async:
        return asyncio.run(args.func(args))
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
