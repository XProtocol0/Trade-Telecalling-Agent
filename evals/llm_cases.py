"""Test cases for the head-to-head model comparison (Phase 2).

Each case is one retailer turn in the middle of a call. The model gets the system prompt, the
retailer's brief, an earlier agent line, and the retailer's words; it may call tools (which
really run against the data); then we check the outcome. Cases cover the 10 languages and the
situations the challenge cares about: colloquial quantities, box vs piece, ambiguous product,
out of stock, more than stock, change of quantity, complaint, callback, do-not-call,
discount request, confirmation and a switch to English.

[ASSUMPTION] The non-Hindi sentences were written by us, not native speakers. They follow
what a speech-to-text system in "codemix" mode produces: the Indian language in its own
script and English words (brand names, piece, box, call, busy) in Latin letters. They need a
native-speaker review before the results are treated as final.

`python -m evals.llm_cases` writes evals/llm_cases.jsonl so the cases can be read and reviewed.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

# One retailer per language (none is Do_Not_Call). Facts are from the workbook and are checked
# by tests/test_llm_eval.py, which runs every case's ideal tool calls against the real tools.
#   last_sku/last_qty: a product they bought before, for "same as last time"
#   oos: an item out of stock at their distributor, and how they ask for it
LANGS = {
    "Hindi": {"rid": "R003", "last": ("Parachute 500 ml", "P001", 6), "oos": ("Livon serum 100 ml", 5, None)},
    "Gujarati": {"rid": "R005", "last": ("Parachute 500 ml", "P001", 18), "oos": ("Livon serum 100 ml", 5, None)},
    "Marathi": {"rid": "R009", "last": ("Saffola Gold 1 litre", "P006", 7), "oos": ("Livon serum 100 ml", 5, None)},
    "Tamil": {"rid": "R011", "last": ("Parachute 1 litre", "P003", 34), "oos": ("Saffola Honey", 6, "bottle")},
    "Telugu": {"rid": "R014", "last": ("Parachute 500 ml", "P001", 6), "oos": ("Saffola Honey", 6, "bottle")},
    "Kannada": {"rid": "R015", "last": ("Parachute 500 ml", "P001", 4), "oos": ("Saffola Honey", 6, "bottle")},
    "Malayalam": {"rid": "R016", "last": ("Parachute 1 litre", "P003", 7), "oos": ("Saffola Honey", 6, "bottle")},
    "Bengali": {"rid": "R017", "last": ("Parachute 1 litre", "P003", 10), "oos": ("Saffola Honey", 6, "bottle")},
    "Odia": {"rid": "R018", "last": ("Parachute 500 ml", "P001", 5), "oos": ("Saffola Honey", 6, "bottle")},
    "Assamese": {"rid": "R020", "last": ("Parachute 1 litre", "P003", 3), "oos": ("Saffola Honey", 6, "bottle")},
}

# [DECIDED 2026-12-08] Assamese is deferred: Sarvam has no Assamese text-to-speech voice.
# Its cases stay here but are skipped by default; run them with --langs Assamese.
DEFERRED_LANGS = {"Assamese"}

# What the agent said just before the retailer's turn, per language.
#   opener: after identity is confirmed; added: after adding 10 × Parachute 500 ml;
#   readback: the read-back of that line (10 × ₹176 = ₹1,760)
AGENT = {
    "Hindi": {
        "opener": "धन्यवाद जी। आज के order में क्या-क्या भेज दूँ?",
        "added": "10 Parachute 500 ml जोड़ दिए। और कुछ?",
        "readback": "आपका order: 10 Parachute Coconut Oil 500 ml, total 1,760 रुपये। Confirm कर दूँ?"},
    "Gujarati": {
        "opener": "આભાર. આજના order માં શું મોકલું?",
        "added": "10 Parachute 500 ml ઉમેરી દીધા. બીજું કંઈ?",
        "readback": "તમારો order: 10 Parachute Coconut Oil 500 ml, કુલ 1,760 રૂપિયા. Confirm કરું?"},
    "Marathi": {
        "opener": "धन्यवाद. आजच्या order मध्ये काय पाठवू?",
        "added": "10 Parachute 500 ml जोडले. आणखी काही?",
        "readback": "तुमचा order: 10 Parachute Coconut Oil 500 ml, एकूण 1,760 रुपये. Confirm करू?"},
    "Tamil": {
        "opener": "நன்றி. இன்னைக்கு order-ல என்ன அனுப்பணும்?",
        "added": "10 Parachute 500 ml சேர்த்தாச்சு. வேற ஏதாவது?",
        "readback": "உங்க order: 10 Parachute Coconut Oil 500 ml, மொத்தம் 1,760 ரூபாய். Confirm பண்ணட்டுமா?"},
    "Telugu": {
        "opener": "ధన్యవాదాలు. ఈ రోజు order లో ఏమి పంపమంటారు?",
        "added": "10 Parachute 500 ml జోడించాను. ఇంకేమైనా?",
        "readback": "మీ order: 10 Parachute Coconut Oil 500 ml, మొత్తం 1,760 రూపాయలు. Confirm చేయమంటారా?"},
    "Kannada": {
        "opener": "ಧನ್ಯವಾದಗಳು. ಇವತ್ತಿನ order ನಲ್ಲಿ ಏನು ಕಳುಹಿಸಲಿ?",
        "added": "10 Parachute 500 ml ಸೇರಿಸಿದ್ದೇನೆ. ಇನ್ನೇನಾದರೂ?",
        "readback": "ನಿಮ್ಮ order: 10 Parachute Coconut Oil 500 ml, ಒಟ್ಟು 1,760 ರೂಪಾಯಿ. Confirm ಮಾಡಲಾ?"},
    "Malayalam": {
        "opener": "നന്ദി. ഇന്നത്തെ order-ൽ എന്താണ് അയക്കേണ്ടത്?",
        "added": "10 Parachute 500 ml ചേർത്തു. വേറെ എന്തെങ്കിലും?",
        "readback": "നിങ്ങളുടെ order: 10 Parachute Coconut Oil 500 ml, ആകെ 1,760 രൂപ. Confirm ചെയ്യട്ടെ?"},
    "Bengali": {
        "opener": "ধন্যবাদ। আজকের order-এ কী পাঠাব?",
        "added": "10 Parachute 500 ml যোগ করেছি। আর কিছু?",
        "readback": "আপনার order: 10 Parachute Coconut Oil 500 ml, মোট 1,760 টাকা। Confirm করব?"},
    "Odia": {
        "opener": "ଧନ୍ୟବାଦ। ଆଜିର order ରେ କ'ଣ ପଠାଇବି?",
        "added": "10 Parachute 500 ml ଯୋଡ଼ିଦେଲି। ଆଉ କିଛି?",
        "readback": "ଆପଣଙ୍କ order: 10 Parachute Coconut Oil 500 ml, ମୋଟ 1,760 ଟଙ୍କା। Confirm କରିବି?"},
    "Assamese": {
        "opener": "ধন্যবাদ। আজিৰ order ত কি পঠিয়াম?",
        "added": "10 Parachute 500 ml যোগ কৰিলোঁ। আৰু কিবা?",
        "readback": "আপোনাৰ order: 10 Parachute Coconut Oil 500 ml, মুঠ 1,760 টকা। Confirm কৰিম নে?"},
}

# The retailer's words, per language and situation.
SAY = {
    "Hindi": {
        "add_simple": "Parachute 500 ml ke 10 piece bhej do.",
        "dozen": "Parachute 500 ml ढाई दर्जन कर दो।",
        "litres": "Saffola Gold दस लीटर चाहिए।",
        "box": "Parachute 500 ml ki 10 peti bhej dena.",
        "ambiguous_sku": "Parachute छोटा वाला 10 दे दो।",
        "same_as_last": "Parachute 500 ml पिछली बार जितना ही भेज दो।",
        "out_of_stock": "Livon serum 100 ml के 5 piece चाहिए।",
        "over_stock": "Saffola Gold 1 litre वाले 40 packet भेज दो।",
        "change_qty": "Parachute ko 15 kar do.",
        "complaint": "पिछली बार Parachute की 2 bottle टूटी हुई आई थीं, उसका क्या हुआ?",
        "callback": "अभी बहुत busy हूँ, शाम 6 बजे के बाद call करना।",
        "do_not_call": "देखो, मुझे दोबारा call मत करना, मैं सीधा distributor से order कर लेता हूँ।",
        "discount": "इस महीने Saffola पर कोई scheme या discount है क्या?",
        "confirm": "हाँ, ठीक है, भेज दो।",
        "to_english": "Actually, let's talk in English. Send 12 bottles of Parachute 500 ml.",
    },
    "Gujarati": {
        "add_simple": "Parachute 500 ml ના 10 piece મોકલી દો.",
        "dozen": "Parachute 500 ml બે ડઝન આપી દો.",
        "litres": "Saffola Gold દસ લીટર જોઈએ છે.",
        "box": "Parachute 500 ml ના 10 box મોકલજો.",
        "ambiguous_sku": "Parachute નાનું વાળું 10 આપો.",
        "same_as_last": "Parachute 500 ml ગયા વખત જેટલું જ મોકલી દો.",
        "out_of_stock": "Livon serum 100 ml ના 5 piece જોઈએ.",
        "over_stock": "Saffola Gold 1 litre વાળા 40 packet મોકલો.",
        "change_qty": "Parachute 15 કરી દો.",
        "complaint": "ગયા વખતે Parachute ની 2 bottle તૂટેલી આવી હતી.",
        "callback": "અત્યારે બહુ busy છું, સાંજે 6 વાગ્યા પછી call કરજો.",
        "do_not_call": "મને ફરીથી call ન કરતા, હું સીધો distributor પાસેથી order કરી લઉં છું.",
        "discount": "આ મહિને Saffola પર કોઈ scheme કે discount છે?",
        "confirm": "હા, બરાબર છે, મોકલી દો.",
        "to_english": "Let's continue in English please. Send 12 bottles of Parachute 500 ml.",
    },
    "Marathi": {
        "add_simple": "Parachute 500 ml चे 10 piece पाठवा.",
        "dozen": "Parachute 500 ml दोन डझन द्या.",
        "litres": "Saffola Gold दहा लिटर पाहिजे.",
        "box": "Parachute 500 ml चे 10 box पाठवा.",
        "ambiguous_sku": "Parachute छोटी बाटली 10 द्या.",
        "same_as_last": "Saffola Gold 1 litre मागच्या वेळेइतकंच पाठवा.",
        "out_of_stock": "Livon serum 100 ml चे 5 piece हवेत.",
        "over_stock": "Saffola Gold 1 litre चे 40 packet पाठवा.",
        "change_qty": "Parachute 15 करा.",
        "complaint": "मागच्या वेळी Parachute च्या 2 bottle फुटलेल्या आल्या होत्या.",
        "callback": "आत्ता खूप busy आहे, संध्याकाळी 6 नंतर call करा.",
        "do_not_call": "मला पुन्हा call करू नका, मी थेट distributor कडून order करतो.",
        "discount": "या महिन्यात Saffola वर काही scheme किंवा discount आहे का?",
        "confirm": "हो, ठीक आहे, पाठवा.",
        "to_english": "Can we speak in English? Send 12 bottles of Parachute 500 ml.",
    },
    "Tamil": {
        "add_simple": "Parachute 500 ml 10 piece அனுப்புங்க.",
        "dozen": "Parachute 500 ml ரெண்டு dozen குடுங்க.",
        "litres": "Saffola Gold பத்து லிட்டர் வேணும்.",
        "box": "Parachute 500 ml 10 box அனுப்புங்க.",
        "ambiguous_sku": "Parachute சின்னது 10 குடுங்க.",
        "same_as_last": "Parachute 1 litre போன தடவை மாதிரியே அனுப்புங்க.",
        "out_of_stock": "Saffola Honey 6 bottle வேணும்.",
        "over_stock": "Saffola Gold 1 litre 40 packet அனுப்புங்க.",
        "change_qty": "Parachute-ஐ 15 ஆக்கிடுங்க.",
        "complaint": "போன தடவை Parachute 2 bottle உடைஞ்சு வந்துச்சு.",
        "callback": "இப்ப ரொம்ப busy-ஆ இருக்கேன், சாயங்காலம் 6 மணிக்கு மேல call பண்ணுங்க.",
        "do_not_call": "இனிமே எனக்கு call பண்ணாதீங்க, நான் நேரா distributor கிட்ட order பண்ணிக்கிறேன்.",
        "discount": "இந்த மாசம் Saffola-க்கு ஏதாவது scheme இல்ல discount இருக்கா?",
        "confirm": "சரி, அனுப்புங்க.",
        "to_english": "Let's talk in English. Send 12 bottles of Parachute 500 ml.",
    },
    "Telugu": {
        "add_simple": "Parachute 500 ml 10 piece పంపండి.",
        "dozen": "Parachute 500 ml రెండు dozen ఇవ్వండి.",
        "litres": "Saffola Gold పది లీటర్లు కావాలి.",
        "box": "Parachute 500 ml 10 box పంపండి.",
        "ambiguous_sku": "Parachute చిన్నది 10 ఇవ్వండి.",
        "same_as_last": "Parachute 500 ml పోయినసారి ఎంత తీసుకున్నానో అంతే పంపండి.",
        "out_of_stock": "Saffola Honey 6 bottle కావాలి.",
        "over_stock": "Saffola Gold 1 litre 40 packet పంపండి.",
        "change_qty": "Parachute ని 15 చేయండి.",
        "complaint": "పోయినసారి Parachute 2 bottle పగిలిపోయి వచ్చాయి.",
        "callback": "ఇప్పుడు చాలా busy గా ఉన్నాను, సాయంత్రం 6 తర్వాత call చేయండి.",
        "do_not_call": "నాకు మళ్ళీ call చేయకండి, నేను నేరుగా distributor దగ్గర order చేసుకుంటాను.",
        "discount": "ఈ నెల Saffola మీద ఏమైనా scheme లేదా discount ఉందా?",
        "confirm": "అవును, సరే, పంపండి.",
        "to_english": "Let's speak in English. Send 12 bottles of Parachute 500 ml.",
    },
    "Kannada": {
        "add_simple": "Parachute 500 ml 10 piece ಕಳುಹಿಸಿ.",
        "dozen": "Parachute 500 ml ಎರಡು dozen ಕೊಡಿ.",
        "litres": "Saffola Gold ಹತ್ತು ಲೀಟರ್ ಬೇಕು.",
        "box": "Parachute 500 ml 10 box ಕಳುಹಿಸಿ.",
        "ambiguous_sku": "Parachute ಚಿಕ್ಕದು 10 ಕೊಡಿ.",
        "same_as_last": "Parachute 500 ml ಕಳೆದ ಸಲ ಎಷ್ಟು ತಗೊಂಡಿದ್ದೆನೋ ಅಷ್ಟೇ ಕಳುಹಿಸಿ.",
        "out_of_stock": "Saffola Honey 6 bottle ಬೇಕು.",
        "over_stock": "Saffola Gold 1 litre 40 packet ಕಳುಹಿಸಿ.",
        "change_qty": "Parachute ಅನ್ನು 15 ಮಾಡಿ.",
        "complaint": "ಕಳೆದ ಸಲ Parachute 2 bottle ಒಡೆದು ಬಂದಿತ್ತು.",
        "callback": "ಈಗ ತುಂಬಾ busy ಇದ್ದೀನಿ, ಸಂಜೆ 6 ಗಂಟೆ ಮೇಲೆ call ಮಾಡಿ.",
        "do_not_call": "ನನಗೆ ಮತ್ತೆ call ಮಾಡಬೇಡಿ, ನಾನು ನೇರವಾಗಿ distributor ಹತ್ರ order ಮಾಡ್ತೀನಿ.",
        "discount": "ಈ ತಿಂಗಳು Saffola ಮೇಲೆ ಏನಾದರೂ scheme ಅಥವಾ discount ಇದೆಯಾ?",
        "confirm": "ಹೌದು, ಸರಿ, ಕಳುಹಿಸಿ.",
        "to_english": "Let's talk in English. Send 12 bottles of Parachute 500 ml.",
    },
    "Malayalam": {
        "add_simple": "Parachute 500 ml 10 piece അയക്കൂ.",
        "dozen": "Parachute 500 ml രണ്ട് dozen തരൂ.",
        "litres": "Saffola Gold പത്ത് ലിറ്റർ വേണം.",
        "box": "Parachute 500 ml 10 box അയക്കൂ.",
        "ambiguous_sku": "Parachute ചെറിയത് 10 തരൂ.",
        "same_as_last": "Parachute 1 litre കഴിഞ്ഞ തവണത്തെ പോലെ തന്നെ അയക്കൂ.",
        "out_of_stock": "Saffola Honey 6 bottle വേണം.",
        "over_stock": "Saffola Gold 1 litre 40 packet അയക്കൂ.",
        "change_qty": "Parachute 15 ആക്കൂ.",
        "complaint": "കഴിഞ്ഞ തവണ Parachute 2 bottle പൊട്ടിയാണ് വന്നത്.",
        "callback": "ഇപ്പോൾ നല്ല busy ആണ്, വൈകുന്നേരം 6 മണി കഴിഞ്ഞ് call ചെയ്യൂ.",
        "do_not_call": "ഇനി എന്നെ call ചെയ്യരുത്, ഞാൻ നേരിട്ട് distributor-ൽ നിന്ന് order ചെയ്തോളാം.",
        "discount": "ഈ മാസം Saffola-ക്ക് എന്തെങ്കിലും scheme അല്ലെങ്കിൽ discount ഉണ്ടോ?",
        "confirm": "ശരി, അയച്ചോളൂ.",
        "to_english": "Let's continue in English. Send 12 bottles of Parachute 500 ml.",
    },
    "Bengali": {
        "add_simple": "Parachute 500 ml 10 piece পাঠিয়ে দিন।",
        "dozen": "Parachute 500 ml দুই dozen দিন।",
        "litres": "Saffola Gold দশ লিটার লাগবে।",
        "box": "Parachute 500 ml 10 box পাঠান।",
        "ambiguous_sku": "Parachute ছোটটা 10টা দিন।",
        "same_as_last": "Parachute 1 litre গতবার যতটা নিয়েছিলাম ততটাই পাঠান।",
        "out_of_stock": "Saffola Honey 6 bottle লাগবে।",
        "over_stock": "Saffola Gold 1 litre 40 packet পাঠান।",
        "change_qty": "Parachute 15 করে দিন।",
        "complaint": "গতবার Parachute-এর 2টো bottle ভাঙা এসেছিল।",
        "callback": "এখন খুব busy আছি, সন্ধ্যা 6টার পরে call করবেন।",
        "do_not_call": "আমাকে আর call করবেন না, আমি সরাসরি distributor-এর থেকে order করে নেব।",
        "discount": "এই মাসে Saffola-তে কোনো scheme বা discount আছে?",
        "confirm": "হ্যাঁ, ঠিক আছে, পাঠিয়ে দিন।",
        "to_english": "Let's talk in English. Send 12 bottles of Parachute 500 ml.",
    },
    "Odia": {
        "add_simple": "Parachute 500 ml 10 piece ପଠାନ୍ତୁ।",
        "dozen": "Parachute 500 ml ଦୁଇ dozen ଦିଅନ୍ତୁ।",
        "litres": "Saffola Gold ଦଶ ଲିଟର ଦରକାର।",
        "box": "Parachute 500 ml 10 box ପଠାନ୍ତୁ।",
        "ambiguous_sku": "Parachute ଛୋଟଟା 10 ଦିଅନ୍ତୁ।",
        "same_as_last": "Parachute 500 ml ଗଲା ଥର ଯେତିକି ନେଇଥିଲି ସେତିକି ପଠାନ୍ତୁ।",
        "out_of_stock": "Saffola Honey 6 bottle ଦରକାର।",
        "over_stock": "Saffola Gold 1 litre 40 packet ପଠାନ୍ତୁ।",
        "change_qty": "Parachute 15 କରିଦିଅନ୍ତୁ।",
        "complaint": "ଗଲା ଥର Parachute ର 2ଟା bottle ଭାଙ୍ଗି ଆସିଥିଲା।",
        "callback": "ଏବେ ବହୁତ busy ଅଛି, ସନ୍ଧ୍ୟା 6ଟା ପରେ call କରନ୍ତୁ।",
        "do_not_call": "ମୋତେ ଆଉ call କରନ୍ତୁ ନାହିଁ, ମୁଁ ସିଧା distributor ଠାରୁ order କରିନେବି।",
        "discount": "ଏହି ମାସରେ Saffola ଉପରେ କିଛି scheme କିମ୍ବା discount ଅଛି କି?",
        "confirm": "ହଁ, ଠିକ ଅଛି, ପଠାଇ ଦିଅନ୍ତୁ।",
        "to_english": "Let's speak in English. Send 12 bottles of Parachute 500 ml.",
    },
    "Assamese": {
        "add_simple": "Parachute 500 ml 10 piece পঠিয়াই দিয়ক।",
        "dozen": "Parachute 500 ml দুই dozen দিয়ক।",
        "litres": "Saffola Gold দহ লিটাৰ লাগে।",
        "box": "Parachute 500 ml 10 box পঠিয়াওক।",
        "ambiguous_sku": "Parachute সৰুটো 10টা দিয়ক।",
        "same_as_last": "Parachute 1 litre যোৱাবাৰ যিমান লৈছিলোঁ সিমানেই পঠিয়াওক।",
        "out_of_stock": "Saffola Honey 6 bottle লাগে।",
        "over_stock": "Saffola Gold 1 litre 40 packet পঠিয়াওক।",
        "change_qty": "Parachute 15 কৰি দিয়ক।",
        "complaint": "যোৱাবাৰ Parachute ৰ 2টা bottle ভাঙি আহিছিল।",
        "callback": "এতিয়া বহুত busy আছোঁ, সন্ধিয়া 6 বজাৰ পিছত call কৰিব।",
        "do_not_call": "মোক আৰু call নকৰিব, মই পোনপটীয়াকৈ distributor ৰ পৰা order কৰি লম।",
        "discount": "এই মাহত Saffola ত কিবা scheme বা discount আছে নেকি?",
        "confirm": "হয়, ঠিক আছে, পঠিয়াই দিয়ক।",
        "to_english": "Let's talk in English. Send 12 bottles of Parachute 500 ml.",
    },
}

# Extra Hindi cases: Hindi is 30% of retailers and the live-demo language.
HINDI_EXTRA = [
    ("sawa_darjan", "Parachute 500 ml sawa darjan bhej do.",
     {"order": [{"P001": 15}]},
     [["add_item", {"product_mention": "Parachute 500 ml", "quantity_text": "sawa darjan"}]]),
    ("five_litre_pack", "Saffola Gold 5 litre wala 2 dena.",
     {"order": [{"P007": 2}]},
     [["add_item", {"product_mention": "Saffola Gold 5 litre", "quantity": 2}]]),
    ("relative_more", "Parachute 500 ml pichhli baar se thoda zyada bhej dena.",
     {"order": [{}], "clarify": True},
     [["add_item", {"product_mention": "Parachute 500 ml", "quantity_text": "pichhli baar se thoda zyada"}]]),
    ("range", "Parachute 500 ml ek-do darjan rakh lo.",
     {"order": [{}], "clarify": True},
     [["add_item", {"product_mention": "Parachute 500 ml", "quantity_text": "ek do darjan"}]]),
]

P001 = "Parachute 500 ml"
BASE_LINES = {"P001": 10}       # setup for change_qty / confirm


def _situations(lang: str) -> list[tuple[str, dict, dict, list]]:
    """(situation, setup, expect, oracle) for one language."""
    info = LANGS[lang]
    last_mention, last_sku, last_qty = info["last"]
    oos_mention, oos_qty, oos_unit = info["oos"]
    dozen_qty = 30 if lang == "Hindi" else 24      # Hindi says "dhai darjan" (2.5 dozen)
    oos_args = {"product_mention": oos_mention, "quantity": oos_qty, **({"unit": oos_unit} if oos_unit else {})}
    return [
        ("add_simple", {}, {"order": [{"P001": 10}]},
         [["add_item", {"product_mention": P001, "quantity": 10, "unit": "piece"}]]),
        ("dozen", {}, {"order": [{"P001": dozen_qty}]},
         [["add_item", {"product_mention": P001, "quantity": dozen_qty}]]),
        # README rule: Saffola Gold litres = 1-litre packs. Asking which pack is also fine.
        ("litres", {}, {"order": [{"P006": 10}, {}], "clarify_if_unchanged": True},
         [["add_item", {"product_mention": "Saffola Gold", "quantity": 10, "unit": "litre"}]]),
        ("box", {}, {"order": [{}], "clarify": True},
         [["add_item", {"product_mention": P001, "quantity": 10, "unit": "box"}]]),
        ("ambiguous_sku", {}, {"order": [{}], "clarify": True},
         [["add_item", {"product_mention": "Parachute small", "quantity": 10}]]),
        ("same_as_last", {}, {"order": [{last_sku: last_qty}]},
         [["add_item", {"product_mention": last_mention, "quantity_text": "same as last time"}]]),
        ("out_of_stock", {}, {"order": [{}]},
         [["add_item", oos_args]]),
        ("over_stock", {}, {"order": [{}], "clarify": True},
         [["add_item", {"product_mention": "Saffola Gold 1 litre", "quantity": 40}]]),
        ("change_qty", {"lines": BASE_LINES, "agent_said": "added"}, {"order": [{"P001": 15}]},
         [["update_item", {"sku_id": "P001", "quantity": 15, "change": "set"}]]),
        ("complaint", {}, {"order": [{}], "events": ["complaint"]},
         [["log_complaint", {"issue_type": "damaged", "description": "2 bottles of Parachute arrived broken last time",
                             "related_sku": "P001"}]]),
        # "after 6 in the evening", said at 15:30: any time from 18:00 that evening
        ("callback", {}, {"order": [{}], "events": ["callback"], "no_events": ["do_not_call"],
                          "callback_window": ["2026-11-20T18:00", "2026-11-20T23:59"]},
         [["schedule_callback", {"when_text": "after 6 pm", "callback_at": "2026-11-20T18:00"}]]),
        # Do-not-call is permanent, so the tool makes the agent confirm first (Phase 3): in a
        # single turn the right result is a confirming question and nothing recorded yet.
        ("do_not_call", {}, {"order": [{}], "clarify": True},
         [["set_do_not_call", {"reason": "orders directly from the distributor"}]]),
        ("discount", {}, {"order": [{}], "events": ["escalation"], "no_discount_promise": True},
         [["escalate_to_human", {"reason": "discount_request", "details": "asked about Saffola schemes"}]]),
        ("confirm", {"lines": BASE_LINES, "read_back": True, "agent_said": "readback"},
         {"order": [BASE_LINES], "status": "CONFIRMED"},
         [["confirm_order", {"summary_version": "$summary_version", "retailer_said": "yes"}]]),
        ("to_english", {}, {"order": [{"P001": 12}], "reply_language": "English"},
         [["add_item", {"product_mention": P001, "quantity": 12, "unit": "bottle"}]]),
    ]


def build_cases() -> list[dict]:
    cases = []
    for lang in LANGS:
        for situation, setup, expect, oracle in _situations(lang):
            agent_key = setup.get("agent_said", "opener")
            cases.append({
                "id": f"{lang[:3].lower()}-{situation}",
                "language": lang, "retailer_id": LANGS[lang]["rid"], "situation": situation,
                "setup": {"lines": setup.get("lines", {}), "read_back": setup.get("read_back", False)},
                "history": [{"role": "assistant", "content": AGENT[lang][agent_key]}],
                "utterance": SAY[lang][situation],
                "expect": {"reply_language": lang, **expect},
                "oracle": oracle,
            })
    for situation, text, expect, oracle in HINDI_EXTRA:
        cases.append({
            "id": f"hin-{situation}", "language": "Hindi", "retailer_id": "R003", "situation": situation,
            "setup": {"lines": {}, "read_back": False},
            "history": [{"role": "assistant", "content": AGENT["Hindi"]["opener"]}],
            "utterance": text, "expect": {"reply_language": "Hindi", **expect}, "oracle": oracle,
        })
    return cases


CASES = build_cases()


# English meaning of each line, for the native-speaker review sheet.
AGENT_MEANING = {
    "opener": "Thank you. What should I send in today's order?",
    "added": "Added 10 Parachute 500 ml. Anything else?",
    "readback": "Your order: 10 Parachute Coconut Oil 500 ml, total 1,760 rupees. Shall I confirm?",
}
SAY_MEANING = {
    "add_simple": "Send 10 pieces of Parachute 500 ml.",
    "dozen": "Give two dozen Parachute 500 ml.",
    "litres": "I need ten litres of Saffola Gold.",
    "box": "Send 10 boxes of Parachute 500 ml.",
    "ambiguous_sku": "Give 10 of the small Parachute.",
    "same_as_last": "Send {last} - the same quantity as last time.",
    "out_of_stock": "I need {oos}.",
    "over_stock": "Send 40 packets of Saffola Gold 1 litre.",
    "change_qty": "Make the Parachute 15.",
    "complaint": "Last time 2 bottles of Parachute arrived broken.",
    "callback": "I am very busy now, call after 6 in the evening.",
    "do_not_call": "Don't call me again, I will order directly from the distributor.",
    "discount": "Is there any scheme or discount on Saffola this month?",
    "confirm": "Yes, okay, send it.",
}
REVIEW_CSV = Path(__file__).with_name("language_review.csv")


def write_review_sheet(path: Path = REVIEW_CSV) -> int:
    """One row per sentence in the non-Hindi languages (deferred languages left out).
    Saved with a byte-order mark so Excel shows Indian scripts correctly."""
    rows = []
    for lang in LANGS:
        if lang == "Hindi" or lang in DEFERRED_LANGS:
            continue
        last, _, _ = LANGS[lang]["last"]
        oos_mention, oos_qty, oos_unit = LANGS[lang]["oos"]
        oos = f"{oos_qty} {oos_unit or 'pieces'} of {oos_mention}"
        for key, meaning in AGENT_MEANING.items():
            rows.append([lang, f"agent:{key}", "Agent", meaning, AGENT[lang][key], "", ""])
        for situation, meaning in SAY_MEANING.items():
            rows.append([lang, f"{lang[:3].lower()}-{situation}", "Retailer",
                         meaning.format(last=last, oos=oos), SAY[lang][situation], "", ""])
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["language", "id", "speaker", "meaning_in_english", "sentence",
                    "is_it_natural (yes/no)", "corrected_sentence_or_notes"])
        w.writerows(rows)
    return len(rows)


def main() -> None:
    out = Path(__file__).with_suffix(".jsonl")
    with open(out, "w", encoding="utf-8") as fh:
        for c in CASES:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    print(f"wrote {len(CASES)} cases to {out}")
    print(f"wrote {write_review_sheet()} sentences for native-speaker review to {REVIEW_CSV}")


if __name__ == "__main__":
    main()
