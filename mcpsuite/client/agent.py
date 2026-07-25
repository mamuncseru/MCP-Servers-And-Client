"""The agent loop: model ↔ discovered MCP tools, until the model stops asking.

The system prompt is *generated from discovery* — the servers, their instructions,
and their resources are described to the model at run time. Nothing here names a
specific tool, so a new server shows up in the prompt and the tool list without a
code change.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .hub import ServerHub
from .models import ModelClient, ModelTurn, Usage

DEFAULT_MAX_ITERATIONS = 12
TOOL_RESULT_CHAR_LIMIT = 20_000


@dataclass
class ToolInvocation:
    """One executed tool call, kept for the transcript."""

    name: str
    arguments: dict[str, Any]
    ok: bool
    text: str
    elapsed_ms: float

    def preview(self, width: int = 160) -> str:
        flat = " ".join(self.text.split())
        return flat if len(flat) <= width else flat[: width - 1] + "…"


@dataclass
class AgentRun:
    """Everything one question produced."""

    question: str
    answer: str
    invocations: list[ToolInvocation] = field(default_factory=list)
    turns: int = 0
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    stop_reason: str = "end_turn"
    hit_iteration_cap: bool = False

    @property
    def cost_usd(self) -> float:
        return self.usage.cost_usd(self.model)

    def transcript(self) -> str:
        lines = [f"Q: {self.question}", ""]
        for step, call in enumerate(self.invocations, start=1):
            status = "ok" if call.ok else "ERROR"
            lines.append(
                f"{step:>2}. {call.name} {call.arguments} "
                f"-> [{status} {call.elapsed_ms:.0f}ms] {call.preview()}"
            )
        lines += ["", f"A: {self.answer}"]
        return "\n".join(lines)


def build_system_prompt(hub: ServerHub, extra: str | None = None) -> str:
    """Describe the connected servers using only what discovery returned."""
    lines = [
        "You are an agent with tools from several MCP (Model Context Protocol) "
        "servers. Tool names are namespaced `server__tool`.",
        "",
        "Connected servers:",
    ]
    for name, handshake in hub.handshakes.items():
        tool_names = sorted(t.name for t in hub.tools if t.server == name)
        lines.append(
            f"- {name} ({handshake.server_name} v{handshake.server_version}): "
            f"{', '.join(tool_names) or 'no tools'}"
        )
        if handshake.instructions:
            lines.append(f"  {handshake.instructions.strip()}")

    readable = [r for r in hub.resources if not r.is_template]
    templates = [r for r in hub.resources if r.is_template]
    if readable or templates:
        lines += ["", "Resources you can ask the user's client to read:"]
        for resource in readable:
            lines.append(f"- {resource.uri} ({resource.server}) — {resource.description}")
        for resource in templates:
            lines.append(
                f"- {resource.uri} ({resource.server}, template) — {resource.description}"
            )

    lines += [
        "",
        "Working rules:",
        "- Inspect schema/structure before querying blind; a wrong guess costs a turn.",
        "- A tool result marked as an error is a real failure: read the message, fix "
        "the arguments, and retry rather than repeating the same call.",
        "- Some servers are deliberately restricted (read-only databases, sandboxed "
        "filesystems). Treat a refusal as a boundary, not an obstacle to route around.",
        "- Answer from tool results only. If the tools cannot answer, say so plainly.",
    ]
    if extra:
        lines += ["", extra.strip()]
    return "\n".join(lines)


class MCPAgent:
    """Runs questions against whatever tools the hub discovered."""

    def __init__(
        self,
        hub: ServerHub,
        model: ModelClient,
        *,
        max_iterations: int = DEFAULT_MAX_ITERATIONS,
        system_extra: str | None = None,
        context_resources: list[str] | None = None,
    ) -> None:
        self.hub = hub
        self.model = model
        self.max_iterations = max_iterations
        self.system_extra = system_extra
        # MCP resources are application-controlled: the *client* decides what to
        # put in context, unlike tools which the model chooses. These URIs are
        # read once at run start and pinned into the system prompt.
        self.context_resources = context_resources or []

    async def _preloaded_context(self) -> str:
        if not self.context_resources:
            return ""
        chunks = ["Resource contents pinned by the client for this run:"]
        for uri in self.context_resources:
            outcome = await self.hub.read_resource(uri)
            body = outcome.text if outcome.ok else f"(unavailable: {outcome.text})"
            chunks.append(f"\n<resource uri=\"{uri}\">\n{body}\n</resource>")
        return "\n".join(chunks)

    async def run(self, question: str) -> AgentRun:
        tools = self.hub.anthropic_tools()
        preloaded = await self._preloaded_context()
        extra = "\n\n".join(part for part in (self.system_extra, preloaded) if part)
        system = build_system_prompt(self.hub, extra or None)

        messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
        run = AgentRun(
            question=question, answer="", model=getattr(self.model, "model", "unknown")
        )

        for _ in range(self.max_iterations):
            turn: ModelTurn = await self.model.complete(
                system=system, messages=messages, tools=tools
            )
            run.turns += 1
            run.usage += turn.usage
            run.stop_reason = turn.stop_reason
            messages.append({"role": "assistant", "content": turn.assistant_content})

            if not turn.tool_calls:
                run.answer = turn.text
                return run

            results: list[dict[str, Any]] = []
            for call in turn.tool_calls:
                started = time.monotonic()
                outcome = await self.hub.call_tool(call.name, call.arguments)
                elapsed = (time.monotonic() - started) * 1000
                run.invocations.append(
                    ToolInvocation(
                        name=call.name,
                        arguments=call.arguments,
                        ok=outcome.ok,
                        text=outcome.text,
                        elapsed_ms=elapsed,
                    )
                )
                body = outcome.text
                if len(body) > TOOL_RESULT_CHAR_LIMIT:
                    body = (
                        body[:TOOL_RESULT_CHAR_LIMIT]
                        + f"\n…truncated at {TOOL_RESULT_CHAR_LIMIT} characters"
                    )
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": body,
                        # Errors go back marked as errors so the model can course
                        # correct instead of treating the message as data.
                        "is_error": not outcome.ok,
                    }
                )

            # All results for one assistant turn go back in a single user message.
            messages.append({"role": "user", "content": results})

        run.hit_iteration_cap = True
        run.answer = (
            f"Stopped after {self.max_iterations} tool-use rounds without a final "
            "answer. Partial results are in the transcript."
        )
        return run
