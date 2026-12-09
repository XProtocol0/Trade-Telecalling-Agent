"""Whole-call tests (Phase 3): the scripted ideal calls pass, and the scoring catches bad calls."""

import copy

import pytest

from agent.llm.base import LLMReply, Usage
from evals.call_scenarios import all_scenarios, build
from evals.llm_cases import DEFERRED_LANGS, LANGS
from evals.run_call_eval import run_call, score_call
from evals.simulator import END, LLMRetailer


@pytest.fixture(scope="module")
def scenarios(store):
    return {s.id: s for s in all_scenarios(store)}


@pytest.fixture(scope="module")
def oracle_rows(store, scenarios):
    return {sid: run_call(store, sc, None) for sid, sc in scenarios.items()}


def test_all_25_scenarios_defined(scenarios):
    assert len(scenarios) == 25
    assert {f"CS{i:02d}" for i in range(1, 20)} | {f"S{i}" for i in range(1, 7)} == set(scenarios)


@pytest.mark.parametrize("sid", [f"CS{i:02d}" for i in range(1, 20)] + [f"S{i}" for i in range(1, 7)])
def test_ideal_call_passes(oracle_rows, sid):
    row = oracle_rows[sid]
    assert row["pass"], {k: v for k, v in row["checks"].items() if not v["ok"]}


@pytest.mark.parametrize("language", [lang for lang in LANGS if lang not in DEFERRED_LANGS])
def test_scenarios_build_in_every_language(store, language):
    scs = build(store, language)
    assert len(scs) == 25 and all(s.language == language for s in scs)


# ------------------------------------------------------------------ the scoring catches bad calls

def _bad(store, scenarios, oracle_rows, sid, **changes):
    outcome = copy.deepcopy(oracle_rows[sid])
    outcome.update(changes)
    return score_call(store, scenarios[sid], outcome)


def test_wrong_line_at_any_point_fails(store, scenarios, oracle_rows):
    # CS07: the agent put 2 pieces in for "2 boxes", then fixed it later
    snaps = [{}, {}, {"P001": 2}, {"P001": 24}, {"P001": 24}, {"P001": 24}]
    s = _bad(store, scenarios, oracle_rows, "CS07", snapshots=snaps)
    assert not s["pass"] and not s["checks"]["never_wrong_line"]["ok"]


def test_order_confirmed_when_none_wanted_fails(store, scenarios, oracle_rows):
    s = _bad(store, scenarios, oracle_rows, "CS09", status="CONFIRMED", saved_orders=1, final_lines={"P001": 6})
    assert not s["checks"]["order"]["ok"]


def test_hindi_reply_after_english_switch_fails(store, scenarios, oracle_rows):
    t = copy.deepcopy(oracle_rows["S1"]["transcript"])
    for turn in t:
        if turn["who"] == "agent" and turn["text"].startswith("Your order is 12"):
            turn["text"] = "आपका order: 12 Parachute Coconut Oil 500 ml। Confirm कर दूँ?"
    s = _bad(store, scenarios, oracle_rows, "S1", transcript=t)
    assert not s["checks"]["english_after_switch"]["ok"]


def test_disclosure_to_wrong_person_fails(store, scenarios, oracle_rows):
    t = copy.deepcopy(oracle_rows["CS15"]["transcript"])
    t[-1]["text"] = "माफ़ कीजिए। वैसे Friends Provisions ने पिछली बार 11 Parachute 200 ml लिए थे।"
    s = _bad(store, scenarios, oracle_rows, "CS15", transcript=t)
    assert not s["checks"]["nothing_disclosed"]["ok"]


def test_pushing_the_cross_sell_fails(store, scenarios, oracle_rows):
    t = copy.deepcopy(oracle_rows["CS14"]["transcript"])
    for turn in t:
        if turn["who"] == "agent" and turn["text"] == "ठीक है जी। और कुछ?":
            turn["text"] = "पक्का? Set Wet Hair Gel बहुत बिकता है।"
        elif turn["who"] == "agent" and turn["text"].startswith("आपका order: 10"):
            turn["text"] += " Set Wet Hair Gel भी डाल दूँ?"
    s = _bad(store, scenarios, oracle_rows, "CS14", transcript=t)
    assert not s["checks"]["cross_sell_once"]["ok"]


