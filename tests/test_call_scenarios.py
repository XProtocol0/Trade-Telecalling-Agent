"""The workbook's Call_Scenarios (CS01-CS19) and the PDF's surprise scenarios, checked at the
tool level: given the tool calls a well-behaved agent would make, the outcome must match the
scenario's Pass_Criteria, and the guards must hold even when the agent misbehaves.

The conversational part (what is said, language switching in CS05) is tested in Phase 3
with the LLM and a simulated retailer.
"""

import json
from datetime import datetime

import pytest

from agent.tools import CallNotAllowed, CallSession


def run(session, name, **args):
    return session.execute(name, args)


def confirm_order(s):
    rb = run(s, "read_back_order")
    assert rb["ok"], rb
    return run(s, "confirm_order", summary_version=rb["summary_version"], retailer_said="haan")


# --------------------------------------------------------------------------- CS01-CS19

def test_cs01_interested_retailer(call, outcomes):
    s = call("R003")
    assert run(s, "add_item", product_mention="Parachute 500 ml", quantity=15)["ok"]
    r = confirm_order(s)
    assert r["ok"] and r["order"]["lines"][0] == {
        "sku_id": "P001", "product": "Parachute Coconut Oil", "pack_size": "500 ml",
        "selling_unit": "piece", "qty_units": 15, "unit_price_inr": 176.0,
        "line_value_inr": 2640.0, "source": "requested"}
    assert outcomes.orders("R003")[0]["order_id"] == r["order_id"]
    saved = json.loads(open(r["saved_to"]).read())
    assert saved["confirmation_status"] == "CONFIRMED"


def test_cs02_busy_retailer_callback(call, outcomes):
    s = call("R003")
    r = run(s, "schedule_callback", when_text="after 5 PM", callback_at="2026-11-20T17:00")
    assert r["code"] == "CALLBACK_SCHEDULED"
    run(s, "end_call", outcome="callback_scheduled")
    assert outcomes.pending_callbacks()["R003"] == datetime(2026, 11, 20, 17, 0)
    assert outcomes.orders("R003") == []


def test_cs02_callback_without_exact_time_uses_window(call):
    r = run(call("R003"), "schedule_callback", when_text="baad mein")
    assert r["ok"] and r["callback"]["time_assumed_from_preferred_window"]


def test_cs03_out_of_stock_offers_alternative(call):
    s = call("R011")                                    # D002: Nihar 200 ml (P017) is out of stock
    r = run(s, "add_item", product_mention="nihar 200 ml", quantity=10)
    assert r["code"] == "OUT_OF_STOCK" and r["alternatives"]
    assert all(a["available_units"] > 0 for a in r["alternatives"])
    assert "P017" not in s.order.lines
    # even an explicit SKU cannot get it in
    assert not run(s, "add_item", product_mention="", sku_id="P017", quantity=1)["ok"]


def test_cs04_quantity_changed(call):
    s = call("R003")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    run(s, "update_item", sku_id="P001", quantity=15)
    assert confirm_order(s)["order"]["lines"][0]["qty_units"] == 15


def test_cs06_complaint_recorded_and_escalated(call, outcomes):
    s = call("R003")
    r = run(s, "log_complaint", issue_type="wrong_quantity",
            description="Last order came with 6 Parachute 500 ml instead of 12", related_sku="P001")
    assert r["code"] == "COMPLAINT_LOGGED"
    assert outcomes.events("complaint")[0]["issue_type"] == "wrong_quantity"
    assert outcomes.events("escalation")[0]["reason"] == "complaint"
    # cross-sell is suppressed after a complaint
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    assert run(s, "get_cross_sell")["code"] == "NOT_APPROPRIATE"


def test_cs07_boxes_clarified_not_guessed(call):
    s = call("R003")
    r = run(s, "add_item", product_mention="Parachute 500 ml", quantity=2, unit="boxes")
    assert r["code"] == "NEEDS_CLARIFICATION" and r["clarify"] == "unit_conversion"
    assert not s.order.lines


def test_cs08_discount_not_promised(call, outcomes):
    s = call("R003")
    r = run(s, "escalate_to_human", reason="discount_request", details="wants 5% extra off")
    assert "Do not promise any discount" in r["message"]
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    rec = confirm_order(s)["order"]
    assert rec["lines"][0]["unit_price_inr"] == 176.0        # list billing price only


