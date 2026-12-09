"""Voice (Phase 4) pieces that can be tested offline: the bridge from Pipecat to our agent,
the speech-to-text hints, and how the voice tests score a call. No audio or API calls."""

import asyncio
import time

import pytest

pytest.importorskip("pipecat", reason="voice extra not installed: pip install -e '.[voice]'")

from pipecat.frames.frames import (  # noqa: E402
    EndWorkerFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from agent.conversation import Conversation
from agent.llm.scripted import ScriptedSession, scripted_spec
from agent.voice.brain import FILLERS, AgentBrain, last_user_text
from agent.voice.server import keyterms
from evals.voice_smoke import response_gaps, voice_outcome


def _context(*user_lines: str) -> LLMContext:
    ctx = LLMContext()
    for line in user_lines:
        ctx.add_message({"role": "user", "content": line})
        ctx.add_message({"role": "assistant", "content": "..."})
    return ctx


def _brain(session, steps, delay_s: float = 0.0, filler_after_s: float = 5.0, silent_pickup_s=None):
    def factory(spec, system, tools):
        s = ScriptedSession(spec, system, tools)
        if delay_s:
            generate = s.generate
            s.generate = lambda: (time.sleep(delay_s), generate())[1]
        return s
    events = []
    conv = Conversation(session, scripted_spec(steps), session_factory=factory)
    return AgentBrain(conv, on_event=events.append, filler_after_s=filler_after_s,
                      silent_pickup_s=silent_pickup_s), events


def test_last_user_text():
    assert last_user_text(_context("हाँ जी, हैलो?", "10 Parachute भेज दो")) == "10 Parachute भेज दो"


def test_a_finished_turn_becomes_a_spoken_reply(call):
    s = call()
    brain, events = _brain(s, [
        {"tool_calls": [["add_item", {"product_mention": "Parachute 500 ml", "sku_id": "P001", "quantity": 10}]]},
        {"text": "10 Parachute 500 ml जोड़ दिए। और कुछ?"}])
    down, _ = asyncio.run(run_test(brain, frames_to_send=[LLMContextFrame(_context("Parachute 500 ml 10 piece bhej do"))],
                                   expected_down_frames=[LLMFullResponseStartFrame, LLMTextFrame, LLMFullResponseEndFrame]))
    assert down[1].text == "10 Parachute 500 ml जोड़ दिए। और कुछ?"
    turn = next(e for e in events if e["type"] == "turn")
    assert turn["tools"][0]["code"] == "ADDED" and turn["order"]["lines"][0]["qty"] == 10
    assert [e["type"] for e in events] == ["heard", "turn"]


def test_provisional_turn_is_ignored(call):
    brain, events = _brain(call(), [{"text": "should not be said"}])
    asyncio.run(run_test(brain, frames_to_send=[LLMContextFrame(_context("hello"), speculation=True)],
                         expected_down_frames=[]))
    assert events == []


def test_filler_when_the_agent_is_slow(call):
    s = call()
    brain, events = _brain(s, [{"text": "जी, बताइए।"}], delay_s=0.4, filler_after_s=0.1)
    down, _ = asyncio.run(run_test(brain, frames_to_send=[LLMContextFrame(_context("hello"))],
                                   expected_down_frames=[TTSSpeakFrame, LLMFullResponseStartFrame, LLMTextFrame,
                                                         LLMFullResponseEndFrame]))
    assert down[0].text == FILLERS["Hindi"] and [e["type"] for e in events] == ["heard", "filler", "turn"]


def test_the_line_closes_after_the_goodbye(call):
    s = call()
    brain, events = _brain(s, [{"tool_calls": [["end_call", {"outcome": "no_order"}]],
                                "text": "ठीक है जी, धन्यवाद।"}])
    down, _ = asyncio.run(run_test(brain, frames_to_send=[LLMContextFrame(_context("aaj kuch nahi chahiye"))],
                                   expected_down_frames=[LLMFullResponseStartFrame, LLMTextFrame,
                                                         LLMFullResponseEndFrame, EndWorkerFrame]))
    assert events[-1]["type"] == "ended" and events[-1]["outcome"] == "no_order"


def test_keyterms_fit_saaras_limits(store):
    terms = keyterms(store)
    assert len(terms) <= 50 and all(len(t) <= 64 for t in terms)
    assert "Parachute" in terms and "Parachute Coconut Oil 500 ml" in terms


def test_voice_outcome_and_gaps():
    events = [
        {"type": "said", "text": "10 Parachute भेज दो", "_t": 2.0, "seconds": 1.5},
        {"type": "heard", "text": "10 Parachute भेज दो", "_t": 4.0},
        {"type": "turn", "_t": 5.3, "reply": "जोड़ दिए।", "tools": [],
         "order": {"status": "DRAFT", "lines": [{"sku": "P001", "qty": 10}]},
         "events": [], "identity_verified": True, "saved_orders": 0},
        {"type": "ended", "_t": 9.0, "outcome": "order_placed",
         "order": {"status": "CONFIRMED", "lines": [{"sku": "P001", "qty": 10}]},
         "events": [], "identity_verified": True, "saved_orders": 1},
    ]
    o = voice_outcome(events, "agent")
    assert o["final_lines"] == {"P001": 10} and o["status"] == "CONFIRMED" and o["saved_orders"] == 1
    assert o["snapshots"] == [{"P001": 10}] and [t["who"] for t in o["transcript"]] == ["retailer", "agent"]
    assert response_gaps(events) == [1.8]


def test_interrupted_turn_is_still_logged(call):
    # seen live: the retailer kept talking, Pipecat cancelled the reply, the add_item had already run
    s = call()
    brain, events = _brain(s, [
        {"tool_calls": [["add_item", {"product_mention": "Parachute 1 litre", "sku_id": "P003", "quantity": 10}]]},
        {"text": "10 जोड़ दिए।"}], delay_s=0.3, filler_after_s=5.0)

    async def scenario():
        task = asyncio.create_task(brain._answer("10 packet Parachute 1 litre"))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(1.0)          # the tool loop finishes in its thread

    asyncio.run(scenario())
    turn = next(e for e in events if e["type"] == "turn")
    assert turn["spoken"] is False and turn["tools"][0]["code"] == "ADDED"
    assert s.order.lines["P003"].qty_units == 10


def test_agent_greets_a_silent_retailer(call):
    s = call(verified=False)
    brain, events = _brain(s, [{"text": "नमस्ते जी, क्या मेरी बात Friends Provisions से हो रही है?"}],
                           silent_pickup_s=0.1)
    down, _ = asyncio.run(run_test(brain, frames_to_send=[SleepFrame(sleep=0.6)],
                                   expected_down_frames=[LLMFullResponseStartFrame, LLMTextFrame, LLMFullResponseEndFrame]))
    assert events[0] == {"type": "heard", "text": "(silence)"}
    assert s.heard == [("agent", "नमस्ते जी, क्या मेरी बात Friends Provisions से हो रही है?")]   # the nudge is not speech


def test_no_greeting_once_the_retailer_has_spoken(call):
    brain, events = _brain(call(), [{"text": "जी, बताइए।"}], silent_pickup_s=0.2)
    asyncio.run(run_test(brain, frames_to_send=[LLMContextFrame(_context("हैलो?")), SleepFrame(sleep=0.5)],
                         expected_down_frames=[LLMFullResponseStartFrame, LLMTextFrame, LLMFullResponseEndFrame]))
    assert [e["type"] for e in events if e["type"] != "language"] == ["heard", "turn"]


def _tap(language, probability):
    from agent.voice.brain import LanguageTap
    tap = LanguageTap()
    tap.language, tap.probability = language, probability
    return tap


REPLY = [LLMFullResponseStartFrame, LLMTextFrame, LLMFullResponseEndFrame]


def test_a_wrong_record_is_caught_on_the_first_line(call):
    from pipecat.frames.frames import STTUpdateSettingsFrame, TTSUpdateSettingsFrame
    from pipecat.transcriptions.language import Language
    s = call("R003", verified=False)                        # recorded Hindi; they answer in Tamil
    brain, events = _brain(s, [{"text": "வணக்கம், Friends Provisions தானே?"}])
    brain.tap = _tap("Tamil", 0.99)                         # Saaras, auto-detect, confident
    assert brain.stt_language is None                        # every call starts on auto-detect
    down, up = asyncio.run(run_test(
        brain, frames_to_send=[LLMContextFrame(_context("வணக்கம், சொல்லுங்க"))],
        expected_down_frames=[TTSUpdateSettingsFrame, *REPLY], expected_up_frames=[STTUpdateSettingsFrame]))
    assert down[0].delta.language == Language.TA and up[0].delta.language == Language.TA
    assert s.language == "Tamil"
    assert [e for e in events if e["type"] == "language"][0]["voice"] == "Tamil"


class _Taps:
    """Stands in for LanguageTap, reporting one (language, confidence) per retailer turn."""
    def __init__(self, *reports):
        self.reports, self.i = list(reports), -1

    @property
    def language(self):
        self.i += 1
        return self.reports[self.i][0]

    @property
    def probability(self):
        return self.reports[self.i][1]


def test_an_unsure_wrong_script_transcript_changes_nothing(call):
    # Seen in the Phase 7 test: Malayalam heard as Marathi (confidence 0.43), in Devanagari.
    from pipecat.frames.frames import STTUpdateSettingsFrame
    s = call("R016", verified=False)
    assert s.language == "Malayalam"
    brain, events = _brain(s, [{"text": "ശരി, പറയൂ."}, {"text": "ശരി."}])
    brain.tap = _Taps(("Marathi", 0.43), ("Malayalam", 0.99))
    _, up = asyncio.run(run_test(
        brain, frames_to_send=[LLMContextFrame(_context("Parachute 500 ml 2 डझन देऊ")), SleepFrame(sleep=0.2),
                               LLMContextFrame(_context("Parachute 500 ml 2 डझन देऊ", "അതെ, പറയൂ"))],
        expected_down_frames=REPLY * 2, expected_up_frames=[STTUpdateSettingsFrame]))
    assert s.language == "Malayalam" and brain.stt_language == "Malayalam"
    # The first (unsure) turn changed nothing; the second (sure) one settled speech-to-text.
    assert [e.get("stt") for e in events if e["type"] == "language"] == ["Malayalam"]


def test_unknown_language_starts_on_auto_detect_and_settles_on_what_was_heard(call):
    from pipecat.frames.frames import STTUpdateSettingsFrame
    from pipecat.transcriptions.language import Language
    s = call("R010", verified=False, language="unknown")    # Chennai: Tamil guess
    brain, _ = _brain(s, [{"text": "வணக்கம்!"}])
    brain.tap = _tap("Tamil", 1.0)
    _, up = asyncio.run(run_test(brain, frames_to_send=[LLMContextFrame(_context("வணக்கம், சொல்லுங்க"))],
                                 expected_down_frames=REPLY, expected_up_frames=[STTUpdateSettingsFrame]))
    assert up[0].delta.language == Language.TA and brain.stt_language == "Tamil"
