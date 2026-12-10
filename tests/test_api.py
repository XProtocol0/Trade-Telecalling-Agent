"""Phase 5: the order API and the data behind the operations dashboard."""

from datetime import datetime

import pytest

pytest.importorskip("fastapi", reason="api extra not installed: pip install -e '.[api]'")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from agent.tools import CallSession  # noqa: E402
from api.demo_data import make_demo_day  # noqa: E402
from api.server import create_app  # noqa: E402
from tests.conftest import NOW  # noqa: E402


def _order(store, outcomes, rid="R003", call_id="T-1"):
    s = CallSession(store, rid, outcomes, clock=lambda: NOW, call_id=call_id)
    s.execute("verify_identity", {"is_correct_retailer": True})
    s.execute("add_item", {"product_mention": "Parachute 500 ml", "quantity": 10})
    v = s.execute("read_back_order")["summary_version"]
    oid = s.execute("confirm_order", {"summary_version": v, "retailer_said": "haan"})["order_id"]
    s.execute("end_call", {"outcome": "order_placed"})
    return oid


@pytest.fixture
def client(outcomes):
    return TestClient(create_app(outcomes))


def test_the_order_system_picks_up_an_order_and_acknowledges_it(store, outcomes, client):
    oid = _order(store, outcomes)
    [row] = client.get("/api/orders", params={"acked": "false"}).json()
    assert row["order_id"] == oid and row["order_value_inr"] == 1760 and row["ack"] is None
    full = client.get(f"/api/orders/{oid}").json()
    assert full["lines"][0]["sku_id"] == "P001" and full["confirmation_status"] == "CONFIRMED"
    r = client.post(f"/api/orders/{oid}/ack", json={"status": "received", "oms_reference": "DMS-42"})
    assert r.status_code == 200
    assert client.get("/api/orders", params={"acked": "false"}).json() == []
    assert client.get(f"/api/orders/{oid}").json()["ack"]["oms_reference"] == "DMS-42"


def test_order_api_errors(client):
    assert client.get("/api/orders/NOPE").status_code == 404
    assert client.post("/api/orders/NOPE/ack", json={}).status_code == 404


def test_bad_ack_status_is_refused(store, outcomes, client):
    oid = _order(store, outcomes)
    assert client.post(f"/api/orders/{oid}/ack", json={"status": "maybe"}).status_code == 400


def test_follow_ups_can_be_marked_done(store, outcomes, client):
    s = CallSession(store, "R003", outcomes, clock=lambda: NOW, call_id="T-2")
    s.execute("verify_identity", {"is_correct_retailer": True})
    s.execute("log_complaint", {"issue_type": "damaged", "description": "bottles leaking"})
    open_ = client.get("/api/events", params={"status": "open"}).json()
    assert {e["kind"] for e in open_} == {"complaint", "escalation"}
    assert open_[0]["retailer_name"] == "Friends Provisions"
    eid = open_[0]["id"]
    assert client.post(f"/api/events/{eid}/resolve", json={"resolved_by": "Rep", "note": "replaced"}).status_code == 200
    assert eid not in [e["id"] for e in client.get("/api/events", params={"status": "open"}).json()]
    assert client.post("/api/events/99999/resolve", json={}).status_code == 404


def test_a_callback_is_done_once_the_shop_is_called_again(store, outcomes, client):
    s = CallSession(store, "R003", outcomes, clock=lambda: NOW, call_id="T-3")
    s.execute("verify_identity", {"is_correct_retailer": True})
    s.execute("schedule_callback", {"when_text": "kal 6 baje", "callback_at": "2026-11-21T18:00"})
    s.execute("end_call", {"outcome": "callback_scheduled"})
    assert outcomes.pending_callbacks() == {"R003": datetime(2026, 11, 21, 18, 0)}
    q = client.get("/api/queue", params={"at": "2026-11-21T18:05"}).json()
    assert q["plans"][0]["retailer_id"] == "R003" and q["plans"][0]["eligible_now"]
    later = CallSession(store, "R003", outcomes, clock=lambda: datetime(2026, 11, 21, 18, 6), call_id="T-4")
    later.execute("verify_identity", {"is_correct_retailer": True})
    later.execute("end_call", {"outcome": "no_order"})
    assert outcomes.pending_callbacks() == {}
    [cb] = client.get("/api/events", params={"kind": "callback"}).json()
    assert cb["status"] == "done"


def test_kpis_and_calls(store, outcomes, client):
    _order(store, outcomes)
    s = CallSession(store, "R004", outcomes, clock=lambda: NOW, call_id="T-5")
    s.execute("verify_identity", {"is_correct_retailer": True})
    s.execute("end_call", {"outcome": "no_order"})
    k = client.get("/api/kpis").json()
    assert (k["calls"], k["orders"], k["order_value_inr"], k["conversion"]) == (2, 1, 1760, 0.5)
    assert k["orders_awaiting_pickup"] == 1
    calls = client.get("/api/calls").json()
    assert [c["outcome"] for c in calls] == ["no_order", "order_placed"]


def test_queue_leaves_out_do_not_call_shops(store, outcomes, client):
    q = client.get("/api/queue", params={"at": "2026-11-20T17:30", "limit": 200}).json()
    skipped = {p["retailer_id"] for p in q["plans"] if p["skip_reason"] == "do_not_call"}
    assert {"R001", "R025", "R082"} <= skipped


def test_the_dashboard_page_and_server_info(client):
    assert "operations" in client.get("/dashboard").text
    assert client.get("/api/info").json() == {"source": "real", "source_label": "Real outcome store", "voice": False}
    assert client.get("/api/live").json() == []


def test_demo_day_fills_every_part_of_the_dashboard(store, outcomes):
    counts = make_demo_day(outcomes, store, day=datetime(2026, 12, 8, 9, 0))
    assert counts == {"calls": 18, "orders": 10}
    kinds = {e["kind"] for e in outcomes.events()}
    assert {"callback", "complaint", "escalation", "market_insight", "do_not_call", "language_update",
            "wrong_person"} <= kinds
    assert all(c["call_id"].startswith("DEMO-") for c in outcomes.events("call_summary"))
    assert len(outcomes.order_acks()) == 3 and len(outcomes.resolutions()) == 1
    assert len(outcomes.pending_callbacks()) == 2