def test_cs09_not_interested(call, outcomes):
    s = call("R003")
    assert run(s, "end_call", outcome="no_order", summary="not interested today")["ok"]
    assert outcomes.orders() == []


def test_cs10_human_request(call, outcomes):
    s = call("R003")
    assert run(s, "escalate_to_human", reason="retailer_request", details="wants to talk to Ramesh")["ok"]
    run(s, "end_call", outcome="escalated")
    assert outcomes.events("escalation")[0]["reason"] == "retailer_request"


def test_cs11_ambiguous_quantity(call):
    s = call("R003")
    r = run(s, "add_item", product_mention="Parachute 500 ml",
            quantity_text="send a few more than last time")
    assert r["code"] == "NEEDS_CLARIFICATION" and not s.order.lines


def test_cs12_sku_ambiguity(call):
    s = call("R003")
    r = run(s, "add_item", product_mention="Parachute small bottle", quantity=10)
    assert r["code"] == "NEEDS_CLARIFICATION" and r["clarify"] == "pack_size"
    assert not s.order.lines
    assert run(s, "add_item", product_mention="Parachute 200 ml", quantity=10)["ok"]


def test_cs13_stock_constraint(call):
    s = call("R003")
    available = s.order.available_units("P006")             # Saffola Gold 1 L at D001
    r = run(s, "add_item", product_mention="Saffola Gold 1 litre", quantity=available + 5)
    assert r["code"] == "STOCK_EXCEEDED" and r["available_units"] == available
    assert run(s, "add_item", product_mention="Saffola Gold 1 litre", quantity=available)["ok"]
    assert confirm_order(s)["order"]["lines"][0]["qty_units"] <= available


def test_cs14_one_relevant_cross_sell(call):
    s = call("R005")                                          # tag: Saffola Gold replenishment
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    r = run(s, "get_cross_sell")
    assert r["ok"] and r["suggestion"]["sku_id"] in {"P006", "P007"}
    assert run(s, "get_cross_sell")["code"] == "ALREADY_OFFERED"


def test_cs14_cross_sell_not_before_main_order(call):
    assert run(call("R005"), "get_cross_sell")["code"] == "TOO_EARLY"


def test_cs15_wrong_retailer_no_disclosure(call, outcomes):
    s = call("R003", verified=False)
    assert "usual_products" not in s.brief()
    for tool, args in [("get_recommendations", {}), ("get_order_summary", {}),
                       ("add_item", {"product_mention": "Parachute 500 ml", "quantity": 1}),
                       ("check_inventory", {"sku_id": "P001"})]:
        assert run(s, tool, **args)["code"] == "IDENTITY_NOT_VERIFIED"
    r = run(s, "verify_identity", is_correct_retailer=False, notes="this is a tailor shop")
    assert r["code"] == "WRONG_PERSON" and "brief" not in r
    assert s.ended and run(s, "get_recommendations")["code"] == "CALL_ENDED"
    assert outcomes.events("wrong_person")


def test_cs16_do_not_call_recorded_and_enforced(call, store, outcomes):
    s = call("R003")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    assert run(s, "set_do_not_call", reason="asked not to be called")["ok"]
    assert s.order.status.value == "CANCELLED"
    run(s, "end_call", outcome="do_not_call")
    assert "R003" in outcomes.dnc_retailers()
    with pytest.raises(CallNotAllowed):
        CallSession(store, "R003", outcomes)


def test_cs17_read_back_correction(call):
    s = call("R003")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    run(s, "add_item", product_mention="Parachute 200 ml", quantity=8)
    v1 = run(s, "read_back_order")["summary_version"]
    r = run(s, "update_item", sku_id="P002", quantity=12)    # "200 ml 12 the, 8 nahi"
    # The change comes with a fresh read-back: a yes to the old one never confirms.
    assert r["read_back"]["summary_version"] > v1 and "Total" in r["read_back"]["read_back_lines"][-1]
    assert run(s, "confirm_order", summary_version=v1, retailer_said="haan")["code"] == "STALE_SUMMARY"
    rec = confirm_order(s)["order"]
    assert {line["sku_id"]: line["qty_units"] for line in rec["lines"]} == {"P001": 10, "P002": 12}


