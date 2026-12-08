from datetime import date

from agent.data_loader import build_sqlite, load_from_sqlite, quality_report


def test_counts(store):
    assert len(store.retailers) == 100
    assert len(store.products) == 20
    assert sum(len(v) for v in store.history.values()) == 1000
    assert len(store.inventory) == 200
    assert len(store.preferences) == 100
    assert len(store.scenarios) == 19  # README claims 20


def test_as_of_date_is_snapshot_date(store):
    assert store.as_of_date == date(2026, 11, 20)


def test_dnc_retailers(store):
    assert {rid for rid, p in store.preferences.items() if p.do_not_call} == {"R001", "R025", "R082"}


def test_pack_measures_parse(store):
    assert store.product("P001").measure == ("volume", 500.0)
    assert store.product("P007").measure == ("volume", 5000.0)
    assert store.product("P010").measure == ("weight", 1000.0)
    assert all(p.measure for p in store.products.values())


def test_quality_report_flags_known_traps(store):
    msgs = " ".join(f.message for f in quality_report(store))
    assert "R001 (Sharma Traders)" in msgs
    assert "README says 20 scenarios but the sheet has 19" in msgs
    assert "retailer names appear more than once" in msgs
    assert "No box/case/carton conversion" in msgs
    assert not [f for f in quality_report(store) if f.severity == "error"]


def test_sqlite_round_trip(store, tmp_path):
    db = build_sqlite(store, tmp_path / "m.db")
    back = load_from_sqlite(db)
    assert back.retailers == store.retailers
    assert back.products == store.products
    assert back.history == store.history
    assert back.inventory == store.inventory
    assert back.preferences == store.preferences
    assert back.scenarios == store.scenarios
    assert back.as_of_date == store.as_of_date
