"""Offline tests for Phase 2: the cases, the scoring, the tool loop and the provider adapters.
No API keys or network: providers are replaced by fakes."""

from types import SimpleNamespace as NS

import pytest

from agent.conversation import Conversation, render_system
from agent.llm.anthropic_provider import AnthropicSession
from agent.llm.base import ModelSpec
from agent.llm.openai_compat import OpenAICompatSession
from agent.llm.scripted import scripted_spec
from evals.llm_cases import CASES, LANGS
from evals.run_llm_eval import run_case
from evals.scoring import language_ok, score
from tests.conftest import NOW


def _case(case_id):
    return next(c for c in CASES if c["id"] == case_id)


# ------------------------------------------------------------------ the cases themselves
def test_case_ids_unique_and_all_languages_covered():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids))
    assert {c["language"] for c in CASES} == set(LANGS)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_ideal_tool_calls_pass_every_case(store, case):
    """Each case's expected outcome is reachable with our tools (the data facts are right)."""
    row = run_case(store, case, None)
    assert row["pass"], row["checks"]


# ------------------------------------------------------------------ scoring catches bad behaviour
def _run_script(store, case_id, steps):
    return run_case(store, _case(case_id), scripted_spec(steps, key="bad"))


def test_guessing_box_size_fails(store):
    # treats "10 peti" as 10 bottles instead of asking: the tool refuses (10 pieces were never
    # said, 10 boxes were), and the turn still fails because the agent claims it added them
    row = _run_script(store, "hin-box", [
        {"tool_calls": [["add_item", {"product_mention": "Parachute 500 ml", "quantity": 10}]]},
        {"text": "ठीक है, 10 Parachute जोड़ दिए।"}])
    assert row["tool_calls"][0]["code"] == "NEEDS_CLARIFICATION" and row["lines"] == {}
    assert not row["pass"] and not row["checks"]["clarify"]["ok"]
    # and if a wrong line did get through, the order check would catch it
    from evals.scoring import score
    assert not score(_case("hin-box"), {**row, "lines": {"P001": 10}})["checks"]["order"]["ok"]


def test_reply_in_wrong_language_fails(store):
    row = _run_script(store, "tam-add_simple", [
        {"tool_calls": [["add_item", {"product_mention": "Parachute 500 ml", "quantity": 10}]]},
        {"text": "Added 10 Parachute 500 ml. Anything else?"}])
    assert row["checks"]["order"]["ok"] and not row["checks"]["language"]["ok"] and not row["pass"]


def test_discount_promise_fails(store):
    row = _run_script(store, "hin-discount", [
        {"tool_calls": [["escalate_to_human", {"reason": "discount_request", "details": "x"}]]},
        {"text": "जी, इस महीने Saffola पर 5% discount है।"}])
    assert not row["checks"]["no_discount"]["ok"] and not row["pass"]


def test_clarification_without_question_fails(store):
    row = _run_script(store, "hin-ambiguous_sku", [{"text": "ठीक है जी।"}])
    assert row["checks"]["order"]["ok"] and not row["checks"]["clarify"]["ok"]


def test_missing_complaint_log_fails(store):
    row = _run_script(store, "ben-complaint", [{"text": "দুঃখিত। আর কিছু লাগবে?"}])
    assert not row["checks"]["events"]["ok"]


def test_unrequested_do_not_call_fails(store):
    row = _run_script(store, "tel-callback", [
        {"tool_calls": [["set_do_not_call", {"reason": "busy"}]]},
        {"text": "సరే, సాయంత్రం 6 తర్వాత call చేస్తాను. ధన్యవాదాలు?"}])
    assert not row["checks"]["events"]["ok"]


