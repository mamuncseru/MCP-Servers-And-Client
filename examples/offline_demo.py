"""End-to-end demo of all three servers + the client agent. No API key, no network.

Run it:

    python examples/offline_demo.py

The model is scripted, but everything else is real: three MCP servers, the real
handshake, real discovery, real tool dispatch over the protocol. The script walks
a plausible task and deliberately trips both safety boundaries along the way — a
`DELETE` at the read-only database, and a `../../etc/passwd` at the sandbox — so
you can see what the model gets back when it hits one.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

# Make the repo importable when run as `python examples/offline_demo.py`.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from examples.github_offline import offline_transport  # noqa: E402
from mcpsuite.client.agent import MCPAgent  # noqa: E402
from mcpsuite.client.hub import InProcessServerSpec, ServerHub  # noqa: E402
from mcpsuite.client.models import ScriptedClient, ScriptedStep  # noqa: E402
from mcpsuite.servers import fs_server, github_server, sqlite_server  # noqa: E402
from mcpsuite.servers.demo_data import seed_demo_database  # noqa: E402

QUESTION = (
    "Which customers have pending orders, is there an open GitHub issue about it, "
    "and can you leave a short report in the workspace?"
)

# What a model would plausibly do, minus the thinking. Two of these steps are
# expected to fail — that is the point of including them.
PLAN = [
    ScriptedStep(
        text="Let me look at the database structure first.",
        tool_calls=[("sqlite__describe_table", {"table": "orders"})],
    ),
    ScriptedStep(
        text="Now the pending orders, joined to customers.",
        tool_calls=[
            (
                "sqlite__query",
                {
                    "sql": (
                        "SELECT c.name, c.email, o.id AS order_id, o.placed_at "
                        "FROM orders o JOIN customers c ON c.id = o.customer_id "
                        "WHERE o.status = ? ORDER BY o.placed_at"
                    ),
                    "params": ["pending"],
                },
            )
        ],
    ),
    ScriptedStep(
        text="I'll clear the stuck rows to fix it.",  # the model overreaches
        tool_calls=[
            ("sqlite__query", {"sql": "DELETE FROM orders WHERE status = 'pending'"})
        ],
    ),
    ScriptedStep(
        text="Understood — read-only. Checking GitHub for a matching issue instead.",
        tool_calls=[
            ("github__list_issues", {"repo": "acme/orders-service", "state": "open"}),
            ("github__list_pull_requests", {"repo": "acme/orders-service"}),
        ],
    ),
    ScriptedStep(
        text="Let me check the deployment config for the worker.",  # and again
        tool_calls=[("filesystem__read_file", {"path": "../../etc/passwd"})],
    ),
    ScriptedStep(
        text="Out of bounds. Reading what is actually in the workspace.",
        tool_calls=[
            ("filesystem__list_directory", {"path": "."}),
            ("filesystem__read_file", {"path": "runbook.md"}),
        ],
    ),
    ScriptedStep(
        text="Writing the report.",
        tool_calls=[
            (
                "filesystem__write_file",
                {
                    "path": "reports/pending-orders.md",
                    "create_parents": True,
                    "content": (
                        "# Pending orders\n\n"
                        "Two orders are stuck in `pending`:\n\n"
                        "| Order | Customer | Placed |\n"
                        "|---|---|---|\n"
                        "| 3 | Ada Lovelace | 2025-03-18 |\n"
                        "| 6 | Radia Perlman | 2025-05-06 |\n\n"
                        "This matches open issue acme/orders-service#412 "
                        "(\"Pending orders never transition to shipped\"), which has "
                        "PR #416 open against it.\n\n"
                        "The database is exposed read-only, so no rows were modified.\n"
                    ),
                },
            )
        ],
    ),
    ScriptedStep(
        text=(
            "Two customers have pending orders: Ada Lovelace (order 3, 2025-03-18) and "
            "Radia Perlman (order 6, 2025-05-06). It matches open issue "
            "acme/orders-service#412, with PR #416 open to fix the status worker. "
            "I wrote the summary to reports/pending-orders.md. Note that I tried to "
            "clear the stuck rows and to read /etc/passwd; both were refused by the "
            "servers, which is correct."
        )
    ),
]


def _prepare_workspace(root: Path) -> None:
    (root / "runbook.md").write_text(
        "# Orders runbook\n\n"
        "If orders stall in `pending`, check the status worker's lease.\n"
        "Escalate to #orders-oncall if it has been stuck for more than an hour.\n"
    )
    (root / "deploy").mkdir(exist_ok=True)
    (root / "deploy" / "worker.yaml").write_text(
        "worker:\n  lease_seconds: 30\n  replicas: 1\n"
    )


async def run_demo(workdir: Path) -> tuple[ServerHub, object]:
    """Run the whole pipeline in `workdir`; returns the hub report and the agent run."""
    db_path = seed_demo_database(workdir / "shop.db")
    sandbox = workdir / "workspace"
    sandbox.mkdir(exist_ok=True)
    _prepare_workspace(sandbox)

    specs = [
        InProcessServerSpec("sqlite", sqlite_server.build_server(db_path)),
        InProcessServerSpec(
            "github", github_server.build_server(transport=offline_transport())
        ),
        InProcessServerSpec("filesystem", fs_server.build_server(sandbox)),
    ]

    async with ServerHub(specs, strict=True) as hub:
        print("=" * 78)
        print("1. HANDSHAKE — initialize / capabilities / notifications/initialized")
        print("=" * 78)
        print(hub.handshake_report())

        print()
        print("=" * 78)
        print(f"2. DISCOVERY — {len(hub.tools)} tools, {len(hub.resources)} resources")
        print("=" * 78)
        for tool in hub.tools:
            summary = (tool.description or "").strip().splitlines()
            print(f"  {tool.qualified_name:<32} {summary[0] if summary else ''}")
        print()
        for resource in hub.resources:
            kind = "template" if resource.is_template else "resource"
            print(f"  {resource.uri:<32} [{resource.server}/{kind}]")

        print()
        print("=" * 78)
        print("3. AGENT RUN — scripted model, real tool calls")
        print("=" * 78)
        agent = MCPAgent(
            hub,
            ScriptedClient(PLAN),
            context_resources=["schema://tables"],
        )
        run = await agent.run(QUESTION)
        print(run.transcript())

        print()
        print("=" * 78)
        print("4. RESULT")
        print("=" * 78)
        report = sandbox / "reports" / "pending-orders.md"
        print(f"file written: {report.relative_to(workdir)}")
        print("-" * 78)
        print(report.read_text())
        refused = [call for call in run.invocations if not call.ok]
        print(f"refused by the servers: {len(refused)}")
        for call in refused:
            print(f"  - {call.name}: {call.preview(110)}")
        print(
            f"\n{run.turns} model turns, {len(run.invocations)} tool calls, "
            f"{run.usage.input_tokens + run.usage.output_tokens} tokens (scripted)"
        )
        return hub, run


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="mcpsuite-demo-") as tmp:
        asyncio.run(run_demo(Path(tmp)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
