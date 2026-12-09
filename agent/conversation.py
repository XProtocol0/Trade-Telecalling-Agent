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
import re
from dataclasses import dataclass, field
from pathlib import Path

from agent.llm.base import LLMError, ModelSpec, ToolCall, Usage
from agent.llm.registry import MODELS, open_session
from agent.order_state import OrderStatus
from agent.tools import TOOL_SCHEMAS, CallSession

PROMPT_DIR = Path(__file__).parent / "prompts"
DEFAULT_PROMPT = "system_v3.md"
MAX_TOOL_ROUNDS = 6           # model calls per retailer turn before we stop the loop
CALL_CONNECTED = "[The call has connected. The retailer has picked up.]"
# Last resort when a call ends and the model said nothing: never hang up in silence.
# [ASSUMPTION] Our wording; to be reviewed with the other native-language sentences.
GOODBYE = {
    "English": "Sorry to have troubled you. Thank you.",
    "Hindi": "परेशानी के लिए माफ़ कीजिए। धन्यवाद।",
    "Marathi": "त्रासाबद्दल माफ करा. धन्यवाद.",
    "Gujarati": "તકલીફ બદલ માફ કરશો. આભાર.",
    "Tamil": "தொந்தரவுக்கு மன்னிக்கவும். நன்றி.",
    "Telugu": "ఇబ్బంది కలిగించినందుకు క్షమించండి. ధన్యవాదాలు.",
    "Kannada": "ತೊಂದರೆಗಾಗಿ ಕ್ಷಮಿಸಿ. ಧನ್ಯವಾದಗಳು.",
    "Malayalam": "ബുദ്ധിമുട്ടിച്ചതിന് ക്ഷമിക്കണം. നന്ദി.",
    "Bengali": "বিরক্ত করার জন্য দুঃখিত। ধন্যবাদ।",
    "Odia": "ଅସୁବିଧା ପାଇଁ କ୍ଷମା କରିବେ। ଧନ୍ୟବାଦ।",
    "Assamese": "অসুবিধাৰ বাবে ক্ষমা কৰিব। ধন্যবাদ।",
}

_ENGLISH_MARKERS = {"the", "and", "is", "are", "can", "we", "in", "of", "to", "please", "send",
                    "add", "let", "i", "you", "my", "it", "that", "all", "yes", "no", "talk", "speak",
                    "english", "what", "how", "want", "need", "this", "for", "with", "me"}


def detect_english(text: str) -> bool:
    """Text-mode stand-in for speech-to-text language detection: mostly Latin letters and at
    least two common English words. Romanised Hindi ("Parachute 10 bhej do") is not English."""
    letters = [ch for ch in text if ch.isalpha()]
    if not letters or sum(ch.isascii() for ch in letters) / len(letters) < 0.9:
        return False
    return len(set(re.findall(r"[a-z]+", text.lower())) & _ENGLISH_MARKERS) >= 2


# Last resort when the model says nothing mid-call. [ASSUMPTION] Our wording; to be reviewed.
PLEASE_REPEAT = {
    "English": "Sorry, could you please say that again?",
    "Hindi": "माफ़ कीजिए, क्या आप एक बार फिर से बता सकते हैं?",
    "Marathi": "माफ करा, पुन्हा एकदा सांगाल का?",
    "Gujarati": "માફ કરશો, ફરી એક વાર કહેશો?",
    "Tamil": "மன்னிக்கவும், இன்னொரு முறை சொல்ல முடியுமா?",
    "Telugu": "క్షమించండి, మళ్ళీ ఒకసారి చెప్పగలరా?",
    "Kannada": "ಕ್ಷಮಿಸಿ, ಇನ್ನೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?",
    "Malayalam": "ക്ഷമിക്കണം, ഒന്നുകൂടി പറയാമോ?",
    "Bengali": "দুঃখিত, আরেকবার বলবেন?",
    "Odia": "କ୍ଷମା କରିବେ, ଆଉ ଥରେ କହିବେ କି?",
    "Assamese": "ক্ষমা কৰিব, আকৌ এবাৰ ক'ব নেকি?",
}

ENGLISH_GOODBYE = {
    "order_placed": "Your order is confirmed and will reach you through your distributor. Thank you!",
    "callback_scheduled": "Thank you. I will call you back at the time we agreed. Goodbye!",
    None: "Thank you for your time. Goodbye!",
}