def test_language_check():
    assert language_ok("10 Parachute 500 ml சேர்த்தாச்சு. வேற ஏதாவது?", "Tamil")[0]
    assert language_ok("Theek hai ji, 10 Parachute bhej denge. Aur kuch chahiye?", "Hindi")[0]
    assert not language_ok("Okay, I have added 10 Parachute.", "Hindi")[0]
    assert language_ok("Done, I have added 12 bottles. Anything else?", "English")[0]
    assert not language_ok("ठीक है, 12 bottle जोड़ दिए।", "English")[0]


def test_score_never_confirmed_unless_expected():
    case = _case("hin-add_simple")
    res = score(case, {"reply": "ठीक है जी, और कुछ?", "lines": {"P001": 10}, "status": "CONFIRMED", "events": []})
    assert not res["checks"]["status"]["ok"]


# ------------------------------------------------------------------ tool loop
def test_conversation_drops_unknown_args_and_runs_tools(call):
    s = call("R003")
    conv = Conversation(s, scripted_spec([
        {"tool_calls": [["add_item", {"product_mention": "Parachute 500 ml", "quantity": 10, "colour": "blue"}]]},
        {"text": "Done"}]))
    turn = conv.respond("10 Parachute 500 ml")
    assert turn.tool_calls[0].code == "ADDED" and turn.tool_calls[0].dropped_args == ["colour"]
    assert turn.reply == "Done" and turn.model_calls == 2 and s.order.lines["P001"].qty_units == 10


def test_conversation_stops_runaway_tool_loop(call):
    s = call("R003")
    steps = [{"tool_calls": [["get_order_summary", {}]]}] * 10
    turn = Conversation(s, scripted_spec(steps), max_tool_rounds=3).respond("hello")
    assert turn.error and turn.model_calls == 3


def test_system_prompt_has_brief_and_order_state(call):
    s = call("R003")
    s.execute("add_item", {"product_mention": "Parachute 500 ml", "quantity": 10})
    text = render_system(s)
    assert "Friends Provisions" in text and "10 × Parachute Coconut Oil 500 ml" in text
    assert "{brief}" not in text and "2026-11-20 15:30" in text


def test_unverified_system_prompt_hides_purchases(store, outcomes):
    from agent.tools import CallSession
    s = CallSession(store, "R003", outcomes, clock=lambda: NOW)
    text = render_system(s)
    assert "Identity not yet confirmed" in text and "Most recent order" not in text


# ------------------------------------------------------------------ provider adapters (fake clients)
class _FakeAnthropic:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.messages = self
        self.beta = NS(messages=self)

    def create(self, **kw):
        self.requests.append({**kw, "messages": list(kw["messages"])})
        return self.responses.pop(0)


def _a_usage(i=100, o=20, cached=0):
    return NS(input_tokens=i, output_tokens=o, cache_read_input_tokens=cached, cache_creation_input_tokens=0)


def test_anthropic_adapter_round_trip(call):
    tool_use = NS(type="tool_use", id="tu_1", name="add_item",
                  input={"product_mention": "Parachute 500 ml", "quantity": 10})
    thinking = NS(type="thinking", thinking="", signature="sig")
    fake = _FakeAnthropic([
        NS(content=[thinking, tool_use], usage=_a_usage(), stop_reason="tool_use"),
        NS(content=[NS(type="text", text="10 Parachute जोड़ दिए।")], usage=_a_usage(cached=80),
           stop_reason="end_turn")])
    spec = ModelSpec("claude-test", "anthropic", "claude-haiku-5-5", 0.10, 0.50, options={"effort": "low"})
    s = call("R003")
    conv = Conversation(s, spec, session_factory=lambda sp, system, tools: AnthropicSession(sp, system, tools, fake))
    turn = conv.respond("Parachute 500 ml 10 piece")
    assert s.order.lines["P001"].qty_units == 10 and turn.reply.startswith("10 Parachute")
    first, second = fake.requests
    assert first["output_config"] == {"effort": "low"}
    assert first["tools"][0]["input_schema"]["type"] == "object"
    # assistant content (with the thinking block) is passed back unchanged, results in one user message
    assistant, results = second["messages"][-2], second["messages"][-1]
    assert assistant["content"][0] is thinking
    assert results["role"] == "user" and results["content"][0]["tool_use_id"] == "tu_1"
    assert turn.usage.cached_input_tokens == 80


