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

from agent.languages import COURTESY, same_script, script_language
from agent.llm.base import LLMError, ModelSpec, ToolCall, Usage
from agent.llm.registry import MODELS, open_session
from agent.order_state import OrderStatus
from agent.quantity import heard_quantities
from agent.sku_resolver import _detect_brands
from agent.tools import TOOL_SCHEMAS, CallSession

PROMPT_DIR = Path(__file__).parent / "prompts"
DEFAULT_PROMPT = "system_v4.md"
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
    "Punjabi": "ਤਕਲੀਫ਼ ਲਈ ਮਾਫ਼ ਕਰਨਾ। ਧੰਨਵਾਦ।",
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
    "Punjabi": "ਮਾਫ਼ ਕਰਨਾ, ਇੱਕ ਵਾਰ ਫੇਰ ਦੱਸੋਗੇ?",
}

ENGLISH_GOODBYE = {
    "order_placed": "Your order is confirmed and will reach you through your distributor. Thank you!",
    "callback_scheduled": "Thank you. I will call you back at the time we agreed. Goodbye!",
    None: "Thank you for your time. Goodbye!",
}


def _mostly_latin(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and sum(ch.isascii() for ch in letters) / len(letters) >= 0.9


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
        self._unsupported_noted: set[str] = set()
        for m in history or []:
            (self.chat.add_assistant if m["role"] == "assistant" else self.chat.add_user)(m["content"])
            self.session.note_speech("agent" if m["role"] == "assistant" else "retailer", m["content"])
        self.turns: list[Turn] = []

    # Tools that show the model dealt with the products the retailer named.
    _HANDLED = {"add_item", "update_item", "remove_item", "check_inventory", "get_order_summary",
                "note_unclear_speech", "log_complaint", "escalate_to_human", "schedule_callback",
                "set_do_not_call", "end_call"}

    def _missed_item(self, retailer_text: str, traces: list) -> bool:
        """The retailer named a product with a count, and the model answered without touching the
        order. Seen 2026-12-09: "10 Parachute 500 ml भेज दो। और मैं usually क्या लेता हूँ?" got the
        list of usual products, and the 10 Parachute was never added (1 run in 5)."""
        s = self.session
        if (not s.identity_verified or s.order.status in (OrderStatus.CONFIRMED, OrderStatus.CANCELLED)
                or any(t.name in self._HANDLED for t in traces)):
            return False
        if not _detect_brands(retailer_text.lower()):
            return False
        if not any(kind in ("count", "case") for _, kind in heard_quantities(retailer_text, s.language)):
            return False
        # Only when the line points to one product: "Parachute 10" (which size?) is rightly a question.
        return s.resolver.resolve(retailer_text).resolved

    def _wrong_language(self, reply: str) -> bool:
        """The reply is not in the language the retailer is speaking: not Latin letters when they
        speak English, or another Indian script. (Brand names in Latin letters are fine.)"""
        if self.speaking == "English":
            return not _mostly_latin(reply)
        lang, _ = script_language(reply)
        return lang is not None and not same_script(lang, self.speaking)

    def _track_language(self, text: str, detected: str | None, trust_script: bool = True) -> str | None:
        """Update the language from what the retailer just said; returns a note for the model when
        it should change language. detected: 'English' (turn_language), or the language
        speech-to-text reported (voice calls), or None.

        * English is a temporary switch: it lasts until they speak an Indian language again (a
          short "Yes, confirm it." is not detected as English, but the call is still in English).
        * Another Indian language, read from the script (Tamil letters) or reported by Saaras,
          becomes the call's language: our record was wrong or missing (CallSession.switch_language).
          Devanagari without a telling word is not enough to switch between Hindi and Marathi.
        * A language we can't serve (Punjabi, Urdu) is not switched to: the model offers a person."""
        s = self.session
        if detected == "English":
            self.speaking = "English"
            return None
        if not detected and not trust_script:
            # Voice, auto-detect, and Saaras wasn't confident: the letters it wrote may be the
            # wrong script (Malayalam came out in Devanagari), so they prove nothing.
            return None
        script, sure = script_language(text)
        heard = detected or script
        if detected and script and not same_script(detected, script):
            heard, sure = script, sure          # trust the letters over the label
        elif detected:
            sure = True
        if heard is None:                      # Latin letters only: nothing to go on
            return None
        if heard == s.language or (not sure and same_script(heard, s.language)):
            s.language_confirmed = True
            self.speaking = s.language
            return None
        # A different script always means a different language; within one script (Hindi and
        # Marathi, Bengali and Assamese) only a telling word switches.
        if heard not in s.languages:
            first = heard not in self._unsupported_noted
            self._unsupported_noted.add(heard)
            if heard in COURTESY:
                self.speaking = heard
                return (f"The retailer is speaking {heard}. We cannot take orders in {heard} yet. In {heard}, "
                        f"briefly ask whether they can continue in {s.language} or English. If not, apologise, "
                        "call escalate_to_human (reason language_not_supported) and end the call politely.")
            self.speaking = s.language
            if not first:
                return None
            return (f"The retailer seems to be speaking {heard}, which this service cannot speak yet. Ask, in "
                    f"simple {s.language} and English, whether they can continue in {s.language} or English. "
                    f"If not, apologise, escalate_to_human (reason language_not_supported) so a person "
                    f"calls back, and end the call politely.")
        before = s.language
        s.switch_language(heard, "heard")
        s.language_confirmed = True
        self.speaking = heard
        return (f"The retailer is speaking {heard}, not {before}. Reply in {heard} from now on, "
                f"in {heard} script.")

    def respond(self, retailer_text: str, detected_language: str | None = None, *, spoken: bool = True,
                trust_script: bool = True) -> Turn:
        """detected_language: 'English' when the retailer speaks or asks for English
        (turn_language), or the language speech-to-text confidently reported for this line (voice
        calls). trust_script=False: the script of the words is not evidence (voice, auto-detect,
        low confidence). When the language changes, the model is told, so it switches with them."""
        note = self._track_language(retailer_text, detected_language, trust_script) if spoken else None
        if note is None and self.speaking != self.session.language:
            note = f"The retailer is speaking {self.speaking}. Reply in {self.speaking}."
        self.chat.add_user(f"{retailer_text}\n[{note}]" if note else retailer_text)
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
        checked_items = False
        try:
            for _ in range(self.max_tool_rounds):
                r = generate()
                if r.text:
                    reply = r.text if not reply else f"{reply} {r.text}"
                if not r.tool_calls:
                    if not checked_items and self._missed_item(retailer_text, traces):
                        checked_items = True
                        self.chat.add_user(
                            "[Check before you answer: the retailer's last line names a product with a "
                            "quantity, and the order was not changed. If they asked for it, call add_item "
                            "(or update_item) now, then give your whole reply again, answering their "
                            "question too. If they did not ask to order it, just give your reply again.]")
                        reply = ""
                        continue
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
                    if out.get("code") == "SUGGEST_FIRST":
                        reply = ""    # it had started on the read-back ("अब order दोहराता हूँ"); it rewrites
                    results.append((call, json.dumps(out, ensure_ascii=False, default=str)))
                    if call.name == "set_language" and out.get("ok"):
                        self.speaking = out["language"]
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
                    reply = reply or GOODBYE.get(self.speaking, GOODBYE["English"])
                    if self.speaking == "English" and not _mostly_latin(reply):
                        # Models write the goodbye in the shop's usual language even after the
                        # call switched to English (Phase 3, CS05/S1).
                        reply = ENGLISH_GOODBYE.get(self.session.outcome, ENGLISH_GOODBYE[None])
                    elif self._wrong_language(reply):
                        reply = GOODBYE.get(self.speaking, GOODBYE["English"])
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
            if reply and not error and not self.session.ended and self._wrong_language(reply):
                # Seen in Phase 4 (Marathi, by voice): the retailer switched to English and the
                # model kept answering in Marathi, even with the note. And when the language is
                # unknown, a reply in a script the call isn't using (Phase 7 language tests). The
                # voice speaks one language at a time, so ask once to say it in the right one.
                want = self.speaking
                self.chat.add_user(f"[Your last reply was not in {want}. The retailer is speaking {want}: "
                                   f"say the same thing again, in {want} only.]")
                r = generate()
                if r.text and not self._wrong_language(r.text) and not r.tool_calls:
                    reply = r.text.strip()
                elif r.tool_calls:      # keep the native history valid: answer the calls, unrun
                    self.chat.add_tool_results([(c, json.dumps({"ok": False, "code": "NOT_RUN",
                                                                "message": f"Just repeat your reply in {want}."}))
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