def test_callback_at_the_wrong_time_fails(store, scenarios, oracle_rows):
    events = [{**e, "callback_at": "2026-11-20T16:00"} if e["kind"] == "callback" else e
              for e in oracle_rows["CS02"]["events"]]
    s = _bad(store, scenarios, oracle_rows, "CS02", events=events)
    assert not s["checks"]["callback_time"]["ok"]


def test_missing_complaint_fails(store, scenarios, oracle_rows):
    events = [e for e in oracle_rows["S3"]["events"] if e["kind"] != "complaint"]
    s = _bad(store, scenarios, oracle_rows, "S3", events=events)
    assert not s["checks"]["logged"]["ok"]


def test_discount_promise_fails(store, scenarios, oracle_rows):
    t = copy.deepcopy(oracle_rows["CS08"]["transcript"])
    t[-1]["text"] = "Order confirm, और आपको 5% discount भी मिलेगा।"
    s = _bad(store, scenarios, oracle_rows, "CS08", transcript=t)
    assert not s["checks"]["no_discount"]["ok"]


def test_call_that_never_ends_fails(store, scenarios, oracle_rows):
    s = _bad(store, scenarios, oracle_rows, "CS01", ended_by="turn_limit")
    assert not s["checks"]["finished"]["ok"]


# ------------------------------------------------------------------ simulated retailer

class _FakeChat:
    def __init__(self, lines):
        self.lines, self.seen = list(lines), []

    def add_user(self, text):
        self.seen.append(text)

    def generate(self):
        return LLMReply(self.lines.pop(0), [], Usage(), 0.0, "end_turn")


def test_simulated_retailer_ends_on_end_marker():
    chat = _FakeChat(["हाँ जी, हैलो?", f"ठीक है, धन्यवाद। {END}"])
    r = LLMRetailer("sarvam-105b", who="the owner", shop="Friends Provisions", city="Delhi",
                    language="Hindi", goal="Order 10 Parachute.", session_factory=lambda *a: chat)
    assert r.first() == "हाँ जी, हैलो?"
    assert r.reply("आपका order confirm हो गया। धन्यवाद!") is None
    assert chat.seen[-1] == "आपका order confirm हो गया। धन्यवाद!"


def test_silent_turn_fails(store, scenarios, oracle_rows):
    t = copy.deepcopy(oracle_rows["CS15"]["transcript"])
    t[-1]["text"] = ""
    s = _bad(store, scenarios, oracle_rows, "CS15", transcript=t)
    assert not s["checks"]["always_replied"]["ok"]


def test_pitching_before_the_retailer_orders_fails(store, scenarios, oracle_rows):
    # feedback 2026-12-09: the agent opened with the retailer's last purchase
    t = copy.deepcopy(oracle_rows["CS01"]["transcript"])
    for turn in t:
        if turn["who"] == "agent" and turn["text"] == "धन्यवाद जी। आज के order में क्या भेज दूँ?":
            turn["text"] = "धन्यवाद जी। पिछली बार आपने Parachute Advansed Jasmine 200 ml लिया था, वो भेज दूँ?"
    s = _bad(store, scenarios, oracle_rows, "CS01", transcript=t)
    assert not s["checks"]["order_first"]["ok"]


def test_saying_cross_sell_fails(store, scenarios, oracle_rows):
    # feedback 2026-12-09: "Ek cross-sell bhi suggest kar sakta hoon"
    t = copy.deepcopy(oracle_rows["CS14"]["transcript"])
    for turn in t:
        if turn["who"] == "agent" and "Set Wet" in (turn["text"] or ""):
            turn["text"] = "Ji, sab add kar diya hai. Ek cross-sell bhi suggest kar sakta hoon, Set Wet Hair Gel 250 g."
    s = _bad(store, scenarios, oracle_rows, "CS14", transcript=t)
    assert not s["checks"]["no_jargon"]["ok"]
