import pytest

from agent.recommender import NO_OPPORTUNITY, Recommender


@pytest.fixture(scope="module")
def rec(store):
    return Recommender(store)


def test_replenishment_never_exceeds_stock_or_includes_oos(store, rec):
    for rid in store.retailers:
        for r in rec.replenishment(rid):
            inv = store.stock_for_retailer(rid, r.sku_id)
            assert inv.available_units > 0
            assert 0 < r.suggested_qty <= inv.available_units
            assert r.due_ratio >= 0.8


def test_cross_sell_respects_tag_and_stock(store, rec):
    for rid, pref in store.preferences.items():
        xs = rec.cross_sell(rid)
        if pref.cross_sell_opportunity == NO_OPPORTUNITY:
            assert xs is None
        if xs:
            assert store.stock_for_retailer(rid, xs.sku_id).available_units >= xs.suggested_qty > 0


def test_cross_sell_excludes_items_in_order(store, rec):
    xs = rec.cross_sell("R005")
    assert xs is not None
    again = rec.cross_sell("R005", exclude={xs.sku_id})
    assert again is None or again.sku_id != xs.sku_id


def test_trade_up_explains_per_ml_saving(rec):
    xs = rec.cross_sell("R011")         # tag: Parachute 200 ml to 500 ml trade-up
    assert xs.kind == "trade_up" and xs.sku_id == "P001"
    assert "less per ml" in xs.reason


def test_alternatives_in_stock_same_category(store, rec):
    # R011 is on D002, where Nihar 200 ml (P017) is out of stock
    alts = rec.alternatives("R011", "P017")
    assert alts and alts[0].sku_id == "P018"           # same product, other pack first
    for a in alts:
        assert store.product(a.sku_id).category == store.product("P017").category
        assert store.stock_for_retailer("R011", a.sku_id).available_units > 0


def test_unavailable_usuals_listed(rec):
    items = rec.unavailable_usuals("R019")             # D002: P005, P009 out of stock
    assert {i["sku_id"] for i in items} >= {"P005", "P009"}


def test_quantity_rule_c_cycle_plus_refill(rec):
    # R003 / Parachute 500 ml: sells 12/month, orders every 12 days, last 6 (previous 12),
    # 22 days since last order although 6 units last ~15 days.
    # cycle 4.8 + buffer 2.8 (7 overdue days x 0.4/day) = 7.6, x 0.9 falling trend = 6.84 -> 7
    qty, capped, why = rec.suggest_quantity("R003", "P001")
    assert qty == 7 and not capped
    assert "buffer" in why and "falling trend" in why


def test_quantity_no_buffer_when_not_overdue(store, rec):
    for rid in store.retailers:
        for h in store.history_for(rid):
            sig = rec.sku_signals(rid, h.sku_id)
            if sig["due_ratio"] < 1:
                _, _, why = rec.suggest_quantity(rid, h.sku_id)
                assert "buffer" not in why
                return
