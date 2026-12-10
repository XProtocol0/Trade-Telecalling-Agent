"""The bridge between the voice pipeline (Pipecat) and our agent.

Pipecat does the audio work: the browser connection, voice activity detection, deciding when the
retailer has finished speaking, speech-to-text (Saaras) and text-to-speech (Bulbul), and
interruptions. Each finished retailer turn arrives here as an LLMContextFrame; this processor
passes the retailer's words to the same Conversation and tools as the text agent (Phase 3), so
every rule and check is unchanged, and sends the reply on to the voice.

It also:
* says a short filler ("ek second ji...") if the agent takes longer than FILLER_AFTER_S;
* ends the call after the goodbye has been spoken;
* reports everything (what was heard, tool calls, the order, timings) to the call page;
* keeps the voice in the retailer's language: when the conversation switches language (the
  retailer spoke or asked for another one), the text-to-speech language is changed, and
  speech-to-text moves from auto-detect to the confirmed language (agent.languages).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from loguru import logger
from pipecat.frames.frames import (
    EndWorkerFrame,
    STTUpdateSettingsFrame,
    TTSUpdateSettingsFrame,
    InterimTranscriptionFrame,
    StartFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import STTSettings, TTSSettings
from pipecat.transcriptions.language import Language

from agent.conversation import Conversation, turn_language
from agent.languages import STT_SURE, from_stt_code, is_sure, script_language, words_in_script

FILLER_AFTER_S = 1.2       # [ASSUMPTION] about when a pause starts to feel like a dead line
CHECK_TURNS = 2           # retailer turns on auto-detect before trusting the record anyway
SILENT_PICKUP_S = 4.0      # [ASSUMPTION] if the retailer picks up and says nothing, greet them
SILENT_PICKUP = ("[The retailer picked up but has not said anything. Greet them and ask whether "
                 "you are speaking with the shop.]")

# Said while the agent is still working. [ASSUMPTION] Our wording; to be reviewed.
FILLERS = {
    "English": "One moment, please.",
    "Hindi": "एक second जी।",
    "Marathi": "एक second हं.",
    "Gujarati": "એક second.",
    "Tamil": "ஒரு நிமிஷம்.",
    "Telugu": "ఒక్క నిమిషం అండి.",
    "Kannada": "ಒಂದು ನಿಮಿಷ.",
    "Malayalam": "ഒരു നിമിഷം.",
    "Bengali": "এক মিনিট।",
    "Odia": "ଗୋଟେ ମିନିଟ୍।",
    "Assamese": "এক মিনিট।",
    "Punjabi": "ਇੱਕ ਮਿੰਟ ਜੀ।",
}


def _user_messages(context) -> list[dict]:
    # get_messages() can also hold provider-specific objects; only plain dicts are user speech.
    return [m for m in context.get_messages() if isinstance(m, dict) and m.get("role") == "user"]


def last_user_text(context) -> str:
    """The newest retailer message in Pipecat's context (the turn that just ended)."""
    for m in reversed(_user_messages(context)):
        content = m.get("content")
        if isinstance(content, list):     # multi-part content: join the text parts
            content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
        return (content or "").strip()
    return ""


class LanguageTap(FrameProcessor):
    """Sits right after speech-to-text and remembers the language Saaras reported for the latest
    transcript (only reported when it runs without a language hint). The context aggregator
    after it keeps only the words."""

    def __init__(self):
        super().__init__()
        self.language: str | None = None
        self.probability: float | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            self.language = from_stt_code(getattr(frame, "language", None))
            result = getattr(frame, "result", None)
            data = result.get("data", result) if isinstance(result, dict) else {}
            prob = data.get("language_probability") if isinstance(data, dict) else None
            self.probability = float(prob) if isinstance(prob, (int, float)) else None
        await self.push_frame(frame, direction)