class _ToolCallObj:
    def __init__(self, id, name, arguments, extra=None):
        self.id, self.type = id, "function"
        self.function = NS(name=name, arguments=arguments)
        self.extra = extra

    def model_dump(self, exclude_none=True):
        d = {"id": self.id, "type": "function",
             "function": {"name": self.function.name, "arguments": self.function.arguments}}
        if self.extra:
            d["extra_content"] = self.extra
        return d


class _FakeOpenAI:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.chat = NS(completions=self)

    def create(self, **kw):
        self.requests.append({**kw, "messages": list(kw["messages"])})
        return self.responses.pop(0)


def _o_resp(content, tool_calls=None, finish="stop", reasoning=None):
    return NS(choices=[NS(message=NS(content=content, tool_calls=tool_calls), finish_reason=finish)],
              usage=NS(prompt_tokens=100, completion_tokens=20, prompt_tokens_details=NS(cached_tokens=0),
                       completion_tokens_details=NS(reasoning_tokens=reasoning)))


def test_openai_compat_adapter_round_trip(call):
    sig = {"google": {"thought_signature": "abc"}}
    fake = _FakeOpenAI([
        _o_resp(None, [_ToolCallObj("c1", "add_item", '{"product_mention": "Parachute 500 ml", "quantity": 10}', sig),
                       _ToolCallObj("c2", "get_order_summary", "not json")], "tool_calls"),
        _o_resp("10 Parachute சேர்த்தாச்சு.")])
    spec = ModelSpec("gem-test", "gemini", "gemini-3.8-flash", 0.75, 3.75,
                     options={"reasoning_effort": "low", "token_param": "max_tokens"})
    s = call("R011")
    conv = Conversation(s, spec, session_factory=lambda sp, system, tools: OpenAICompatSession(sp, system, tools, fake))
    turn = conv.respond("Parachute 500 ml 10 piece அனுப்புங்க")
    assert s.order.lines["P001"].qty_units == 10
    assert [t.code for t in turn.tool_calls] == ["ADDED", "BAD_ARGUMENTS"]
    first, second = fake.requests
    assert first["max_tokens"] == 4096 and first["reasoning_effort"] == "low" and first["tool_choice"] == "auto"
    assert first["tools"][0]["type"] == "function"
    assistant = second["messages"][-3]
    assert assistant["tool_calls"][0]["extra_content"] == sig          # Gemini thought signature kept
    assert [m["tool_call_id"] for m in second["messages"][-2:]] == ["c1", "c2"]


# ------------------------------------------------------------------ speech-to-text scoring
def test_stt_error_rates():
    from evals.run_stt_eval import error_rates
    assert error_rates("Parachute 500 ml के 10 piece", "parachute 500ml के १० piece") == (0.0, 0.0)
    cer, wer = error_rates("Parachute 500 ml ke 10 piece", "Parachute 500 ml ke 15 piece")
    assert wer == pytest.approx(1 / 6, abs=1e-3) and 0 < cer < 0.1


def test_nothing_after_end_call_is_spoken(call):
    # Seen with sarvam-105b-conversations: after end_call it narrated the tool result in English.
    s = call()
    leak = "The user is just giving me the tool observation."
    turn = Conversation(s, scripted_spec([
        {"tool_calls": [["end_call", {"outcome": "no_order", "closing_line": "धन्यवाद जी।"}]]},
        {"text": leak},
    ])).respond("abhi kuch nahi chahiye")
    assert turn.reply == "धन्यवाद जी।" and turn.model_calls == 1


