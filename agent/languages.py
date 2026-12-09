"""Which language to speak when we don't know, or our record is wrong.

Three questions, all answered in plain code:

1. What language do we open the call in?  `call_language()`: what the retailer used on an
   earlier call (learned), else the workbook's preferred language, else a guess from the shop's
   state, else Hindi. The source is kept, so the agent knows how sure it is.
2. What language did the retailer just speak?  `script_language()` reads it from the script of
   the words (Tamil letters are Tamil). Devanagari is Hindi or Marathi and Bengali letters are
   Bengali or Assamese, so common words decide; when they don't, the answer is "not sure".
   On voice calls Saaras also reports the language it heard (`from_stt_code`).
3. Can we serve it?  `SUPPORTED` are the languages the agent takes orders in. A retailer speaking
   anything else is asked whether Hindi or English works, else offered a callback from a person.
   For `COURTESY` languages (Punjabi) the agent says that in their language.

[ASSUMPTION] The word lists are ours, to be reviewed with native speakers.
"""

from __future__ import annotations

import re

# The languages the agent can hold a call in (text). Voice also needs a text-to-speech voice:
# Bulbul has none for Assamese (Phase 2), so Assamese is text-only for now.
SUPPORTED = ["Hindi", "Marathi", "Gujarati", "Tamil", "Telugu", "Kannada", "Malayalam", "Bengali",
             "Odia", "Assamese", "English"]
VOICE_SUPPORTED = [lang for lang in SUPPORTED if lang != "Assamese"]
# Languages the model and Sarvam's voice can speak, but we don't take orders in: no quantity word
# list or native-speaker review yet. The agent may only explain, in that language, that someone
# will call back. (Punjabi: in Pipecat's Sarvam speech-to-text and voice language maps.)
COURTESY = ["Punjabi"]
DEFAULT = "Hindi"   # [ASSUMPTION] the most widely understood language when we know nothing

# Sarvam's language codes (speech-to-text reports one per utterance; text-to-speech needs one).
CODES = {"Hindi": "hi-IN", "Marathi": "mr-IN", "Gujarati": "gu-IN", "Tamil": "ta-IN",
         "Telugu": "te-IN", "Kannada": "kn-IN", "Malayalam": "ml-IN", "Bengali": "bn-IN",
         "Odia": "od-IN", "Assamese": "as-IN", "English": "en-IN", "Punjabi": "pa-IN"}
_FROM_CODE = {code.split("-")[0]: lang for lang, code in CODES.items()} | {"or": "Odia"}

# The main language of each state, for a first guess. In the workbook this matches the recorded
# language for 95 of 100 shops; the 5 exceptions are Hindi-speaking shops in Mumbai.
STATE_LANGUAGE = {
    "Maharashtra": "Marathi", "Goa": "Marathi", "Gujarat": "Gujarati", "Tamil Nadu": "Tamil",
    "Puducherry": "Tamil", "Andhra Pradesh": "Telugu", "Telangana": "Telugu", "Karnataka": "Kannada",
    "Kerala": "Malayalam", "West Bengal": "Bengali", "Tripura": "Bengali", "Odisha": "Odia",
    "Assam": "Assamese",
    **{s: "Hindi" for s in ["Delhi", "Uttar Pradesh", "Bihar", "Madhya Pradesh", "Rajasthan",
                            "Haryana", "Jharkhand", "Chhattisgarh", "Uttarakhand", "Himachal Pradesh",
                            "Chandigarh"]},
}

# Unicode blocks of each script.
_SCRIPTS = [
    ("Devanagari", 0x0900, 0x097F), ("Bengali", 0x0980, 0x09FF), ("Gurmukhi", 0x0A00, 0x0A7F),
    ("Gujarati", 0x0A80, 0x0AFF), ("Odia", 0x0B00, 0x0B7F), ("Tamil", 0x0B80, 0x0BFF),
    ("Telugu", 0x0C00, 0x0C7F), ("Kannada", 0x0C80, 0x0CFF), ("Malayalam", 0x0D00, 0x0D7F),
    ("Arabic", 0x0600, 0x06FF),
]
# One language per script, except the two shared ones decided below. Gurmukhi (Punjabi) and
# Arabic letters (Urdu) are languages we don't serve.
_SCRIPT_LANGUAGE = {"Gujarati": "Gujarati", "Odia": "Odia", "Tamil": "Tamil", "Telugu": "Telugu",
                    "Kannada": "Kannada", "Malayalam": "Malayalam", "Gurmukhi": "Punjabi",
                    "Arabic": "Urdu"}

# Everyday words that tell Marathi from Hindi in Devanagari.
_MARATHI_WORDS = {"आहे", "आहेत", "नाही", "नाहीत", "पाहिजे", "पाहिजेत", "हवे", "हवं", "हवेत", "द्या",
                  "करा", "पाठवा", "मला", "आम्हाला", "तुम्ही", "आम्ही", "बोलतोय", "बोलते", "बोलतो", "नको",
                  "आणि", "पण", "होय", "काय", "किती", "झालं", "झाले", "माझं", "माझे", "आमचं", "आमचे",
                  "दुकानात", "सांगा", "करतो", "देतो", "घ्या", "बरं", "आहात", "बोला", "नमस्कार"}
