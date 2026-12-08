import pytest

from agent.quantity import QtyStatus, parse_quantity, resolve_units

ML500 = ("volume", 500.0)
L1 = ("volume", 1000.0)
L5 = ("volume", 5000.0)
KG1 = ("weight", 1000.0)


@pytest.mark.parametrize("text,unit,lang,value,qunit", [
    ("15", None, None, 15, None),
    (15, None, None, 15, None),
    ("15 pcs", None, None, 15, "unit"),
    ("10pcs", None, None, 10, "unit"),
    ("fifteen pieces", None, None, 15, "unit"),
    ("twenty five", None, None, 25, None),
    ("pandrah", None, "Hindi", 15, None),
    ("dhai darjan", None, None, 30, "unit"),
    ("aadha darjan", None, None, 6, "unit"),
    ("a dozen", None, None, 12, "unit"),
    ("do darjan", None, None, 24, "unit"),
    ("dedh sau", None, None, 150, None),
    ("saade teen sau", None, None, 350, None),
    ("10 litre", None, None, 10, "l"),
    ("half litre", None, None, 0.5, "l"),
    ("१५", None, None, 15, None),          # Devanagari digits
    ("rendu dozen", None, "Tamil", 24, "unit"),
    ("irupathu anju", None, "Tamil", 25, None),
    ("be so", None, "Gujarati", 200, None),
    ("don", None, "Marathi", 2, None),
    ("ek tin", None, None, 1, "unit"),
    (10, "boxes", None, 10, "case"),
    ("2 peti", None, None, 2, "case"),
])
def test_parse_ok(text, unit, lang, value, qunit):
    q = parse_quantity(text, unit, lang)
    assert q.status == QtyStatus.OK, q.reason
    assert q.value == pytest.approx(value)
    assert q.unit == qunit


@pytest.mark.parametrize("text", [
    "send a few more than last time",      # CS11
    "pichhli baar se thoda zyada",
    "10-12", "10 ya 12", "ek do", "pandrah se bees",
    "thoda", "kuch",
])
def test_parse_ambiguous(text):
    assert parse_quantity(text).status == QtyStatus.AMBIGUOUS


def test_language_specific_words_do_not_leak():
    # "baar" is 12 in Gujarati but "time" in Hindi
    assert parse_quantity("pichhli baar jitna").status == QtyStatus.SAME_AS_LAST
    assert parse_quantity("adhi", language="Hindi").value == 0.5
    assert parse_quantity("adhi", language="Gujarati").value == 2.5
    assert parse_quantity("I don't know").status == QtyStatus.UNPARSED


def test_relative_and_delegated():
    assert parse_quantity("same as last time").status == QtyStatus.SAME_AS_LAST
    d = parse_quantity("last time se 5 zyada")
    assert d.status == QtyStatus.RELATIVE_DELTA and d.value == 5
    assert parse_quantity("aap dekh lo").status == QtyStatus.DELEGATED


def test_pack_hint_in_quantity_phrase():
    q = parse_quantity("500 ml ke 15")
    assert q.status == QtyStatus.OK and q.value == 15 and q.pack_hint == ML500


def test_approximate_flag():
    assert parse_quantity("lagbhag 20").approximate


# ---- resolve_units

def test_boxes_never_converted():                          # CS07 / surprise "10 boxes"
    r = resolve_units(parse_quantity(10, "boxes"), ML500, "piece")
    assert not r.ok and r.needs == "unit_conversion"


def test_litres_to_packs():
    assert resolve_units(parse_quantity("10 litre"), L1, "1-litre pack").qty_units == 10
    assert resolve_units(parse_quantity("10 litre"), L5, "5-litre pack").qty_units == 2
    assert resolve_units(parse_quantity("2 litre"), ML500, "piece").qty_units == 4
    assert resolve_units(parse_quantity("ek kilo"), KG1, "piece").qty_units == 1


def test_litres_not_whole_packs_asks():
    r = resolve_units(parse_quantity("7 litre"), L5, "5-litre pack")
    assert not r.ok and r.needs == "exact_quantity"


def test_wrong_measure_kind_asks():
    r = resolve_units(parse_quantity("2 kg"), ML500, "piece")
    assert not r.ok and r.needs == "unit_conversion"


def test_fractional_pieces_ask():
    r = resolve_units(parse_quantity("dedh"), ML500, "piece")
    assert not r.ok


def test_same_as_last_uses_history():
    r = resolve_units(parse_quantity("same as last time"), ML500, "piece", last_qty=12)
    assert r.ok and r.qty_units == 12 and r.derived_from == "history"
    assert not resolve_units(parse_quantity("same as last time"), ML500, "piece", last_qty=None).ok


def test_delta_from_last():
    r = resolve_units(parse_quantity("last time se 5 zyada"), ML500, "piece", last_qty=12)
    assert r.ok and r.qty_units == 17


def test_ambiguous_never_guesses():
    r = resolve_units(parse_quantity("send a few more than last time"), ML500, "piece", last_qty=12)
    assert not r.ok and r.qty_units is None
