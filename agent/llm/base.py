"""Provider-neutral interface for the conversation model.

Each provider keeps the conversation in its own native message format, because some
providers need their own blocks passed back unchanged (Claude's thinking blocks, Gemini's
thought signatures). The rest of the code only sees `ChatSession` and `LLMReply`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    raw_arguments: str | None = None      # set when the model sent invalid JSON


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0          # included in input_tokens
    reasoning_tokens: int = 0             # included in output_tokens; 0 when the API does not say

    def __iadd__(self, other: "Usage") -> "Usage":
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cached_input_tokens += other.cached_input_tokens
        self.reasoning_tokens += other.reasoning_tokens
        return self

    def to_dict(self) -> dict:
        return {"input": self.input_tokens, "cached": self.cached_input_tokens,
                "output": self.output_tokens, "reasoning": self.reasoning_tokens}


@dataclass
class LLMReply:
    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    latency_s: float
    stop_reason: str | None = None


@dataclass
class ModelSpec:
    """One entry in the model registry (agent/llm/registry.py)."""
    key: str                     # our short name, e.g. "claude-sonnet"
    provider: str                # anthropic | openai | gemini | sarvam
    model: str                   # the provider's model id
    price_in_per_m: float        # price per 1M input tokens
    price_out_per_m: float       # per 1M output tokens (incl. reasoning)
    currency: str = "USD"
    price_cached_in_per_m: float | None = None
    options: dict = field(default_factory=dict)   # provider-specific request options
    notes: str = ""

    def cost(self, u: Usage) -> float:
        cached_price = self.price_cached_in_per_m if self.price_cached_in_per_m is not None else self.price_in_per_m
        uncached = max(0, u.input_tokens - u.cached_input_tokens)
        return (uncached * self.price_in_per_m + u.cached_input_tokens * cached_price
                + u.output_tokens * self.price_out_per_m) / 1_000_000


class ChatSession(Protocol):
    spec: ModelSpec

    def add_user(self, text: str) -> None: ...
    def add_assistant(self, text: str) -> None: ...
    def generate(self) -> LLMReply: ...
    def add_tool_results(self, results: list[tuple[ToolCall, str]]) -> None: ...


class LLMError(RuntimeError):
    pass


class Timer:
    def __enter__(self):
        self.start = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.elapsed = time.perf_counter() - self.start
