"""Who to call, and when: a daily ranked call list.

Hard filters (never overridden by score):
  * Do_Not_Call in the data, or a do-not-call request recorded during a call  -> never dial
  * only inside the retailer's Preferred_Calling_Window
  * a scheduled callback replaces the normal window for that retailer
  * nothing worth selling right now (no due SKU in stock and no cross-sell)   -> skip today

Priority score in [0, 1] (weights are [ASSUMPTION] and tunable):
  urgency       0.45  how overdue the retailer is (recency vs purchase frequency, and the
                      share of their SKUs that are due)
  value         0.25  Typical_Order_Value relative to the highest in the base
  availability  0.20  share of their due SKUs the distributor can actually supply
  cross_sell    0.10  a relevant, in-stock cross-sell exists
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta

from agent.data_loader import DataStore
from agent.outcomes import OutcomeStore
from agent.recommender import DUE_THRESHOLD, Recommender

WEIGHTS = {"urgency": 0.45, "value": 0.25, "availability": 0.20, "cross_sell": 0.10}


@dataclass
class CallPlan:
    retailer_id: str
    retailer_name: str
    city: str
    language: str
    score: float
    components: dict
    window: tuple[str, str]
    eligible_now: bool
    next_slot: str | None           # ISO datetime of the next allowed call time
    skip_reason: str | None = None
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _t(hhmm: str) -> time:
    h, m = hhmm.split(":")
    return time(int(h), int(m))


def in_window(now: datetime, window: tuple[str, str]) -> bool:
    return _t(window[0]) <= now.time() < _t(window[1])


def next_window_start(now: datetime, window: tuple[str, str]) -> datetime:
    start = datetime.combine(now.date(), _t(window[0]))
    if in_window(now, window):
        return now
    return start if now < start else start + timedelta(days=1)


class Scheduler:
    def __init__(self, store: DataStore, recommender: Recommender | None = None,
                 outcomes: OutcomeStore | None = None):
        """With `outcomes`, do-not-call requests saved on earlier calls are excluded
        automatically, on top of the workbook's Do_Not_Call flag."""
        self.store = store
        self.rec = recommender or Recommender(store)
        self.outcomes = outcomes
        self._max_value = max(p.typical_order_value_inr for p in store.preferences.values())

    def score(self, retailer_id: str) -> tuple[float, dict, list[str]]:
        pref = self.store.preference(retailer_id)
        rows = self.store.history_for(retailer_id)
        reasons = []
        if rows:
            recency = min(r.days_since_last_order for r in rows)
            recency_score = min(recency / pref.purchase_frequency_days, 2.0) / 2.0
            due = [r for r in rows
                   if (self.rec.sku_signals(retailer_id, r.sku_id) or {}).get("due_ratio", 0) >= DUE_THRESHOLD]
            due_share = len(due) / len(rows)
            in_stock_due = [r for r in due
                            if (inv := self.store.stock_for_retailer(retailer_id, r.sku_id)) and inv.available_units > 0]
            availability = len(in_stock_due) / len(due) if due else 0.0
            reasons.append(f"last order {recency} days ago vs usual every {pref.purchase_frequency_days} days")
            reasons.append(f"{len(due)}/{len(rows)} usual SKUs due, {len(in_stock_due)} of them in stock")
        else:
            recency_score, due_share, availability = 0.5, 0.0, 0.0
            in_stock_due = []
        urgency = 0.5 * recency_score + 0.5 * due_share
        value = pref.typical_order_value_inr / self._max_value if self._max_value else 0.0
        xs = self.rec.cross_sell(retailer_id)
        if xs:
            reasons.append(f"cross-sell: {xs.product}")
        comps = {"urgency": round(urgency, 3), "value": round(value, 3),
                 "availability": round(availability, 3), "cross_sell": 1.0 if xs else 0.0,
                 "due_in_stock": len(in_stock_due)}
        total = sum(WEIGHTS[k] * comps[k] for k in WEIGHTS)
        return round(total, 4), comps, reasons

    def plan(self, now: datetime | None = None, dnc_overrides: set[str] | None = None,
             callbacks: dict[str, datetime] | None = None) -> list[CallPlan]:
        """Ranked call list. Skipped retailers are included (at the end) with the reason."""
        now = now or datetime.combine(self.store.as_of_date, time(10, 0))
        dnc_overrides = set(dnc_overrides or ())
        if self.outcomes is not None:
            dnc_overrides |= self.outcomes.dnc_retailers()
        callbacks = callbacks or {}
        plans = []
        for rid, r in self.store.retailers.items():
            pref = self.store.preference(rid)
            score, comps, reasons = self.score(rid)
            plan = CallPlan(rid, r.name, r.city, pref.preferred_language, score, comps,
                            pref.calling_window, False, None, reasons=reasons)
            if pref.do_not_call or rid in dnc_overrides:
                plan.skip_reason = "do_not_call"
                plan.score = 0.0
            elif rid in callbacks:
                cb = callbacks[rid]
                plan.next_slot = cb.isoformat(timespec="minutes")
                plan.eligible_now = now >= cb
                plan.reasons.insert(0, f"callback requested for {plan.next_slot}")
                plan.score = round(min(1.0, score + 0.25), 4)   # promised callbacks come first
            elif comps["due_in_stock"] == 0 and comps["cross_sell"] == 0:
                plan.skip_reason = "nothing_to_sell_now"
            else:
                plan.eligible_now = in_window(now, pref.calling_window)
                plan.next_slot = next_window_start(now, pref.calling_window).isoformat(timespec="minutes")
            plans.append(plan)
        plans.sort(key=lambda p: (p.skip_reason is not None, not p.eligible_now, -p.score, p.retailer_id))
        return plans

    def callable_now(self, now: datetime, **kw) -> list[CallPlan]:
        return [p for p in self.plan(now, **kw) if p.eligible_now and not p.skip_reason]


def is_dialable(store: DataStore, retailer_id: str, dnc_overrides: set[str] | None = None) -> tuple[bool, str]:
    """The last check before any call starts."""
    if retailer_id not in store.retailers:
        return False, "unknown_retailer"
    if store.preference(retailer_id).do_not_call or retailer_id in (dnc_overrides or set()):
        return False, "do_not_call"
    return True, "ok"


def default_now(store: DataStore) -> datetime:
    return datetime.combine(store.as_of_date if isinstance(store.as_of_date, date) else date.today(),
                            time(10, 0))
