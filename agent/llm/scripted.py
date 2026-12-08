"""A scripted stand-in for a real model, for offline tests.

spec.options["script"] is a list of steps; each call to generate() plays the next step:
    {"tool_calls": [["add_item", {"product_mention": "Parachute 500 ml", "quantity": 10}]]}
    {"text": "Theek hai, 10 Parachute 500 ml add kar diye."}

An argument value "$summary_version" is replaced by the summary_version of the latest tool
result that had one (read_back_order), so a scripted agent can confirm an order.
"""

from __future__ import annotations

import json

from agent.llm.base import LLMError, LLMReply, ModelSpec, ToolCall, Usage


def scripted_spec(script: list[dict], key: str = "scripted") -> ModelSpec:
    return ModelSpec(key, "scripted", "scripted", 0.0, 0.0, "USD", options={"script": list(script)})


class ScriptedSession:
    def __init__(self, spec: ModelSpec, system: str, tools: list[dict]):
        self.spec = spec
        self.system = system
        self.tools = tools
        self.script = list(spec.options.get("script", []))
        self.messages: list[dict] = []
        self._n = 0
        self._summary_version = None

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_assistant(self, text: str) -> None:
        self.messages.append({"role": "assistant", "content": text})

    def add_tool_results(self, results: list[tuple[ToolCall, str]]) -> None:
        self.messages.append({"role": "tool", "content": [r for _, r in results]})
        for _, r in results:
            try:
                version = json.loads(r).get("summary_version")
            except (ValueError, AttributeError):
                version = None
            if version is not None:
                self._summary_version = version

    def generate(self) -> LLMReply:
        if not self.script:
            raise LLMError("scripted model ran out of steps")
        step = self.script.pop(0)
        calls = []
        for name, args in step.get("tool_calls", []):
            self._n += 1
            args = {k: (self._summary_version if v == "$summary_version" else v) for k, v in args.items()}
            calls.append(ToolCall(f"call_{self._n}", name, args))
        text = step.get("text", "")
        self.messages.append({"role": "assistant", "content": text, "tool_calls": calls})
        return LLMReply(text, calls, Usage(), 0.0, "tool_use" if calls else "end_turn")
