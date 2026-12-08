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
    ("sawa darjan", None, None, 15, "unit"),       # prefix with no number = 1.25 dozen
    ("paune darjan", None, None, 9, "unit"),
    ("sawa sau", None, None, 125, None),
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


# --- native scripts (what Saaras transcribes and the models copy into tool calls) -------------

@pytest.mark.parametrize("text,language,value", [
    ("ढाई दर्जन", "Hindi", 30), ("साढ़े तीन", "Hindi", 3.5), ("दोन डझन", "Marathi", 24),
    ("બે ડઝન", "Gujarati", 24), ("ரெண்டு dozen", "Tamil", 24), ("రెండు dozen", "Telugu", 24),
    ("ಎರಡು dozen", "Kannada", 24), ("രണ്ട് dozen", "Malayalam", 24), ("দুই dozen", "Bengali", 24),
    ("ଦୁଇ dozen", "Odia", 24), ("पंद्रह", "Hindi", 15), ("பத்து", "Tamil", 10), ("പത്തു piece", "Malayalam", 10),
])
def test_native_script_numbers(text, language, value):
    p = parse_quantity(text, None, language)
    assert p.status == QtyStatus.OK and p.value == value


def test_nukta_spelling_variants_match():
    # "ढ़" typed as one code point or as "ढ" + nukta
    assert parse_quantity("ढ़ाई दर्जन").value == 30
    assert parse_quantity("डेढ़ दर्जन").value == 18


@pytest.mark.parametrize("text,language", [
    ("पिछली बार जितना", "Hindi"), ("मागच्या वेळेइतकंच", "Marathi"), ("ગયા વખત જેટલું જ", "Gujarati"),
    ("போன தடவை மாதிரியே", "Tamil"), ("పోయినసారి ఎంత తీసుకున్నానో అంతే", "Telugu"),
    ("ಕಳೆದ ಸಲ ಎಷ್ಟು ತಗೊಂಡಿದ್ದೆನೋ ಅಷ್ಟೇ", "Kannada"), ("കഴിഞ്ഞ തവണത്തെ പോലെ", "Malayalam"),
    ("গতবার যতটা নিয়েছিলাম ততটাই", "Bengali"), ("ଗଲା ଥର ଯେତିକି ନେଇଥିଲି ସେତିକି", "Odia"),
])
def test_native_same_as_last(text, language):
    assert parse_quantity(text, None, language).status == QtyStatus.SAME_AS_LAST


def test_native_more_than_last_without_amount_asks():
    assert parse_quantity("पिछली बार से थोड़ा ज़्यादा", None, "Hindi").status == QtyStatus.AMBIGUOUS


def test_native_box_and_litre_units():
    assert parse_quantity("10 पेटी", None, "Hindi").unit == "case"
    assert parse_quantity("दस लीटर", None, "Hindi").unit == "l"


def test_unknown_word_before_dozen_is_not_one_dozen():
    # "doha" is not a number word: never read it as "a dozen"
    p = parse_quantity("doha darjan", None, "Marathi")
    assert p.status == QtyStatus.UNPARSED and "doha darjan" in p.reason
    assert parse_quantity("a dozen").value == 12
    assert parse_quantity("darjan").value == 12


def test_hyphenated_range_asks():
    p = parse_quantity("ek-do darjan", None, "Hindi")
    assert p.status == QtyStatus.AMBIGUOUS and "12 or 24" in p.reason