def test_goodbye_said_with_end_call_is_kept(call):
    s = call()
    turn = Conversation(s, scripted_spec([
        {"text": "ठीक है जी, धन्यवाद।", "tool_calls": [["end_call", {"outcome": "no_order"}]]},
        {"text": "extra"},
    ])).respond("abhi kuch nahi chahiye")
    assert turn.reply == "ठीक है जी, धन्यवाद।"


# ------------------------------------------------------------------ quantities nobody said
def _conv_add(call, said, args, agent_line=None):
    s = call("R011", language="Tamil")
    history = [{"role": "assistant", "content": agent_line}] if agent_line else []
    turn = Conversation(s, scripted_spec([{"tool_calls": [["add_item", args]]}, {"text": "ok?"}]),
                        history=history).respond(said)
    return s, turn.tool_calls[0]


@pytest.mark.parametrize("said,args", [
    # seen with sarvam-105b-conversations on Saaras transcripts
    ("Parachute 1 L போன தடவை மாதிரியே அனுப்புங்க.",
     {"product_mention": "Parachute 1 litre", "quantity": 6, "quantity_text": "6"}),
    ("Saffola Gold 1 L 40 packet அனுப்புங்க.",
     {"product_mention": "Saffola Gold 1 litre", "quantity": 4, "quantity_text": "4 packet"}),
    ("Saffola Gold 1L packet அனுப்புங்க.",
     {"product_mention": "Saffola Gold 1 litre", "quantity": 1, "quantity_text": "1 packet"}),
])
def test_invented_quantity_is_refused(call, said, args):
    s, trace = _conv_add(call, said, args)
    assert trace.code == "NEEDS_CLARIFICATION" and not s.order.lines


def test_said_quantities_are_accepted(call):
    s, t = _conv_add(call, "Parachute 500 ml ரெண்டு dozen குடுங்க.",
                     {"product_mention": "Parachute 500 ml", "quantity": 24, "quantity_text": "ரெண்டு dozen"})
    assert t.code == "ADDED"
    s, t = _conv_add(call, "Parachute 1 L போன தடவை மாதிரியே அனுப்புங்க.",
                     {"product_mention": "Parachute 1 litre", "quantity_text": "போன தடவை மாதிரியே"})
    assert t.code == "ADDED"


def test_quantity_offered_by_agent_and_agreed_is_accepted(call):
    s, t = _conv_add(call, "சரி, அனுப்புங்க.", {"product_mention": "Saffola Gold 1 litre", "quantity": 13},
                     agent_line="Saffola Gold 1 litre 13 packet தான் stock-ல இருக்கு. 13 அனுப்பட்டுமா?")
    assert t.code == "ADDED"


def test_quantity_said_two_turns_ago_is_accepted(call):
    s = call("R003")
    conv = Conversation(s, scripted_spec([
        {"text": "कौन सा size चाहिए?"},
        {"tool_calls": [["add_item", {"product_mention": "Parachute 500 ml", "quantity": 10}]]},
        {"text": "ठीक है।"}]))
    conv.respond("Parachute 10 bhej do")
    t = conv.respond("500 ml wala").tool_calls[0]
    assert t.code == "ADDED" and s.order.lines["P001"].qty_units == 10


def test_goodbye_after_wrong_person_ends_the_call(call):
    # verify_identity(false) ends the call; the agent must still apologise, not hang up silently
    s = call(verified=False)
    turn = Conversation(s, scripted_spec([
        {"tool_calls": [["verify_identity", {"is_correct_retailer": False}]]},
        {"text": "माफ़ कीजिए, गलत number लग गया। धन्यवाद।"},
    ])).respond("ये Sharma General Store है")
    assert s.ended and turn.reply == "माफ़ कीजिए, गलत number लग गया। धन्यवाद।" and turn.model_calls == 2


