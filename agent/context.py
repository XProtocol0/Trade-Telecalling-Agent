"""The "call brief": what the agent knows about a retailer, in two layers.

* public  - safe to use before the person on the phone has confirmed who they are: shop
            name, city, language, how to greet. Nothing about purchases or orders.
* full    - unlocked only after identity is confirmed (CS15): usual products, last order,
            due items with suggested quantities, stock at their distributor, one cross-sell,
            and items the distributor cannot supply right now.

The LLM never sees raw tables; it gets this compact brief.
"""

from __future__ import annotations

from agent.data_loader import DataStore
from agent.recommender import Recommender

# First words of shop names that are family names, so "Sharma Traders" -> "Sharma ji".
# [ASSUMPTION] Other shops are addressed by shop name until the owner gives a name.
SURNAMES = {"Sharma", "Gupta", "Patel", "Agarwal", "Jain", "Verma", "Shah", "Mehta", "Reddy",
            "Iyer", "Nair", "Das", "Bose", "Singh", "Yadav", "Mishra"}

POLICY = [
    "Never promise a discount, scheme or credit term; offer to have the sales representative call back.",
    "Never add an item or quantity the retailer did not clearly agree to.",
    "Never accept more than the stock the tools report; offer the available quantity instead.",
    "Read back the full order and get an explicit yes before confirming.",
    "First ask what they need and take their order; suggest anything only after that. Suggest at "
    "most one extra product, and accept a no immediately.",
    "If the retailer asks for a person, complains, or is upset, log it and offer a callback.",
]


def greeting_name(name: str) -> str | None:
    first = name.split()[0]
    return f"{first} ji" if first in SURNAMES else None


def public_brief(store: DataStore, retailer_id: str) -> dict:
    r = store.retailer(retailer_id)
    p = store.preference(retailer_id)
    return {"retailer_id": r.retailer_id, "shop_name": r.name, "city": r.city,
            "preferred_language": p.preferred_language, "greet_as": greeting_name(r.name),
            "calling_window": "-".join(p.calling_window)}


def full_brief(store: DataStore, retailer_id: str, rec: Recommender | None = None) -> dict:
    rec = rec or Recommender(store)
    r = store.retailer(retailer_id)
    p = store.preference(retailer_id)
    rows = sorted(store.history_for(retailer_id), key=lambda h: h.days_since_last_order)
    usual = []
    for h in rows:
        prod = store.product(h.sku_id)
        inv = store.stock(r.distributor_id, h.sku_id)
        usual.append({"sku_id": h.sku_id, "product": prod.display_name,
                      "last_qty": h.last_qty, "previous_qty": h.previous_qty,
                      "avg_monthly_qty": h.avg_monthly_qty,
                      "days_since_last_order": h.days_since_last_order,
                      "billing_price_inr": prod.billing_price_inr, "mrp_inr": prod.mrp_inr,
                      "distributor_stock": inv.available_units if inv else 0,
                      "stock_status": inv.stock_status if inv else "Unknown"})
    latest_days = rows[0].days_since_last_order if rows else None
    last_order = [u for u in usual if u["days_since_last_order"] == latest_days]
    plan = rec.plan(retailer_id)
    return {
        **public_brief(store, retailer_id),
        "outlet_type": r.outlet_type, "segment": r.segment, "distributor_id": r.distributor_id,
        "preferred_brands": list(p.preferred_brands),
        "purchase_frequency_days": p.purchase_frequency_days,
        "typical_order_value_inr": p.typical_order_value_inr,
        "cross_sell_tag": p.cross_sell_opportunity,
        "last_order": {"days_ago": latest_days, "items": last_order},
        "usual_products": usual,
        "recommended_now": plan["replenish"],
        "cross_sell": plan["cross_sell"],
        "unavailable_usuals": plan["unavailable_usuals"],
        "stock_snapshot_date": store.as_of_date.isoformat(),
        "policy": POLICY,
    }


def render_brief(brief: dict) -> str:
    """Compact text version for the LLM system prompt."""
    lines = [f"Retailer {brief['retailer_id']}: {brief['shop_name']}, {brief['city']} "
             f"(language: {brief['preferred_language']}"
             + (f", greet as '{brief['greet_as']}'" if brief.get("greet_as") else "") + ")"]
    if "usual_products" not in brief:
        lines.append("Identity not yet confirmed: do not mention purchases, orders or prices.")
        return "\n".join(lines)
    lines.append(f"{brief['outlet_type']}, {brief['segment']} segment, distributor {brief['distributor_id']}. "
                 f"Orders every ~{brief['purchase_frequency_days']} days, typical order "
                 f"₹{brief['typical_order_value_inr']:,.0f}. Preferred brands: {', '.join(brief['preferred_brands'])}.")
    lo = brief["last_order"]
    if lo["items"]:
        items = ", ".join(f"{i['product']} × {i['last_qty']}" for i in lo["items"])
        lines.append(f"Most recent order ({lo['days_ago']} days ago, for your reference; do not bring it up "
                     f"before they have given their order): {items}.")
    if brief["recommended_now"]:
        lines.append("Usually due now (suggested qty, capped by stock). Suggest these only after they "
                     "have given their own order, one at a time:")
        for x in brief["recommended_now"]:
            lines.append(f"  - {x['sku_id']} {x['product']}: suggest {x['suggested_qty']} "
                         f"(last {x['last_qty']}, stock {x['available_units']} {x['stock_status']})")
    if brief["cross_sell"]:
        x = brief["cross_sell"]
        lines.append(f"One more product to suggest after their order, as a natural suggestion: "
                     f"{x['sku_id']} {x['product']} × {x['suggested_qty']}. Why: {x['reason']}")
    for u in brief["unavailable_usuals"]:
        alts = ", ".join(a["product"] for a in u["alternatives"]) or "none"
        lines.append(f"Not available now: {u['product']} ({u['stock_status']}). Alternatives: {alts}.")
    lines.append("Rules: " + " ".join(brief["policy"]))
    return "\n".join(lines)


def main() -> None:
    """Print the call brief for a retailer:  python -m agent.context R003 [--json]"""
    import argparse
    import json

    from agent.data_loader import get_store

    parser = argparse.ArgumentParser(description="Show the agent's call brief for a retailer")
    parser.add_argument("retailer_id")
    parser.add_argument("--json", action="store_true", help="print the full brief as JSON")
    args = parser.parse_args()
    from agent.outcomes import OutcomeStore
    from agent.scheduler import is_dialable

    store = get_store()
    rid = args.retailer_id.upper()
    brief = full_brief(store, rid)
    if is_dialable(store, rid, OutcomeStore().dnc_retailers())[1] == "do_not_call":
        print("NOTE: this retailer is do-not-call (workbook flag or a request on an earlier call) "
              "and will never be dialled.\n")
    print(json.dumps(brief, indent=2, ensure_ascii=False) if args.json else render_brief(brief))


if __name__ == "__main__":
    main()
