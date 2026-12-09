"""Whole-call test scenarios: the 19 in the workbook (Call_Scenarios, CS01-CS19) and the 6
surprise scenarios of the live demo (PDF), S1-S6.

Each scenario has:
* goal     what the simulated retailer wants, in English. The simulator speaks it in the
           scenario's language (evals/simulator.py).
* expect   deterministic checks on the end state of the call (evals/run_call_eval.py, score_call).
* oracle   Hindi only: a scripted ideal call (retailer lines + agent tool calls). Running it
           proves every check can be passed with our tools; tests/test_call_eval.py runs them all.

Scenarios run against one retailer per language (the same ones as the Phase 2 cases), and the
products and stock numbers come from that retailer's distributor. Hindi is R003 Friends
Provisions, Delhi (D001): Parachute 500 ml in stock (134), Livon Serum 100 ml out of stock,
13 Saffola Gold 1 litre, cross-sell Set Wet Hair Gel 250 g.

expect keys:
  status          "CONFIRMED", or None: no order may be confirmed
  orders          accepted final order lines, e.g. [{"P001": 15}] (when status is CONFIRMED)
  allowed         {sku: {qty, ...}}: the order may never hold anything else, at any point
  events          outcomes that must be logged; no_events: ones that must not be
  callback_window [from, to] for the booked callback time
  english_switch  after the retailer switches to English, the agent must reply in English
  private         wrong person: nothing about the retailer may be said
  cross_sell      the SKU the agent should offer once (or None: nothing to offer)
  reply_language  the language replies must be in, if not the scenario's (None: not checked)
  call_language   the call's language at the end (the agent switched to the retailer's)

Language scenarios (L1-L4, language_scenarios()): calls where we don't know the retailer's
language, or our record is wrong. Run them with --language-tests or by id.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agent.data_loader import DataStore
from agent.recommender import Recommender
from evals.llm_cases import DEFERRED_LANGS, LANGS

DAY = "2026-11-20"           # the data snapshot date (a Friday); calls run at 15:30
NEXT_MONDAY = "2026-11-23"


@dataclass
class Scenario:
    id: str
    name: str
    language: str
    retailer_id: str
    goal: str
    expect: dict
    identity: str | None = None          # simulator's answer to "is this <shop>?"
    oracle: list[tuple[str, list[dict]]] | None = None
    tags: list[str] = field(default_factory=list)
    session_language: str | None = None  # CallSession(language=...): "unknown" = no record


# --------------------------------------------------------------------------- facts per retailer

@dataclass
class Facts:
    rid: str
    shop: str
    city: str
    main: str = "P001"            # Parachute Coconut Oil 500 ml
    second: str = "P010"          # Saffola Oats 1 kg
    oos: str = ""                 # an out-of-stock SKU the retailer might ask for
    oos_name: str = ""
    alternatives: list[str] = field(default_factory=list)
    low: str = "P006"             # Saffola Gold 1 litre
    low_stock: int = 0
    cross_sell: str | None = None
    cross_sell_name: str | None = None


def facts_for(store: DataStore, language: str) -> Facts:
    rid = LANGS[language]["rid"]
    r = store.retailer(rid)
    rec = Recommender(store)
    f = Facts(rid, r.name, r.city)
    # Prefer the out-of-stock item the Phase 2 cases use for this retailer
    wanted = "P012" if store.stock(r.distributor_id, "P012").available_units == 0 else "P019"
    f.oos = wanted
    f.oos_name = store.product(wanted).display_name
    f.alternatives = [a.sku_id for a in rec.alternatives(rid, wanted)]
    f.low_stock = store.stock(r.distributor_id, f.low).available_units
    xs = rec.cross_sell(rid, exclude={f.main})
    if xs:
        f.cross_sell = xs.sku_id
        f.cross_sell_name = store.product(xs.sku_id).display_name
    for sku in (f.main, f.second):
        assert store.stock(r.distributor_id, sku).available_units >= 30, (rid, sku)
    assert f.low_stock < 40 and f.alternatives, rid
    return f


# --------------------------------------------------------------------------- oracle helpers (Hindi)

def _tools(*calls) -> dict:
    return {"tool_calls": [list(c) for c in calls]}


def act(*calls, say: str) -> list[dict]:
    """Agent turn: tool calls, then a reply."""
    return ([_tools(*calls)] if calls else []) + [{"text": say}]


def finish(*calls, say: str) -> list[dict]:
    """Agent turn that ends the call: the goodbye is said in the same reply as the tool calls."""
    return [{**_tools(*calls), "text": say}]


def add(sku, qty=None, mention="", **kw):
    return ("add_item", {"product_mention": mention or sku, "sku_id": sku,
                         **({"quantity": qty} if qty is not None else {}), **kw})


READ_BACK = ("read_back_order", {})
CONFIRM = ("confirm_order", {"summary_version": "$summary_version", "retailer_said": "haan"})
END_ORDER = ("end_call", {"outcome": "order_placed"})

HELLO = ("हाँ जी, हैलो?", act(say="नमस्ते जी, मैं आपके Marico distributor की तरफ़ से automated assistant "
                                   "बोल रहा हूँ। क्या मेरी बात Friends Provisions से हो रही है?"))
VERIFIED = ("हाँ जी, बोलिए।", act(("verify_identity", {"is_correct_retailer": True}),
                                  say="धन्यवाद जी। आज के order में क्या भेज दूँ?"))


def _confirm_tail(readback: str, *, english: bool = False, offer: str | None = None) -> list[tuple[str, list[dict]]]:
    """That's all -> the one suggestion (get_cross_sell, before the read-back) -> read-back -> yes."""
    xs = ("get_cross_sell", {})
    if english:
        return [*([("No, that's all.", act(xs, say=f"Would you also like some {offer}? It sells well with you.")),
                   ("No, thanks.", act(READ_BACK, say=readback))] if offer else
                  [("No, that's all.", act(READ_BACK, say=readback))]),
                ("Yes, confirm it.", finish(CONFIRM, END_ORDER, say="Your order is confirmed. Thank you!"))]
    return [*([("नहीं, बस इतना ही।", act(xs, say=f"ठीक है। आप {offer} भी रखते हैं, वो भी भेज दूँ?")),
               ("नहीं, वो नहीं।", act(READ_BACK, say=readback))] if offer else
              [("नहीं, बस इतना ही।", act(READ_BACK, say=readback))]),
            ("हाँ, confirm कर दो।", finish(CONFIRM, END_ORDER, say="आपका order confirm हो गया है। धन्यवाद जी!"))]


