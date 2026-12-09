"""The bridge between the voice pipeline (Pipecat) and our agent.

Pipecat does the audio work: the browser connection, voice activity detection, deciding when the
retailer has finished speaking, speech-to-text (Saaras) and text-to-speech (Bulbul), and
interruptions. Each finished retailer turn arrives here as an LLMContextFrame; this processor
passes the retailer's words to the same Conversation and tools as the text agent (Phase 3), so
every rule and check is unchanged, and sends the reply on to the voice.

It also:
* says a short filler ("ek second ji...") if the agent takes longer than FILLER_AFTER_S;
* ends the call after the goodbye has been spoken;
* reports everything (what was heard, tool calls, the order, timings) to the call page.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from loguru import logger
from pipecat.frames.frames import (
    EndWorkerFrame,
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

from agent.conversation import Conversation, turn_language

FILLER_AFTER_S = 1.2       # [ASSUMPTION] about when a pause starts to feel like a dead line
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


class AgentBrain(FrameProcessor):
    def __init__(self, conversation: Conversation, *, on_event: Callable[[dict], None] | None = None,
                 filler_after_s: float = FILLER_AFTER_S, silent_pickup_s: float | None = SILENT_PICKUP_S):
        super().__init__()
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
        events = self.session.outcomes.events()
        return {"identity_verified": self.session.identity_verified,
                "saved_orders": len(self.session.outcomes.orders()),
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

    async def _answer(self, said: str, spoken: bool = True) -> None:
        self._heard_anything = self._heard_anything or spoken
        async with self._lock:
            self._emit("heard", text=said if spoken else "(silence)")
            started = time.monotonic()
            language = turn_language(said) if spoken else None
            work = asyncio.create_task(asyncio.to_thread(self.conv.respond, said, language, spoken=spoken))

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
            if turn.reply:
                await self.push_frame(LLMFullResponseStartFrame())
                await self.push_frame(LLMTextFrame(turn.reply))
                await self.push_frame(LLMFullResponseEndFrame())
            if self.session.ended:
                self._ending = True
                self._emit("ended", outcome=self.session.outcome, order=self.order_snapshot(), **self.state())
                # Graceful end: frames queued ahead (the goodbye audio) are played first.
                await self.push_frame(EndWorkerFrame(reason=f"call ended: {self.session.outcome}"))