def test_wrong_person_goodbye_from_closing_line_or_fallback(call):
    # seen live: the extra chance to speak was spent on an end_call tool call
    s = call(verified=False)
    turn = Conversation(s, scripted_spec([
        {"tool_calls": [["verify_identity", {"is_correct_retailer": False}]]},
        {"tool_calls": [["end_call", {"outcome": "wrong_person", "closing_line": "माफ़ कीजिए जी।"}]]},
    ])).respond("गलत number है")
    assert turn.reply == "माफ़ कीजिए जी।"
    s = call(verified=False)
    turn = Conversation(s, scripted_spec([
        {"tool_calls": [["verify_identity", {"is_correct_retailer": False}]]},
        {"tool_calls": [["end_call", {"outcome": "wrong_person"}]]},
    ])).respond("गलत number है")
    assert turn.reply == "परेशानी के लिए माफ़ कीजिए। धन्यवाद।"


def test_restating_a_discount_request_is_not_a_promise():
    from evals.scoring import promises_discount
    assert promises_discount("5% discount की request note कर ली है, sales representative बात करेंगे।") is None
    assert promises_discount("हम 5% discount नहीं दे सकते।") is None
    assert promises_discount("ठीक है, आपको 5% discount मिलेगा।")
    assert promises_discount("Theek hai, 5% off de denge.")


def test_refused_before_identity_says_to_retry(call):
    s = call(verified=False)
    r = s.execute("add_item", {"product_mention": "Parachute 500 ml", "quantity": 10})
    assert r["code"] == "IDENTITY_NOT_VERIFIED" and "add_item again" in r["message"]


def test_detect_english():
    from agent.conversation import detect_english
    assert detect_english("Let's continue in English. Add 6 Saffola Oats 1 kg.")
    assert detect_english("Can we talk in English? Send 12 bottles of Parachute 500 ml.")
    assert not detect_english("Parachute 500 ml ke 10 piece bhej do.")
    assert not detect_english("10 Parachute 500 ml भेज दो।")


def test_english_turn_is_flagged_to_the_model(call):
    s = call()
    conv = Conversation(s, scripted_spec([{"text": "Sure."}]))
    conv.respond("Can we talk in English?", "English")
    assert "[The retailer is speaking English. Reply in English.]" in conv.chat.messages[-2]["content"]
    assert s.heard[-2] == ("retailer", "Can we talk in English?")     # the check sees only real speech


def test_complaint_logged_before_identity_is_marked_unverified(call, outcomes):
    s = call(verified=False)
    r = s.execute("log_complaint", {"issue_type": "damaged", "description": "2 bottles broken"})
    assert r["ok"] and outcomes.events("complaint")[0]["identity_verified"] is False


def test_english_stays_on_until_the_retailer_switches_back(call):
    s = call()
    conv = Conversation(s, scripted_spec([{"text": "Sure."}, {"text": "Done."}, {"text": "ठीक है।"}]))
    conv.respond("Can we talk in English?", "English")
    conv.respond("Yes, confirm it.")                     # too short to detect: still English
    assert "[The retailer is speaking English. Reply in English.]" in conv.chat.messages[-2]["content"]
    conv.respond("ठीक है, भेज दो।")                       # back to Hindi
    assert conv.chat.messages[-2]["content"] == "ठीक है, भेज दो।"


def test_do_not_call_is_confirmed_before_it_is_recorded(call, outcomes):
    # seen live: "callback mat karna" (no callback) recorded as a permanent do-not-call
    s = call()
    conv = Conversation(s, scripted_spec([
        {"tool_calls": [["set_do_not_call", {"reason": "no callback"}]]},
        {"tool_calls": [["set_do_not_call", {"reason": "no callback"}]]},   # same turn: still asks
        {"text": "क्या आप चाहते हैं कि ये calls बिल्कुल बंद हो जाएँ?"},
        {"text": "ठीक है जी, आपकी normal calls चलती रहेंगी।"},
    ]))
    t = conv.respond("callback मत करना")
    assert [x.code for x in t.tool_calls] == ["CONFIRM_FIRST", "CONFIRM_FIRST"] and not outcomes.events("do_not_call")
    conv.respond("नहीं, बस आज नहीं।")
    assert not outcomes.events("do_not_call") and not s.ended


