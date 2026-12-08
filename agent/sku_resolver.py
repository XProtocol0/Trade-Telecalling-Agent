"""Map what the retailer called a product ("Parachute chhota", "safola gold", "Livon 100")
to a SKU, or say exactly what is ambiguous so the agent can ask (CS12).

Rules:
* A SKU is "resolved" only when exactly one product is left AND the pack size was said
  (or the product exists in one pack size only). Relative words like "small"/"chhota" never
  resolve on their own; they produce a suggestion the agent must confirm.
* A plain brand mention defaults to the brand's core line where the trade does so
  ("Parachute 500 ml" = Parachute Coconut Oil 500 ml); the read-back states the full name.
* README rule: litres of Saffola Gold mean 1-litre packs (10 litres = 10 units). This is
  applied only when the pack is otherwise unknown and the quantity was said in litres.
"""

from __future__ import annotations

import difflib
import math
import re
from dataclasses import dataclass, field

from agent.data_loader import DataStore, Product
from agent.quantity import MEASURE_FACTORS, QtyStatus, parse_quantity
from agent.quantity import normalise_text as _normalise

BRAND_ALIASES = {
    "Parachute": ["parachute", "parachut", "parashoot", "parashut", "paracute", "perashoot",
                  "parachoot", "parasut", "पैराशूट"],
    "Saffola": ["saffola", "safola", "saffolla", "safolla", "saffoala", "safoola", "सफोला",
                "सफ़ोला"],
    "Livon": ["livon", "leevon", "livan", "lyvon", "liwon", "लिवॉन", "लिवोन"],
    "Set Wet": ["set wet", "setwet", "set-wet", "सेट वेट"],
    "Nihar": ["nihar", "neehar", "nihaar", "niharr", "निहार"],
}

# Keywords that point to a product line (Product_Name). Matched as whole words/phrases.
LINE_KEYWORDS = {
    "Parachute Coconut Oil": ["coconut", "nariyal", "नारियल", "naariyal", "thengai", "kobbari",
                              "khobrel", "narkel", "narikel", "velichenna", "tenginakai",
                              "nalikera"],
    "Parachute Advansed Jasmine": ["jasmine", "chameli", "malli", "mogra",
                                   "jui"],
    "Parachute Advansed Aloe Vera": ["aloe", "aloevera", "aloe vera", "ghritkumari"],
    "Parachute Hair Cream": ["cream", "hair cream"],
    "Saffola Gold": ["gold", "गोल्ड"],
    "Saffola Active": ["active", "एक्टिव"],
    "Saffola Oats": ["oats", "oat", "plain oats", "ओट्स"],
    "Saffola Masala Oats": ["masala", "masala oats"],
    "Saffola Honey": ["honey", "shahad", "shehad", "madhu", "then", "jenu"],
    "Saffola Peanut Butter": ["peanut", "peanut butter", "butter", "moongphali"],
    "Livon Serum": ["serum", "सीरम"],
    "Set Wet Hair Gel": ["gel", "hair gel", "जेल"],
    "Set Wet Deodorant": ["deo", "deodorant", "spray", "body spray", "perfume"],
    "Nihar Naturals Coconut Oil": ["naturals", "natural", "coconut", "nariyal"],
}
# When only the brand is said, which line does the trade mean?
BRAND_DEFAULT_LINE = {
    "Parachute": "Parachute Coconut Oil",
    "Nihar": "Nihar Naturals Coconut Oil",
    "Livon": "Livon Serum",
}
# "Saffola oil"/"Saffola tel" narrows Saffola to its edible oils (Gold, Active)
OIL_WORDS = {"oil", "tel", "tael", "oyil", "ennai", "nune", "enne", "tela", "तेल"}

SMALL_WORDS = {"small", "chhota", "chota", "chhoti", "choti", "sanna", "chinna", "chinnadi",
               "nanna", "chiku", "lahan", "nano", "mini"}
BIG_WORDS = {"big", "bada", "badi", "bara wala", "large", "periya", "pedda", "dodda", "valiya",
             "motu", "mota", "mothi", "family"}

