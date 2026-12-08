"""One call between the language model and the retailer: the tool loop.

    conv = Conversation(call_session, "claude-sonnet")
    turn = conv.respond("Parachute 500 ml ke 10 piece bhej do")
    turn.reply        -> what the agent says next
    turn.tool_calls   -> what it did, with each tool's result code

The same loop runs for every provider, so the model comparison measures the models and
not differences in plumbing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from agent.llm.base import LLMError, ModelSpec, ToolCall, Usage
from agent.llm.registry import MODELS, open_session
from agent.order_state import OrderStatus
from agent.tools import TOOL_SCHEMAS, CallSession

PROMPT_DIR = Path(__file__).parent / "prompts"
DEFAULT_PROMPT = "system_v1.md"
MAX_TOOL_ROUNDS = 6           # model calls per retailer turn before we stop the loop
CALL_CONNECTED = "[The call has connected. The retailer has picked up.]"

_ALLOWED_ARGS = {s["name"]: set(s["parameters"].get("properties", {})) for s in TOOL_SCHEMAS}


def order_state_text(session: CallSession) -> str:
    order = session.order
    if not order.lines:
        return "Current order: empty."
    lines = "; ".join(f"{line.qty_units} × {session.store.product(sku).display_name} ({sku})"
                      for sku, line in order.lines.items())
    text = f"Current order (agreed earlier in this call): {lines}. Status {order.status.value}."
    if order.status == OrderStatus.READ_BACK:
        text += (f" The read-back has been given (summary_version {order.version}); waiting for the "
                 "retailer's yes.")
    return text


def render_system(session: CallSession, prompt_file: str = DEFAULT_PROMPT) -> str:
    template = (PROMPT_DIR / prompt_file).read_text(encoding="utf-8")
    brief = session.brief_text()
    if session.identity_verified:
        brief = "Identity: confirmed (verify_identity already returned VERIFIED).\n" + brief
    return (template.replace("{now}", session.clock().strftime("%Y-%m-%d %H:%M (%A)"))
            .replace("{brief}", brief)
            .replace("{order_state}", order_state_text(session)))


@dataclass
class ToolTrace:
    name: str
    args: dict
    code: str | None
    ok: bool | None
    dropped_args: list[str] = field(default_factory=list)


@dataclass
class Turn:
    reply: str
    tool_calls: list[ToolTrace]
    usage: Usage
    latency_s: float                      # total model time for this turn
    first_latency_s: float                # time to the model's first response
    model_calls: int
    error: str | None = None


def _clean_args(call: ToolCall) -> tuple[dict, list[str]]:
    allowed = _ALLOWED_ARGS.get(call.name)
    if allowed is None:
        return call.arguments, []
    dropped = [k for k in call.arguments if k not in allowed]
    return {k: v for k, v in call.arguments.items() if k in allowed}, dropped


class Conversation:
    def __init__(self, session: CallSession, model: str | ModelSpec, *, prompt_file: str = DEFAULT_PROMPT,
                 history: list[dict] | None = None, max_tool_rounds: int = MAX_TOOL_ROUNDS,
                 session_factory=open_session):
        """session_factory(spec, system, tools) -> ChatSession; tests pass one with a fake client."""
        self.session = session
        self.spec = MODELS[model] if isinstance(model, str) else model
        self.max_tool_rounds = max_tool_rounds
        self.chat = session_factory(self.spec, render_system(session, prompt_file), TOOL_SCHEMAS)
        self.chat.add_user(CALL_CONNECTED)
        self.session.heard = []      # switches on the "was this quantity said?" check
        for m in history or []:
            (self.chat.add_assistant if m["role"] == "assistant" else self.chat.add_user)(m["content"])
            self.session.note_speech("agent" if m["role"] == "assistant" else "retailer", m["content"])
        self.turns: list[Turn] = []

    def respond(self, retailer_text: str) -> Turn:
        self.chat.add_user(retailer_text)
        self.session.note_speech("retailer", retailer_text)
        traces: list[ToolTrace] = []
        usage = Usage()
        latency = first = 0.0
        calls = 0
        reply = ""
        closing = ""
        error = None
        try:
            for _ in range(self.max_tool_rounds):
                r = self.chat.generate()
                calls += 1
                latency += r.latency_s
                first = first or r.latency_s
                usage += r.usage
                if r.text:
                    reply = r.text if not reply else f"{reply} {r.text}"
                if not r.tool_calls:
                    break
                results = []
                for call in r.tool_calls:
                    if call.raw_arguments is not None:
                        out = {"ok": False, "code": "BAD_ARGUMENTS", "message": "Arguments were not valid JSON."}
                        args, dropped = {}, []
                    else:
                        args, dropped = _clean_args(call)
                        out = self.session.execute(call.name, args)
                    traces.append(ToolTrace(call.name, args, out.get("code"), out.get("ok"), dropped))
                    results.append((call, json.dumps(out, ensure_ascii=False, default=str)))
                    if call.name == "end_call" and out.get("ok"):
                        closing = closing or str(args.get("closing_line") or "")
                self.chat.add_tool_results(results)
                if self.session.ended:
                    # The call is over: do not ask the model for more text. Models tend to answer
                    # the tool result itself, and anything they write here would be spoken.
                    reply = reply or closing
                    break
            else:
                error = f"stopped after {self.max_tool_rounds} model calls without a reply"
        except LLMError as exc:
            error = str(exc)
        if reply:
            self.session.note_speech("agent", reply)
        turn = Turn(reply, traces, usage, latency, first, calls, error)
        self.turns.append(turn)
        return turn
