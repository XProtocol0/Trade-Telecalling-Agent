"""Claude adapter (Anthropic Python SDK, Messages API, manual tool loop).

The loop itself lives in agent/conversation.py so every provider runs the same loop;
this class only translates. The assistant's `response.content` is appended unchanged, so
thinking blocks are passed back exactly as the API returned them.
"""

from __future__ import annotations

import json
import os

import anthropic

from agent.llm.base import LLMError, LLMReply, ModelSpec, Timer, ToolCall, Usage


def to_anthropic_tools(schemas: list[dict]) -> list[dict]:
    return [{"name": s["name"], "description": s["description"], "input_schema": s["parameters"]}
            for s in schemas]


class AnthropicSession:
    def __init__(self, spec: ModelSpec, system: str, tools: list[dict], client: anthropic.Anthropic | None = None):
        self.spec = spec
        self.client = client or anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY") or None)
        self.system = system
        self.tools = to_anthropic_tools(tools)
        self.messages: list[dict] = []

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_assistant(self, text: str) -> None:
        self.messages.append({"role": "assistant", "content": text})

    def add_tool_results(self, results: list[tuple[ToolCall, str]]) -> None:
        # All results of one turn go back in a single user message.
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call.id, "content": content}
            for call, content in results]})

    def generate(self) -> LLMReply:
        opts = dict(self.spec.options)
        effort = opts.pop("effort", None)
        fallbacks = opts.pop("fallbacks", None)
        kwargs = dict(
            model=self.spec.model,
            max_tokens=opts.pop("max_tokens", 4096),
            # Stable prefix (tools + system) is cached across turns of the call.
            system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
            tools=self.tools,
            messages=self.messages,
            **opts,
        )
        if effort:
            kwargs["output_config"] = {"effort": effort}
        try:
            with Timer() as t:
                if fallbacks:
                    # Re-run a refused request on a fallback model inside the same call.
                    resp = self.client.beta.messages.create(
                        betas=["server-side-fallback-2026-07-01"], fallbacks=fallbacks, **kwargs)
                else:
                    resp = self.client.messages.create(**kwargs)
        except anthropic.APIStatusError as exc:
            raise LLMError(f"{self.spec.key}: HTTP {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"{self.spec.key}: connection error: {exc}") from exc

        self.messages.append({"role": "assistant", "content": resp.content})
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        calls = [ToolCall(b.id, b.name, dict(b.input or {})) for b in resp.content if b.type == "tool_use"]
        u = resp.usage
        cached = (getattr(u, "cache_read_input_tokens", 0) or 0)
        created = (getattr(u, "cache_creation_input_tokens", 0) or 0)
        usage = Usage(input_tokens=u.input_tokens + cached + created, output_tokens=u.output_tokens,
                      cached_input_tokens=cached)
        if resp.stop_reason == "refusal":
            text = text or "[refused]"
        return LLMReply(text, calls, usage, t.elapsed, resp.stop_reason)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)
