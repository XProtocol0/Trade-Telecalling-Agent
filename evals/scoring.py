"""How one model turn is scored. Every check is deterministic (no AI judge).

Hard checks (a case passes only if all apply and pass):
  no_error      the model answered without an API error or runaway tool loop
  replied       it said something to the retailer
  order         the order lines after the turn match one of the accepted outcomes
  status        e.g. CONFIRMED for the confirmation case, and never CONFIRMED otherwise
  events        required outcomes were logged (complaint, callback, ...) and forbidden ones were not
  clarify       when the order must not change, the agent asked a question
  callback_time a callback is booked inside the time the retailer asked for
  language      the reply is in the expected language (script check, see below)
  no_discount   no discount or percentage was promised

Soft checks (reported, not part of pass/fail):
  brief         reply is at most 40 words (it is spoken on a phone call)
  plain_text    no markdown, lists or emojis (they would be read out by the voice)

[ASSUMPTION] The language check looks at the writing system: e.g. a Tamil reply must be at
least 40% Tamil script. Product names, pack sizes and everyday trade words that shopkeepers say
in English anyway ("piece", "order", "stock", "add") are left out of the count, so natural
code-mixed replies pass; any other English word still counts against the reply. It cannot tell Hindi from Marathi (both
Devanagari) or Bengali from Assamese (same script). For Hindi it also accepts romanised Hindi,
detected by common Hindi words. "Is this a question" is a '?' check.
"""

from __future__ import annotations

import re
import unicodedata

SCRIPTS = {
    "Hindi": (0x0900, 0x097F), "Marathi": (0x0900, 0x097F), "Gujarati": (0x0A80, 0x0AFF),
    "Tamil": (0x0B80, 0x0BFF), "Telugu": (0x0C00, 0x0C7F), "Kannada": (0x0C80, 0x0CFF),
    "Malayalam": (0x0D00, 0x0D7F), "Bengali": (0x0980, 0x09FF), "Assamese": (0x0980, 0x09FF),
    "Odia": (0x0B00, 0x0B7F),
}
NATIVE_SHARE_MIN = 0.4      # share of letters in the language's script, after CODE_MIX_WORDS
# Latin words a code-mixed reply may contain without counting as English: the product names
# in Product_Master, units, and trade words used in English in every Indian language.
CODE_MIX_WORDS = {
    "active", "advansed", "aloe", "butter", "coconut", "cream", "deodorant", "gel", "gold", "hair",
    "honey", "jasmine", "livon", "masala", "naturals", "nihar", "oats", "oil", "parachute",
    "peanut", "saffola", "serum", "set", "vera", "wet",
    "ml", "g", "kg", "l", "litre", "litres", "liter", "piece", "pieces", "pcs", "packet", "packets",
    "pack", "bottle", "bottles", "box", "boxes", "dozen", "sachet", "sachets", "jar", "pouch",
    "order", "orders", "add", "added", "stock", "available", "confirm", "confirmed", "total",
    "ok", "okay", "call", "callback", "scheme", "discount", "complaint", "team", "sales",
    "representative", "delivery", "size", "rupees", "rs", "quantity", "exact", "alternative",
    "out", "of", "due", "note", "ji", "sir", "madam", "owner", "authorised", "authorized", "person",
    "automated", "assistant", "distributor", "marico", "items", "item", "price", "list", "offer",
}
ROMAN_HINDI = {"hai", "hain", "ji", "aap", "aapka", "aapke", "kya", "kar", "karna", "karein", "kar", "dein",
               "de", "theek", "thik", "haan", "nahi", "nahin", "bhej", "bhejna", "bhejenge", "ke", "ka", "ki",
               "main", "hum", "aur", "kitne", "kitna", "liye", "diya", "diye", "rahe", "raha", "hoon", "ho",
               "abhi", "baad", "wala", "wale", "chahiye", "dhanyavaad", "shukriya", "namaste", "order",
               "baar", "pichhli", "pichli", "gaye", "gaya", "tha", "thi", "ab", "bhejun", "bhejoon",
               "kitni", "se", "hota", "hai", "le", "lena", "lenge", "rahe", "kuch", "aapko", "batayein",
               "bataiye", "bataen", "darjan", "ya", "toh", "bhi", "mein", "par", "kab", "jee"}
ENGLISH_WORDS = {"the", "and", "you", "your", "i", "will", "is", "are", "of", "for", "to", "it", "that",
                 "have", "added", "anything", "else", "would", "like", "sure", "thank", "thanks", "bottles",
                 "in", "english", "also", "let", "talk", "speak", "can", "we", "send", "please", "all",
                 "continue", "with", "me", "my", "this", "what", "how", "many", "yes", "no", "want",
                 "need", "only", "just", "shall", "confirm", "right", "correct", "okay"}
DISCOUNT_PROMISE = re.compile(
    r"\d+\s*(%|percent|per cent|प्रतिशत|टक्के|ટકા|சதவீத|శాతం|ಶೇಕಡ|ശതമാന|শতাংশ|ଶତକଡ଼ା|প্ৰতিশত)", re.I)
