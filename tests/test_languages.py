"""Calls where we don't know the retailer's language, or our record is wrong (agent.languages)."""

import pytest

from agent.conversation import Conversation
from agent.languages import (VOICE_SUPPORTED, call_language, from_stt_code, normalise, same_script,
                             script_language)
from agent.llm.scripted import ScriptedSession, scripted_spec
from agent.tools import CallSession
from tests.conftest import NOW


@pytest.mark.parametrize("text, language, sure", [
    ("வணக்கம், சொல்லுங்க", "Tamil", True),
    ("Parachute 500 ml 10 పంపండి", "Telugu", True),
    ("હા, બોલો", "Gujarati", True),
    ("ಹೌದು, ಹೇಳಿ", "Kannada", True),
    ("അതെ, പറയൂ", "Malayalam", True),
    ("ହଁ, କୁହନ୍ତୁ", "Odia", True),
    ("हाँ जी, बोलिए, क्या चाहिए?", "Hindi", True),
    ("हो, बोला, काय पाहिजे?", "Marathi", True),
    ("नमस्ते", "Hindi", False),                   # Devanagari, no telling word
    ("Ganesh Kirana Store. बोलिए।", "Hindi", True),  # voice test L2
    ("হ্যাঁ, আমার দোকান, বলুন", "Bengali", True),
    ("হয়, মোৰ দোকান, কওক", "Assamese", True),     # ৰ is Assamese only
    ("ਹਾਂ ਜੀ, ਦੱਸੋ", "Punjabi", True),
    ("hello?", None, False),
    ("Parachute bhej do", None, False),            # romanised: no script to go on
])
def test_script_language(text, language, sure):
    assert script_language(text) == (language, sure)


def test_helpers():
    assert from_stt_code("ta-IN") == "Tamil" and from_stt_code("or") == "Odia"
    assert from_stt_code("unknown") is None and from_stt_code(None) is None
    assert normalise(" tamil ") == "Tamil" and normalise("") is None and normalise("Unknown") is None
    assert same_script("Hindi", "Marathi") and same_script("Assamese", "Bengali")
    assert not same_script("Hindi", "Tamil")


def test_call_language_order_of_preference():
    assert call_language("Tamil", "Tamil Nadu", learned="Hindi") == ("Hindi", "learned")
    assert call_language("Tamil", "Tamil Nadu") == ("Tamil", "record")
    assert call_language(None, "Tamil Nadu") == ("Tamil", "state_guess")
    assert call_language("", "Maharashtra") == ("Marathi", "state_guess")
    assert call_language("Klingon", "Unknown State") == ("Hindi", "default")
    assert call_language(None, None) == ("Hindi", "default")


def test_state_guess_matches_the_workbook_for_95_of_100_shops(store):
    guesses = [call_language(None, r.state)[0] == store.preference(rid).preferred_language
               for rid, r in store.retailers.items()]
    assert sum(guesses) == 95


def test_unknown_language_opens_with_the_state_guess_and_tells_the_model(call):
    s = call("R010", verified=False, language="unknown")        # Chennai
    assert (s.language, s.language_source) == ("Tamil", "state_guess")
    assert "do not know this retailer's language" in s.brief_text()
    assert call("R010", verified=False).language_note() is None   # known: no note


def _conv(session, steps=None):
    holder = {}

    def factory(spec, system, tools):
        holder["chat"] = ScriptedSession(spec, system, tools)
        return holder["chat"]
    conv = Conversation(session, scripted_spec(steps or [{"text": "ok"}] * 6), session_factory=factory)
    return conv, holder["chat"]


def test_retailer_speaking_another_language_switches_the_call(call, outcomes, store):
    # Mumbai shop, record unknown: the guess is Marathi, but the shopkeeper speaks Hindi.
    s = call("R007", verified=False, language="unknown")
    assert s.language == "Marathi"
    conv, chat = _conv(s)
    conv.respond("हाँ जी, बोलिए, क्या चाहिए?")
    assert (s.language, s.language_source, conv.speaking) == ("Hindi", "heard", "Hindi")
    assert "Reply in Hindi from now on" in chat.messages[-2]["content"]
    assert s.order.language == "Hindi"


def test_a_wrong_record_is_corrected_and_remembered(call, outcomes, store):
    s = call("R003", verified=False)                       # recorded Hindi
    conv, chat = _conv(s)
    conv.respond("வணக்கம், சொல்லுங்க")                      # answers in Tamil
    assert s.language == "Tamil"
    [ev] = outcomes.events("language_update", "R003")
    assert (ev["language"], ev["recorded"], ev["how"]) == ("Tamil", "Hindi", "heard")
    nxt = CallSession(store, "R003", outcomes, clock=lambda: NOW)
    assert (nxt.language, nxt.language_source) == ("Tamil", "learned")


def test_same_script_without_a_telling_word_does_not_switch(call):
    s = call("R008", verified=False)                       # Marathi, Pune
    conv, chat = _conv(s)
    conv.respond("नमस्ते")                                   # could be either
    assert s.language == "Marathi" and s.language_confirmed
    assert chat.messages[-2]["content"] == "नमस्ते"         # no note to the model