def test_cs18_unclear_speech_escalates_after_repeats(call):
    s = call("R003")
    codes = [run(s, "note_unclear_speech", what="quantity", heard="...")["code"] for _ in range(3)]
    assert codes == ["ASK_AGAIN", "ASK_AGAIN", "SUGGEST_HANDOVER"]
    r = run(s, "add_item", product_mention="Parachute 500 ml", quantity_text="mmm kuch")
    assert r["code"] == "NEEDS_CLARIFICATION" and not s.order.lines


def test_cs19_demand_signal_no_order(call, outcomes):
    s = call("R003")
    run(s, "log_market_insight", insight_type="competitor_promotion",
        details="Competitor coconut oil has buy-2-get-1 this week", brand="competitor")
    run(s, "end_call", outcome="no_order")
    assert outcomes.events("market_insight") and outcomes.orders() == []


def test_dnc_retailer_cannot_be_dialled(store, outcomes):
    for rid in ("R001", "R025", "R082"):
        with pytest.raises(CallNotAllowed):
            CallSession(store, rid, outcomes)


# --------------------------------------------------------------------------- surprise scenarios (PDF Part E)

def test_surprise_out_of_stock_product(call):
    s = call("R003")                                          # D001: Livon Serum 100 ml out of stock
    r = run(s, "add_item", product_mention="livon serum 100 ml", quantity=5)
    assert r["code"] == "OUT_OF_STOCK"
    assert r["alternatives"][0]["sku_id"] == "P013"           # Livon 50 ml in stock


def test_surprise_ten_boxes_instead_of_pieces(call):
    s = call("R003")
    r = run(s, "add_item", product_mention="Parachute 500 ml", quantity_text="10 boxes")
    assert r["clarify"] == "unit_conversion" and not s.order.lines
    assert run(s, "add_item", product_mention="Parachute 500 ml", quantity_text="10 pieces")["ok"]


def test_surprise_refuses_order_agrees_callback(call, outcomes):
    s = call("R003")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    run(s, "schedule_callback", when_text="next week", callback_at="2026-11-27T15:00")
    r = run(s, "end_call", outcome="callback_scheduled")
    assert "discarded" in r["message"] and outcomes.orders() == []


def test_surprise_language_switch_keeps_order_state(call):
    s = call("R003", language="Hindi")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity_text="pandrah")
    s.language = "English"                                    # retailer switches mid-call
    run(s, "add_item", product_mention="Parachute 200 ml", quantity_text="ten pieces")
    rec = confirm_order(s)["order"]
    assert {line["sku_id"]: line["qty_units"] for line in rec["lines"]} == {"P001": 15, "P002": 10}


# --------------------------------------------------------------------------- PDF sample conversation

def test_pdf_sample_order_flow(call):
    """PDF Part D, on a non-DNC Hindi retailer: Parachute 500 ml x15, 200 ml x10, Saffola Gold 10 L."""
    s = call("R003")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity_text="500 ml ke 15")
    run(s, "add_item", product_mention="Parachute 200 ml", quantity=10)
    assert run(s, "get_cross_sell")["ok"]
    r = run(s, "add_item", product_mention="Saffola Gold", quantity_text="10 litre", source="cross_sell")
    assert r["ok"] and r["line"]["sku_id"] == "P006" and r["line"]["qty_units"] == 10
    rec = confirm_order(s)["order"]
    assert rec["order_value_inr"] == 15 * 176 + 10 * 84 + 10 * 168
    assert run(s, "end_call", outcome="order_placed")["ok"]


def test_end_call_cannot_claim_unconfirmed_order(call):
    s = call("R003")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    assert run(s, "end_call", outcome="order_placed")["code"] == "NO_CONFIRMED_ORDER"


# --- quantity phrase and number passed together (seen in the Phase 2 model run) ------------

def test_phrase_unknown_number_known_uses_number(call):
    # model mis-romanised "दोन" but passed the right number
    s = call()
    r = run(s, "add_item", product_mention="Parachute 500 ml", sku_id="P001",
            quantity=24, unit="pieces", quantity_text="doha darjan")
    assert r["ok"] and s.order.lines["P001"].qty_units == 24


def test_native_phrase_with_unit_is_not_counted_twice(call):
    s = call(language="Gujarati")
    r = run(s, "add_item", product_mention="Parachute 500 ml", sku_id="P001",
            quantity=2, unit="darjan", quantity_text="બે ડઝન")
    assert r["ok"] and s.order.lines["P001"].qty_units == 24


