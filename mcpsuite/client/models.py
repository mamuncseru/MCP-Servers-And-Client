"""Model clients for the agent loop: the real Anthropic API, or a scripted stand-in.

The agent talks to a small `ModelClient` interface rather than to the SDK directly,
so the whole loop — tool dispatch, error feedback, iteration cap — can be exercised
offline with no API key. `ScriptedClient` is not a mock of the transport; it returns
the same `ModelTurn` shape the live client does, so the loop under test is the loop
that ships.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any, Protocol

DEFAULT_MODEL = "claude-opus-5"
DEFAULT_MAX_TOKENS = 16000

# USD per million tokens, (input, output).
PRICING: dict[str, tuple[float, float]] = {
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-sonnet-5": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
}


@dataclass
class ToolCall:
    """A tool the model asked for, in hub-qualified form (`server__tool`)."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __iadd__(self, other: "Usage") -> "Usage":
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens
        return self

    def cost_usd(self, model: str) -> float:
        rate_in, rate_out = PRICING.get(model, (0.0, 0.0))
        return (
            self.input_tokens * rate_in
            + self.cache_read_tokens * rate_in * 0.1
            + self.cache_write_tokens * rate_in * 1.25
            + self.output_tokens * rate_out
        ) / 1_000_000


@dataclass
class ModelTurn:
    """One assistant turn, normalized across clients."""

    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop_reason: str = "end_turn"
    # Echoed back verbatim as the assistant message — for the live client this
    # carries thinking blocks, which must be replayed unchanged on the same model.
    assistant_content: Any = None
    usage: Usage = field(default_factory=Usage)


class ModelClient(Protocol):
    model: str

    async def complete(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelTurn: ...


# ------------------------------------------------------------------- live


class AnthropicClient:
    """The real thing: Claude with adaptive thinking over the discovered tools."""

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        effort: str = "high",
        api_key: str | None = None,
    ) -> None:
        try:
            from anthropic import AsyncAnthropic
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise RuntimeError("pip install anthropic to use AnthropicClient") from exc

        # No key check here: the SDK also resolves ANTHROPIC_AUTH_TOKEN and
        # `ant auth login` profiles, so an unset ANTHROPIC_API_KEY is not an error.
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self._client = AsyncAnthropic(api_key=api_key) if api_key else AsyncAnthropic()

    async def complete(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelTurn:
        # Streamed so a long tool-heavy turn cannot trip the HTTP timeout; the
        # final message is what the loop actually consumes.
        async with self._client.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=messages,
            tools=tools,
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
        ) as stream:
            response = await stream.get_final_message()

        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                calls.append(
                    ToolCall(id=block.id, name=block.name, arguments=dict(block.input))
                )

        usage = response.usage
        return ModelTurn(
            text="\n".join(text_parts).strip(),
            tool_calls=calls,
            stop_reason=response.stop_reason or "end_turn",
            assistant_content=response.content,
            usage=Usage(
                input_tokens=usage.input_tokens or 0,
                output_tokens=usage.output_tokens or 0,
                cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
                cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            ),
        )


# --------------------------------------------------------------- scripted


@dataclass
class ScriptedStep:
    """One canned assistant turn: some text, and/or tools to call."""

    text: str = ""
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


class ScriptedClient:
    """Replays a fixed plan, so the agent loop runs with no API key.

    Records the system prompt and tool list it was handed, which is how tests
    assert that the *discovered* tools actually reached the model.
    """

    def __init__(
        self, steps: list[ScriptedStep], *, final_text: str = "Done.", model: str = "scripted"
    ) -> None:
        self.steps = list(steps)
        self.final_text = final_text
        self.model = model
        self.calls = 0
        self.seen_tools: list[str] = []
        self.seen_system: str = ""
        self.seen_messages: list[list[dict[str, Any]]] = []

    async def complete(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelTurn:
        self.calls += 1
        self.seen_system = system
        self.seen_tools = [tool["name"] for tool in tools]
        # Snapshot: the agent mutates one `messages` list in place, so storing the
        # reference would make every recorded turn look like the final state.
        self.seen_messages.append(copy.deepcopy(messages))

        step = self.steps.pop(0) if self.steps else ScriptedStep(text=self.final_text)

        content: list[dict[str, Any]] = []
        if step.text:
            content.append({"type": "text", "text": step.text})

        calls: list[ToolCall] = []
        for index, (name, arguments) in enumerate(step.tool_calls):
            call_id = f"toolu_{self.calls}_{index}"
            calls.append(ToolCall(id=call_id, name=name, arguments=arguments))
            content.append(
                {
                    "type": "tool_use",
                    "id": call_id,
                    "name": name,
                    "input": arguments,
                }
            )

        return ModelTurn(
            text=step.text,
            tool_calls=calls,
            stop_reason="tool_use" if calls else "end_turn",
            assistant_content=content,
            # Rough but non-zero, so cost plumbing is exercised offline too.
            usage=Usage(
                input_tokens=len(json.dumps(messages)) // 4,
                output_tokens=len(json.dumps(content)) // 4,
            ),
        )