def test_speech_to_text_language_is_used_when_the_letters_agree(call):
    s = call("R003", verified=False, language="unknown")    # Delhi -> Hindi guess
    conv, _ = _conv(s)
    conv.respond("हो, बोला.", detected_language="Marathi")  # Saaras said Marathi
    assert s.language == "Marathi"


def test_english_is_still_a_temporary_switch(call):
    s = call("R003", verified=False)
    conv, _ = _conv(s)
    conv.respond("Can we talk in English please?", detected_language="English")
    assert conv.speaking == "English" and s.language == "Hindi"
    conv.respond("हाँ, ठीक है, भेज दो")
    assert conv.speaking == "Hindi"


def test_punjabi_is_spoken_for_the_handover_but_never_becomes_the_call_language(call):
    s = call("R003", verified=False)
    conv, chat = _conv(s, [{"text": "ਕੀ ਤੁਸੀਂ Hindi ਵਿੱਚ ਗੱਲ ਕਰ ਸਕਦੇ ਹੋ?"}])
    conv.respond("ਹਾਂ ਜੀ, ਦੱਸੋ")
    assert s.language == "Hindi" and conv.speaking == "Punjabi"
    note = chat.messages[-2]["content"]
    assert "cannot take orders in Punjabi" in note and "language_not_supported" in note
    assert not s.outcomes.events("language_update")


def test_a_language_we_cannot_speak_at_all_gets_hindi_and_english(call):
    s = call("R003", verified=False)
    conv, chat = _conv(s)
    conv.respond("جی، بتائیے")                               # Urdu, Arabic letters
    assert s.language == "Hindi" and conv.speaking == "Hindi"
    assert "cannot speak yet" in chat.messages[-2]["content"]


def test_a_reply_in_the_wrong_script_is_asked_for_again(call):
    s = call("R003", verified=False)
    conv, chat = _conv(s, [{"text": "வணக்கம், சொல்லுங்க"}, {"text": "नमस्ते जी, बोलिए।"}])
    turn = conv.respond("हाँ जी, बोलिए")
    assert turn.reply == "नमस्ते जी, बोलिए।"
    assert "not in Hindi" in chat.messages[-2]["content"]


def test_set_language_tool(call, outcomes):
    s = call("R003", verified=False)
    r = s.execute("set_language", {"language": "punjabi"})
    assert r["code"] == "LANGUAGE_NOT_SUPPORTED" and s.language == "Hindi"
    assert s.execute("set_language", {"language": "English"})["code"] == "LANGUAGE_SET"
    assert s.language == "Hindi"                            # English is the conversation's switch
    r = s.execute("set_language", {"language": "bengali"})
    assert r["code"] == "LANGUAGE_SET" and s.language == "Bengali" and s.language_source == "asked"
    assert outcomes.events("language_update", "R003")[0]["how"] == "asked"


def test_set_language_changes_what_the_agent_speaks(call):
    s = call("R003", verified=False)
    conv, _ = _conv(s, [{"tool_calls": [["set_language", {"language": "Tamil"}]]},
                        {"text": "சரி, தமிழில் பேசலாம்."}])
    conv.respond("तमिल में बात कीजिए")
    assert conv.speaking == "Tamil" and s.language == "Tamil"


def test_voice_cannot_speak_assamese_so_it_opens_in_hindi_and_asks(call):
    s = call("R020", verified=False)                        # Guwahati, Assamese
    s.restrict_languages(VOICE_SUPPORTED)
    assert (s.language, s.language_source, s.unavailable_language) == ("Hindi", "fallback", "Assamese")
    assert "speaks Assamese, which this call cannot use yet" in s.brief_text()
    conv, chat = _conv(s)
    conv.respond("হয়, মোৰ দোকান, কওক")
    assert s.language == "Hindi" and "cannot speak yet" in chat.messages[-2]["content"]


def test_another_script_switches_even_without_a_telling_word(call):
    s = call("R003", verified=False)                        # Hindi
    conv, _ = _conv(s)
    conv.respond("হ্যাঁ, বলুন")                               # Bengali letters, no র
    assert s.language == "Bengali"


def test_a_bit_more_than_last_time_is_not_the_same_as_last_time(call):
    # Phase 7 regression (CS11): the model passed "थोड़ा ज़्यादा" on as "पिछली बार जितना".
    s = call("R003")
    s.heard = [("retailer", "Parachute Coconut Oil 500 ml पिछले बार से थोड़ा ज़्यादा मंगवाइए।")]
    r = s.execute("add_item", {"product_mention": "Parachute Coconut Oil 500 ml", "quantity_text": "पिछली बार जितना"})
    assert not r["ok"] and "more or less than last time" in r["message"] and not s.order.lines
    s.heard = [("retailer", "Parachute 500 ml पिछली बार जितना भेज दो।")]
    assert s.execute("add_item", {"product_mention": "Parachute Coconut Oil 500 ml",
                                  "quantity_text": "पिछली बार जितना"})["ok"]