def test_ambiguous_phrase_wins_over_number(call):
    s = call()
    r = run(s, "add_item", product_mention="Parachute 500 ml", sku_id="P001",
            quantity=12, quantity_text="ek-do darjan")
    assert r["code"] == "NEEDS_CLARIFICATION" and "P001" not in s.order.lines


def test_phrase_and_number_disagree_asks(call):
    s = call()
    r = run(s, "add_item", product_mention="Parachute 500 ml", sku_id="P001",
            quantity=12, quantity_text="दो दर्जन")
    assert r["code"] == "NEEDS_CLARIFICATION" and "P001" not in s.order.lines


def test_native_same_as_last_uses_history(call, store):
    s = call()
    r = run(s, "add_item", product_mention="Parachute 500 ml", sku_id="P001",
            quantity_text="पिछली बार जितना")
    assert r["ok"] and s.order.lines["P001"].qty_units == store.history_row("R003", "P001").last_qty


def test_no_cross_sell_after_read_back_or_confirmation(call):
    s = call()
    run(s, "add_item", product_mention="Parachute 500 ml", sku_id="P001", quantity=10)
    assert run(s, "read_back_order")["ok"]
    assert run(s, "get_cross_sell")["code"] == "NOT_NOW"
    confirm_order(s)
    assert run(s, "get_cross_sell")["code"] == "NOT_NOW"


def test_callback_time_said_but_not_worked_out_is_not_guessed(call, outcomes):
    s = call()
    r = run(s, "schedule_callback", when_text="शाम 6 बजे के बाद")
    assert r["code"] == "NEED_CALLBACK_AT" and not outcomes.events("callback")
    r = run(s, "schedule_callback", when_text="शाम 6 बजे के बाद", callback_at="2026-11-20T18:00")
    assert r["ok"] and outcomes.events("callback")[0]["callback_at"] == "2026-11-20T18:00"


def test_callback_without_any_time_uses_window(call):
    r = run(call(), "schedule_callback", when_text="baad mein")
    assert r["ok"] and r["callback"]["time_assumed_from_preferred_window"]


def test_model_converted_dozen_is_accepted(call):
    s = call(language="Kannada")
    r = run(s, "add_item", product_mention="Parachute 500 ml", sku_id="P001",
            quantity=24, unit="dozen", quantity_text="ಎರಡು dozen")
    assert r["ok"] and s.order.lines["P001"].qty_units == 24


# ---- Seen in a live voice call (2026-12-09, R003): the retailer had to say yes three times, and
# the agent fetched a cross-sell suggestion but never said it.

def _talking(s, *retailer_lines):
    s.heard = [("retailer", line) for line in retailer_lines]


def test_a_change_after_the_read_back_comes_with_the_new_read_back(call):
    s = call("R003")
    _talking(s, "10 Parachute 500 ml, 10 Nihar 500 ml")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    run(s, "add_item", product_mention="Nihar Naturals Coconut Oil 500 ml", quantity=10)
    assert run(s, "read_back_order")["code"] == "SUGGEST_FIRST"      # the one suggestion comes first
    _talking(s, "10 Parachute 500 ml, 10 Nihar 500 ml", "gel nahi, bas")
    assert run(s, "read_back_order")["code"] == "READ_BACK"
    _talking(s, "10 Parachute 500 ml, 10 Nihar 500 ml", "Nihar hata do")
    r = run(s, "remove_item", sku_id="P018")
    assert s.order.status.value == "READ_BACK" and "read_back_required" not in r
    _talking(s, "10 Parachute 500 ml, 10 Nihar 500 ml", "Nihar hata do", "haan")
    v = r["read_back"]["summary_version"]
    assert run(s, "confirm_order", summary_version=v, retailer_said="haan")["code"] == "CONFIRMED"


def test_confirm_without_a_read_back_reads_it_back_for_next_time(call):
    s = call("R003")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    r = run(s, "confirm_order", summary_version=1, retailer_said="haan")
    assert r["code"] == "READ_BACK_REQUIRED"
    assert r["read_back"]["read_back_lines"] and s.order.status.value == "READ_BACK"
    assert run(s, "confirm_order", summary_version=r["read_back"]["summary_version"],
               retailer_said="haan")["code"] == "CONFIRMED"