_HINDI_WORDS = {"है", "हैं", "नहीं", "चाहिए", "दो", "दीजिए", "करो", "कर", "भेज", "भेजो", "भेजिए", "मुझे",
                "हमें", "आप", "हम", "और", "लेकिन", "हाँ", "हां", "क्या", "कितना", "कितने", "हुआ", "मेरा",
                "हमारा", "दुकान", "बोल", "रहा", "रही", "बताइए", "जी", "था", "थे", "वाला", "वाले", "भी",
                "बोलिए", "बोलो", "बताओ", "हूँ", "हूं", "मैं", "कहिए", "रहे", "चलेगा", "अच्छा"}
# Assamese has two letters Bengali doesn't use: ৰ (ra) and ৱ (wa).
_ASSAMESE_LETTERS = re.compile("[ৰৱ]")
_BENGALI_RA = "র"
_WORD = re.compile("[\u0900-\u0963\u0966-\u0DFF]+")   # words, without the danda (।)


def script_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ch in text:
        cp = ord(ch)
        for name, lo, hi in _SCRIPTS:
            if lo <= cp <= hi:
                counts[name] = counts.get(name, 0) + 1
                break
        else:
            if ch.isascii() and ch.isalpha():
                counts["Latin"] = counts.get("Latin", 0) + 1
    return counts


def script_language(text: str) -> tuple[str | None, bool]:
    """(language, sure) from the script of a line. (None, False) for Latin letters only: romanised
    Hindi, Tamil and English look alike, and English is checked separately (turn_language).
    Devanagari without a telling word is ("Hindi", False); Bengali letters without one are
    ("Bengali", False)."""
    counts = {k: v for k, v in script_counts(text).items() if k != "Latin"}
    if not counts:
        return None, False
    script = max(counts, key=counts.get)
    if script in _SCRIPT_LANGUAGE:
        return _SCRIPT_LANGUAGE[script], True
    words = set(_WORD.findall(text))
    if script == "Devanagari":
        mr, hi = len(words & _MARATHI_WORDS), len(words & _HINDI_WORDS)
        if mr > hi:
            return "Marathi", True
        return "Hindi", hi > mr
    # Bengali script
    if _ASSAMESE_LETTERS.search(text):
        return "Assamese", True
    return "Bengali", _BENGALI_RA in text


_LANGUAGE_SCRIPT = {"Hindi": "Devanagari", "Marathi": "Devanagari", "Bengali": "Bengali", "Assamese": "Bengali",
                    "Punjabi": "Gurmukhi", "Urdu": "Arabic",
                    **{lang: lang for lang in ("Gujarati", "Odia", "Tamil", "Telugu", "Kannada", "Malayalam")}}


def words_in_script(text: str, language: str) -> int:
    """How many words of the line are written in that language's script."""
    script = _LANGUAGE_SCRIPT.get(language)
    blocks = [(lo, hi) for name, lo, hi in _SCRIPTS if name == script]
    return sum(any(lo <= ord(ch) <= hi for lo, hi in blocks for ch in word) for word in text.split())


# Saaras's own confidence in the language it reports. At 0.95 or more, 123 of its 127 right
# answers and 2 of its 12 wrong ones (one of them "English", which we don't take from Saaras) in
# the Phase 7 test (evals/results/langid-20261209-140402).
STT_SURE = 0.95


def same_script(a: str | None, b: str | None) -> bool:
    """Hindi and Marathi share Devanagari; Bengali and Assamese share Bengali letters."""
    family = {"Marathi": "Hindi", "Assamese": "Bengali"}
    return a is not None and b is not None and family.get(a, a) == family.get(b, b)


def from_stt_code(code: str | None) -> str | None:
    """'ta-IN' (or a Pipecat Language value such as 'ta-IN' / 'ta') -> 'Tamil'. None if unknown."""
    if not code:
        return None
    code = str(getattr(code, "value", code))
    if code == "unknown":
        return None
    return _FROM_CODE.get(code.split("-")[0].lower())


def normalise(name: str | None) -> str | None:
    """'tamil', 'Tamil', 'ta-IN' -> 'Tamil'; anything else unchanged in title case; None/blank or
    'unknown' -> None."""
    if not name or not str(name).strip() or str(name).strip().lower() in {"unknown", "none", "na", "n/a", "-"}:
        return None
    name = str(name).strip()
    for lang in [*SUPPORTED, "Punjabi", "Urdu"]:
        if name.lower() == lang.lower():
            return lang
    return from_stt_code(name) or name.title()


def call_language(recorded: str | None, state: str | None, learned: str | None = None) -> tuple[str, str]:
    """(language to open the call in, where it came from).

    source: "learned" (the retailer spoke it on an earlier call), "record" (the workbook),
    "state_guess" (no usable record; the state's main language) or "default" (nothing known)."""
    learned, recorded = normalise(learned), normalise(recorded)
    if learned in SUPPORTED:
        return learned, "learned"
    if recorded in SUPPORTED:
        return recorded, "record"
    if state and STATE_LANGUAGE.get(state.strip()) in SUPPORTED:
        return STATE_LANGUAGE[state.strip()], "state_guess"
    return DEFAULT, "default"


def is_sure(source: str) -> bool:
    return source in {"learned", "record", "override"}