# Spoken pack sizes ("aadha litre", "ek kilo", "litre wala")
_SIZE_PHRASES = [
    (r"\b(aadha|adha|half|ardha|ara|arai)\s+(litre|liter|ltr|l)\b", ("volume", 500.0)),
    (r"\b(aadha|adha|half|ardha|ara|arai)\s+(kilo|kg)\b", ("weight", 500.0)),
    (r"\b(paav|pav|quarter)\s+(kilo|kg)\b", ("weight", 250.0)),
    (r"\b(ek|one|1)?\s*(litre|liter|ltr)\s+(wala|wali|vala|vali|pack|bottle)\b", ("volume", 1000.0)),
    (r"\b(paanch|panch|five)\s+(litre|liter|ltr|l)\b", ("volume", 5000.0)),
    (r"\b(ek|one)\s+(litre|liter|ltr)\b", ("volume", 1000.0)),
    (r"\b(ek|one)\s+(kilo|kg)\b", ("weight", 1000.0)),
    (r"\b(kilo|kg)\s+(wala|wali|vala|vali|pack)\b", ("weight", 1000.0)),
]
_SIZE_NUM = re.compile(r"\b(\d+(?:\.\d+)?)\s*(ml|l|ltr|litre|liter|g|gm|gram|grams|kg|kilo)\b")
_FACTOR = {"ml": ("volume", 1), "l": ("volume", 1000), "ltr": ("volume", 1000),
           "litre": ("volume", 1000), "liter": ("volume", 1000), "g": ("weight", 1),
           "gm": ("weight", 1), "gram": ("weight", 1), "grams": ("weight", 1),
           "kg": ("weight", 1000), "kilo": ("weight", 1000)}
# A bare number after a brand often names the size: "Parachute 500", "Livon 100"
_BARE_NUM = re.compile(r"\b(\d{2,4})\b")

# README "Unit rule": Saffola Gold litres are 1-litre packs.
README_LITRE_DEFAULTS = {"Saffola Gold": ("volume", 1000.0)}


@dataclass
class SkuResolution:
    status: str                     # "resolved" | "ambiguous" | "not_found"
    sku_id: str | None = None
    candidates: list[str] = field(default_factory=list)
    suggested: str | None = None    # best guess to offer, never to add without a yes
    clarify: str | None = None      # "brand" | "product_line" | "pack_size"
    reason: str = ""
    assumptions: list[str] = field(default_factory=list)

    @property
    def resolved(self) -> bool:
        return self.status == "resolved"