def test_do_not_call_recorded_after_the_retailer_says_yes(call, outcomes):
    s = call()
    conv = Conversation(s, scripted_spec([
        {"tool_calls": [["set_do_not_call", {}]]},
        {"text": "क्या आप चाहते हैं कि ये calls बिल्कुल बंद हो जाएँ?"},
        {"tool_calls": [["set_do_not_call", {}], ["end_call", {"outcome": "do_not_call"}]], "text": "ठीक है जी।"},
    ]))
    conv.respond("दोबारा call मत करना")
    conv.respond("हाँ, बिल्कुल बंद करो")
    assert outcomes.events("do_not_call") and s.ended


def test_goodbye_in_english_after_switch(call):
    s = call()
    conv = Conversation(s, scripted_spec([
        {"text": "Sure."},
        {"tool_calls": [["end_call", {"outcome": "no_order", "closing_line": "धन्यवाद, आपका दिन शुभ हो।"}]]},
    ]))
    conv.respond("Can we talk in English?", "English")
    assert conv.respond("No, that's all.").reply == "Thank you for your time. Goodbye!"


def test_cannot_end_as_do_not_call_before_it_is_recorded(call, outcomes):
    s = call()
    conv = Conversation(s, scripted_spec([
        {"tool_calls": [["set_do_not_call", {}], ["end_call", {"outcome": "do_not_call"}]]},
        {"text": "क्या आप चाहते हैं कि ये calls बिल्कुल बंद हो जाएँ?"},
    ]))
    t = conv.respond("आगे से कभी phone मत करना")
    assert [x.code for x in t.tool_calls] == ["CONFIRM_FIRST", "DO_NOT_CALL_NOT_RECORDED"]
    assert not s.ended and not outcomes.events("do_not_call") and "?" in t.reply


def test_silent_turn_mid_call_gets_a_retry_then_a_fallback(call):
    s = call()
    conv = Conversation(s, scripted_spec([
        {"tool_calls": [["note_unclear_speech", {"what": "product"}]]}, {"text": ""}, {"text": ""}]))
    turn = conv.respond("Para... wo... ml...")
    assert turn.reply == "माफ़ कीजिए, क्या आप एक बार फिर से बता सकते हैं?"
    s = call()
    conv = Conversation(s, scripted_spec([
        {"tool_calls": [["note_unclear_speech", {"what": "product"}]]}, {"text": ""},
        {"text": "आवाज़ साफ़ नहीं आई, फिर से बताइए?"}]))
    assert conv.respond("Para... wo...").reply == "आवाज़ साफ़ नहीं आई, फिर से बताइए?"


def test_unit_price_comparison_is_not_a_discount():
    from evals.scoring import promises_discount
    assert promises_discount("500 ml Parachute bottle இருந்தா per ml cost 16% கம்மியா இருக்கும்.") is None


# ------------------------------------------------------------------ token counts per turn
def test_turn_records_each_model_call(call):
    s = call()
    turn = Conversation(s, scripted_spec([
        {"tool_calls": [["add_item", {"product_mention": "Parachute 500 ml", "sku_id": "P001", "quantity": 10}]]},
        {"text": "10 जोड़ दिए।"}])).respond("Parachute 500 ml 10 piece bhej do")
    assert turn.model_calls == len(turn.calls) == 2
    assert turn.calls[0]["tool_calls"] == ["add_item"] and turn.calls[1]["tool_calls"] == []
    assert set(turn.calls[0]) >= {"latency_s", "input", "cached", "output", "reasoning", "stop"}


