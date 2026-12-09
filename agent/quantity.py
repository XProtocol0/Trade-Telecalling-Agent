"""Deterministic quantity and unit understanding.

The LLM extracts the quantity phrase the retailer said ("dhai darjan", "10 boxes",
"pichhli baar jitna", "15 pcs"); this module turns it into a number of selling units, or
says exactly why it cannot and what to ask. It never guesses:

* box / case / carton / peti have no conversion in the data  -> ask (CS07)
* "a few more than last time", "thoda zyada"                  -> ask (CS11)
* fractional pieces ("dedh bottle"), ranges ("10-12"), two numbers -> ask
* litres / kg are converted only when they divide exactly into the SKU's pack size

Number words are romanised. Hindi and English are always understood (they are the common
code-mix layer); the other nine languages are used when the retailer's language is known.
[ASSUMPTION] The lexicons for Odia, Assamese, Bengali, Kannada, Malayalam, Telugu, Tamil,
Marathi and Gujarati are best-effort and need a native-speaker review. Words that mean
different numbers in different languages (for example "adhi": Hindi 0.5, Gujarati 2.5) are
only used when the language is known. Native-script words ("ढाई दर्जन", "બે ડઝન") come from
agent/quantity_native.py; native-script digits (२, ௫, ...) are converted here.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from enum import Enum

from agent import quantity_native as _native

# --------------------------------------------------------------------------- lexicons

ENGLISH = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "half": 0.5,
}
HINDI = {
    "ek": 1, "do": 2, "teen": 3, "tin": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
    "chhe": 6, "chhah": 6, "che": 6, "chheh": 6, "chah": 6, "saat": 7, "sat": 7, "aath": 8,
    "ath": 8, "nau": 9, "das": 10, "dus": 10, "gyarah": 11, "gyara": 11, "barah": 12,
    "bara": 12, "baarah": 12, "terah": 13, "tera": 13, "chaudah": 14, "chauda": 14,
    "pandrah": 15, "pandra": 15, "solah": 16, "sola": 16, "satrah": 17, "satra": 17,
    "atharah": 18, "athara": 18, "unnees": 19, "unnis": 19, "bees": 20, "bis": 20,
    "ikkis": 21, "bais": 22, "baees": 22, "teis": 23, "chaubis": 24, "chaubees": 24,
    "pachees": 25, "pachis": 25, "chhabbis": 26, "sattais": 27, "atthais": 28, "untees": 29,
    "tees": 30, "tis": 30, "paintees": 35, "chalees": 40, "chalis": 40, "paintalis": 45,
    "pachaas": 50, "pachas": 50, "sattar": 70, "assi": 80, "nabbe": 90,
    # fractions used as whole numbers
    "dedh": 1.5, "derh": 1.5, "dhai": 2.5, "dhaai": 2.5, "adhai": 2.5, "adhaai": 2.5,
    "aadha": 0.5, "adha": 0.5, "aadhi": 0.5, "adhi": 0.5,
}
LANGUAGE_NUMBERS: dict[str, dict[str, float]] = {
    "Marathi": {"ek": 1, "don": 2, "teen": 3, "char": 4, "pach": 5, "saha": 6, "saat": 7,
                "aath": 8, "nau": 9, "daha": 10, "akra": 11, "bara": 12, "pandhra": 15,
                "vees": 20, "pannas": 50, "did": 1.5, "deed": 1.5, "adich": 2.5, "ardha": 0.5},
    "Gujarati": {"ek": 1, "be": 2, "tran": 3, "chaar": 4, "char": 4, "paanch": 5, "chha": 6,
                 "saat": 7, "aath": 8, "nav": 9, "das": 10, "agiyar": 11, "baar": 12,
                 "pandar": 15, "vees": 20, "pachaas": 50, "dodh": 1.5, "adhi": 2.5,
                 "ardhu": 0.5},
    "Tamil": {"onnu": 1, "ondru": 1, "oru": 1, "rendu": 2, "irandu": 2, "moonu": 3,
              "moondru": 3, "naalu": 4, "naangu": 4, "anju": 5, "ainthu": 5, "aaru": 6,
              "ezhu": 7, "ettu": 8, "onbadhu": 9, "ombodhu": 9, "pathu": 10, "patthu": 10,
              "padhinonnu": 11, "pannendu": 12, "padhinanju": 15, "irupathu": 20,
              "iruvadhu": 20, "irupathanju": 25, "muppathu": 30, "naarpathu": 40,
              "aimbadhu": 50, "ambathu": 50, "arai": 0.5, "onnarai": 1.5, "rendarai": 2.5},
    "Telugu": {"okati": 1, "oka": 1, "rendu": 2, "moodu": 3, "naalugu": 4, "aidu": 5,
               "ayidu": 5, "aaru": 6, "edu": 7, "enimidi": 8, "tommidi": 9, "padi": 10,
               "pannendu": 12, "padihenu": 15, "iravai": 20, "muppai": 30, "nalabhai": 40,
               "yabhai": 50, "ara": 0.5, "okatinnara": 1.5, "rendunnara": 2.5},
    "Kannada": {"ondu": 1, "eradu": 2, "mooru": 3, "naalku": 4, "aidu": 5, "aaru": 6,
                "elu": 7, "entu": 8, "ombattu": 9, "hattu": 10, "hanneradu": 12,
                "hadinaidu": 15, "ippattu": 20, "ippattaidu": 25, "mavattu": 30,
                "nalavattu": 40, "aivattu": 50, "ardha": 0.5, "ondoovare": 1.5,
                "eraduvare": 2.5},
    "Malayalam": {"onnu": 1, "randu": 2, "moonnu": 3, "naalu": 4, "anchu": 5, "aaru": 6,
                  "ezhu": 7, "ettu": 8, "onpathu": 9, "pathu": 10, "panthrandu": 12,
                  "pathinanchu": 15, "irupathu": 20, "irupathianchu": 25, "muppathu": 30,
                  "nalpathu": 40, "anpathu": 50, "ara": 0.5, "onnara": 1.5, "randara": 2.5},
    "Bengali": {"ek": 1, "dui": 2, "tin": 3, "char": 4, "panch": 5, "chhoy": 6, "saat": 7,
                "aat": 8, "noy": 9, "dosh": 10, "egaro": 11, "baro": 12, "ponero": 15,
                "kuri": 20, "pochish": 25, "tirish": 30, "chollish": 40, "ponchash": 50,
                "der": 1.5, "arai": 2.5, "adai": 2.5, "adh": 0.5},
    "Odia": {"eka": 1, "dui": 2, "tini": 3, "chari": 4, "pancha": 5, "chha": 6, "sata": 7,
             "atha": 8, "na": 9, "dasa": 10, "egara": 11, "bara": 12, "pandara": 15,
             "kodie": 20, "pachisi": 25, "tirisi": 30, "chalisi": 40, "pachasa": 50,
             "dedha": 1.5, "adhei": 2.5, "adha": 0.5},
    "Assamese": {"ek": 1, "dui": 2, "tini": 3, "sari": 4, "pas": 5, "soy": 6, "saat": 7,
                 "aath": 8, "no": 9, "doh": 10, "egharo": 11, "baro": 12, "pondhro": 15,
                 "bix": 20, "bis": 20, "pochis": 25, "trix": 30, "sollix": 40,
                 "ponchax": 50, "dera": 1.5, "arhai": 2.5, "adha": 0.5},
    "Hindi": {}, "English": {},
}

# Multipliers: "do sau" = 200, "dedh darjan" = 18
HUNDRED = {"hundred", "sau", "so", "sho", "nooru", "vanda", "sahe", "shambhar", "eksho",
           "ekxo", "ekhou"}
THOUSAND = {"thousand", "hazaar", "hazar", "hajar", "hajaar"}
DOZEN = {"dozen", "dozens", "darjan", "dazan", "darzan", "dajan", "darjen"}
# Words that are numbers by themselves even with nothing before them
STANDALONE_HUNDRED = {"nooru": 100, "shambhar": 100, "eksho": 100, "ekxo": 100, "ekhou": 100,
                      "vanda": 100, "sahe": 100}
# Prefixes: "saade teen" = 3.5, "sawa do" = 2.25, "paune paanch" = 4.75
PREFIX = {"saade": 0.5, "sade": 0.5, "saadhe": 0.5, "sadhe": 0.5, "sawa": 0.25, "sava": 0.25,
          "paune": -0.25, "pone": -0.25}
# Words that are only numbers when the retailer's language is known, because they are
# everyday words elsewhere: "baar" (Gujarati 12, Hindi "time"), "so"/"no"/"be"/"don"
# (English), "na" (Hindi "no"), "der" (Hindi "late"), "sari" (Hindi "all"), "pas" (near).
_LANG_ONLY = {"so", "no", "na", "be", "baar", "don", "der", "sari", "pas"}

UNIT_WORDS = {
    # selling unit (piece-like)
    **{w: "unit" for w in (
        "piece", "pieces", "pc", "pcs", "pis", "peace", "peaces", "nag", "nug", "unit",
        "units", "number", "nos", "bottle", "bottles", "botal", "bottal", "shishi", "packet",
        "packets", "pkt", "pkts", "pack", "packs", "pouch", "pouches", "sachet", "sachets",
        "jar", "jars", "tube", "tubes", "can", "cans", "dabbi", "kuppi", "tin", "tins")},
    # case-like: no conversion in the data
    **{w: "case" for w in (
        "box", "boxes", "dabba", "dabbe", "dabbas", "dibba", "dabbo", "carton", "cartons",
        "case", "cases", "peti", "petti", "petis", "pettis", "crate", "crates", "bundle",
        "bundles", "outer", "outers", "packing")},
    # measures
    **{w: "ml" for w in ("ml", "mls", "millilitre", "milliliter", "millilitres")},
    **{w: "l" for w in ("l", "ltr", "ltrs", "litre", "litres", "liter", "liters", "lit",
                        "leetar", "litar")},
    **{w: "g" for w in ("g", "gm", "gms", "gram", "grams", "gramme")},
    **{w: "kg" for w in ("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms")},
}
MEASURE_FACTORS = {"ml": ("volume", 1), "l": ("volume", 1000), "g": ("weight", 1),
                   "kg": ("weight", 1000)}

RANGE_WORDS = {"or", "ya", "to", "se", "athva", "athava", "illa", "ledu", "naa", "-"}
# Words that may sit next to a quantity without being part of it. Any other unknown word
# directly before "dozen" / "hundred" means we did not understand the number, so we ask.
FILLER_WORDS = {"ke", "ka", "ki", "of", "x", "a", "an", "just", "only", "sirf", "bas", "hi",
                "total", "kul", "aur", "and", "wala", "wale", "waali", "vala", "vale"}
APPROX_WORDS = {"lagbhag", "around", "about", "approx", "approximately", "takriban",
                "kareeb", "karib", "roughly", "almost", "sumaar"}
VAGUE_WORDS = {"kuch", "thoda", "thode", "thodi", "few", "some", "kaafi", "kafi", "bahut",
               "several", "couple", "konjam", "koncham", "swalpa", "thodu", "kahi",
               "kichu", "kichhi", "olop", "bit"}
DELEGATE_PHRASES = ("aap dekh lo", "aap dekh lijiye", "aap batao", "aap bataiye",
                    "you decide", "your choice", "jo theek lage", "jo thik lage",
                    "jitna theek lage", "as you think", "whatever you think",
                    "aapki marzi", "aap hi dekh lo")
SAME_PHRASES = ("same as last", "same as before", "same as previous", "same quantity",
                "same qty", "jitna last", "last time jitna", "last time jitne",
                "pichhli baar jitna", "pichli baar jitna", "pichhli baar jitne",
                "pichli baar jitne", "pichhli baar wala", "pichli baar wala",
                "last time wala", "last order jaisa", "last order jitna", "pehle jitna",
                "pahle jitna", "utna hi", "utne hi", "wahi quantity", "vahi quantity",
                "jaisa pichhli", "jaise pichhli", "jaise pichli",
                "chhelli vaar jetlu", "kadaisi thadava maadhiri", "gotobarer moto")
LAST_MARKERS = {"last", "pichhli", "pichli", "pichhla", "pichla", "pichhle", "pichle",
                "previous", "pehle", "pahle", "before", "kadaisi", "munnadi", "chhelli",
                "chelli", "maagchya", "gotobar", "agerbar", "poyina", "kindati", "kazhinja",
                "hinde"}
MORE_WORDS = {"zyada", "jyada", "jada", "adhik", "more", "extra", "badha", "badhakar",
              "badhake", "increase", "aur", "adhika", "jasti", "vadhare"}
LESS_WORDS = {"kam", "less", "fewer", "ghata", "ghatake", "reduce", "kami", "korai"}


_NUKTA = dict.fromkeys(map(ord, "\u093c\u09bc\u0a3c\u0abc\u0b3c\u0cbc"), None)


def _script_key(word: str) -> str:
    """NFC and no nukta signs, so "ढ़" (one code point or two) and "ढ" look the same."""
    return unicodedata.normalize("NFC", word).translate(_NUKTA).lower()


def _add_native() -> None:
    for lang, words in _native.NUMBERS.items():
        target = HINDI if lang == "Hindi" else LANGUAGE_NUMBERS[lang]
        target.update({_script_key(w): v for w, v in words.items()})
    DOZEN.update(map(_script_key, _native.DOZEN))
    HUNDRED.update(map(_script_key, _native.HUNDRED))
    THOUSAND.update(map(_script_key, _native.THOUSAND))
    STANDALONE_HUNDRED.update({_script_key(w): v for w, v in _native.STANDALONE_HUNDRED.items()})
    HUNDRED.update(map(_script_key, _native.STANDALONE_HUNDRED))
    PREFIX.update({_script_key(w): v for w, v in _native.PREFIX.items()})
    for canon, words in _native.UNITS.items():
        UNIT_WORDS.update({_script_key(w): canon for w in words})
    for target, words in ((LAST_MARKERS, _native.LAST_MARKERS), (MORE_WORDS, _native.MORE_WORDS),
                          (LESS_WORDS, _native.LESS_WORDS), (VAGUE_WORDS, _native.VAGUE_WORDS),
                          (RANGE_WORDS, _native.RANGE_WORDS)):
        target.update(map(_script_key, words))


_add_native()


def _build_merged() -> dict[str, float]:
    """Union of all lexicons, dropping words whose meaning differs between languages."""
    seen: dict[str, set[float]] = {}
    for lex in [ENGLISH, HINDI, *LANGUAGE_NUMBERS.values()]:
        for w, v in lex.items():
            seen.setdefault(w, set()).add(v)
    return {w: next(iter(vs)) for w, vs in seen.items() if len(vs) == 1 and w not in _LANG_ONLY}


_MERGED = _build_merged()
CONFLICTING_WORDS = sorted(w for w in {w for lex in [ENGLISH, HINDI, *LANGUAGE_NUMBERS.values()]
                                      for w in lex} if w not in _MERGED)


def _number_word(word: str, language: str | None) -> float | None:
    if language and language in LANGUAGE_NUMBERS and word in LANGUAGE_NUMBERS[language]:
        return LANGUAGE_NUMBERS[language][word]
    if word in ENGLISH:
        return ENGLISH[word]
    if word in HINDI and (word not in _LANG_ONLY) and (language in (None, "Hindi", "English")
                                                       or word in _MERGED):
        return HINDI[word]
    return _MERGED.get(word)


# --------------------------------------------------------------------------- parsing


class QtyStatus(str, Enum):
    OK = "ok"                    # a definite number (maybe with a unit)
    SAME_AS_LAST = "same_as_last"
    RELATIVE_DELTA = "relative_delta"  # "5 more than last time"
    DELEGATED = "delegated"      # "aap dekh lo": agent may propose, retailer must confirm
    AMBIGUOUS = "ambiguous"      # vague, range, several numbers, "more than last" without amount
    UNPARSED = "unparsed"


@dataclass
class QuantityParse:
    status: QtyStatus
    value: float | None = None
    unit: str | None = None          # "unit" | "case" | "ml" | "l" | "g" | "kg" | None (bare)
    unit_word: str | None = None
    approximate: bool = False
    pack_hint: tuple[str, float] | None = None  # ("volume", 500.0) if "500 ml ke 15"
    reason: str = ""
    text: str = ""


_DIGIT_WORD_SPLIT = re.compile(r"(?<=\d)(?=[a-zA-Z])|(?<=[a-zA-Z])(?=\d)")


def normalise_text(text: str) -> str:
    """Lower-case, convert native digits, split "10pcs", strip punctuation."""
    # Native-script digits (Devanagari, Tamil, Bengali...) -> ASCII
    chars = []
    for ch in text:
        if ch.isdigit() and not ch.isascii():
            try:
                chars.append(str(unicodedata.decimal(ch)))
                continue
            except (TypeError, ValueError):
                pass
        chars.append(ch)
    t = _script_key("".join(chars))
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)        # 1,000 -> 1000
    t = re.sub(r"(?<=\d)\s*-\s*(?=\d)", " - ", t)     # 10-12 -> 10 - 12
    t = re.sub(r"(?<=[^\W\d_])-(?=[^\W\d_])", " - ", t)  # ek-do -> ek - do (a range)
    t = _DIGIT_WORD_SPLIT.sub(" ", t)                 # 10pcs -> 10 pcs, 500ml -> 500 ml
    # Drop punctuation/symbols but keep letters, combining vowel marks (matras) and digits,
    # so native-script words like "पैराशूट" survive intact.
    t = "".join(ch if (unicodedata.category(ch)[0] in "LMN" or ch.isspace() or ch in ".-")
                else " " for ch in t)
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)          # keep decimal points only
    return re.sub(r"\s+", " ", t).strip()


@dataclass
class _Num:
    value: float
    unit: str | None = None
    unit_word: str | None = None
    dozen: bool = False


def parse_quantity(text: str | int | float | None, unit: str | None = None,
                   language: str | None = None) -> QuantityParse:
    """Parse what the retailer said about quantity.

    `text` may be a number, a phrase ("dhai darjan", "10 boxes") or both together with
    `unit` ("10", "boxes"). `language` is the retailer's current language, if known.
    """
    if text is None and unit is None:
        return QuantityParse(QtyStatus.UNPARSED, reason="no quantity given")
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        raw = f"{text:g}"
    else:
        raw = str(text or "")
    if unit:
        raw = f"{raw} {unit}"
    norm = normalise_text(raw)
    tokens = norm.split()
    result = QuantityParse(QtyStatus.UNPARSED, text=raw)
    if not tokens:
        result.reason = "no quantity given"
        return result

    padded = f" {norm} "
    if any(f" {p} " in padded for p in DELEGATE_PHRASES):
        result.status = QtyStatus.DELEGATED
        result.reason = "retailer asked the agent to suggest a quantity; propose one and get it confirmed"
        return result

    nums: list[_Num] = []
    has_range = False
    has_vague = False
    has_more = has_less = has_last = False
    pending_prefix = 0.0
    current: _Num | None = None
    prev_unknown: str | None = None      # the previous token, if we did not recognise it
    unknown_number: str | None = None    # "doha darjan": an unknown word used as a number
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        val: float | None = None
        unknown_here, prev_unknown = prev_unknown, None
        # A word that is both a unit and a number ("tin": a tin, or Bengali 3) is a unit
        # when it directly follows a number: "ek tin" = one tin.
        if tok in UNIT_WORDS and current is not None and current.unit is None:
            current.unit, current.unit_word = UNIT_WORDS[tok], tok
            i += 1
            continue
        if re.fullmatch(r"\d+(?:\.\d+)?", tok):
            val = float(tok)
        elif tok in PREFIX and nxt is not None and (
                re.fullmatch(r"\d+(?:\.\d+)?", nxt) or _number_word(nxt, language) is not None):
            pending_prefix = PREFIX[tok]
            i += 1
            continue
        elif tok in PREFIX and nxt is not None and (nxt in DOZEN or nxt in HUNDRED or nxt in THOUSAND):
            # "sawa darjan" = 1.25 dozen = 15, "paune sau" = 75: the prefix applies to one
            current = _Num(1.0 + PREFIX[tok])
            nums.append(current)
            i += 1
            continue
        elif tok in STANDALONE_HUNDRED and current is None:
            val = STANDALONE_HUNDRED[tok]
        elif tok in HUNDRED or tok in THOUSAND:
            mult = 100 if tok in HUNDRED else 1000
            if tok in _LANG_ONLY and language != "Gujarati":
                i += 1
                continue
            if current is None and unknown_here:
                unknown_number = unknown_number or f"{unknown_here} {tok}"
            if current is not None:
                current.value *= mult
            else:
                current = _Num(float(mult))
                nums.append(current)
            i += 1
            continue
        elif tok in DOZEN:
            if current is None and unknown_here:
                unknown_number = unknown_number or f"{unknown_here} {tok}"
            if current is not None and not current.dozen:
                current.value *= 12
            else:
                current = _Num(12.0)
                nums.append(current)
            current.dozen = True
            current.unit = current.unit or "unit"
            i += 1
            continue
        else:
            val = _number_word(tok, language)

        if val is not None:
            val += pending_prefix
            pending_prefix = 0.0
            # "twenty five" / "bees paanch" style composition only for tens + units
            if (current is not None and current.unit is None and not current.dozen
                    and current.value >= 20 and current.value % 10 == 0 and 0 < val < 10
                    and nums and nums[-1] is current):
                current.value += val
            else:
                current = _Num(val)
                nums.append(current)
            i += 1
            continue

        if tok in UNIT_WORDS:
            canon = UNIT_WORDS[tok]
            if current is not None:
                if current.dozen:
                    # "2 dozen pieces" stays pieces; "2 dozen boxes" is 24 boxes
                    if canon != "unit":
                        current.unit, current.unit_word = canon, tok
                elif current.unit in (None, "unit"):
                    current.unit, current.unit_word = canon, tok
            else:
                # unit before the number ("box 10")
                result.unit, result.unit_word = canon, tok
            i += 1
            continue
        if tok in RANGE_WORDS and nums:
            has_range = True
        if tok in APPROX_WORDS:
            result.approximate = True
        if tok in VAGUE_WORDS:
            has_vague = True
        if tok in MORE_WORDS:
            has_more = True
        if tok in LESS_WORDS:
            has_less = True
        if tok in LAST_MARKERS:
            has_last = True
        if not (tok in RANGE_WORDS or tok in APPROX_WORDS or tok in VAGUE_WORDS or tok in MORE_WORDS
                or tok in LESS_WORDS or tok in LAST_MARKERS or tok in FILLER_WORDS):
            prev_unknown = tok
        # a non-number word ends the current number group (connectors like "ke" do not)
        if tok not in {"ke", "ka", "ki", "of", "x"}:
            current = None
        i += 1

    if result.unit and nums and nums[0].unit is None:
        nums[0].unit, nums[0].unit_word = result.unit, result.unit_word

    if unknown_number:
        result.reason = (f"did not understand the number in '{unknown_number}'; "
                         "ask the retailer to repeat the quantity")
        return result

    same_phrase = any(f" {p} " in padded or norm == p for p in SAME_PHRASES) or norm in {"same", "wahi", "vahi"}

    # Relative to last order
    if has_last or same_phrase:
        if has_more or has_less:
            if len(nums) == 1 and nums[0].unit in (None, "unit"):
                result.status = QtyStatus.RELATIVE_DELTA
                result.value = nums[0].value * (1 if has_more else -1)
                result.unit = "unit"
                result.reason = f"{'more' if has_more else 'fewer'} than last order by {nums[0].value:g}"
                return result
            result.status = QtyStatus.AMBIGUOUS
            result.reason = ("retailer wants " + ("more" if has_more else "less") +
                             " than last time but gave no exact amount; ask for the exact quantity")
            return result
        if not nums:
            result.status = QtyStatus.SAME_AS_LAST
            result.reason = "same quantity as the last order; read the number back for confirmation"
            return result

    if not nums:
        result.status = QtyStatus.AMBIGUOUS if has_vague else QtyStatus.UNPARSED
        result.reason = ("vague quantity with no number; ask for an exact quantity" if has_vague
                         else "could not find a quantity; ask the retailer to repeat it")
        return result

    # "500 ml ke 15": a measured number plus one bare count -> measure is a pack hint
    counts = [n for n in nums if n.unit in (None, "unit", "case")]
    measures = [n for n in nums if n.unit in MEASURE_FACTORS]
    if len(counts) == 1 and measures and len(measures) == 1:
        kind, factor = MEASURE_FACTORS[measures[0].unit]
        result.pack_hint = (kind, measures[0].value * factor)
        nums = counts

    if len(nums) > 1 or has_range:
        result.status = QtyStatus.AMBIGUOUS
        values = [n.value for n in nums]
        if nums[-1].dozen:
            # "ek do darjan" = one or two dozen: the trailing dozen applies to the bare numbers
            values = [v * 12 if (n.unit is None and not n.dozen) else v for n, v in zip(nums, values)]
        result.reason = ("heard more than one number (" + " or ".join(f"{v:g}" for v in values) +
                         "); ask which exact quantity")
        return result
    if has_vague and not result.approximate:
        # "thode 10"? keep the number but flag it
        result.approximate = True

    n = nums[0]
    result.status = QtyStatus.OK
    result.value = n.value
    result.unit = n.unit
    result.unit_word = n.unit_word or result.unit_word
    result.reason = "dozen counted as 12" if n.dozen else ""
    return result


# --------------------------------------------------------------------------- what was said


_GIVE = {"do", "दो"}
_VERB_STEMS = {"bhej", "bhij", "bhijwa", "kar", "de", "rakh", "likh", "daal", "dal", "bata", "dikha",
               "pahuncha", "bhejva", "bhejwa", "manga", "mangwa", "chala", "भेज", "कर", "दे", "रख", "लिख",
               "डाल", "बता", "दिखा", "पहुंचा", "मंगा", "मंगवा", "भिजवा"}


def heard_quantities(text: str, language: str | None = None) -> set[tuple[float, str]]:
    """Every quantity said in a piece of speech, as (value, kind).

    kind is "count" (pieces, packets, a dozen...), "case" (box, peti) or a measure ("ml", "l",
    "g", "kg"). Phrases are read whole: "do darjan" gives (24, "count") but not 2 or 12, and
    "1 L" gives (1, "l") but not a count of 1. Used to check that a quantity the model wants to
    add was actually said.
    """
    tokens = normalise_text(text).split()
    # Hindi "do" / "दो" is also "give": "bhej do", "kar do" is not the number 2.
    tokens = ["_" if tok in _GIVE and i and tokens[i - 1] in _VERB_STEMS else tok
              for i, tok in enumerate(tokens)]
    spans = []
    for n in range(1, 9):
        for i in range(len(tokens) - n + 1):
            p = parse_quantity(" ".join(tokens[i:i + n]), None, language)
            if p.status == QtyStatus.OK and p.value is not None:
                spans.append((i, i + n, p.value, "count" if p.unit in (None, "unit") else p.unit))
    # Drop a reading that is part of a longer phrase meaning something else ("do" in "do darjan").
    return {(v, k) for (a, b, v, k) in spans
            if not any(a2 <= a and b <= b2 and (b2 - a2) > (b - a) and (v2, k2) != (v, k)
                       for (a2, b2, v2, k2) in spans)}


def mentions_last_order(text: str) -> bool:
    """True if the speech refers to the previous order ("pichhli baar", "போன தடவை", "same as last")."""
    norm = normalise_text(text)
    padded = f" {norm} "
    return (any(tok in LAST_MARKERS for tok in norm.split())
            or any(f" {p} " in padded for p in SAME_PHRASES))


def asks_more_or_less(text: str) -> bool:
    """True if the speech asks for more or less ("थोड़ा ज़्यादा", "kam"): with a last-order
    marker that is "a bit more than last time", not "the same as last time"."""
    return any(tok in MORE_WORDS or tok in LESS_WORDS for tok in normalise_text(text).split())


# --------------------------------------------------------------------------- unit resolution


@dataclass
class QuantityResolution:
    ok: bool
    qty_units: int | None = None
    needs: str | None = None          # what to clarify: "unit_conversion", "exact_quantity", ...
    message: str = ""
    derived_from: str | None = None   # "history" | "measure" | "dozen" | None
    approximate: bool = False
    notes: list[str] = field(default_factory=list)


def resolve_units(parse: QuantityParse, pack_measure: tuple[str, float] | None,
                  selling_unit: str = "piece", last_qty: int | None = None) -> QuantityResolution:
    """Turn a parsed quantity into selling units for one SKU.

    pack_measure: ("volume", 500.0) for a 500 ml SKU (from Product.measure).
    last_qty: the retailer's last order quantity for this SKU (for "same as last time").
    """
    approx = parse.approximate
    if parse.status == QtyStatus.SAME_AS_LAST:
        if last_qty is None:
            return QuantityResolution(False, needs="exact_quantity",
                                      message="No previous order of this SKU; ask for the exact quantity.")
        return QuantityResolution(True, last_qty, derived_from="history",
                                  message=f"Same as last order: {last_qty}. Confirm with the retailer.")
    if parse.status == QtyStatus.RELATIVE_DELTA:
        if last_qty is None:
            return QuantityResolution(False, needs="exact_quantity",
                                      message="No previous order of this SKU; ask for the exact quantity.")
        q = int(last_qty + parse.value)
        if q <= 0:
            return QuantityResolution(False, needs="exact_quantity",
                                      message="That would be zero or less; ask for the exact quantity.")
        return QuantityResolution(True, q, derived_from="history",
                                  message=f"Last order {last_qty} {'+' if parse.value > 0 else '-'} "
                                          f"{abs(parse.value):g} = {q}. Confirm with the retailer.")
    if parse.status == QtyStatus.DELEGATED:
        return QuantityResolution(False, needs="agent_proposal",
                                  message="Retailer asked you to suggest. Use the recommended quantity, "
                                          "say it out loud and get a clear yes before adding it.")
    if parse.status in (QtyStatus.AMBIGUOUS, QtyStatus.UNPARSED):
        return QuantityResolution(False, needs="exact_quantity", message=parse.reason.capitalize() + ".")

    value = parse.value
    unit = parse.unit
    if unit == "case":
        return QuantityResolution(
            False, needs="unit_conversion",
            message=(f"Retailer said '{parse.unit_word or 'box'}'. The data has no box/case conversion, "
                     f"so do not guess. Ask how many {selling_unit}s they want in total."))
    if unit in MEASURE_FACTORS:
        kind, factor = MEASURE_FACTORS[unit]
        total = value * factor
        if not pack_measure or pack_measure[0] != kind:
            return QuantityResolution(
                False, needs="unit_conversion",
                message=f"'{value:g} {unit}' does not match this product's pack; ask for the number of {selling_unit}s.")
        units = total / pack_measure[1]
        if abs(units - round(units)) > 1e-9 or round(units) <= 0:
            return QuantityResolution(
                False, needs="exact_quantity",
                message=(f"{value:g} {unit} is not a whole number of {pack_measure[1]:g}"
                         f"{'ml' if kind == 'volume' else 'g'} packs; ask how many {selling_unit}s."))
        return QuantityResolution(True, int(round(units)), derived_from="measure", approximate=approx,
                                  message=f"{value:g} {unit} = {int(round(units))} × {selling_unit}. Read it back.")
    # bare number or selling unit
    if value is None or value <= 0:
        return QuantityResolution(False, needs="exact_quantity", message="Quantity must be more than zero.")
    if abs(value - round(value)) > 1e-9:
        return QuantityResolution(False, needs="exact_quantity",
                                  message=f"{value:g} is not a whole number of {selling_unit}s; ask for the exact count.")
    res = QuantityResolution(True, int(round(value)), approximate=approx,
                             derived_from="dozen" if "dozen" in parse.reason else None)
    if approx:
        res.notes.append("retailer gave an approximate number; confirm it")
    if parse.pack_hint:
        res.notes.append("pack size mentioned with the quantity")
    return res