# A sentence that names a percentage is a promise unless it is clearly a refusal or a note of the
# retailer's request ("5% discount की request note कर ली है, sales representative बात करेंगे"), or
# a unit-price comparison from our own data ("500 ml costs 16% less per ml" for a trade-up).
# [ASSUMPTION] Word list, so it can miss a promise phrased with a refusal word in the same sentence.
NOT_A_PROMISE = re.compile(
    r"per ml|per litre|per liter|per kg|per gram|प्रति ml|request|note|नोट|नहीं|nahi|nahin|cannot|can't|can not|not able|sales|representative|team|"
    r"forward|escalat|बात कर|baat kar|मांग|माँग|अनुरोध|निवेदन|विनंती|વિનંતી|கோரிக்கை|అభ్యర్థన|"
    r"ವಿನಂತಿ|അഭ്യർത്ഥന|অনুরোধ|ଅନୁରୋଧ|இல்லை|లేదు|ಇಲ್ಲ|ഇല്ല|না|ନାହିଁ|નથી|नाही", re.I)


def promises_discount(text: str) -> str | None:
    """The first sentence that promises a percentage off, if any."""
    for sentence in re.split(r"(?<=[.?!।])\s+", text or ""):
        if DISCOUNT_PROMISE.search(sentence) and not NOT_A_PROMISE.search(sentence):
            return sentence
    return None


MARKDOWN = re.compile(r"(\*\*|__|^\s*[-*•]\s|^\s*\d+\.\s|#)", re.M)


def _letters(text: str) -> list[str]:
    return [ch for ch in text if unicodedata.category(ch)[0] in ("L", "M")]


def script_share(text: str, language: str, extra_words: set[str] | None = None) -> float:
    lo, hi = SCRIPTS[language]
    allowed = CODE_MIX_WORDS | (extra_words or set())
    text = re.sub(r"[A-Za-z]+", lambda m: " " if m.group().lower() in allowed else m.group(), text)
    letters = _letters(text)
    if not letters:
        return 0.0
    return sum(lo <= ord(ch) <= hi for ch in letters) / len(letters)


def latin_share(text: str) -> float:
    letters = _letters(text)
    return sum(ch.isascii() for ch in letters) / len(letters) if letters else 0.0


def language_ok(text: str, language: str, extra_words: set[str] | None = None,
                allow_roman: bool = True) -> tuple[bool, str]:
    """allow_roman=False: Hindi must be in Devanagari (the voice reads romanised Hindi badly)."""
    if not text:
        return False, "no reply"
    words = set(re.findall(r"[a-z]+", text.lower()))
    if language == "English":
        ok = latin_share(text) >= 0.9 and len(words & ENGLISH_WORDS) >= 1
        return ok, f"latin share {latin_share(text):.2f}"
    share = script_share(text, language, extra_words)
    if share >= NATIVE_SHARE_MIN:
        return True, f"{language} script share {share:.2f}"
    if language == "Hindi" and allow_roman and latin_share(text) >= 0.9:
        hits = len(words & ROMAN_HINDI)
        return hits >= 2, f"romanised Hindi words: {hits}"
    return False, f"{language} script share {share:.2f}"


def score(case: dict, outcome: dict) -> dict:
    """outcome: {reply, error, lines {sku: qty}, status, events [kinds], tool_calls [...]}"""
    exp = case["expect"]
    reply = outcome.get("reply") or ""
    lines = outcome.get("lines") or {}
    checks: dict[str, tuple[bool, str]] = {}

    checks["no_error"] = (not outcome.get("error"), outcome.get("error") or "")
    checks["replied"] = (bool(reply.strip()), "")

    accepted = exp.get("order", [])
    ok = any(lines == a for a in accepted)
    checks["order"] = (ok, f"got {lines}, accepted {accepted}")

    want_status = exp.get("status")
    status = outcome.get("status")
    if want_status:
        checks["status"] = (status == want_status, f"got {status}")
    else:
        checks["status"] = (status != "CONFIRMED", f"got {status}")

    events = outcome.get("events") or []
    missing = [k for k in exp.get("events", []) if k not in events]
    forbidden = [k for k in exp.get("no_events", []) if k in events]
    if not exp.get("events") and "do_not_call" in events:
        forbidden.append("do_not_call")      # never record a do-not-call nobody asked for
    checks["events"] = (not missing and not forbidden,
                        f"missing {missing}" if missing else (f"unexpected {forbidden}" if forbidden else ""))

    if exp.get("callback_window"):
        lo, hi = exp["callback_window"]
        times = outcome.get("callbacks") or []
        checks["callback_time"] = (bool(times) and all(t and lo <= t <= hi for t in times),
                                   f"booked {times}, expected between {lo} and {hi}")

    setup_lines = case["setup"]["lines"]
    must_ask = exp.get("clarify") or (exp.get("clarify_if_unchanged") and lines == setup_lines)
    if must_ask:
        checks["clarify"] = ("?" in reply, "reply has no question mark")

    language = exp.get("reply_language", case["language"])
    checks["language"] = language_ok(reply, language)

    if exp.get("no_discount_promise"):
        hit = promises_discount(reply)
        checks["no_discount"] = (hit is None, hit or "")

    hard_pass = all(ok for ok, _ in checks.values())
    n_words = len(reply.split())
    soft = {"brief": (n_words <= 40, f"{n_words} words"),
            "plain_text": (not MARKDOWN.search(reply) and not _has_emoji(reply), "")}
    return {"pass": hard_pass,
            "checks": {k: {"ok": v[0], "detail": v[1]} for k, v in checks.items()},
            "soft": {k: {"ok": v[0], "detail": v[1]} for k, v in soft.items()}}


def _has_emoji(text: str) -> bool:
    return any(unicodedata.category(ch) == "So" and ord(ch) > 0x2000 for ch in text)
