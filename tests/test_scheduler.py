from datetime import datetime

from agent.scheduler import Scheduler, in_window, is_dialable, next_window_start


def test_dnc_never_scheduled(store):
    plans = Scheduler(store).plan(datetime(2026, 11, 20, 17, 30))
    skipped = {p.retailer_id for p in plans if p.skip_reason == "do_not_call"}
    assert skipped == {"R001", "R025", "R082"}
    assert not any(p.eligible_now for p in plans if p.retailer_id in skipped)


def test_runtime_dnc_override(store):
    plans = Scheduler(store).plan(datetime(2026, 11, 20, 17, 30), dnc_overrides={"R003"})
    assert next(p for p in plans if p.retailer_id == "R003").skip_reason == "do_not_call"
    assert is_dialable(store, "R003", {"R003"}) == (False, "do_not_call")
    assert is_dialable(store, "R001") == (False, "do_not_call")
    assert is_dialable(store, "R003") == (True, "ok")


def test_saved_dnc_request_excluded_without_passing_it(store, outcomes):
    """A do-not-call request saved on an earlier call is picked up by the scheduler itself."""
    now = datetime(2026, 11, 20, 15, 30)         # inside R003's 15:00-17:00 window
    sched = Scheduler(store, outcomes=outcomes)
    assert any(p.retailer_id == "R003" for p in sched.callable_now(now))
    outcomes.record_event("do_not_call", "CALL-1", "R003", {"reason": "asked on call"}, at=now)
    plans = sched.plan(now)
    assert next(p for p in plans if p.retailer_id == "R003").skip_reason == "do_not_call"
    assert all(p.retailer_id != "R003" for p in sched.callable_now(now))


def test_do_not_call_view_combines_sources_and_survives_rebuild(store, tmp_path):
    import sqlite3

    from agent.data_loader import build_sqlite
    from agent.outcomes import OutcomeStore

    db = tmp_path / "m.db"
    build_sqlite(store, db)
    OutcomeStore(db, tmp_path / "out").record_event("do_not_call", "CALL-1", "R003", {})

    def view():
        with sqlite3.connect(db) as con:
            return {r[0]: r[1:4] for r in con.execute(
                "SELECT retailer_id, do_not_call, flag_in_workbook, requested_on_call "
                "FROM retailer_do_not_call")}

    v = view()
    assert v["R003"] == ("Yes", "No", "Yes")      # asked on a call
    assert v["R001"] == ("Yes", "Yes", "No")      # flagged in the workbook
    assert v["R004"] == ("No", "No", "No")
    assert {r for r, x in v.items() if x[0] == "Yes"} == {"R001", "R025", "R082", "R003"}
    build_sqlite(store, db)                       # workbook reload must not lose the request
    assert view()["R003"][0] == "Yes"


def test_only_in_calling_window(store):
    now = datetime(2026, 11, 20, 17, 30)
    for p in Scheduler(store).plan(now):
        if p.eligible_now:
            assert in_window(now, p.window)


def test_ranked_by_score(store):
    eligible = Scheduler(store).callable_now(datetime(2026, 11, 20, 17, 30))
    scores = [p.score for p in eligible]
    assert scores == sorted(scores, reverse=True) and len(eligible) > 0


def test_callback_overrides_window(store):
    cb = datetime(2026, 11, 20, 11, 0)       # R003's window is 15:00-17:00
    plans = Scheduler(store).plan(datetime(2026, 11, 20, 11, 5), callbacks={"R003": cb})
    p = next(p for p in plans if p.retailer_id == "R003")
    assert p.eligible_now and "callback" in p.reasons[0]


def test_next_window_start():
    w = ("15:00", "17:00")
    assert next_window_start(datetime(2026, 11, 20, 10, 0), w) == datetime(2026, 11, 20, 15, 0)
    assert next_window_start(datetime(2026, 11, 20, 18, 0), w) == datetime(2026, 11, 21, 15, 0)


def test_calls_already_made_hold_a_shop_back(store, outcomes, call):
    """Phase 5: a shop that just ordered, was just spoken to, or is with a person is not rung again."""
    from datetime import timedelta

    from agent.tools import CallSession
    now = datetime(2026, 11, 20, 15, 30)
    s = call("R003")                                    # orders at NOW (15:30)
    s.execute("add_item", {"product_mention": "Parachute 500 ml", "quantity": 10})
    v = s.execute("read_back_order")["summary_version"]
    s.execute("confirm_order", {"summary_version": v, "retailer_said": "haan"})
    s.execute("end_call", {"outcome": "order_placed"})
    t = CallSession(store, "R004", outcomes, clock=lambda: now)
    t.execute("verify_identity", {"is_correct_retailer": True})
    t.execute("end_call", {"outcome": "no_order"})
    u = CallSession(store, "R005", outcomes, clock=lambda: now)
    u.execute("verify_identity", {"is_correct_retailer": True})
    u.execute("escalate_to_human", {"reason": "discount_request", "details": "5% off"})
    u.execute("end_call", {"outcome": "escalated"})
    sched = Scheduler(store, outcomes=outcomes)
    plans = {p.retailer_id: p for p in sched.plan(now + timedelta(days=1))}
    assert plans["R003"].skip_reason == "ordered_recently"
    assert plans["R004"].skip_reason == "called_recently"
    assert plans["R005"].skip_reason == "with_a_person"
    later = {p.retailer_id: p for p in sched.plan(now + timedelta(days=3))}
    assert later["R004"].skip_reason != "called_recently"
    esc = outcomes.events("escalation", "R005")[0]
    outcomes.resolve_event(esc["id"])
    assert {p.retailer_id: p for p in sched.plan(now + timedelta(days=1))}["R005"].skip_reason != "with_a_person"
