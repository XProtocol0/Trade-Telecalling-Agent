import pytest

from agent.sku_resolver import SkuResolver


@pytest.fixture(scope="module")
def resolver(store):
    return SkuResolver(store)


@pytest.mark.parametrize("mention,sku", [
    ("parachute 500 ml", "P001"),
    ("Parachute 500", "P001"),
    ("parashoot aadha litre", "P001"),       # misspelling + spoken size
    ("parachute 200ml", "P002"),
    ("parachute litre wala", "P003"),
    ("Parachute jasmine", "P004"),
    ("parachute aloe vera", "P005"),
    ("saffola gold 5 litre", "P007"),
    ("masala oats", "P011"),
    ("saffola oats ek kilo", "P010"),
    ("livon 100", "P012"),
    ("leevon serum 50ml", "P013"),
    ("set wet gel", "P014"),
    ("setwet deo", "P015"),
    ("Parachute hair cream", "P016"),
    ("nihar 200", "P017"),
    ("honey", "P019"),
    ("peanut butter", "P020"),
    ("P011", "P011"),
    ("पैराशूट 500 ml", "P001"),              # native script brand
])
def test_resolves(resolver, mention, sku):
    r = resolver.resolve(mention)
    assert r.resolved and r.sku_id == sku, r.reason


def test_small_bottle_asks_pack_size(resolver):           # CS12
    r = resolver.resolve("Parachute small bottle", history_skus=["P002"])
    assert r.status == "ambiguous" and r.clarify == "pack_size"
    assert r.suggested == "P002"                           # a suggestion only, never auto-added


@pytest.mark.parametrize("mention", ["Saffola Gold", "Saffola oil", "Saffola", "coconut oil",
                                     "nihar", "Livon", "Parachute 300 ml"])
def test_ambiguous(resolver, mention):
    assert resolver.resolve(mention).status == "ambiguous"


def test_readme_rule_saffola_gold_litres(resolver):
    r = resolver.resolve("Saffola Gold", quantity_unit="l")
    assert r.resolved and r.sku_id == "P006"
    assert any("README" in a for a in r.assumptions)


def test_not_found(resolver):
    assert resolver.resolve("Clinic Plus shampoo").status == "not_found"


def test_pack_hint_from_quantity_phrase(resolver):
    assert resolver.resolve("Parachute", pack_hint=("volume", 500.0)).sku_id == "P001"


def test_size_in_words_as_speech_to_text_writes_it(store):
    # Saaras writes "500 ml" spoken in English as "five hundred milliliter"
    from agent.sku_resolver import SkuResolver
    r = SkuResolver(store).resolve("Parachute five hundred milliliter")
    assert r.status == "resolved" and r.sku_id == "P001"
