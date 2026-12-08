"""Adapter for providers that speak the OpenAI Chat Completions format:
OpenAI itself, Sarvam (api.sarvam.ai/v1) and Gemini (its OpenAI-compatibility endpoint).

Sources checked 2026-12-08:
* Sarvam: https://docs.sarvam.ai/api-reference/chat/chat-completions-v1 (tools, role "tool"
  results, `reasoning_effort`, auth via `api-subscription-key` and Bearer)
* Gemini: https://ai.google.dev/gemini-api/docs/openai (base URL, function calling,
  `reasoning_effort`; reasoning cannot be switched off on Gemini 3 models)
"""

from __future__ import annotations

import json
import os

import openai

from agent.llm.base import LLMError, LLMReply, ModelSpec, Timer, ToolCall, Usage

PROVIDERS = {
    # provider: (base_url or None, env var holding the key)
    "openai": (None, "OPENAI_API_KEY"),
    "sarvam": ("https://api.sarvam.ai/v1", "SARVAM_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "GOOGLE_API_KEY"),
}


def to_openai_tools(schemas: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": s["name"], "description": s["description"],
                                              "parameters": s["parameters"]}} for s in schemas]


# Retries inside the SDK on rate limits and server errors. The eval runner sets this to 0 and
# retries whole cases itself, so that waiting out a rate limit is not counted as turn latency.
MAX_RETRIES = 2


def make_client(provider: str) -> openai.OpenAI:
    base_url, env = PROVIDERS[provider]
    key = os.environ.get(env)
    if not key:
        raise LLMError(f"{env} is not set (needed for {provider}); add it to .env")
    headers = {"api-subscription-key": key} if provider == "sarvam" else None
    return openai.OpenAI(api_key=key, base_url=base_url, default_headers=headers, max_retries=MAX_RETRIES)


class OpenAICompatSession:
    def __init__(self, spec: ModelSpec, system: str, tools: list[dict], client: openai.OpenAI | None = None):
        self.spec = spec
        self.client = client or make_client(spec.provider)
        self.tools = to_openai_tools(tools)
        self.messages: list[dict] = [{"role": "system", "content": system}]

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_assistant(self, text: str) -> None:
        self.messages.append({"role": "assistant", "content": text})

    def add_tool_results(self, results: list[tuple[ToolCall, str]]) -> None:
        for call, content in results:
            self.messages.append({"role": "tool", "tool_call_id": call.id, "content": content})

    def generate(self) -> LLMReply:
        opts = dict(self.spec.options)
        max_tokens = opts.pop("max_tokens", 4096)
        token_param = opts.pop("token_param", "max_completion_tokens")
        try:
            with Timer() as t:
                tool_opts = {"tools": self.tools, "tool_choice": "auto"} if self.tools else {}
                resp = self.client.chat.completions.create(
                    model=self.spec.model, messages=self.messages, **tool_opts,
                    **{token_param: max_tokens}, **opts)
        except openai.APIStatusError as exc:
            raise LLMError(f"{self.spec.key}: HTTP {exc.status_code}: {exc.message}") from exc
        except openai.APIConnectionError as exc:
            raise LLMError(f"{self.spec.key}: connection error: {exc}") from exc
        if not resp.choices:
            raise LLMError(f"{self.spec.key}: empty response")
        choice = resp.choices[0]
        msg = choice.message
        calls: list[ToolCall] = []
        assistant: dict = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            native = []
            for tc in msg.tool_calls:
                raw = tc.function.arguments or "{}"
                try:
                    args = json.loads(raw)
                    bad = None
                except json.JSONDecodeError:
                    args, bad = {}, raw
                calls.append(ToolCall(tc.id, tc.function.name, args if isinstance(args, dict) else {}, bad))
                d = tc.model_dump(exclude_none=True)   # keeps Gemini's thought signature (extra_content)
                native.append(d)
            assistant["tool_calls"] = native
        self.messages.append(assistant)
        u = resp.usage
        cached = 0
        if u is not None and getattr(u, "prompt_tokens_details", None) is not None:
            cached = getattr(u.prompt_tokens_details, "cached_tokens", 0) or 0
        reasoning = 0
        if u is not None and getattr(u, "completion_tokens_details", None) is not None:
            reasoning = getattr(u.completion_tokens_details, "reasoning_tokens", 0) or 0
        usage = Usage(input_tokens=getattr(u, "prompt_tokens", 0) or 0,
                      output_tokens=getattr(u, "completion_tokens", 0) or 0,
                      cached_input_tokens=cached, reasoning_tokens=reasoning)
        return LLMReply((msg.content or "").strip(), calls, usage, t.elapsed, choice.finish_reason)