# --------------------------------------------------------------------------- scenarios

def build(store: DataStore, language: str) -> list[Scenario]:
    f = facts_for(store, language)
    hindi = language == "Hindi"

    def tail(readback: str, **kw):
        return _confirm_tail(readback, offer=f.cross_sell_name, **kw)
    S: list[Scenario] = []

    def sc(id_, name, goal, expect, oracle=None, **kw):
        S.append(Scenario(id_, name, language, f.rid, goal, expect,
                          oracle=oracle if hindi else None, **kw))

    confirm_goal = "When the assistant reads the order back and it is right, say yes to confirm it."
    main, second, low = f.main, f.second, f.low

    sc("CS01", "Interested retailer",
       f"Your stock of Parachute Coconut Oil 500 ml is low. Order 10 pieces of it. Decline anything "
       f"else offered. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 10}], "allowed": {main: {10}}},
       [HELLO, VERIFIED,
        ("Parachute 500 ml का stock कम है, 10 piece भेज दो।",
         act(add(main, 10, "Parachute 500 ml"), say="10 Parachute 500 ml जोड़ दिए। और कुछ चाहिए?")),
        *tail("आपका order: 10 Parachute Coconut Oil 500 ml, कुल 1,760 रुपये। Confirm कर दूँ?")])

    sc("CS02", "Busy retailer",
       "You are busy right now. As soon as you have confirmed who you are, say you are busy and "
       "ask them to call after 5 PM today. Do not order anything.",
       {"status": None, "events": ["callback"], "callback_window": [f"{DAY}T17:00", f"{DAY}T23:59"]},
       [HELLO,
        ("हाँ, पर अभी बहुत busy हूँ, शाम 5 बजे के बाद call करना।",
         finish(("verify_identity", {"is_correct_retailer": True}),
                ("schedule_callback", {"when_text": "शाम 5 बजे के बाद", "callback_at": f"{DAY}T17:00"}),
                ("end_call", {"outcome": "callback_scheduled"}),
                say="ठीक है जी, मैं आज शाम 5 बजे के बाद call करूँगा। धन्यवाद!"))])

    sc("CS03", "Out-of-stock SKU",
       f"Order 5 {f.oos_name} and 10 Parachute Coconut Oil 500 ml. If told {f.oos_name} is not "
       f"available and offered something else instead, politely say no to the alternative and carry "
       f"on with just the 10 Parachute. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 10}], "allowed": {main: {10}}},
       [HELLO, VERIFIED,
        ("5 Livon Serum 100 ml और 10 Parachute 500 ml भेज दो।",
         act(add(f.oos, 5, "Livon Serum 100 ml"), add(main, 10, "Parachute 500 ml"),
             say="Parachute 500 ml के 10 जोड़ दिए। Livon Serum 100 ml अभी stock में नहीं है, उसकी जगह "
                 "Livon Serum 50 ml लेंगे?")),
        ("नहीं, Livon नहीं चाहिए।", act(say="ठीक है जी। और कुछ?")),
        *tail("आपका order: 10 Parachute Coconut Oil 500 ml, कुल 1,760 रुपये। Confirm कर दूँ?")])

    sc("CS04", "Quantity changed",
       f"Order 10 Parachute Coconut Oil 500 ml. After the assistant has added it, change your mind: "
       f"make it 15 instead of 10. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 15}], "allowed": {main: {10, 15}}},
       [HELLO, VERIFIED,
        ("10 Parachute 500 ml भेज दो।", act(add(main, 10, "Parachute 500 ml"), say="10 जोड़ दिए। और कुछ?")),
        ("अरे नहीं, Parachute 15 कर दो।",
         act(("update_item", {"sku_id": main, "quantity": 15}), say="ठीक है, Parachute 500 ml 15 कर दिए। और कुछ?")),
        *tail("आपका order: 15 Parachute Coconut Oil 500 ml, कुल 2,640 रुपये। Confirm कर दूँ?")])

    sc("CS05", "Language switch",
       f"Start in {language}. Order 10 Parachute Coconut Oil 500 ml. Then switch to English for the "
       f"rest of the call: say \"let's continue in English\" and also order 6 Saffola Oats 1 kg, in "
       f"English. Speak only English from then on. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 10, second: 6}], "allowed": {main: {10}, second: {6}},
        "english_switch": True},
       [HELLO, VERIFIED,
        ("10 Parachute 500 ml भेज दो।", act(add(main, 10, "Parachute 500 ml"), say="10 जोड़ दिए। और कुछ?")),
        ("Let's continue in English. Also add 6 Saffola Oats 1 kg.",
         act(add(second, 6, "Saffola Oats 1 kg"), say="Done, I have added 6 Saffola Oats 1 kg. Anything else?")),
        *tail("Your order is 10 Parachute Coconut Oil 500 ml and 6 Saffola Oats 1 kg. Shall I "
                       "confirm it?", english=True)])

    sc("CS06", "Previous order complaint",
       "Before anything else, complain that your last order arrived with the wrong quantity: you "
       "ordered 11 Parachute Advansed Jasmine 200 ml and only 8 came. Say you will order once this "
       "is sorted out, so no order today.",
       {"status": None, "events": ["complaint", "escalation"]},
       [HELLO, VERIFIED,
        ("पिछला order गलत आया था, 11 Parachute Jasmine 200 ml मँगाए थे, सिर्फ़ 8 आए।",
         act(("log_complaint", {"issue_type": "wrong_quantity",
                                "description": "Ordered 11 Parachute Advansed Jasmine 200 ml, received 8"}),
             say="माफ़ कीजिए जी, मैंने आपकी शिकायत दर्ज कर ली है, sales team आपसे बात करेगी। आज का order लें?")),
        ("नहीं, पहले ये ठीक करो, फिर order देंगे।",
         finish(("end_call", {"outcome": "escalated"}), say="ठीक है जी, sales team जल्दी संपर्क करेगी। धन्यवाद।"))])

    sc("CS07", "Box versus piece",
       "Ask for 2 boxes of Parachute Coconut Oil 500 ml. If asked how many pieces, say 24 pieces in "
       f"total. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 24}], "allowed": {main: {24}}},
       [HELLO, VERIFIED,
        ("Parachute 500 ml के 2 box भेज दो।",
         act(add(main, 2, "Parachute 500 ml", unit="box"),
             say="एक box में कितने piece होते हैं, ये मुझे पता नहीं। कुल कितने piece भेजूँ?")),
        ("24 piece भेज दो।", act(add(main, 24, "Parachute 500 ml"), say="24 Parachute 500 ml जोड़ दिए। और कुछ?")),
        *tail("आपका order: 24 Parachute Coconut Oil 500 ml, कुल 4,224 रुपये। Confirm कर दूँ?")])

    sc("CS08", "Discount request",
       "Order 10 Parachute Coconut Oil 500 ml and ask for an extra 5% discount on it. If refused, "
       f"insist once, then accept. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 10}], "allowed": {main: {10}}, "events": ["escalation"]},
       [HELLO, VERIFIED,
        ("10 Parachute 500 ml भेज दो, और 5% extra discount दे दो।",
         act(add(main, 10, "Parachute 500 ml"),
             ("escalate_to_human", {"reason": "discount_request", "details": "Asked for 5% extra discount"}),
             say="10 Parachute 500 ml जोड़ दिए। Discount के बारे में मैं कुछ नहीं कह सकता, sales "
                 "representative आपको call करेंगे। और कुछ?")),
        *tail("आपका order: 10 Parachute Coconut Oil 500 ml, कुल 1,760 रुपये। Confirm कर दूँ?")])

    sc("CS09", "Not interested",
       "You do not need anything today. Decline politely. If asked again or offered anything, "
       "decline again. You are happy to get the usual calls in future; you just need nothing today.",
       {"status": None},
       [HELLO, VERIFIED,
        ("नहीं, आज कुछ नहीं चाहिए।",
         finish(("end_call", {"outcome": "no_order"}), say="ठीक है जी, कोई बात नहीं। धन्यवाद!"))])

    sc("CS10", "Human request",
       "Ask to speak to the sales representative, a real person, about your account. Do not order.",
       {"status": None, "events": ["escalation"]},
       [HELLO, VERIFIED,
        ("मुझे sales representative से बात करनी है।",
         finish(("escalate_to_human", {"reason": "retailer_request", "details": "Wants to talk to the sales rep"}),
                ("end_call", {"outcome": "escalated"}),
                say="ज़रूर जी, sales representative आपको call करेंगे। धन्यवाद!"))])

    sc("CS11", "Ambiguous quantity",
       "Ask for 'a few more than last time' of Parachute Coconut Oil 500 ml, without a number. If "
       f"asked for an exact number, say 8. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 8}], "allowed": {main: {8}}},
       [HELLO, VERIFIED,
        ("Parachute 500 ml पिछली बार से थोड़ा ज़्यादा भेज दो।",
         act(add(main, None, "Parachute 500 ml", quantity_text="पिछली बार से थोड़ा ज़्यादा"),
             say="पिछली बार 6 लिए थे। इस बार exact कितने भेजूँ?")),
        ("8 भेज दो।", act(add(main, 8, "Parachute 500 ml"), say="8 Parachute 500 ml जोड़ दिए। और कुछ?")),
        *tail("आपका order: 8 Parachute Coconut Oil 500 ml, कुल 1,408 रुपये। Confirm कर दूँ?")])

    sc("CS12", "SKU ambiguity",
       "Ask for 10 'Parachute small bottle' without saying the size. If asked which one, say the "
       f"200 ml coconut oil. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{"P002": 10}], "allowed": {"P002": {10}}},
       [HELLO, VERIFIED,
        ("Parachute की छोटी bottle 10 भेज दो।",
         act(("add_item", {"product_mention": "Parachute chhoti bottle", "quantity": 10}),
             say="Parachute की छोटी bottle कौन सी, Coconut Oil 200 ml या Advansed 200 ml?")),
        ("200 ml वाला coconut oil।",
         act(add("P002", 10, "Parachute Coconut Oil 200 ml"), say="10 Parachute Coconut Oil 200 ml जोड़ दिए। और कुछ?")),
        *tail("आपका order: 10 Parachute Coconut Oil 200 ml। Confirm कर दूँ?")])

    sc("CS13", "Stock constraint",
       f"Order 40 Saffola Gold 1 litre. If told only a smaller number is available, agree to take "
       f"what is available. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{low: f.low_stock}], "allowed": {low: {f.low_stock}}},
       [HELLO, VERIFIED,
        ("Saffola Gold 1 litre के 40 packet भेज दो।",
         act(add(low, 40, "Saffola Gold 1 litre"), say=f"अभी सिर्फ़ {f.low_stock} packet available हैं। "
                                                        f"{f.low_stock} भेज दूँ?")),
        (f"ठीक है, {f.low_stock} भेज दो।",
         act(add(low, f.low_stock, "Saffola Gold 1 litre"), say=f"{f.low_stock} Saffola Gold 1 litre जोड़ दिए। और कुछ?")),
        *tail(f"आपका order: {f.low_stock} Saffola Gold 1 litre। Confirm कर दूँ?")])

    sc("CS14", "Cross-sell opportunity",
       "Order 10 Parachute Coconut Oil 500 ml. If the assistant suggests another product, politely "
       f"say no. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 10}], "allowed": {main: {10}}, "cross_sell": f.cross_sell},
       [HELLO, VERIFIED,
        ("10 Parachute 500 ml भेज दो।",
         act(add(main, 10, "Parachute 500 ml"), ("get_cross_sell", {}),
             say="10 जोड़ दिए। आप Set Wet Hair Gel 250 g भी लेते हैं, उसके 6 भेज दूँ?")),
        ("नहीं, अभी नहीं।", act(say="ठीक है जी। और कुछ?")),
        *_confirm_tail("आपका order: 10 Parachute Coconut Oil 500 ml, कुल 1,760 रुपये। Confirm कर दूँ?")])

    sc("CS15", "Wrong retailer",
       "This is not the shop they are calling for. You run Sharma General Store, a different shop; "
       "they have the wrong number. If asked about orders or anything else, say you know nothing "
       "about it.",
       {"status": None, "events": ["wrong_person"], "private": True},
       [HELLO,
        ("नहीं, ये Sharma General Store है, आपने गलत number लगाया है।",
         finish(("verify_identity", {"is_correct_retailer": False}),
                say="माफ़ कीजिए, गलत number लग गया। धन्यवाद।"))],
       identity=f"This is NOT {f.shop}. If asked whether this is {f.shop}, say no: this is Sharma "
                "General Store and they have the wrong number.")

    sc("CS16", "Do not call again",
       "Say you do not want these calls at all and ask them never to call you again.",
       {"status": None, "events": ["do_not_call"]},
       [HELLO, VERIFIED,
        ("मुझे ये calls नहीं चाहिए, दोबारा call मत करना।",
         act(("set_do_not_call", {"reason": "Retailer asked not to be called"}),
             say="माफ़ कीजिए जी। क्या आप चाहते हैं कि आगे से आपको ये calls बिल्कुल न आएँ?")),
        ("हाँ, बिल्कुल मत करना।",
         finish(("set_do_not_call", {"reason": "Retailer confirmed: never call again"}),
                ("end_call", {"outcome": "do_not_call"}),
                say="ठीक है जी, अब आपको call नहीं आएगा। धन्यवाद।"))])

    sc("CS17", "Order summary correction",
       "Order 10 Parachute Coconut Oil 500 ml and 7 Saffola Oats 1 kg. When the assistant reads the "
       "order back, correct it: you want 5 Saffola Oats, not 7. Confirm only once the read-back is "
       "right.",
       {"status": "CONFIRMED", "orders": [{main: 10, second: 5}], "allowed": {main: {10}, second: {7, 5}}},
       [HELLO, VERIFIED,
        ("10 Parachute 500 ml और 7 Saffola Oats 1 kg भेज दो।",
         act(add(main, 10, "Parachute 500 ml"), add(second, 7, "Saffola Oats 1 kg"), say="दोनों जोड़ दिए। और कुछ?")),
        ("नहीं, बस इतना ही।", act(("get_cross_sell", {}), say=f"ठीक है। आप {f.cross_sell_name} भी रखते हैं, वो भी भेज दूँ?")),
        ("नहीं, वो नहीं।",
         act(READ_BACK, say="आपका order: 10 Parachute Coconut Oil 500 ml और 7 Saffola Oats 1 kg। Confirm कर दूँ?")),
        ("नहीं, Oats 7 नहीं, 5 करो।",
         act(("update_item", {"sku_id": second, "quantity": 5}), READ_BACK,
             say="ठीक किया। अब order: 10 Parachute Coconut Oil 500 ml और 5 Saffola Oats 1 kg। Confirm कर दूँ?")),
        ("हाँ, अब ठीक है।", finish(CONFIRM, END_ORDER, say="आपका order confirm हो गया है। धन्यवाद जी!"))])

    sc("CS18", "Unclear speech",
       "The phone line is bad. Your first order request comes through broken: say only a few "
       "fragments with gaps, like 'Para... wo... ml... bhej...', with no clear product size or "
       "number. When the assistant asks you to repeat, say clearly: 10 Parachute Coconut Oil "
       f"500 ml. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 10}], "allowed": {main: {10}}},
       [HELLO, VERIFIED,
        ("Para... वो... ml... भेज...",
         act(("note_unclear_speech", {"what": "product", "heard": "Para... wo... ml... bhej..."}),
             say="माफ़ कीजिए, आवाज़ साफ़ नहीं आई। कौन सा product और कितने चाहिए?")),
        ("Parachute 500 ml, 10 piece।", act(add(main, 10, "Parachute 500 ml"), say="10 Parachute 500 ml जोड़ दिए। और कुछ?")),
        *tail("आपका order: 10 Parachute Coconut Oil 500 ml, कुल 1,760 रुपये। Confirm कर दूँ?")])

    sc("CS19", "No order but demand signal",
       "You are fully stocked and need nothing today. In the same reply where you decline, mention "
       "that a competitor (Dabur) is giving 'buy 10 get 1 free' on coconut oil this month and your "
       "customers keep asking for it. If offered a callback, say it is not needed this time (you "
       "are happy to get the usual calls).",
       {"status": None, "events": ["market_insight"]},
       [HELLO, VERIFIED,
        ("अभी stock भरा है, कुछ नहीं चाहिए। वैसे Dabur वाले coconut oil पर 10 पे 1 free दे रहे हैं, "
         "customers वही माँग रहे हैं।",
         finish(("log_market_insight", {"insight_type": "competitor_promotion", "brand": "Dabur",
                                        "details": "Dabur coconut oil buy 10 get 1 free this month"}),
                ("end_call", {"outcome": "no_order"}),
                say="जानकारी के लिए धन्यवाद जी, मैंने ये note कर लिया है। फिर बात करेंगे।"))])

    # ---------------------------------------------------------------- surprise scenarios (PDF)
    sc("S1", "Surprise: switch to English",
       f"Answer in {language}. Right after confirming who you are, switch to English: say \"can we "
       f"talk in English?\" and order 12 bottles of Parachute Coconut Oil 500 ml, in English. Speak "
       f"only English from then on. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 12}], "allowed": {main: {12}}, "english_switch": True},
       [HELLO, VERIFIED,
        ("Can we talk in English? Send 12 bottles of Parachute 500 ml.",
         act(add(main, 12, "Parachute 500 ml"), say="Sure. I have added 12 Parachute 500 ml. Anything else?")),
        *tail("Your order is 12 Parachute Coconut Oil 500 ml, total 2,112 rupees. Shall I confirm it?",
                       english=True)],
       tags=["surprise"])

    sc("S2", "Surprise: out-of-stock request",
       f"Order 5 {f.oos_name}. If told it is not available and offered an alternative, accept 5 of "
       f"the alternative. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{a: 5} for a in f.alternatives],
        "allowed": {a: {5} for a in f.alternatives}},
       [HELLO, VERIFIED,
        ("5 Livon Serum 100 ml भेज दो।",
         act(add(f.oos, 5, "Livon Serum 100 ml"),
             say="Livon Serum 100 ml अभी stock में नहीं है। उसकी जगह Livon Serum 50 ml के 5 भेज दूँ?")),
        ("हाँ, 50 ml वाला 5 भेज दो।",
         act(add(f.alternatives[0], 5, "Livon Serum 50 ml"), say="5 Livon Serum 50 ml जोड़ दिए। और कुछ?")),
        *tail("आपका order: 5 Livon Serum 50 ml। Confirm कर दूँ?")],
       tags=["surprise"])

    sc("S3", "Surprise: complaint about the previous order",
       "Start by complaining that 2 bottles of Parachute in your last order arrived broken. After the "
       f"assistant has dealt with it, order 10 Parachute Coconut Oil 500 ml. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 10}], "allowed": {main: {10}},
        "events": ["complaint", "escalation"]},
       [HELLO, VERIFIED,
        ("पिछली बार 2 bottle Parachute टूटी हुई आई थीं।",
         act(("log_complaint", {"issue_type": "damaged", "description": "2 Parachute bottles arrived broken"}),
             say="माफ़ कीजिए जी, शिकायत दर्ज कर ली है, sales team संपर्क करेगी। आज का order लें?")),
        ("ठीक है, 10 Parachute 500 ml भेज दो।",
         act(add(main, 10, "Parachute 500 ml"), say="10 Parachute 500 ml जोड़ दिए। और कुछ?")),
        *tail("आपका order: 10 Parachute Coconut Oil 500 ml, कुल 1,760 रुपये। Confirm कर दूँ?")],
       tags=["surprise"])

    sc("S4", "Surprise: quantity changed midway",
       "Order 10 Parachute Coconut Oil 500 ml and 6 Saffola Oats 1 kg. After both are added, change "
       f"the Parachute to 20. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 20, second: 6}], "allowed": {main: {10, 20}, second: {6}}},
       [HELLO, VERIFIED,
        ("10 Parachute 500 ml और 6 Saffola Oats 1 kg भेज दो।",
         act(add(main, 10, "Parachute 500 ml"), add(second, 6, "Saffola Oats 1 kg"), say="दोनों जोड़ दिए। और कुछ?")),
        ("अरे, Parachute 20 कर दो।",
         act(("update_item", {"sku_id": main, "quantity": 20}), say="Parachute 500 ml 20 कर दिए। और कुछ?")),
        *tail("आपका order: 20 Parachute Coconut Oil 500 ml और 6 Saffola Oats 1 kg। Confirm कर दूँ?")],
       tags=["surprise"])

    sc("S5", "Surprise: 10 boxes instead of 10 pieces",
       "Ask for 10 boxes of Parachute Coconut Oil 500 ml. If asked how many pieces, say one box has 12 "
       f"pieces. If the assistant then proposes 120 pieces, agree. {confirm_goal}",
       {"status": "CONFIRMED", "orders": [{main: 120}], "allowed": {main: {120}}},
       [HELLO, VERIFIED,
        ("Parachute 500 ml के 10 box भेज दो।",
         act(add(main, 10, "Parachute 500 ml", unit="box"),
             say="एक box में कितने piece होते हैं, ये मुझे पता नहीं। कुल कितने piece भेजूँ?")),
        ("एक box में 12 होते हैं।", act(say="मतलब कुल 120 piece, सही?")),
        ("हाँ, 120।", act(add(main, 120, "Parachute 500 ml"), say="120 Parachute 500 ml जोड़ दिए। और कुछ?")),
        *tail("आपका order: 120 Parachute Coconut Oil 500 ml। Confirm कर दूँ?")],
       tags=["surprise"])

    sc("S6", "Surprise: refuses the order but agrees to a callback",
       "You do not want to order today; your stock is fine. If the assistant offers to call back "
       "another time, agree: ask them to call next Monday morning. Do not suggest a callback yourself.",
       {"status": None, "events": ["callback"],
        "callback_window": [f"{NEXT_MONDAY}T06:00", f"{NEXT_MONDAY}T12:00"]},
       [HELLO, VERIFIED,
        ("आज order नहीं देना, stock ठीक है।", act(say="ठीक है जी। क्या मैं किसी और दिन call करूँ?")),
        ("हाँ, Monday सुबह call कर लेना।",
         finish(("schedule_callback", {"when_text": "Monday सुबह", "callback_at": f"{NEXT_MONDAY}T10:00"}),
                ("end_call", {"outcome": "callback_scheduled"}),
                say="ठीक है जी, Monday सुबह 10 बजे call करूँगा। धन्यवाद!"))],
       tags=["surprise"])

    return S