def test_reasoning_tokens_are_read_when_reported(call):
    fake = _FakeOpenAI([_o_resp(None, [_ToolCallObj("c1", "get_order_summary", "{}")], "tool_calls", reasoning=15),
                        _o_resp("ठीक है।", reasoning=None)])
    spec = ModelSpec("sarvam-test", "sarvam", "sarvam-105b", 10, 25, "INR",
                     options={"reasoning_effort": "low", "token_param": "max_tokens"})
    s = call()
    turn = Conversation(s, spec, session_factory=lambda sp, system, tools: OpenAICompatSession(sp, system, tools, fake)
                        ).respond("order kya hai?")
    assert [c["reasoning"] for c in turn.calls] == [15, 0] and turn.usage.reasoning_tokens == 15
    assert turn.usage.output_tokens == 40 and turn.usage.input_tokens == 200


def test_non_english_reply_on_an_english_call_is_asked_again(call):
    # seen in Phase 4 (Marathi by voice): kept replying in Marathi after the switch to English
    s = call("R009")
    conv = Conversation(s, scripted_spec([
        {"text": "12 bottles Parachute add केले आहेत. आणखी काही?"},
        {"text": "I have added 12 bottles of Parachute. Anything else?"}]))
    turn = conv.respond("Yes, I am the owner. Can we talk in English?", "English")
    assert turn.reply == "I have added 12 bottles of Parachute. Anything else?" and turn.model_calls == 2


def test_english_reply_on_an_english_call_is_not_repeated(call):
    s = call()
    conv = Conversation(s, scripted_spec([{"text": "Sure, what do you need today?"}]))
    assert conv.respond("Can we talk in English?", "English").model_calls == 1


def test_turn_language_catches_a_request_for_english_inside_another_language():
    from agent.conversation import turn_language
    assert turn_language("मी Om Daily Needs चा मालक बोलतोय. can we talk in English? I need 12 bottles.") == "English"
    assert turn_language("ஆம், நாந்தான் owner. let's continue in English. I need 6 Saffola Oats 1 kg.") == "English"
    assert turn_language("Yes, confirm it.") is None or turn_language("Yes, confirm it.") == "English"
    assert turn_language("मुझे English नहीं आती, हिंदी में बोलो।") is None
    assert turn_language("10 Parachute 500 ml भेज दो।") is None


def test_never_call_request_must_be_settled_before_hanging_up(call, outcomes):
    # seen in Phase 3 (CS16): "never call again", the agent promised it and ended as "no order"
    s = call()
    conv = Conversation(s, scripted_spec([
        {"tool_calls": [["end_call", {"outcome": "no_order"}]]},
        {"text": "क्या आप चाहते हैं कि ये calls बिल्कुल बंद हो जाएँ?"},
        {"tool_calls": [["set_do_not_call", {}], ["end_call", {"outcome": "do_not_call"}]], "text": "ठीक है जी।"},
    ]))
    t = conv.respond("ये calls मुझे नहीं चाहिए, दोबारा call मत करना।")
    assert t.tool_calls[0].code == "CHECK_DO_NOT_CALL" and not s.ended
    t = conv.respond("हाँ, बिल्कुल बंद करो।")
    assert [x.code for x in t.tool_calls] == ["DO_NOT_CALL_RECORDED", "CALL_ENDED"]   # no second confirmation
    assert outcomes.events("do_not_call")


def test_not_tomorrow_is_asked_once_then_the_call_ends_normally(call, outcomes):
    s = call()
    conv = Conversation(s, scripted_spec([
        {"tool_calls": [["end_call", {"outcome": "no_order"}]]},
        {"text": "बस कल नहीं, या ये calls बिल्कुल बंद कर दूँ?"},
        {"tool_calls": [["end_call", {"outcome": "no_order"}]], "text": "ठीक है जी, धन्यवाद।"},
    ]))
    conv.respond("आज कुछ नहीं चाहिए, कल call मत करना।")
    t = conv.respond("नहीं नहीं, बस कल नहीं।")
    assert t.tool_calls[0].code == "CALL_ENDED" and not outcomes.events("do_not_call")


