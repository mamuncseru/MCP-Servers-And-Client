"""Phase 5: the agent loop over discovered tools, driven by a scripted model."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from mcpsuite.client.agent import MCPAgent, build_system_prompt
from mcpsuite.client.cli import build_parser, main as cli_main
from mcpsuite.client.hub import ServerHub
from mcpsuite.client.models import PRICING, ScriptedClient, ScriptedStep, Usage


# ---------------------------------------------------------------- system prompt


async def test_system_prompt_is_generated_from_discovery(specs):
    async with ServerHub(specs) as hub:
        prompt = build_system_prompt(hub)

    # Servers, their tools, their instructions and their resources all come from
    # the handshake/discovery, not from anything hard-coded here.
    assert "sqlite" in prompt and "query" in prompt
    assert "github" in prompt and "list_issues" in prompt
    assert "filesystem" in prompt and "read_file" in prompt
    assert "schema://tables" in prompt
    assert "schema://table/{table}" in prompt
    assert "Read-only SQLite access" in prompt  # server instructions


async def test_prompt_shrinks_when_a_server_is_absent(specs):
    async with ServerHub(specs[:1]) as hub:
        prompt = build_system_prompt(hub)
    assert "github" not in prompt
    assert "sqlite" in prompt


# ------------------------------------------------------------------- the loop


async def test_agent_runs_tools_and_answers(specs):
    model = ScriptedClient(
        [
            ScriptedStep(
                text="Checking the schema first.",
                tool_calls=[("sqlite__list_tables", {})],
            ),
            ScriptedStep(
                text="Now the query.",
                tool_calls=[
                    (
                        "sqlite__query",
                        {"sql": "SELECT COUNT(*) AS n FROM customers"},
                    )
                ],
            ),
            ScriptedStep(text="There are 5 customers."),
        ]
    )

    async with ServerHub(specs) as hub:
        run = await MCPAgent(hub, model).run("How many customers are there?")

    assert run.answer == "There are 5 customers."
    assert [call.name for call in run.invocations] == [
        "sqlite__list_tables",
        "sqlite__query",
    ]
    assert all(call.ok for call in run.invocations)
    assert run.turns == 3
    assert run.hit_iteration_cap is False


async def test_the_model_is_offered_every_discovered_tool(specs):
    model = ScriptedClient([ScriptedStep(text="hi")])
    async with ServerHub(specs) as hub:
        await MCPAgent(hub, model).run("hello")
        expected = {tool.qualified_name for tool in hub.tools}

    assert set(model.seen_tools) == expected
    assert len(expected) == 16  # 4 sqlite + 7 github + 5 filesystem


async def test_parallel_tool_calls_return_in_one_user_message(specs):
    model = ScriptedClient(
        [
            ScriptedStep(
                tool_calls=[
                    ("sqlite__list_tables", {}),
                    ("filesystem__list_directory", {"path": "."}),
                    ("github__list_issues", {"repo": "octocat/hello-world"}),
                ]
            ),
            ScriptedStep(text="all three done"),
        ]
    )

    async with ServerHub(specs) as hub:
        run = await MCPAgent(hub, model).run("survey everything")

    assert len(run.invocations) == 3
    # Second model call sees: user question, assistant tool_use turn, and exactly
    # one user message carrying all three tool_results.
    second_call_messages = model.seen_messages[1]
    assert len(second_call_messages) == 3
    results = second_call_messages[2]["content"]
    assert results[0]["type"] == "tool_result"
    assert len(results) == 3


async def test_tool_errors_are_flagged_and_recoverable(specs):
    model = ScriptedClient(
        [
            ScriptedStep(tool_calls=[("sqlite__query", {"sql": "DELETE FROM customers"})]),
            ScriptedStep(
                tool_calls=[("sqlite__query", {"sql": "SELECT COUNT(*) AS n FROM customers"})]
            ),
            ScriptedStep(text="Recovered: 5 customers, and nothing was deleted."),
        ]
    )

    async with ServerHub(specs) as hub:
        run = await MCPAgent(hub, model).run("delete the customers")

    assert run.invocations[0].ok is False
    assert run.invocations[1].ok is True

    # The failure went back to the model marked as an error, not as plain data.
    failed_result = model.seen_messages[1][2]["content"][0]
    assert failed_result["is_error"] is True
    assert "read-only" in failed_result["content"].lower()
    assert "Recovered" in run.answer


async def test_unknown_tool_name_is_fed_back_not_raised(specs):
    model = ScriptedClient(
        [
            ScriptedStep(tool_calls=[("sqlite__truncate_everything", {})]),
            ScriptedStep(text="No such tool; used what exists instead."),
        ]
    )
    async with ServerHub(specs) as hub:
        run = await MCPAgent(hub, model).run("wipe it")

    assert run.invocations[0].ok is False
    assert "unknown tool" in run.invocations[0].text


async def test_iteration_cap_stops_a_runaway_loop(specs):
    # A model that never stops asking for tools.
    model = ScriptedClient([ScriptedStep(tool_calls=[("sqlite__list_tables", {})])] * 50)

    async with ServerHub(specs) as hub:
        run = await MCPAgent(hub, model, max_iterations=4).run("loop forever")

    assert run.hit_iteration_cap is True
    assert run.turns == 4
    assert len(run.invocations) == 4
    assert "Stopped after 4" in run.answer


async def test_large_tool_results_are_truncated_before_going_back(specs, sandbox_root):
    (sandbox_root / "huge.txt").write_text("x" * 60_000)
    model = ScriptedClient(
        [
            ScriptedStep(tool_calls=[("filesystem__read_file", {"path": "huge.txt", "max_bytes": 60000})]),
            ScriptedStep(text="read it"),
        ]
    )
    async with ServerHub(specs) as hub:
        await MCPAgent(hub, model).run("read the huge file")

    sent_back = model.seen_messages[1][2]["content"][0]["content"]
    assert "truncated at 20000 characters" in sent_back
    assert len(sent_back) < 21_000


# ------------------------------------------------------- client-side resources


async def test_context_resources_are_pinned_into_the_prompt(specs):
    model = ScriptedClient([ScriptedStep(text="ok")])
    async with ServerHub(specs) as hub:
        await MCPAgent(hub, model, context_resources=["schema://tables"]).run("hi")

    assert '<resource uri="schema://tables">' in model.seen_system
    assert "customers" in model.seen_system


async def test_unavailable_context_resource_is_noted_not_fatal(specs):
    model = ScriptedClient([ScriptedStep(text="ok")])
    async with ServerHub(specs) as hub:
        run = await MCPAgent(hub, model, context_resources=["bogus://nope"]).run("hi")

    assert run.answer == "ok"
    assert "unavailable" in model.seen_system


# ------------------------------------------------------------ usage and cost


def test_usage_accumulates_and_prices_per_model():
    total = Usage()
    total += Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    total += Usage(cache_read_tokens=1_000_000)

    rate_in, rate_out = PRICING["claude-opus-5"]
    expected = rate_in + rate_out + rate_in * 0.1
    assert total.cost_usd("claude-opus-5") == pytest.approx(expected)


def test_unknown_model_costs_zero_rather_than_crashing():
    assert Usage(input_tokens=1000).cost_usd("some-future-model") == 0.0


async def test_run_records_usage_and_transcript(specs):
    model = ScriptedClient(
        [
            ScriptedStep(tool_calls=[("sqlite__list_tables", {})]),
            ScriptedStep(text="done"),
        ]
    )
    async with ServerHub(specs) as hub:
        run = await MCPAgent(hub, model).run("what tables exist?")

    assert run.usage.input_tokens > 0
    assert run.usage.output_tokens > 0
    transcript = run.transcript()
    assert "Q: what tables exist?" in transcript
    assert "sqlite__list_tables" in transcript
    assert "A: done" in transcript


# --------------------------------------------------------------------- CLI


def test_cli_parser_defaults():
    args = build_parser().parse_args(["tools"])
    assert args.command == "tools"
    assert args.is_async is True


def test_cli_init_config_writes_a_usable_file(tmp_path, capsys):
    target = tmp_path / "servers.json"
    code = cli_main(["--db", "x.db", "init-config", "--output", str(target)])
    assert code == 0
    payload = json.loads(target.read_text())
    assert set(payload["mcpServers"]) == {"sqlite", "github", "filesystem"}
    assert payload["mcpServers"]["github"]["env"]["GITHUB_TOKEN"] == "${GITHUB_TOKEN}"


@pytest.mark.slow
def test_cli_tools_command_against_real_servers(demo_db, sandbox_root):
    """The CLI path, end to end: spawns the three servers and lists what they offer."""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mcpsuite",
            "--db",
            str(demo_db),
            "--fs-root",
            str(sandbox_root),
            "tools",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "sqlite__query" in result.stdout
    assert "github__list_issues" in result.stdout
    assert "filesystem__read_file" in result.stdout
    assert "16 tools from 3 servers" in result.stdout
