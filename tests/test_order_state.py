from datetime import datetime

import pytest

from agent.order_state import Order, OrderStatus


@pytest.fixture
def order(store):
    return Order(store, "R003", clock=lambda: datetime(2026, 11, 20, 15, 30))   # distributor D001


def test_add_and_value_uses_billing_price(order):
    assert order.add_item("P001", 15).ok
    assert order.total_value_inr == 15 * 176          # billing price, not MRP 220


def test_out_of_stock_refused(order):                 # CS03: P012 is out of stock at D001
    r = order.add_item("P012", 2)
    assert not r.ok and r.code == "OUT_OF_STOCK"
    assert "P012" not in order.lines


def test_stock_exceeded_states_available(order):      # CS13
    available = order.available_units("P005")
    r = order.add_item("P005", available + 1)
    assert not r.ok and r.code == "STOCK_EXCEEDED" and r.data["available_units"] == available
    assert order.add_item("P005", available).ok


@pytest.mark.parametrize("qty", [0, -3, 2.5, "10", True])
def test_invalid_quantities(order, qty):
    assert order.add_item("P001", qty).code == "INVALID_QUANTITY"


def test_unknown_sku(order):
    assert order.add_item("P999", 1).code == "UNKNOWN_SKU"


def test_duplicate_add_requires_update(order):
    order.add_item("P001", 10)
    assert order.add_item("P001", 5).code == "ALREADY_IN_ORDER"
    assert order.lines["P001"].qty_units == 10


def test_quantity_change_midway(order):               # CS04
    order.add_item("P001", 10)
    order.update_item("P001", 15)
    rb = order.read_back()
    assert rb.ok and rb.data["lines"][0]["qty_units"] == 15
    rec = order.confirm(rb.data["summary_version"]).data["order"]
    assert rec["lines"][0]["qty_units"] == 15


def test_confirm_requires_read_back(order):
    order.add_item("P001", 10)
    assert order.confirm(order.version).code == "READ_BACK_REQUIRED"


def test_change_after_read_back_needs_new_read_back(order):   # CS17
    order.add_item("P001", 10)
    v1 = order.read_back().data["summary_version"]
    r = order.update_item("P001", 12)
    assert r.data.get("read_back_required") and order.status == OrderStatus.DRAFT
    assert order.confirm(v1).code == "READ_BACK_REQUIRED"
    v2 = order.read_back().data["summary_version"]
    assert order.confirm(v2).ok
    assert order.lines["P001"].qty_units == 12


def test_stale_version_rejected(order):
    order.add_item("P001", 10)
    v = order.read_back().data["summary_version"]
    assert order.confirm(v - 1).code == "STALE_SUMMARY"


def test_empty_order_cannot_be_read_back(order):
    assert order.read_back().code == "EMPTY_ORDER"


def test_closed_order_is_immutable(order):
    order.add_item("P001", 10)
    order.confirm(order.read_back().data["summary_version"])
    assert order.add_item("P002", 1).code == "ORDER_CLOSED"
    assert order.cancel("x").code == "ORDER_CLOSED"


def test_unusual_quantity_warning(order):
    # R003 buys ~6 x P001; 60 is a likely mis-hearing of 16
    r = order.add_item("P001", 60)
    assert r.ok and any(w.startswith("UNUSUALLY_HIGH") for w in r.data["warnings"])


def test_oms_record_fields(order):
    order.add_item("P001", 15)
    order.add_item("P002", 10)
    rec = order.confirm(order.read_back().data["summary_version"]).data["order"]
    for key in ("order_id", "retailer_id", "distributor_id", "lines", "order_value_inr",
                "confirmation_status", "confirmed_at"):
        assert rec[key] is not None
    assert rec["retailer_id"] == "R003" and rec["distributor_id"] == "D001"
    assert rec["confirmation_status"] == "CONFIRMED"
    assert rec["order_value_inr"] == 15 * 176 + 10 * 84
    assert {line["sku_id"] for line in rec["lines"]} == {"P001", "P002"}
