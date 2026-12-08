"""The models we compare, with prices and request options.

Prices were read from the official pricing pages on 2026-12-08 (standard tier, per 1M tokens):
* Anthropic: Claude API skill model table (cached 2026-11-03)
* OpenAI:    https://developers.openai.com/api/docs/pricing
* Gemini:    https://aistudio.google.com/docs/pricing  (Flash price doubles on 2027-01-01)
* Sarvam:    https://www.sarvam.ai/api-pricing  ("introductory pricing", INR)

[ASSUMPTION] marks values not stated on those pages. Edit this file to add or swap models;
nothing else needs to change.
"""

from __future__ import annotations

import os

from agent.llm.base import ChatSession, LLMError, ModelSpec

# Low reasoning effort everywhere: this is a live phone call, so latency matters more
# than deep reasoning, and the hard rules are enforced by the tools anyway.
MODELS: dict[str, ModelSpec] = {s.key: s for s in [
    ModelSpec("sarvam-105b", "sarvam", "sarvam-105b", 10.0, 25.0, "INR", 0.25,
              {"reasoning_effort": "low", "token_param": "max_tokens"}),
    ModelSpec("sarvam-105b-conv", "sarvam", "sarvam-105b-conversations", 10.0, 25.0, "INR", 0.25,
              {"token_param": "max_tokens"},
              notes="[ASSUMPTION] priced like sarvam-105b; the pricing page does not list it. "
                    "Runs with reasoning off."),
    ModelSpec("gemini-flash", "gemini", "gemini-3.8-flash", 0.75, 3.75, "USD", None,
              {"reasoning_effort": "low", "token_param": "max_tokens"},
              notes="Price doubles to $1.50/$7.50 from 2027-01-01."),
    ModelSpec("gemini-flash-lite", "gemini", "gemini-3.5-flash-lite", 0.30, 2.50, "USD", None,
              {"reasoning_effort": "low", "token_param": "max_tokens"}),
    ModelSpec("gpt-sol", "openai", "gpt-6.1-sol", 2.00, 10.00, "USD", 0.10,
              {"reasoning_effort": "low"},
              notes="[ASSUMPTION] reasoning_effort 'low' is accepted by this model."),
    ModelSpec("gpt-luna", "openai", "gpt-6-luna", 0.10, 0.50, "USD", 0.01,
              {"reasoning_effort": "low"},
              notes="[ASSUMPTION] reasoning_effort 'low' is accepted by this model."),
    ModelSpec("claude-sonnet", "anthropic", "claude-sonnet-5-5", 2.00, 10.00, "USD", 0.10,
              {"effort": "low"}),
    ModelSpec("claude-haiku", "anthropic", "claude-haiku-5-5", 0.10, 0.50, "USD", 0.01,
              {"effort": "low"},
              notes="[ASSUMPTION] cache-read price is 10% of input, as for other Claude models."),
    ModelSpec("claude-opus", "anthropic", "claude-opus-5-5", 4.00, 20.00, "USD", 0.20,
              {"effort": "low"}, notes="Not in the default comparison (cost); run with --models."),
]}

# [DECIDED 2026-12-08] Sarvam is the vendor for speech-to-text, the conversation model and
# text-to-speech. The default run only compares Sarvam's two chat models. The other models stay
# available as fallbacks: pass them with --models if Sarvam misses the bar.
DEFAULT_COMPARISON = ["sarvam-105b", "sarvam-105b-conv"]
OTHER_VENDORS = ["gemini-flash", "gemini-flash-lite", "gpt-sol", "gpt-luna", "claude-sonnet", "claude-haiku"]

KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
           "gemini": "GOOGLE_API_KEY", "sarvam": "SARVAM_API_KEY"}


def usd_inr() -> float:
    """[ASSUMPTION] exchange rate for comparing INR and USD prices; override with USD_INR."""
    return float(os.environ.get("USD_INR", "88"))


def cost_inr(spec: ModelSpec, usage) -> float:
    c = spec.cost(usage)
    return c if spec.currency == "INR" else c * usd_inr()


def has_key(spec: ModelSpec) -> bool:
    return bool(os.environ.get(KEY_ENV[spec.provider]))


def open_session(spec: ModelSpec | str, system: str, tools: list[dict]) -> ChatSession:
    spec = MODELS[spec] if isinstance(spec, str) else spec
    if spec.provider == "anthropic":
        from agent.llm.anthropic_provider import AnthropicSession
        return AnthropicSession(spec, system, tools)
    if spec.provider in ("openai", "sarvam", "gemini"):
        from agent.llm.openai_compat import OpenAICompatSession
        return OpenAICompatSession(spec, system, tools)
    if spec.provider == "scripted":
        from agent.llm.scripted import ScriptedSession
        return ScriptedSession(spec, system, tools)
    raise LLMError(f"Unknown provider {spec.provider!r}")