def _mostly_latin(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and sum(ch.isascii() for ch in letters) / len(letters) >= 0.9


def _native_script(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and sum(not ch.isascii() for ch in letters) / len(letters) >= 0.3


# "English" in Latin and in each language's script, for "can we talk in English?" said inside a
# Marathi or Tamil sentence (seen in Phase 4).
_ENGLISH_NAMES = re.compile(r"english|इंग्लिश|अंग्रेज़ी|अंग्रेजी|इंग्रजी|ઇંગ્લિશ|અંગ્રેજી|ஆங்கில|இங்கிலீஷ்|ఇంగ్లీష్|"
                            r"ఆంగ్ల|ಇಂಗ್ಲಿಷ್|ಆಂಗ್ಲ|ഇംഗ്ലീഷ്|ইংরেজি|ইংলিশ|ଇଂରାଜୀ|ଇଂଲିଶ", re.I)


def turn_language(text: str) -> str | None:
    """'English' if the retailer is speaking English, or asks to (an English line, or a line that
    names English and has some English in it: "…मालक बोलतोय. can we talk in English?").
    'English नहीं आती' does not count. Otherwise None (the call's language)."""
    if detect_english(text):
        return "English"
    if _ENGLISH_NAMES.search(text) and len(set(re.findall(r"[a-z]+", text.lower())) & _ENGLISH_MARKERS) >= 2:
        return "English"
    return None


_ALLOWED_ARGS = {s["name"]: set(s["parameters"].get("properties", {})) for s in TOOL_SCHEMAS}


def order_state_text(session: CallSession) -> str:
    order = session.order
    if not order.lines:
        return "Current order: empty."
    lines = "; ".join(f"{line.qty_units} × {session.store.product(sku).display_name} ({sku})"
                      for sku, line in order.lines.items())
    text = (f"Current order (agreed earlier in this call): {lines}. Status {order.status.value}. "
            "Changes after this point come back in tool results; call get_order_summary if unsure.")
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
    # One entry per model call in this turn, in order: time, tokens, and what it asked for.
    # Shows which call made a slow turn slow (long reasoning, a long prompt, many tool rounds).
    calls: list[dict] = field(default_factory=list)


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
        self.speaking = session.language     # the language the retailer is using now
        for m in history or []:
            (self.chat.add_assistant if m["role"] == "assistant" else self.chat.add_user)(m["content"])
            self.session.note_speech("agent" if m["role"] == "assistant" else "retailer", m["content"])
        self.turns: list[Turn] = []

    def respond(self, retailer_text: str, detected_language: str | None = None, *, spoken: bool = True) -> Turn:
        """detected_language: the language the retailer just spoke, from speech-to-text (Saaras
        returns one per utterance) or detect_english() in text mode. When it is not the call's
        language, the model is told, so it switches with them."""
        # The language stays switched until the retailer speaks the call's language again: a short
        # "Yes, confirm it." is not detected as English, but the call is still in English.
        if detected_language:
            self.speaking = detected_language
        elif _native_script(retailer_text):
            self.speaking = self.session.language
        if self.speaking != self.session.language:
            self.chat.add_user(f"{retailer_text}\n[The retailer is speaking {self.speaking}. "
                               f"Reply in {self.speaking}.]")
        else:
            self.chat.add_user(retailer_text)
        if spoken:        # a nudge such as "the retailer is silent" is not something they said
            self.session.note_speech("retailer", retailer_text)
        traces: list[ToolTrace] = []
        usage = Usage()
        stats: list[dict] = []
        reply = ""

        def generate():
            r = self.chat.generate()
            usage.__iadd__(r.usage)
            stats.append({"latency_s": round(r.latency_s, 3), **r.usage.to_dict(),
                          "tool_calls": [c.name for c in r.tool_calls],
                          "text_chars": len(r.text or ""), "stop": r.stop_reason})
            return r

        closing = ""
        error = None
        try:
            for _ in range(self.max_tool_rounds):
                r = generate()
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
                    # The call is over. If the agent has already said goodbye, stop: models tend to
                    # answer the tool result itself, and anything they write now would be spoken.
                    # If it has said nothing (e.g. verify_identity found the wrong person and ended
                    # the call), give it one chance to say goodbye rather than hang up in silence.
                    reply = reply or closing
                    if not reply:
                        r = generate()
                        reply = (r.text or "").strip() or next(
                            (str(c.arguments.get("closing_line")) for c in r.tool_calls
                             if c.arguments.get("closing_line")), "")
                    reply = reply or GOODBYE.get(self.session.language, GOODBYE["English"])
                    if self.speaking == "English" and not _mostly_latin(reply):
                        # Models write the goodbye in the shop's usual language even after the
                        # call switched to English (Phase 3, CS05/S1).
                        reply = ENGLISH_GOODBYE.get(self.session.outcome, ENGLISH_GOODBYE[None])
                    break
            else:
                error = f"stopped after {self.max_tool_rounds} model calls without a reply"
            if not reply.strip() and not error and not self.session.ended:
                # Seen in Phase 3 (Bengali): after a tool call the model returned no text, and the
                # retailer heard silence. One more try, then a fixed "please say that again".
                r = generate()
                reply = (r.text or "").strip() if not r.tool_calls else ""
                if r.tool_calls:      # keep the native history valid: answer the calls, unrun
                    self.chat.add_tool_results([(c, json.dumps({"ok": False, "code": "NOT_RUN",
                                                                "message": "Speak to the retailer first."}))
                                                for c in r.tool_calls])
                if not reply:
                    reply = PLEASE_REPEAT.get(self.speaking, PLEASE_REPEAT["English"])
                    self.chat.add_assistant(reply)
            if (reply and not error and not self.session.ended and self.speaking == "English"
                    and not _mostly_latin(reply)):
                # Seen in Phase 4 (Marathi, by voice): the retailer switched to English and the
                # model kept answering in Marathi, even with the note. Ask once to say it in English.
                self.chat.add_user("[Your last reply was not in English. The retailer is speaking English: "
                                   "say the same thing again, in English only.]")
                r = generate()
                if r.text and _mostly_latin(r.text) and not r.tool_calls:
                    reply = r.text.strip()
                elif r.tool_calls:      # keep the native history valid: answer the calls, unrun
                    self.chat.add_tool_results([(c, json.dumps({"ok": False, "code": "NOT_RUN",
                                                                "message": "Just repeat your reply in English."}))
                                                for c in r.tool_calls])
        except LLMError as exc:
            error = str(exc)
        if reply:
            self.session.note_speech("agent", reply)
        latency = sum(c["latency_s"] for c in stats)
        first = stats[0]["latency_s"] if stats else 0.0
        turn = Turn(reply, traces, usage, latency, first, len(stats), error, stats)
        self.turns.append(turn)
        return turn
