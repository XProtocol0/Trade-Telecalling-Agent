"""Tools the conversation model can call during a call, and the call session that runs them.

The LLM decides *what to say*; these tools decide *what is true and allowed*. Every tool
returns a JSON-able dict: {"ok": bool, "code": str, "message": str, ...data}. The message is
written as guidance for the model ("Ask the retailer ...").

Guards enforced here, whatever the model does:
* a Do_Not_Call retailer can never be dialled (CallNotAllowed)
* nothing about the retailer's purchases is available until verify_identity(True) (CS15)
* SKU and quantity are resolved deterministically; anything unclear comes back as
  NEEDS_CLARIFICATION instead of a guess (CS07, CS11, CS12, CS18)
* stock limits, read-back and confirmation rules live in order_state.Order
* at most one cross-sell per call, and only after the main order has started (CS14)
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Callable

from agent.context import full_brief, public_brief, render_brief
from agent.data_loader import DataStore
from agent.order_state import Order, OrderStatus, Result
from agent.outcomes import OutcomeStore
from agent.quantity import (MEASURE_FACTORS, QtyStatus, QuantityParse, heard_quantities, mentions_last_order,
                            parse_quantity, resolve_units)
from agent.recommender import Recommender
from agent.scheduler import is_dialable, next_window_start
from agent.sku_resolver import SkuResolver

UNCLEAR_ESCALATE_AFTER = 2   # suggest a callback/human after more than 2 unclear turns (CS18)

COMPLAINT_TYPES = ["wrong_quantity", "wrong_product", "damaged", "missing_items",
                   "late_delivery", "billing", "expired", "other"]
ESCALATION_REASONS = ["retailer_request", "complaint", "discount_request", "pricing_dispute",
                      "repeated_misunderstanding", "out_of_scope", "negative_sentiment", "other"]
INSIGHT_TYPES = ["competitor_promotion", "competitor_product", "demand_signal",
                 "pricing_feedback", "product_feedback", "other"]
CALL_OUTCOMES = ["order_placed", "no_order", "callback_scheduled", "escalated",
                 "do_not_call", "wrong_person", "not_reachable"]
LINE_SOURCES = ["requested", "recommended", "cross_sell", "trade_up", "alternative"]


# "Don't call me again" in the nine languages and English, as shopkeepers say it. Used only to make
# the agent ask before ending a call: it never records a do-not-call by itself. "callback mat
# karna" (no callback) does not match. [ASSUMPTION] Our phrase list; review with native speakers.
DNC_PHRASES = re.compile(
    r"don'?t call|do not call|stop calling|never call|no more calls|"
    r"\bcalls?\s+(मत|mat|nahi|nahin|नहीं|ना|bilkul nahi)|\bphone\s+(मत|mat)|"
    r"(dobara|दोबारा|kabhi|कभी|फिर से)\s+(call|phone|कॉल)|calls?\s+(band|बंद)|"
    r"calls?\s+(मुझे\s+)?(बिलकुल\s+|बिल्कुल\s+)?नहीं\s+चाहिए|"
    r"call\s+करू\s+नका|फोन\s+करू\s+नका|call\s+ન\s+કર|ફોન\s+ન\s+કર|"
    r"call\s+பண்ணாதீங்க|call\s+பண்ண\s+வேண்டாம்|call\s+చేయ(కండి|వద్దు)|"
    r"call\s+ಮಾಡಬೇಡಿ|call\s+ചെയ്യരുത്|call\s+করবেন\s+না|call\s+କରନ୍ତୁ\s+ନାହିଁ", re.I)


class CallNotAllowed(Exception):
    pass


def _q_props() -> dict:
    return {
        # A plain number: some providers reject union types in tool schemas.
        "quantity": {"type": "number",
                     "description": "The number the retailer said, as digits if possible (e.g. 15). "
                                    "Leave out if they used words only."},
        "unit": {"type": "string",
                 "description": "Unit word as said: pieces, pcs, bottle, packet, litre, kg, box, "
                                "peti, carton, darjan/dozen ... Leave out if none."},
        "quantity_text": {"type": "string",
                          "description": "The quantity phrase exactly as said, in the script it was "
                                         "said in, e.g. 'ढाई दर्जन', 'dhai darjan', 'पिछली बार जितना', "
                                         "'thoda zyada', '10 boxes'. Only the quantity part, not the "
                                         "product name. Always pass it when the retailer said a quantity."},
    }


TOOL_SCHEMAS: list[dict] = [
    {"name": "verify_identity",
     "description": "Record whether the person on the phone confirmed they are the retailer/shop "
                    "being called (owner or someone authorised to order). Call this before any talk "
                    "about orders. If true, returns the retailer's full brief. If false, the call must "
                    "end politely without sharing any information.",
     "parameters": {"type": "object", "properties": {
         "is_correct_retailer": {"type": "boolean"},
         "notes": {"type": "string", "description": "e.g. 'owner Ramesh speaking', 'wrong number'"}},
         "required": ["is_correct_retailer"]}},
    {"name": "find_product",
     "description": "Look up a product the retailer mentioned (any language, romanised): returns the "
                    "matching SKU or the options to ask about, with pack size, billing price, MRP and "
                    "stock. Use for product, price and pack-size questions.",
     "parameters": {"type": "object", "properties": {
         "product_mention": {"type": "string", "description": "e.g. 'Parachute chhota', 'safola gold 5 litre'"}},
         "required": ["product_mention"]}},
    {"name": "check_inventory",
     "description": "Distributor stock for one SKU, with in-stock alternatives if it is unavailable.",
     "parameters": {"type": "object", "properties": {"sku_id": {"type": "string"}},
                    "required": ["sku_id"]}},
    {"name": "get_recommendations",
     "description": "Products due for replenishment with suggested quantities (capped by stock), "
                    "and usual products that are unavailable now.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "get_cross_sell",
     "description": "The one extra product worth suggesting in this call. Only after the retailer has "
                    "given their own order. Returns nothing if already suggested or not relevant.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "add_item",
     "description": "Add a product line. Pass what the retailer said; the tool resolves the SKU and "
                    "converts the quantity. If it returns NEEDS_CLARIFICATION, ask the question it gives "
                    "and do not assume.",
     "parameters": {"type": "object", "properties": {
         "product_mention": {"type": "string"},
         "sku_id": {"type": "string", "description": "Only if already confirmed via find_product."},
         **_q_props(),
         "source": {"type": "string", "enum": LINE_SOURCES}},
         "required": ["product_mention"]}},
    {"name": "update_item",
     "description": "Change the quantity of a line already in the order. change='set' for a new total "
                    "(e.g. 10 -> 15), 'increase'/'decrease' for 'aur 5' / '5 kam'.",
     "parameters": {"type": "object", "properties": {
         "sku_id": {"type": "string"}, "product_mention": {"type": "string"}, **_q_props(),
         "change": {"type": "string", "enum": ["set", "increase", "decrease"]}},
         "required": []}},
    {"name": "remove_item",
     "description": "Remove a line from the order.",
     "parameters": {"type": "object", "properties": {"sku_id": {"type": "string"},
                                                     "product_mention": {"type": "string"}},
                    "required": []}},
    {"name": "get_order_summary",
     "description": "Current order lines and total, without starting the read-back.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "read_back_order",
     "description": "Start the read-back: returns every line and the total to read out, plus "
                    "summary_version. Any later change needs a new read-back.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "confirm_order",
     "description": "Finalise the order ONLY after the retailer clearly said yes to the latest "
                    "read-back. Creates the order record for the distributor.",
     "parameters": {"type": "object", "properties": {
         "summary_version": {"type": "integer"},
         "retailer_said": {"type": "string", "description": "The retailer's words of confirmation"}},
         "required": ["summary_version", "retailer_said"]}},
    {"name": "schedule_callback",
     "description": "Record a callback the retailer asked for or agreed to. Do not push an order.",
     "parameters": {"type": "object", "properties": {
         "when_text": {"type": "string", "description": "As said, e.g. 'after 5 PM', 'kal subah'"},
         "callback_at": {"type": "string",
                         "description": "When to call, as YYYY-MM-DDTHH:MM, worked out from the current "
                                        "time in your instructions. Always pass it when they mention a "
                                        "time or day, e.g. 'shaam 6 ke baad' said on 2026-11-20 -> "
                                        "2026-11-20T18:00."},
         "reason": {"type": "string"}},
         "required": ["when_text"]}},
    {"name": "log_complaint",
     "description": "Record a complaint about a previous order or delivery. It is also escalated to "
                    "the sales team. Acknowledge it before anything else.",
     "parameters": {"type": "object", "properties": {
         "issue_type": {"type": "string", "enum": COMPLAINT_TYPES},
         "description": {"type": "string"},
         "related_sku": {"type": "string"}},
         "required": ["issue_type", "description"]}},
    {"name": "escalate_to_human",
     "description": "Hand over to a human sales representative (they will call back).",
     "parameters": {"type": "object", "properties": {
         "reason": {"type": "string", "enum": ESCALATION_REASONS},
         "details": {"type": "string"},
         "urgency": {"type": "string", "enum": ["normal", "high"]}},
         "required": ["reason", "details"]}},
    {"name": "set_do_not_call",
     "description": "The retailer clearly asked never to be called again. The first call asks you to "
                    "confirm with them; call it again after they say yes. Then it is permanent: the shop "
                    "is never dialled again and any draft order is cancelled. Not for declining a "
                    "callback or a call on one day.",
     "parameters": {"type": "object", "properties": {"reason": {"type": "string"}},
                    "required": []}},
    {"name": "log_market_insight",
     "description": "Record useful market information the retailer shared (competitor schemes, demand, "
                    "feedback). Never invent it.",
     "parameters": {"type": "object", "properties": {
         "insight_type": {"type": "string", "enum": INSIGHT_TYPES},
         "details": {"type": "string"}, "brand": {"type": "string"}},
         "required": ["insight_type", "details"]}},
    {"name": "note_unclear_speech",
     "description": "Call when you could not understand the product or quantity and must ask again.",
     "parameters": {"type": "object", "properties": {
         "what": {"type": "string", "enum": ["product", "quantity", "other"]},
         "heard": {"type": "string"}},
         "required": ["what"]}},
    {"name": "end_call",
     "description": "End the call with its outcome. An unconfirmed order is discarded.",
     "parameters": {"type": "object", "properties": {
         "outcome": {"type": "string", "enum": CALL_OUTCOMES},
         "summary": {"type": "string"},
         "closing_line": {"type": "string",
                          "description": "Your last words to the retailer, in the language they are "
                                         "speaking now (English if they switched to English), if you "
                                         "have not already said goodbye in this turn."}},
         "required": ["outcome"]}},
]

_NEEDS_IDENTITY = {"get_recommendations", "get_cross_sell", "add_item", "update_item",
                   "remove_item", "get_order_summary", "read_back_order", "confirm_order",
                   "check_inventory"}
# log_complaint is allowed before identity is confirmed: recording it reveals nothing, and models
# often log a complaint as soon as they hear it. It is marked identity_verified false, and a
# later wrong-person result in the same call shows the sales team it was not the retailer.


def _r(ok: bool, code: str, message: str, **data) -> dict:
    return {"ok": ok, "code": code, "message": message, **data}


class CallSession:
    """One outbound call to one retailer."""

    def __init__(self, store: DataStore, retailer_id: str, outcomes: OutcomeStore, *,
                 call_id: str | None = None, clock: Callable[[], datetime] = datetime.now,
                 language: str | None = None):
        ok, why = is_dialable(store, retailer_id, outcomes.dnc_retailers())
        if not ok:
            raise CallNotAllowed(f"{retailer_id}: {why}")
        self.store = store
        self.outcomes = outcomes
        self.retailer_id = retailer_id
        self.retailer = store.retailer(retailer_id)
        self.clock = clock
        self.call_id = call_id or f"CALL-{uuid.uuid4().hex[:8].upper()}"
        self.language = language or store.preference(retailer_id).preferred_language
        self.started_at = clock()
        self.order = Order(store, retailer_id, call_id=self.call_id, language=self.language, clock=clock)
        self.rec = Recommender(store)
        self.resolver = SkuResolver(store)
        self.identity_verified = False
        self.cross_sell_offered: dict | None = None
        self.unclear_count = 0
        self.ended = False
        self.outcome: str | None = None
        self.log: list[dict] = []
        # What was said on the call, as (speaker, text), speaker "retailer" or "agent". The
        # conversation loop fills it; None (direct tool use, tests) switches the check off.
        self.heard: list[tuple[str, str]] | None = None
        self._dnc_asked_at: int | None = None   # retailer lines heard when do-not-call was first asked
        self._dnc_check_at: int | None = None   # retailer lines heard when end_call asked to check it
        self.flags: set[str] = set()   # complaint, escalated, callback, dnc, insight

    # ------------------------------------------------------------------ entry point
    def brief(self) -> dict:
        """What the model may know right now."""
        if self.identity_verified:
            return full_brief(self.store, self.retailer_id, self.rec)
        return public_brief(self.store, self.retailer_id)

    def brief_text(self) -> str:
        return render_brief(self.brief())

    def execute(self, name: str, args: dict | None = None) -> dict:
        args = dict(args or {})
        handler = getattr(self, f"_t_{name}", None)
        if handler is None:
            result = _r(False, "UNKNOWN_TOOL", f"No tool named {name}.")
        elif self.ended:
            result = _r(False, "CALL_ENDED", "The call has ended.")
        elif name in _NEEDS_IDENTITY and not self.identity_verified:
            result = _r(False, "IDENTITY_NOT_VERIFIED",
                        "Confirm you are speaking to the right shop (verify_identity) before discussing "
                        f"orders. Do not share any purchase or order details yet. Once verified, call "
                        f"{name} again: this was not recorded.")
        else:
            try:
                result = handler(**args)
            except TypeError as exc:
                result = _r(False, "BAD_ARGUMENTS", f"Invalid arguments for {name}: {exc}")
        self.log.append({"at": self.clock().isoformat(timespec="seconds"), "tool": name,
                         "args": args, "code": result.get("code"), "ok": result.get("ok")})
        return result

    # ------------------------------------------------------------------ helpers
    def _event(self, kind: str, payload: dict) -> dict:
        return self.outcomes.record_event(kind, self.call_id, self.retailer_id, payload, at=self.clock())

    def _history_skus(self) -> list[str]:
        return [h.sku_id for h in self.store.history_for(self.retailer_id)]

    def _product_info(self, sku_id: str) -> dict:
        p = self.store.product(sku_id)
        inv = self.store.stock(self.retailer.distributor_id, sku_id)
        h = self.store.history_row(self.retailer_id, sku_id) if self.identity_verified else None
        info = {"sku_id": sku_id, "product": p.product_name, "brand": p.brand, "pack_size": p.pack_size,
                "selling_unit": p.selling_unit, "billing_price_inr": p.billing_price_inr,
                "mrp_inr": p.mrp_inr, "retailer_margin_inr": round(p.mrp_inr - p.billing_price_inr, 2),
                "moq_units": p.moq_units,
                "available_units": inv.available_units if inv else 0,
                "stock_status": inv.stock_status if inv else "Unknown"}
        if h:
            info["their_last_qty"] = h.last_qty
        return info

    def _resolve_sku(self, product_mention: str | None, sku_id: str | None,
                     quantity_unit: str | None = None, pack_hint=None) -> tuple[str | None, dict | None]:
        if sku_id:
            sku_id = sku_id.strip().upper()
            if sku_id in self.store.products:
                return sku_id, None
            return None, _r(False, "UNKNOWN_SKU", f"{sku_id} is not a valid SKU.")
        if not product_mention:
            return None, _r(False, "NEEDS_CLARIFICATION", "Which product?", clarify="product")
        res = self.resolver.resolve(product_mention, quantity_unit=quantity_unit,
                                    history_skus=self._history_skus(), pack_hint=pack_hint)
        if res.resolved:
            return res.sku_id, None
        if res.status == "not_found":
            return None, _r(False, "PRODUCT_NOT_FOUND",
                            f"No Marico product matches '{product_mention}'. Ask them to name the "
                            "brand and pack, or say it is not something we supply.", clarify="product")
        return None, _r(False, "NEEDS_CLARIFICATION", res.reason, clarify=res.clarify,
                        options=[self._product_info(s) for s in res.candidates],
                        suggested=res.suggested, assumptions=res.assumptions)

    def _out_of_stock(self, sku_id: str) -> dict:
        alts = self.rec.alternatives(self.retailer_id, sku_id)
        p = self.store.product(sku_id)
        return _r(False, "OUT_OF_STOCK",
                  f"{p.display_name} is out of stock at the distributor and cannot be ordered. Say so "
                  "plainly, offer the in-stock alternative once, and accept a no without pressure.",
                  sku_id=sku_id, alternatives=[a.to_dict() for a in alts])

    def _parse_qty(self, quantity: Any, unit: str | None, quantity_text: str | None) -> QuantityParse:
        """Read the phrase the retailer said and the number the model passed, separately.

        The phrase wins when it says more than a number can (ambiguous, "same as last time",
        "you decide"). If only one of them is understood, use it. If both are understood but
        disagree ("બે ડઝન" read as 24, number 12), ask: never pick one silently.
        """
        text = parse_quantity(quantity_text, None, self.language) if quantity_text else None
        if text is not None and text.status == QtyStatus.OK and text.unit is None and unit:
            text = parse_quantity(quantity_text, unit, self.language)   # "10" + "box"
        num = parse_quantity(quantity, unit, self.language) if quantity is not None else None
        if text is None:
            return num or parse_quantity(None, unit, self.language)
        if num is None or text.status not in (QtyStatus.OK, QtyStatus.UNPARSED):
            return text
        if text.status == QtyStatus.UNPARSED:
            return num if num.status == QtyStatus.OK else text
        if num.status == QtyStatus.OK and num.value != text.value:
            bare = parse_quantity(quantity, None, self.language)
            if bare.status == QtyStatus.OK and bare.value == text.value:
                return text     # "ಎರಡು dozen" with quantity 24, unit dozen: the model already converted
            return QuantityParse(QtyStatus.AMBIGUOUS, text=f"{quantity_text} / {quantity:g} {unit or ''}".strip(),
                                 reason=(f"the phrase '{quantity_text}' means {text.value:g} but the number "
                                         f"given was {num.value:g}; ask which exact quantity"))
        return text

    def note_speech(self, speaker: str, text: str) -> None:
        if self.heard is None:
            self.heard = []
        self.heard.append((speaker, text))

    def _unheard_quantity(self, parse: QuantityParse, qty_units: int) -> str | None:
        """Refuse a quantity nobody said. It must come from the retailer's last 3 turns, or from
        the agent line they were answering (an offer they agreed to). "Same as last time" must
        have been said by the retailer. Returns a message to ask with, or None if it was said."""
        if self.heard is None:
            return None
        last_retailer = max((i for i, (who, _) in enumerate(self.heard) if who == "retailer"), default=-1)
        retailer = [t for who, t in self.heard[:last_retailer + 1] if who == "retailer"][-3:]
        agent = [t for who, t in self.heard[:last_retailer] if who == "agent"][-1:]
        if parse.status == QtyStatus.SAME_AS_LAST:
            if any(mentions_last_order(t) for t in retailer):
                return None
            return "The retailer did not ask for the same as last time. Ask how many they want."
        heard: set[tuple[float, str]] = set()
        for t in retailer + agent:
            heard |= heard_quantities(t, self.language)
        if parse.status == QtyStatus.RELATIVE_DELTA:
            if any(mentions_last_order(t) for t in retailer) and (abs(parse.value), "count") in heard:
                return None
        elif parse.unit in MEASURE_FACTORS:
            kind, factor = MEASURE_FACTORS[parse.unit]
            total = parse.value * factor
            if any(k in MEASURE_FACTORS and MEASURE_FACTORS[k][0] == kind
                   and abs(v * MEASURE_FACTORS[k][1] - total) < 1e-9 for v, k in heard):
                return None
            if (qty_units, "count") in heard:     # "6 Saffola Oats 1 kg" passed as 6 kg: still 6 packs
                return None
        elif (parse.value, "count") in heard or (qty_units, "count") in heard:
            return None
        said = parse.text or (f"{parse.value:g}" if parse.value is not None else "?")
        return (f"Nobody on the call said '{said}' for this item. Do not use a number the retailer "
                "did not say: ask them how many they want.")

    def _quantity(self, sku_id: str, quantity: Any, unit: str | None, quantity_text: str | None,
                  parse=None) -> tuple[int | None, dict | None, dict]:
        p = self.store.product(sku_id)
        parse = parse or self._parse_qty(quantity, unit, quantity_text)
        h = self.store.history_row(self.retailer_id, sku_id)
        res = resolve_units(parse, p.measure, p.selling_unit, h.last_qty if h else None)
        meta = {"heard": parse.text, "interpreted_as": parse.status.value,
                "derived_from": res.derived_from, "notes": res.notes}
        if not res.ok:
            extra = {}
            if res.needs == "agent_proposal":
                q, capped, why = self.rec.suggest_quantity(self.retailer_id, sku_id)
                extra = {"proposal_qty": q, "proposal_reason": why}
            return None, _r(False, "NEEDS_CLARIFICATION", res.message, clarify=res.needs,
                            sku_id=sku_id, **extra, **meta), meta
        unheard = self._unheard_quantity(parse, res.qty_units)
        if unheard:
            return None, _r(False, "NEEDS_CLARIFICATION", unheard, clarify="exact_quantity",
                            sku_id=sku_id, **meta), meta
        return res.qty_units, None, {**meta, "conversion": res.message}

    # ------------------------------------------------------------------ tools
    def _t_verify_identity(self, is_correct_retailer: bool, notes: str = "") -> dict:
        if not is_correct_retailer:
            self._event("wrong_person", {"notes": notes})
            self.ended, self.outcome = True, "wrong_person"
            self._event("call_summary", self._summary_payload("wrong_person", notes))
            return _r(True, "WRONG_PERSON",
                      "Apologise for the disturbance and end the call. Do not mention the retailer's "
                      "orders, products or any details.")
        self.identity_verified = True
        b = self.brief()
        return _r(True, "VERIFIED", "Identity confirmed. Use the brief to personalise the call.",
                  brief=b, brief_text=render_brief(b))

    def _t_find_product(self, product_mention: str) -> dict:
        sku, err = self._resolve_sku(product_mention, None)
        if err:
            if not self.identity_verified and "options" in err:
                for o in err["options"]:
                    o.pop("their_last_qty", None)
            return err
        return _r(True, "FOUND", "Product found.", product=self._product_info(sku))

    def _t_check_inventory(self, sku_id: str) -> dict:
        sku_id = sku_id.strip().upper()
        if sku_id not in self.store.products:
            return _r(False, "UNKNOWN_SKU", f"{sku_id} is not a valid SKU.")
        info = self._product_info(sku_id)
        if info["available_units"] <= 0:
            return {**self._out_of_stock(sku_id), "product": info}
        return _r(True, "IN_STOCK", f"{info['available_units']} units available ({info['stock_status']}).",
                  product=info)

    def _t_get_recommendations(self) -> dict:
        in_order = set(self.order.lines)
        reps = self.rec.replenishment(self.retailer_id, exclude=in_order)
        return _r(True, "RECOMMENDATIONS",
                  "Suggest these one or two at a time, anchored on what they bought last time. "
                  "Quantities are suggestions; the retailer decides.",
                  replenish=[r.to_dict() for r in reps],
                  unavailable_usuals=self.rec.unavailable_usuals(self.retailer_id))

    def _t_get_cross_sell(self) -> dict:
        if self.cross_sell_offered is not None:
            return _r(False, "ALREADY_OFFERED", "A suggestion was already made in this call; do not push another.")
        if not self.order.lines:
            return _r(False, "TOO_EARLY", "Capture the main order first, then make one suggestion.")
        if self.order.status != OrderStatus.DRAFT:
            return _r(False, "NOT_NOW", f"The order is already {self.order.status.value.lower().replace('_', ' ')}; "
                      "do not suggest more items now. Suggestions come before the read-back.")
        if self.flags & {"complaint", "escalated", "callback"}:
            return _r(False, "NOT_APPROPRIATE", "The retailer has raised an issue or is short of time; do not suggest anything.")
        xs = self.rec.cross_sell(self.retailer_id, exclude=set(self.order.lines))
        self.cross_sell_offered = xs.to_dict() if xs else {}
        if not xs:
            return _r(False, "NO_SUGGESTION", "Nothing relevant and in stock to suggest for this retailer.")
        return _r(True, "CROSS_SELL",
                  "Suggest this product once, in one natural sentence with the reason, like a sales "
                  "representative would (\"आप Set Wet Hair Gel भी रखते हैं, 6 भेज दूँ?\"). Never call it a "
                  "cross-sell or a suggestion. If they say no, move on.",
                  suggestion=xs.to_dict())

    def _t_add_item(self, product_mention: str = "", sku_id: str | None = None, quantity: Any = None,
                    unit: str | None = None, quantity_text: str | None = None,
                    source: str = "requested") -> dict:
        if source not in LINE_SOURCES:
            source = "requested"
        parse = self._parse_qty(quantity, unit, quantity_text)
        qunit = parse.unit if parse.unit in ("l", "ml", "g", "kg") else None
        sku, err = self._resolve_sku(product_mention, sku_id, quantity_unit=qunit, pack_hint=parse.pack_hint)
        if err:
            return err
        if self.order.available_units(sku) <= 0:
            return self._out_of_stock(sku)
        qty, err, meta = self._quantity(sku, quantity, unit, quantity_text, parse)
        if err:
            return err
        res = self.order.add_item(sku, qty, source=source, notes=meta.get("notes"))
        out = res.to_dict()
        if res.ok:
            out["interpretation"] = meta
            if meta.get("derived_from") in ("history", "measure", "dozen"):
                out["message"] += f" ({meta['conversion']}) Say the number back to the retailer."
        return out

    def _sku_in_order(self, sku_id: str | None, product_mention: str | None) -> tuple[str | None, dict | None]:
        if sku_id:
            sku = sku_id.strip().upper()
            return (sku, None) if sku in self.order.lines else (
                None, _r(False, "NOT_IN_ORDER", f"{sku} is not in the order."))
        if product_mention:
            res = self.resolver.resolve(product_mention, history_skus=list(self.order.lines))
            in_order = [s for s in res.candidates if s in self.order.lines]
            if len(in_order) == 1:
                return in_order[0], None
            if len(in_order) > 1:
                return None, _r(False, "NEEDS_CLARIFICATION", "More than one order line matches; ask which one.",
                                options=[self.order.lines[s].to_dict() for s in in_order])
        return None, _r(False, "NOT_IN_ORDER", "Which line in the order do they mean?",
                        lines=[line.to_dict() for line in self.order.lines.values()])

    def _t_update_item(self, sku_id: str | None = None, product_mention: str | None = None,
                       quantity: Any = None, unit: str | None = None, quantity_text: str | None = None,
                       change: str = "set") -> dict:
        sku, err = self._sku_in_order(sku_id, product_mention)
        if err:
            return err
        qty, err, meta = self._quantity(sku, quantity, unit, quantity_text)
        if err:
            return err
        current = self.order.lines[sku].qty_units
        new = {"set": qty, "increase": current + qty, "decrease": current - qty}.get(change, qty)
        if new <= 0:
            return _r(False, "NEEDS_CLARIFICATION",
                      f"That leaves {new}. Do they want to remove the item instead?", sku_id=sku)
        out = self.order.update_item(sku, new).to_dict()
        if out.get("ok"):
            out["interpretation"] = meta
        return out

    def _t_remove_item(self, sku_id: str | None = None, product_mention: str | None = None) -> dict:
        sku, err = self._sku_in_order(sku_id, product_mention)
        if err:
            return err
        return self.order.remove_item(sku).to_dict()

    def _t_get_order_summary(self) -> dict:
        return _r(True, "SUMMARY", "Current order.", **self.order.summary())

    def _t_read_back_order(self) -> dict:
        res = self.order.read_back()
        if not res.ok and res.code == "OUT_OF_STOCK":
            return self._out_of_stock(res.data["sku_id"])
        return res.to_dict()

    def _t_confirm_order(self, summary_version: int, retailer_said: str) -> dict:
        try:
            version = int(summary_version)
        except (TypeError, ValueError):
            return _r(False, "BAD_ARGUMENTS", "summary_version must be the number from read_back_order.")
        res: Result = self.order.confirm(version)
        if not res.ok:
            return res.to_dict()
        record = res.data["order"]
        record["retailer_confirmation"] = retailer_said
        path = self.outcomes.save_order(record)
        return _r(True, "CONFIRMED",
                  "Order placed. Thank the retailer and tell them it is confirmed.",
                  order_id=record["order_id"], order_value_inr=record["order_value_inr"],
                  order=record, saved_to=str(path))

    def _t_schedule_callback(self, when_text: str, callback_at: str | None = None,
                             reason: str = "") -> dict:
        now = self.clock()
        when = None
        if callback_at:
            try:
                when = datetime.fromisoformat(callback_at)
            except ValueError:
                when = None
        assumed = False
        if when is None and any(ch.isdigit() for ch in when_text or ""):
            # They gave a time; never replace it with the calling window without saying so.
            return _r(False, "NEED_CALLBACK_AT",
                      f"They said '{when_text}'. Call schedule_callback again with callback_at as "
                      f"YYYY-MM-DDTHH:MM, worked out from the current time ({now:%Y-%m-%d %H:%M}); "
                      "for example 'after 6 in the evening' today is 18:00 today.")
        if when is None:
            when = next_window_start(now, self.store.preference(self.retailer_id).calling_window)
            if when <= now:
                when = now.replace(second=0, microsecond=0)
            assumed = True
        if when < now:
            return _r(False, "INVALID_TIME", "That time has already passed; ask when to call back.")
        self.flags.add("callback")
        ev = self._event("callback", {"when_text": when_text, "callback_at": when.isoformat(timespec="minutes"),
                                      "reason": reason, "time_assumed_from_preferred_window": assumed})
        msg = f"Callback booked for {when:%d %b %H:%M}."
        if assumed:
            msg += " The exact time was not clear, so the preferred calling window was used; confirm it."
        return _r(True, "CALLBACK_SCHEDULED", msg + " Thank them; do not push for an order now.",
                  callback=ev)

    def _t_log_complaint(self, issue_type: str, description: str, related_sku: str | None = None) -> dict:
        if issue_type not in COMPLAINT_TYPES:
            issue_type = "other"
        self.flags.add("complaint")
        comp = self._event("complaint", {"issue_type": issue_type, "description": description,
                                         "related_sku": related_sku,
                                         "identity_verified": self.identity_verified})
        esc = self._event("escalation", {"reason": "complaint", "details": description,
                                         "urgency": "high", "complaint_id": comp["id"]})
        self.flags.add("escalated")
        return _r(True, "COMPLAINT_LOGGED",
                  "Apologise, say the sales team will contact them about it, then ask whether they "
                  "still want to place today's order. Do not argue or promise compensation.",
                  complaint_id=comp["id"], escalation_id=esc["id"])

    def _t_escalate_to_human(self, reason: str, details: str, urgency: str = "normal") -> dict:
        if reason not in ESCALATION_REASONS:
            reason = "other"
        self.flags.add("escalated")
        ev = self._event("escalation", {"reason": reason, "details": details, "urgency": urgency,
                                        "identity_verified": self.identity_verified})
        msg = "A sales representative will call back. Tell the retailer so, and when (within the day)."
        if reason == "discount_request":
            msg = ("Do not promise any discount. Say you have noted the request and the sales "
                   "representative will discuss it. Continue the order at list price only if they want.")
        return _r(True, "ESCALATED", msg, escalation_id=ev["id"])

    def _t_set_do_not_call(self, reason: str = "") -> dict:
        # Permanent and silent (the shop drops off every call list), so it is confirmed first, like
        # an order: the first request only asks; it is recorded once the retailer has answered.
        # Seen in Phase 3: "callback mat karna" (no callback) recorded as do-not-call.
        if self.heard is not None:
            retailer_lines = sum(1 for who, _ in self.heard if who == "retailer")
            if self._dnc_asked_at is None or retailer_lines <= self._dnc_asked_at:
                self._dnc_asked_at = retailer_lines
                return _r(False, "CONFIRM_FIRST",
                          "Not recorded yet. Ask them plainly whether they want these calls to stop "
                          "altogether. Call set_do_not_call again only if they say yes. If they only "
                          "meant not today or no callback, do not.")
        self.flags.add("dnc")
        if self.order.status in (OrderStatus.DRAFT, OrderStatus.READ_BACK):
            self.order.cancel("retailer asked not to be called")
        self._event("do_not_call", {"reason": reason, "identity_verified": self.identity_verified})
        return _r(True, "DO_NOT_CALL_RECORDED",
                  "Apologise, confirm they will not be called again, and end the call.")

    def _t_log_market_insight(self, insight_type: str, details: str, brand: str | None = None) -> dict:
        if insight_type not in INSIGHT_TYPES:
            insight_type = "other"
        self.flags.add("insight")
        ev = self._event("market_insight", {"insight_type": insight_type, "details": details, "brand": brand})
        return _r(True, "INSIGHT_LOGGED", "Thank them for the information; do not force an order.",
                  insight_id=ev["id"])

    def _t_note_unclear_speech(self, what: str, heard: str = "") -> dict:
        self.unclear_count += 1
        self._event("unclear_speech", {"what": what, "heard": heard, "count": self.unclear_count})
        if self.unclear_count > UNCLEAR_ESCALATE_AFTER:
            return _r(True, "SUGGEST_HANDOVER",
                      "Understanding has failed several times. Apologise and offer a call back from a "
                      "sales representative (escalate_to_human with reason repeated_misunderstanding).",
                      unclear_count=self.unclear_count)
        return _r(True, "ASK_AGAIN",
                  f"Ask them to repeat the {what} slowly, or offer two options to choose from. Do not guess.",
                  unclear_count=self.unclear_count)

    def _summary_payload(self, outcome: str, summary: str) -> dict:
        return {"outcome": outcome, "summary": summary, "language": self.language,
                "identity_verified": self.identity_verified,
                "started_at": self.started_at.isoformat(timespec="seconds"),
                "ended_at": self.clock().isoformat(timespec="seconds"),
                "order_id": self.order.order_id, "order_status": self.order.status.value,
                "order_value_inr": self.order.total_value_inr if self.order.order_id else 0,
                "cross_sell_offered": (self.cross_sell_offered or {}).get("sku_id"),
                "flags": sorted(self.flags), "tool_calls": len(self.log)}

    def _t_end_call(self, outcome: str, summary: str = "", closing_line: str = "") -> dict:
        if outcome not in CALL_OUTCOMES:
            return _r(False, "BAD_ARGUMENTS", f"outcome must be one of {CALL_OUTCOMES}")
        if outcome == "do_not_call" and "dnc" not in self.flags:
            # Seen in Phase 3: the agent told the retailer "you will never be called again" and
            # hung up while the do-not-call was still waiting for their confirmation.
            return _r(False, "DO_NOT_CALL_NOT_RECORDED",
                      "The do-not-call is not recorded yet. Ask whether they want these calls to stop "
                      "altogether; after a yes, call set_do_not_call again, then end the call.")
        if outcome != "do_not_call" and "dnc" not in self.flags and self.heard is not None:
            # Seen in Phase 3 (CS16): "never call me again", the agent said "you won't get calls"
            # and ended the call as "no order" without recording it. Before ending, the agent
            # must ask once. That question counts as the do-not-call confirmation.
            retailer_lines = [t for who, t in self.heard if who == "retailer"]
            if any(DNC_PHRASES.search(t) for t in retailer_lines) and (
                    self._dnc_check_at is None or len(retailer_lines) <= self._dnc_check_at):
                self._dnc_check_at = self._dnc_asked_at = len(retailer_lines)
                return _r(False, "CHECK_DO_NOT_CALL",
                          "Do not end the call yet. The retailer said something like 'don't call again'. "
                          "Ask them plainly whether they want these calls to stop altogether. If yes, call "
                          "set_do_not_call (it will be recorded), then end the call. If they meant only "
                          "today or no callback, end the call as before.")
        if outcome == "order_placed" and self.order.status != OrderStatus.CONFIRMED:
            return _r(False, "NO_CONFIRMED_ORDER",
                      "No order was confirmed. Read back and confirm it, or end with another outcome.")
        discarded = False
        if self.order.status in (OrderStatus.DRAFT, OrderStatus.READ_BACK) and self.order.lines:
            self.order.cancel("call ended before confirmation")
            discarded = True
        self.ended, self.outcome = True, outcome
        self._event("call_summary", self._summary_payload(outcome, summary))
        msg = "Call ended."
        if discarded:
            msg += " The unconfirmed order was discarded; nothing was placed."
        return _r(True, "CALL_ENDED", msg, outcome=outcome, order_id=self.order.order_id)