# Our language names -> Pipecat's codes, for speech-to-text and text-to-speech settings.
LANGUAGE_CODES = {"Hindi": Language.HI, "Marathi": Language.MR, "Gujarati": Language.GU,
                  "Tamil": Language.TA, "Telugu": Language.TE, "Kannada": Language.KN,
                  "Malayalam": Language.ML, "Bengali": Language.BN, "Odia": Language.OR,
                  "English": Language.EN_IN, "Punjabi": Language.PA}


def _code(language: str | None) -> Language | None:
    return LANGUAGE_CODES.get(language)


class AgentBrain(FrameProcessor):
    def __init__(self, conversation: Conversation, *, on_event: Callable[[dict], None] | None = None,
                 filler_after_s: float = FILLER_AFTER_S, silent_pickup_s: float | None = SILENT_PICKUP_S,
                 tap: LanguageTap | None = None, stt_language: str | None = None,
                 stt_settings: type[STTSettings] = STTSettings, tts_settings: type[TTSSettings] = TTSSettings):
        """tap: where Saaras's reported language is read from. stt_language: the language
        speech-to-text was started with (None = auto-detect, as the server does: even a language
        we are sure of is checked on the first turns). stt_settings / tts_settings: the services'
        settings classes, for changing language mid-call."""
        super().__init__()
        self.tap = tap
        self.stt_language = stt_language
        self._spoken_turns = 0
        self.tts_language = conversation.speaking
        self._stt_settings, self._tts_settings = stt_settings, tts_settings
        self.conv = conversation
        self.session = conversation.session
        self.on_event = on_event or (lambda e: None)
        self.filler_after_s = filler_after_s
        self._lock = asyncio.Lock()       # one retailer turn at a time
        self._seen = 0                    # user messages already answered
        self._ending = False
        self.silent_pickup_s = silent_pickup_s
        self._heard_anything = False      # any sign of the retailer speaking
        self._greeter: asyncio.Task | None = None

    def _emit(self, kind: str, **data) -> None:
        try:
            self.on_event({"type": kind, **data})
        except Exception as exc:            # the call page is optional; never break the call
            logger.debug(f"event not sent: {exc}")

    def state(self) -> dict:
        """What has been logged so far, so the page and the voice tests see the call's outcome."""
        # This call only: the voice server keeps one outcome store for all calls in a session.
        cid = self.session.call_id
        events = [e for e in self.session.outcomes.events() if e["call_id"] == cid]
        return {"identity_verified": self.session.identity_verified, "call_language": self.session.language,
                "saved_orders": sum(1 for o in self.session.outcomes.orders() if o["call_id"] == cid),
                "events": [{"kind": e["kind"], "callback_at": e.get("callback_at")}
                           for e in events if e["kind"] != "call_summary"]}

    def order_snapshot(self) -> dict:
        o = self.session.order
        return {"status": o.status.value, "value_inr": o.summary().get("order_value_inr", 0),
                "lines": [{"sku": sku, "product": self.session.store.product(sku).display_name,
                           "qty": line.qty_units} for sku, line in o.lines.items()]}

    async def _greet_if_silent(self) -> None:
        await asyncio.sleep(self.silent_pickup_s)
        if not self._heard_anything and self._seen == 0 and not self._lock.locked():
            await self._answer(SILENT_PICKUP, spoken=False)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame) and self.silent_pickup_s is not None:
            self._greeter = asyncio.create_task(self._greet_if_silent())
        if isinstance(frame, (UserStartedSpeakingFrame, VADUserStartedSpeakingFrame, TranscriptionFrame,
                              InterimTranscriptionFrame)):
            self._heard_anything = True
        if isinstance(frame, LLMContextFrame):
            if getattr(frame, "speculation", False):     # provisional (eager) turn: wait for the real one
                return
            n_user = len(_user_messages(frame.context))
            if n_user <= self._seen or self._ending:
                return
            self._seen = n_user
            said = last_user_text(frame.context)
            if said:
                await self._answer(said)
            return
        await self.push_frame(frame, direction)

    def _heard_language(self, said: str) -> tuple[str | None, bool]:
        """(language, trust the script?) for what the retailer just said. English comes from the
        words. With a hint, Saaras writes in that language, so the script is fine to use. On
        auto-detect, only a confident report backed by words in that script counts: a lone
        "हेलो" or a low-confidence guess changes nothing."""
        english = turn_language(said)
        if english or self.stt_language is not None or self.tap is None:
            return english, True
        lang, prob = self.tap.language, self.tap.probability
        if (lang and lang != "English" and prob is not None and prob >= STT_SURE
                and (words_in_script(said, lang) >= 2 or script_language(said) == (lang, True))):
            return lang, True     # seen: "Ganesh Kirana Store. बोलिए।" (one telling Hindi word)
        return None, False

    async def _sync_language(self) -> None:
        """Bring the voice and the speech-to-text in line with the conversation's language."""
        speaking = self.conv.speaking
        if speaking != self.tts_language and _code(speaking):
            await self.push_frame(TTSUpdateSettingsFrame(delta=self._tts_settings(language=_code(speaking))))
            self._emit("language", voice=speaking, was=self.tts_language)
            self.tts_language = speaking
        # Speech-to-text: auto-detect until the retailer's language is confirmed, then the hint,
        # which transcribes better (Phase 2). The hint is the call language, not English:
        # Saaras in code-mix mode writes English words in Latin letters under any hint.
        s = self.session
        settled = s.language_confirmed or (is_sure(s.language_source) and self._spoken_turns >= CHECK_TURNS)
        target = s.language if settled else (self.stt_language if self.stt_language else None)
        if target != self.stt_language and (target is None or _code(target)):
            await self.push_frame(STTUpdateSettingsFrame(delta=self._stt_settings(language=_code(target))),
                                  FrameDirection.UPSTREAM)
            self._emit("language", stt=target or "auto-detect", was=self.stt_language or "auto-detect")
            self.stt_language = target

    async def _answer(self, said: str, spoken: bool = True) -> None:
        self._heard_anything = self._heard_anything or spoken
        async with self._lock:
            self._emit("heard", text=said if spoken else "(silence)")
            started = time.monotonic()
            language, trust_script = (self._heard_language(said) if spoken else (None, True))
            self._spoken_turns += spoken
            work = asyncio.create_task(asyncio.to_thread(self.conv.respond, said, language, spoken=spoken,
                                                         trust_script=trust_script))

            def report(task, spoken: bool) -> None:
                turn = task.result()
                self._emit("turn", reply=turn.reply, error=turn.error, spoken=spoken,
                           tools=[{"name": t.name, "args": t.args, "code": t.code} for t in turn.tool_calls],
                           model_s=round(turn.latency_s, 2), wall_s=round(time.monotonic() - started, 2),
                           usage=turn.usage.to_dict(), model_calls=turn.calls, order=self.order_snapshot(),
                           **self.state())

            try:
                done, _ = await asyncio.wait({work}, timeout=self.filler_after_s)
                if not done:
                    await self._sync_language()
                    filler = FILLERS.get(self.conv.speaking, FILLERS["English"])
                    self._emit("filler", text=filler)
                    await self.push_frame(TTSSpeakFrame(filler))
                turn = await asyncio.shield(work)
            except asyncio.CancelledError:
                # The retailer spoke again while the agent was working (an interruption). Pipecat
                # cancels this reply, but the tools have run or will finish, and the agent's memory
                # keeps the reply; the next turn answers both. Log it as not spoken (seen live,
                # 2026-12-09: "10 packet 1 litre..." then "...aur 5 litre wale" mid-reply).
                work.add_done_callback(lambda t: report(t, spoken=False))
                raise
            report(work, spoken=True)
            await self._sync_language()
            if turn.reply:
                await self.push_frame(LLMFullResponseStartFrame())
                await self.push_frame(LLMTextFrame(turn.reply))
                await self.push_frame(LLMFullResponseEndFrame())
            if self.session.ended:
                self._ending = True
                self._emit("ended", outcome=self.session.outcome, order=self.order_snapshot(), **self.state())
                # Graceful end: frames queued ahead (the goodbye audio) are played first.
                await self.push_frame(EndWorkerFrame(reason=f"call ended: {self.session.outcome}"))
