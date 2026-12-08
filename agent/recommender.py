"""Rule-based, explainable recommendations: what to suggest, how much, and one cross-sell.

Every number here can be explained to a retailer or a sales manager in one sentence.
Tunable constants are at the top and marked [ASSUMPTION] where they are our choice.

Signals used per retailer x SKU (Purchase_History):
    daily_rate     = Average_Monthly_Quantity / 30
    coverage_days  = Last_Order_Quantity / daily_rate   (how long the last order should last)
    due_ratio      = Days_Since_Last_Order / coverage_days   (>= 1 means likely run out)

How much to suggest (option C, agreed 2026-12-08: "cover the cycle and refill an empty shelf"):
    cycle_need     = daily_rate x Purchase_Frequency_Days      (sales until the next order)
    overdue_days   = max(0, Days_Since_Last_Order - coverage_days)
    buffer         = daily_rate x overdue_days, at most one cycle
                     (they ran out that many days before reordering, so their stock was too
                     thin; add that many days as a safety buffer)
    suggested      = (cycle_need + buffer) x trend, trend = last / previous order clipped to ±10%
    then at least MOQ, and never more than distributor stock.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from agent.data_loader import DataStore, Product

# [ASSUMPTION] tunable thresholds
DUE_THRESHOLD = 0.8          # suggest replenishment when 80% of the expected cover has passed
TREND_CLIP = (0.9, 1.1)      # last vs previous order can move the suggestion at most ±10%
MAX_BUFFER_CYCLES = 1.0      # the refill buffer is at most one purchase cycle of sales
TRIAL_QTY = 3                # starter quantity for a product the retailer has never bought
MAX_REPLENISH_SUGGESTIONS = 5

NO_OPPORTUNITY = "No clear opportunity"
# Cross_Sell_Opportunity tag -> (kind, candidate SKUs in preference order)
CROSS_SELL_RULES = {
    "Saffola Gold replenishment": ("cross_sell", ["P006", "P007"]),
    "Parachute 200 ml to 500 ml trade-up": ("trade_up", ["P001"]),
    "Livon / Set Wet personal care cross-sell": ("cross_sell", ["P012", "P014", "P013", "P015"]),
    "Saffola Oats cross-sell": ("cross_sell", ["P009", "P011", "P010"]),
}


@dataclass
class Recommendation:
    sku_id: str
    product: str
    kind: str                     # replenish | cross_sell | trade_up | alternative
    suggested_qty: int
    reason: str
    last_qty: int | None = None
    avg_monthly_qty: float | None = None
    days_since_last_order: int | None = None
    due_ratio: float | None = None
    available_units: int = 0
    stock_status: str = ""
    capped_by_stock: bool = False
    unit_price_inr: float = 0.0

    @property
    def value_inr(self) -> float:
        return round(self.suggested_qty * self.unit_price_inr, 2)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["value_inr"] = self.value_inr
        return d


class Recommender:
    def __init__(self, store: DataStore):
        self.store = store

    # ------------------------------------------------------------------ signals
    def sku_signals(self, retailer_id: str, sku_id: str) -> dict | None:
        h = self.store.history_row(retailer_id, sku_id)
        if not h:
            return None
        daily = h.avg_monthly_qty / 30 if h.avg_monthly_qty > 0 else 0
        coverage = (h.last_qty / daily) if daily > 0 else math.inf
        due = h.days_since_last_order / coverage if coverage not in (0, math.inf) else 0.0
        return {"daily_rate": daily, "coverage_days": coverage, "due_ratio": due, "row": h}

    def _stock(self, retailer_id: str, sku_id: str) -> tuple[int, str]:
        inv = self.store.stock_for_retailer(retailer_id, sku_id)
        return (inv.available_units, inv.stock_status) if inv else (0, "Unknown")

    # ------------------------------------------------------------------ how much
    def suggest_quantity(self, retailer_id: str, sku_id: str) -> tuple[int, bool, str]:
        """Return (qty, capped_by_stock, explanation)."""
        p = self.store.product(sku_id)
        available, _ = self._stock(retailer_id, sku_id)
        h = self.store.history_row(retailer_id, sku_id)
        if h is None:
            qty = max(p.moq_units, TRIAL_QTY)
            why = f"trial quantity of {qty} for a product they have not bought before"
        else:
            freq = self.store.preference(retailer_id).purchase_frequency_days
            daily = h.avg_monthly_qty / 30
            cycle_need = daily * freq
            coverage = h.last_qty / daily if daily > 0 else math.inf
            overdue_days = max(0.0, h.days_since_last_order - coverage) if coverage != math.inf else 0.0
            buffer = min(daily * overdue_days, MAX_BUFFER_CYCLES * cycle_need)
            trend = 1.0
            if h.previous_qty > 0:
                trend = min(max(h.last_qty / h.previous_qty, TREND_CLIP[0]), TREND_CLIP[1])
            qty = max(p.moq_units, int(round((cycle_need + buffer) * trend)))
            why = f"{cycle_need:.1f} to cover ~{freq} days until the next order (sells ~{h.avg_monthly_qty:g}/month)"
            if buffer > 0:
                why += (f" + {buffer:.1f} buffer (last order should have lasted ~{coverage:.0f} days, "
                        f"it has been {h.days_since_last_order}, so they have likely run out)")
            if trend != 1.0:
                why += f", × {trend:.2f} for the {'rising' if trend > 1 else 'falling'} trend"
        capped = qty > available
        if capped:
            qty = available
            why += f"; capped at the {available} units in stock"
        return qty, capped, why

    # ------------------------------------------------------------------ what
    def replenishment(self, retailer_id: str, limit: int = MAX_REPLENISH_SUGGESTIONS,
                      exclude: set[str] | None = None) -> list[Recommendation]:
        """Due SKUs from history that are in stock, most urgent and valuable first."""
        exclude = exclude or set()
        recs = []
        for h in self.store.history_for(retailer_id):
            if h.sku_id in exclude:
                continue
            sig = self.sku_signals(retailer_id, h.sku_id)
            available, status = self._stock(retailer_id, h.sku_id)
            if sig["due_ratio"] < DUE_THRESHOLD or available <= 0:
                continue
            qty, capped, why = self.suggest_quantity(retailer_id, h.sku_id)
            if qty <= 0:
                continue
            p = self.store.product(h.sku_id)
            recs.append(Recommendation(
                sku_id=h.sku_id, product=p.display_name, kind="replenish", suggested_qty=qty,
                reason=(f"last ordered {h.days_since_last_order} days ago ({h.last_qty} units), "
                        f"expected to last ~{sig['coverage_days']:.0f} days; {why}"),
                last_qty=h.last_qty, avg_monthly_qty=h.avg_monthly_qty,
                days_since_last_order=h.days_since_last_order, due_ratio=round(sig["due_ratio"], 2),
                available_units=available, stock_status=status, capped_by_stock=capped,
                unit_price_inr=p.billing_price_inr))
        recs.sort(key=lambda r: (min(r.due_ratio, 2.0) * r.value_inr), reverse=True)
        return recs[:limit]

    def unavailable_usuals(self, retailer_id: str) -> list[dict]:
        """SKUs the retailer buys that the distributor cannot supply now, with alternatives."""
        out = []
        for h in self.store.history_for(retailer_id):
            available, status = self._stock(retailer_id, h.sku_id)
            if available <= 0:
                out.append({"sku_id": h.sku_id, "product": self.store.product(h.sku_id).display_name,
                            "stock_status": status,
                            "alternatives": [a.to_dict() for a in self.alternatives(retailer_id, h.sku_id)]})
        return out

    def alternatives(self, retailer_id: str, sku_id: str, limit: int = 2) -> list[Recommendation]:
        """In-stock substitutes: same category, preferring the same product line and brand,
        then the closest pack size. Offered once, without pressure (CS03)."""
        target = self.store.product(sku_id)
        scored = []
        for p in self.store.products.values():
            if p.sku_id == sku_id or p.category != target.category:
                continue
            available, status = self._stock(retailer_id, p.sku_id)
            if available <= 0:
                continue
            score = 0.0
            score += 2 if p.product_name == target.product_name else 0
            score += 1 if p.brand == target.brand else 0
            if p.measure and target.measure and p.measure[0] == target.measure[0]:
                ratio = abs(math.log(p.measure[1] / target.measure[1]))
                score += max(0.0, 1 - ratio / math.log(5))
            scored.append((score, p, available, status))
        scored.sort(key=lambda t: (-t[0], t[1].sku_id))
        recs = []
        for score, p, available, status in scored[:limit]:
            qty, capped, why = self.suggest_quantity(retailer_id, p.sku_id)
            relation = ("same product, different pack" if p.product_name == target.product_name
                        else "same brand" if p.brand == target.brand else f"similar {p.category.lower()}")
            recs.append(Recommendation(
                sku_id=p.sku_id, product=p.display_name, kind="alternative", suggested_qty=qty,
                reason=f"{target.display_name} is out of stock; {relation}, in stock ({available})",
                available_units=available, stock_status=status, capped_by_stock=capped,
                unit_price_inr=p.billing_price_inr))
        return recs

    # ------------------------------------------------------------------ cross-sell
    def cross_sell(self, retailer_id: str, exclude: set[str] | None = None) -> Recommendation | None:
        """At most one relevant, in-stock suggestion, driven by the Cross_Sell_Opportunity tag."""
        exclude = exclude or set()
        tag = self.store.preference(retailer_id).cross_sell_opportunity
        if tag == NO_OPPORTUNITY or tag not in CROSS_SELL_RULES:
            return None
        kind, skus = CROSS_SELL_RULES[tag]
        prefs = self.store.preference(retailer_id).preferred_brands

        def ok(s: str) -> bool:
            return s not in exclude and self._stock(retailer_id, s)[0] > 0

        if kind == "trade_up":
            return self._trade_up(retailer_id, exclude) if ok("P001") else None
        # Prefer a SKU they already buy (replenish within the tag), else a preferred brand,
        # else the first in the rule's order
        candidates = [s for s in skus if ok(s)]
        if not candidates:
            return None
        candidates.sort(key=lambda s: (
            self.store.history_row(retailer_id, s) is None,
            self.store.product(s).brand not in prefs,
            skus.index(s)))
        s = candidates[0]
        p = self.store.product(s)
        qty, capped, why = self.suggest_quantity(retailer_id, s)
        available, status = self._stock(retailer_id, s)
        h = self.store.history_row(retailer_id, s)
        reason = (f"{tag}: they buy {p.display_name} regularly (last {h.last_qty})" if h
                  else f"{tag}: not in their recent orders" +
                  (f"; {p.brand} is a preferred brand" if p.brand in prefs else ""))
        return Recommendation(sku_id=s, product=p.display_name, kind=kind, suggested_qty=qty,
                              reason=f"{reason}; {why}",
                              last_qty=h.last_qty if h else None,
                              avg_monthly_qty=h.avg_monthly_qty if h else None,
                              available_units=available, stock_status=status,
                              capped_by_stock=capped, unit_price_inr=p.billing_price_inr)

    def _trade_up(self, retailer_id: str, exclude: set[str]) -> Recommendation | None:
        small, big = self.store.product("P002"), self.store.product("P001")
        h = self.store.history_row(retailer_id, "P002")
        available, status = self._stock(retailer_id, "P001")
        # Same volume in the bigger pack: 200 ml x n -> 500 ml x (n * 0.4)
        base_small = h.last_qty if h else TRIAL_QTY
        qty = max(big.moq_units, int(round(base_small * small.measure[1] / big.measure[1])))
        capped = qty > available
        qty = min(qty, available)
        saving = _per_unit_saving(small, big)
        return Recommendation(
            sku_id="P001", product=big.display_name, kind="trade_up", suggested_qty=qty,
            reason=(f"Parachute 200 ml → 500 ml trade-up: the 500 ml costs {saving:.0f}% less per ml "
                    f"at billing price" + (f"; same volume as their usual {h.last_qty} × 200 ml" if h else "")),
            last_qty=h.last_qty if h else None, available_units=available, stock_status=status,
            capped_by_stock=capped, unit_price_inr=big.billing_price_inr)

    # ------------------------------------------------------------------ all together
    def plan(self, retailer_id: str) -> dict:
        reps = self.replenishment(retailer_id)
        xs = self.cross_sell(retailer_id, exclude={r.sku_id for r in reps})
        return {"replenish": [r.to_dict() for r in reps],
                "cross_sell": xs.to_dict() if xs else None,
                "unavailable_usuals": self.unavailable_usuals(retailer_id)}


def _per_unit_saving(small: Product, big: Product) -> float:
    per_small = small.billing_price_inr / small.measure[1]
    per_big = big.billing_price_inr / big.measure[1]
    return (1 - per_big / per_small) * 100