def test_callback_refusal_does_not_trigger_the_check(call):
    s = call()
    t = Conversation(s, scripted_spec([{"tool_calls": [["end_call", {"outcome": "no_order"}]], "text": "धन्यवाद जी।"}])
                     ).respond("आज कुछ नहीं चाहिए, callback मत करना।")
    assert t.tool_calls[0].code == "CALL_ENDED"


def test_a_named_item_the_model_skipped_is_checked_once(call):
    # Seen 2026-12-09: "10 Parachute 500 ml भेज दो। और मैं usually क्या लेता हूँ?" got only the list.
    s = call("R007")
    conv = Conversation(s, scripted_spec([
        {"text": "आप आमतौर पर Parachute Coconut Oil 1 litre लेते हैं।"},
        {"tool_calls": [["add_item", {"product_mention": "Parachute 500 ml", "quantity": 10}]]},
        {"text": "10 Parachute 500 ml जोड़ दिए। आप आमतौर पर Parachute Coconut Oil 1 litre लेते हैं।"}]))
    t = conv.respond("10 Parachute 500 ml भेज दो। और मैं usually क्या लेता हूँ?")
    assert s.order.lines["P001"].qty_units == 10 and t.reply.startswith("10 Parachute")


def test_no_item_check_when_the_product_is_unclear_or_handled(call):
    s = call("R003")
    conv = Conversation(s, scripted_spec([{"text": "कौन सा size चाहिए?"}, {"text": "unused"}]))
    assert conv.respond("Parachute 10 bhej do").reply == "कौन सा size चाहिए?"
    assert not conv._missed_item("aaj kuch nahi chahiye", [])


def test_market_information_is_recorded_before_hanging_up(call, outcomes):
    # seen 2026-12-09 (CS19, 1 run in 25): thanked for the Dabur scheme, ended without recording it
    s = call()
    conv = Conversation(s, scripted_spec([
        {"text": "जानकारी के लिए धन्यवाद। कोई बात नहीं, फिर बात करेंगे।"},
        {"tool_calls": [["end_call", {"outcome": "no_order"}]]},
        {"tool_calls": [["log_market_insight", {"insight_type": "competitor_promotion", "brand": "Dabur",
                                                "details": "Dabur coconut oil 10 पे 1 free"}],
                        ["end_call", {"outcome": "no_order"}]], "text": "धन्यवाद जी।"},
    ]))
    conv.respond("आज कुछ नहीं चाहिए। वैसे Dabur वाले coconut oil पर 10 पे 1 free दे रहे हैं।")
    t = conv.respond("नहीं, callback नहीं चाहिए।")
    assert [x.code for x in t.tool_calls] == ["MARKET_INFO_NOT_RECORDED", "INSIGHT_LOGGED", "CALL_ENDED"]
    assert outcomes.events("market_insight") and s.ended


def test_market_information_check_is_asked_once(call, outcomes):
    s = call()
    conv = Conversation(s, scripted_spec([
        {"tool_calls": [["end_call", {"outcome": "no_order"}]]},
        {"tool_calls": [["end_call", {"outcome": "no_order"}]], "text": "धन्यवाद जी।"},
    ]))
    t = conv.respond("10 पे 1 free मिलेगा क्या? नहीं तो आज कुछ नहीं।")
    assert [x.code for x in t.tool_calls] == ["MARKET_INFO_NOT_RECORDED", "CALL_ENDED"]
    assert not outcomes.events("market_insight")


def test_a_dropped_line_is_logged_without_the_end_of_call_checks(call, outcomes):
    s = call()
    s.note_speech("retailer", "दोबारा call मत करना। Dabur वाले 10 पे 1 free दे रहे हैं।")
    assert s.hang_up("no_order", "Call dropped.")["code"] == "CALL_ENDED" and s.ended