def _has(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None


def _detect_brands(text: str) -> list[str]:
    found = [b for b, aliases in BRAND_ALIASES.items() if any(_has(text, a) for a in aliases)]
    if found:
        return found
    # fuzzy fallback for misspellings/STT errors, on single tokens
    vocab = {a: b for b, aliases in BRAND_ALIASES.items() for a in aliases if " " not in a}
    for tok in text.split():
        if len(tok) < 4:
            continue
        match = difflib.get_close_matches(tok, list(vocab), n=1, cutoff=0.8)
        if match and vocab[match[0]] not in found:
            found.append(vocab[match[0]])
    return found


def _detect_size(text: str) -> tuple[str, float] | None:
    for pattern, size in _SIZE_PHRASES:
        if re.search(pattern, text):
            return size
    m = _SIZE_NUM.search(text)
    if m:
        kind, factor = _FACTOR[m.group(2)]
        return kind, float(m.group(1)) * factor
    # Number words, as speech-to-text often writes them: "five hundred milliliter", "दस लीटर"
    q = parse_quantity(text)
    if q.status == QtyStatus.OK and q.unit in MEASURE_FACTORS:
        kind, factor = MEASURE_FACTORS[q.unit]
        return kind, q.value * factor
    return q.pack_hint


def _size_label(p: Product) -> str:
    return p.pack_size


class SkuResolver:
    def __init__(self, store: DataStore):
        self.store = store
        self.products = list(store.products.values())

    def resolve(self, mention: str, *, quantity_unit: str | None = None,
                history_skus: tuple[str, ...] | list[str] = (),
                pack_hint: tuple[str, float] | None = None) -> SkuResolution:
        """Resolve a spoken product mention.

        quantity_unit: canonical unit of the quantity ("l", "kg", ...) if the retailer gave
        the quantity in litres/kg; used for the README Saffola Gold rule.
        history_skus: SKUs this retailer has bought, used to rank suggestions.
        pack_hint: a pack size heard inside the quantity phrase ("500 ml ke 15").
        """
        raw = mention or ""
        m = re.search(r"\bP\d{3}\b", raw.upper())
        if m and m.group(0) in self.store.products:
            return SkuResolution("resolved", m.group(0), [m.group(0)], reason="SKU ID given")

        text = _normalise(raw)
        brands = _detect_brands(text)
        assumptions: list[str] = []
        cands = [p for p in self.products if not brands or p.brand in brands]

        # Product line keywords
        line_hits = {p.product_name: sum(_has(text, k) for k in LINE_KEYWORDS.get(p.product_name, []))
                     for p in cands}
        best = max(line_hits.values(), default=0)
        if best > 0:
            cands = [p for p in cands if line_hits[p.product_name] == best]
        elif not brands:
            # no brand and no line keyword: maybe a category ("coconut oil", "oats")
            return SkuResolution("not_found", reason=f"no Marico product recognised in {mention!r}",
                                 clarify="brand")
        else:
            oil_said = any(_has(text, w) for w in OIL_WORDS)
            if len(brands) == 1 and brands[0] in BRAND_DEFAULT_LINE:
                line = BRAND_DEFAULT_LINE[brands[0]]
                cands = [p for p in cands if p.product_name == line]
                assumptions.append(f"'{brands[0]}' taken to mean {line}")
            elif oil_said:
                oils = [p for p in cands if "oil" in p.category.lower()]
                cands = oils or cands

        # Pack size
        size = _detect_size(text) or pack_hint
        if size is None and len({p.product_name for p in cands}) == 1 and len(cands) > 1:
            # "Parachute 500" / "Livon 100": bare number matching a pack size of this line
            for num in _BARE_NUM.findall(text):
                matches = [p for p in cands if p.measure and math.isclose(p.measure[1], float(num))]
                if len(matches) == 1:
                    size = matches[0].measure
                    break
        explicit_size = size is not None
        if size:
            sized = [p for p in cands if p.measure and p.measure[0] == size[0]
                     and math.isclose(p.measure[1], size[1])]
            if not sized:
                avail = ", ".join(sorted({p.display_name for p in cands}))
                return SkuResolution("ambiguous", candidates=[p.sku_id for p in cands],
                                     clarify="pack_size", assumptions=assumptions,
                                     reason=f"no {size[1]:g}{'ml' if size[0] == 'volume' else 'g'} pack; "
                                            f"available: {avail}")
            cands = sized

        # README rule for Saffola Gold quantities in litres
        if (not explicit_size and quantity_unit in ("l", "ml") and cands
                and len({p.product_name for p in cands}) == 1
                and cands[0].product_name in README_LITRE_DEFAULTS):
            want = README_LITRE_DEFAULTS[cands[0].product_name]
            chosen = [p for p in cands if p.measure == want]
            if chosen:
                cands = chosen
                explicit_size = True
                assumptions.append("README unit rule: Saffola Gold litres are 1-litre packs")

        ids = [p.sku_id for p in cands]
        ranked = sorted(ids, key=lambda s: (s not in history_skus, s))

        if not cands:
            return SkuResolution("not_found", reason=f"no product matched {mention!r}", clarify="brand")

        if len(cands) == 1:
            p = cands[0]
            single_pack_line = sum(1 for q in self.products if q.product_name == p.product_name) == 1
            if explicit_size or single_pack_line:
                return SkuResolution("resolved", p.sku_id, ids, reason=f"matched {p.display_name}",
                                     assumptions=assumptions)

        # Relative size words narrow but never resolve
        small = any(_has(text, w) for w in SMALL_WORDS)
        big = any(_has(text, w) for w in BIG_WORDS)
        suggested = None
        measured = [p for p in cands if p.measure]
        if (small or big) and measured:
            pick = (min if small else max)(measured, key=lambda p: p.measure[1])
            same = [p for p in measured if p.measure == pick.measure]
            suggested = sorted(same, key=lambda p: (p.sku_id not in history_skus, p.sku_id))[0].sku_id
        elif ranked and ranked[0] in history_skus:
            suggested = ranked[0]

        lines = {p.product_name for p in cands}
        clarify = "product_line" if len(lines) > 1 else "pack_size"
        options = "; ".join(self.store.products[s].display_name for s in ranked)
        reason = (f"{len(cands)} products match: {options}. Ask which "
                  + ("product" if clarify == "product_line" else "pack size") + ".")
        if suggested:
            reason += f" Suggest {self.store.products[suggested].display_name}"
            reason += (" (the one they usually buy)" if suggested in history_skus else "") + " and get a yes."
        return SkuResolution("ambiguous", None, ranked, suggested=suggested, clarify=clarify,
                             reason=reason, assumptions=assumptions)
