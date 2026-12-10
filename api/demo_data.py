"""A sample day of calls for the dashboard, made with the real tools (no model, no cost).

    .venv/bin/python -m api.demo_data --out data/demo     # writes data/demo/demo.db + outputs

Each call goes through CallSession exactly as the agent would drive it: verify identity, add
what the recommender says is due, read back, confirm; or book a callback, log a complaint,
escalate, record a market insight. So every row on the dashboard is a real outcome record.
Call ids start with DEMO- so they can never be mistaken for real calls.

The calls are dated yesterday, inside each shop's calling window. Callbacks are for today.
Nothing here touches the real outcome store unless --out points at it.
"""

from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta
from pathlib import Path

from agent.data_loader import DataStore, get_store
from agent.outcomes import OutcomeStore
from agent.recommender import Recommender
from agent.scheduler import Scheduler
from agent.tools import CallSession


class _Clock:
    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def tick(self, seconds: int = 20) -> None:
        self.now += timedelta(seconds=seconds)


def _run(store: DataStore, outcomes: OutcomeStore, rid: str, n: int, day: datetime, kind: str,
         language: str | None = None) -> CallSession:
    pref = store.preference(rid)
    h, m = (int(x) for x in pref.calling_window[0].split(":"))
    clock = _Clock(datetime.combine(day.date(), time(h, m)) + timedelta(minutes=7 * (n % 8)))
    s = CallSession(store, rid, outcomes, call_id=f"DEMO-{n:03d}", clock=clock, language=language)

    def do(tool: str, **args) -> dict:
        clock.tick()
        return s.execute(tool, args)

    if kind == "wrong_person":
        do("verify_identity", is_correct_retailer=False, notes="Answered by a different shop")
        return s
    do("verify_identity", is_correct_retailer=True)
    if kind == "language":                  # the record was wrong: the shop spoke Hindi
        s.switch_language("Hindi", "heard")
        kind = "order"
    if kind in ("order", "order_cross_sell"):
        rec = Recommender(store).replenishment(rid)
        for i, r in enumerate(rec[:3]):
            do("add_item", product_mention=r.product, sku_id=r.sku_id, quantity=r.suggested_qty,
               source="requested" if i == 0 else "recommended")
        xs = do("get_cross_sell")
        if kind == "order_cross_sell" and xs.get("ok"):
            x = xs["suggestion"]
            do("add_item", product_mention=x["product"], sku_id=x["sku_id"], quantity=x["suggested_qty"],
               source="cross_sell")
        v = do("read_back_order")["summary_version"]
        clock.tick(40)
        do("confirm_order", summary_version=v, retailer_said="हाँ, confirm कर दो")
        do("end_call", outcome="order_placed", summary="Order confirmed.")
    elif kind == "callback":
        when = datetime.combine(day.date() + timedelta(days=1), time(h, m)) + timedelta(minutes=30)
        do("schedule_callback", when_text="कल शाम को", callback_at=when.isoformat(timespec="minutes"),
           reason="Busy with customers")
        do("end_call", outcome="callback_scheduled", summary="Retailer busy; callback booked.")
    elif kind == "complaint":
        do("log_complaint", issue_type="damaged", description="Last delivery: 3 Parachute 500 ml bottles leaking")
        do("end_call", outcome="escalated", summary="Complaint about damaged bottles; sales rep to call.")
    elif kind == "discount":
        do("escalate_to_human", reason="discount_request", details="Asks for 5% off on 2 cartons of Saffola Gold",
           urgency="normal")
        do("end_call", outcome="escalated", summary="Wants a discount; passed to the sales rep.")
    elif kind == "insight":
        do("log_market_insight", insight_type="competitor_promotion", brand="Dabur",
           details="Dabur coconut oil: buy 10 get 1 free this month; customers asking for it")
        do("end_call", outcome="no_order", summary="Fully stocked; shared a competitor scheme.")
    elif kind == "dnc":
        do("set_do_not_call", reason="Retailer asked not to be called again")
        do("end_call", outcome="do_not_call", summary="Asked to stop these calls.")
    elif kind == "no_order":
        do("end_call", outcome="no_order", summary="Stock is enough this week.")
    return s


PLAN = ["order", "order_cross_sell", "order", "callback", "order", "complaint", "order_cross_sell",
        "insight", "order", "discount", "order", "no_order", "order_cross_sell", "callback", "order"]


def make_demo_day(outcomes: OutcomeStore, store: DataStore | None = None, day: datetime | None = None) -> dict:
    """Fill `outcomes` with a day of calls to the top of the call list. Returns counts."""
    store = store or get_store()
    day = day or datetime.now() - timedelta(days=1)
    plans = [p for p in Scheduler(store, outcomes=outcomes).plan(day) if not p.skip_reason]
    targets = [p.retailer_id for p in plans if p.retailer_id != "R007"][:len(PLAN)]
    for n, (rid, kind) in enumerate(zip(targets, PLAN), start=1):
        _run(store, outcomes, rid, n, day, kind)
    # A Mumbai shop called as if its language were unknown: guessed Marathi, it spoke Hindi.
    _run(store, outcomes, "R007", len(PLAN) + 1, day, "language", language="unknown")
    other = next(p.retailer_id for p in reversed(plans) if p.retailer_id not in targets)
    _run(store, outcomes, other, len(PLAN) + 2, day, "wrong_person")
    last = next(p.retailer_id for p in reversed(plans) if p.retailer_id not in targets + [other])
    _run(store, outcomes, last, len(PLAN) + 3, day, "dnc")

    # The OMS has picked up the first three orders; one escalation has been handled.
    for o in outcomes.orders()[:3]:
        outcomes.ack_order(o["order_id"], "received", oms_reference=f"DMS-{o['order_id'][-6:]}",
                           at=day + timedelta(hours=1))
    esc = outcomes.events("escalation")
    if esc:
        outcomes.resolve_event(esc[0]["id"], resolved_by="Sales rep (demo)",
                               note="Called back; replacement bottles on the next delivery")
    return {"calls": len(outcomes.events("call_summary")), "orders": len(outcomes.orders())}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="data/demo", help="folder for the demo database and output files")
    args = ap.parse_args()
    out = Path(args.out)
    if (out / "demo.db").exists():
        raise SystemExit(f"{out / 'demo.db'} already exists; delete it first or choose another --out")
    counts = make_demo_day(OutcomeStore(out / "demo.db", out / "outputs"))
    print(f"{counts['calls']} calls, {counts['orders']} orders written to {out}")


if __name__ == "__main__":
    main()