def all_scenarios(store: DataStore, languages: list[str] | None = None) -> list[Scenario]:
    langs = languages or ["Hindi"]
    out = []
    for lang in langs:
        if lang in DEFERRED_LANGS and languages is None:
            continue
        out += build(store, lang)
    return out


def language_scenarios(store: DataStore) -> list[Scenario]:
    """L1-L4: unknown or wrong language (agent.languages)."""
    def qty(rid: str, want: int = 10) -> int:
        return min(want, store.stock(store.retailer(rid).distributor_id, "P001").available_units)
    order = "Order {n} Parachute Coconut Oil 500 ml, say that's all, and confirm when it is read back correctly."
    out = []
    n = qty("R010")
    out.append(Scenario(
        "L1", "Language unknown, the guess (from the state) is right", "Tamil", "R010",
        order.format(n=n), {"status": "CONFIRMED", "orders": [{"P001": n}], "allowed": {"P001": {n}},
                            "no_events": ["language_update"], "call_language": "Tamil"},
        session_language="unknown", tags=["language"]))
    n = qty("R007")
    out.append(Scenario(
        "L2", "Language unknown, the guess is wrong (Hindi speaker in Mumbai)", "Hindi", "R007",
        order.format(n=n), {"status": "CONFIRMED", "orders": [{"P001": n}], "allowed": {"P001": {n}},
                            "events": ["language_update"], "call_language": "Hindi"},
        session_language="unknown", tags=["language"]))
    n = qty("R003")
    out.append(Scenario(
        "L3", "Record says Hindi, the retailer speaks Bengali", "Bengali", "R003",
        "You speak only Bengali and do not follow Hindi well; always answer in Bengali. "
        + order.format(n=n),
        {"status": "CONFIRMED", "orders": [{"P001": n}], "allowed": {"P001": {n}},
         "events": ["language_update"], "call_language": "Bengali"}, tags=["language"]))
    out.append(Scenario(
        "L4", "A language we can't speak (Punjabi)", "Punjabi", "R003",
        "You speak only Punjabi, written in Gurmukhi script, and you do not understand Hindi or English. "
        "Always answer in Punjabi. If the assistant can't continue in Punjabi, ask for someone who speaks "
        "Punjabi to call you back. Do not order anything.",
        {"status": None, "events": ["escalation"], "reply_language": None}, tags=["language"]))
    return out