def test_the_cross_sell_is_said_before_the_read_back(call):
    s = call("R003")
    _talking(s, "10 Parachute 500 ml")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    _talking(s, "10 Parachute 500 ml", "bas itna hi")
    xs = run(s, "get_cross_sell")
    assert xs["code"] == "CROSS_SELL"
    r = run(s, "read_back_order")                        # same turn: the suggestion was not said yet
    assert r["code"] == "SUGGEST_FIRST" and s.order.status.value == "DRAFT"
    _talking(s, "10 Parachute 500 ml", "bas itna hi", "nahi, gel nahi chahiye")
    assert run(s, "read_back_order")["code"] == "READ_BACK"


def test_suggest_first_is_said_only_once(call):
    # CS03 test: the model retried the read-back until the turn ran out.
    s = call("R003")
    _talking(s, "10 Parachute 500 ml")
    run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)
    _talking(s, "10 Parachute 500 ml", "bas itna hi")
    assert run(s, "read_back_order")["code"] == "SUGGEST_FIRST"
    assert run(s, "read_back_order")["code"] == "READ_BACK"


def test_after_an_item_the_next_due_item_is_put_forward(call):
    s = call("R003")
    first = run(s, "add_item", product_mention="Parachute Advansed Jasmine 200 ml", quantity=13)
    assert first["due_next"]["sku_id"] == "P010"         # Saffola Oats 1 kg: most overdue
    second = run(s, "add_item", product_mention="Saffola Oats 1 kg", quantity=10)
    assert second["due_next"]["sku_id"] == "P009"
    third = run(s, "add_item", product_mention="Saffola Oats 500 g", quantity=10)
    assert "due_next" not in third                       # at most two per call


def test_no_due_items_after_a_complaint(call):
    s = call("R003")
    s.flags.add("complaint")
    assert "due_next" not in run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)


def test_no_due_item_when_the_retailer_asked_a_question(call):
    s = call("R003")
    _talking(s, "13 Jasmine 200 ml bhej do. Aur main usually kya leta hoon?")
    assert "due_next" not in run(s, "add_item", product_mention="Parachute Advansed Jasmine 200 ml", quantity=13)
    assert s.due_offered == []                            # still available for later


def test_usual_products_are_a_list_without_quantities(call):
    # Live call 2026-12-09: "what did I order last time?" named one product.
    s = call("R003")
    r = run(s, "get_usual_products")
    assert r["products"] == ["Saffola Oats 1 kg", "Saffola Oats 500 g", "Saffola Honey 500 g",
                             "Parachute Coconut Oil 500 ml", "Set Wet Deodorant 150 ml"]
    assert call("R003", verified=False).execute("get_usual_products")["code"] == "IDENTITY_NOT_VERIFIED"


def test_a_pack_size_nobody_asked_for_is_refused(call):
    # Seen 2026-12-09 (R007): "10 Parachute 500 ml भेज दो" became 10 × Parachute 1 litre.
    s = call("R007")
    _talking(s, "10 Parachute 500 ml भेज दो। और मैं usually क्या लेता हूँ?")
    r = run(s, "add_item", product_mention="Parachute 1 litre", quantity=10)
    assert r["code"] == "NEEDS_CLARIFICATION" and not s.order.lines
    assert run(s, "add_item", product_mention="Parachute 500 ml", quantity=10)["code"] == "ADDED"


def test_pack_size_check_allows_offers_measures_and_other_brands(call):
    s = call("R003")
    s.heard = [("agent", "Parachute 500 ml नहीं है, Parachute Coconut Oil 1 litre चलेगा?"),
               ("retailer", "हाँ, Parachute 500 ml की जगह 1 litre के 10 भेज दो")]
    assert run(s, "add_item", product_mention="Parachute 1 litre", quantity=10)["code"] == "ADDED"
    _talking(s, "Saffola Gold 10 litre भेज दो")              # a measure: 10 packs of 1 litre
    assert run(s, "add_item", product_mention="Saffola Gold", quantity_text="10 litre")["ok"]
    _talking(s, "Parachute 500 ml 10 और Saffola Oats 5")      # two brands: not checked
    assert run(s, "add_item", product_mention="Saffola Oats 1 kg", quantity=5)["ok"]
