# B. Product and technology architecture

*Deliverable B of the Marico AI telecalling challenge. Figures were measured on the prototype on
8–9 December 2026 unless marked otherwise. [ASSUMPTION] marks a figure we assumed; [UNKNOWN] marks
one we could not verify.*

## 1. What the prototype is

An AI agent that calls a kirana retailer for their Marico distributor. It identifies the shop,
talks in the retailer's language (including Hindi–English mixing), takes the replenishment order,
suggests what is due plus one relevant extra product, checks distributor stock, understands
colloquial quantities ("ढाई दर्जन", "10 peti", "pichhli baar jitna"), reads the order back, gets
an explicit yes, and writes a structured order record. Complaints, callbacks, discount requests,
"don't call me again" and wrong numbers are handled and logged.

The voice call runs in a browser over WebRTC, since the PDF asks for simulated or consent-based
calling. Moving to a real phone line is a change of transport, not of agent (section 4, E).

## 2. Architecture

```
  Call planner (who to call, when)          Data: Excel workbook → SQLite
  do-not-call, calling windows, priority     retailers, products, purchase history,
            │                                distributor stock, preferences
            ▼                                          ▲
  Voice channel: browser WebRTC today; Exotel / Plivo SIP later
            │ audio
            ▼
  Voice pipeline (Pipecat)
    Silero voice detection → Saaras v4 speech-to-text (code-mix, language check, brand hints)
    → AGENT → Bulbul v3 text-to-speech; filler if slow; interruptions; silent-pickup greeting
            │ retailer's words                         ▲ reply
            ▼                                          │
  AGENT = language model (Sarvam 105B) + deterministic tools
    The model decides what to say and which tool to call. The tools decide what is true and
    what is allowed: stock, prices, quantities, order changes, confirmation, logging.
            │
            ▼
  Outcomes: confirmed order (JSON record for the order system), callbacks, complaints,
  escalations, do-not-call, market insights, call summary → SQLite + files; full call logs
            │
            ▼
  Order API (OMS picks up and acknowledges orders) and operations dashboard (follow-ups a
  person closes, live calls, the call list, which also skips shops already called or ordered)
```

### The key design choice: the model talks, the tools decide

The language model never calculates a quantity, invents a price or confirms an order on its own
say-so. Every fact and every change goes through a tool written in ordinary code:

| Concern | Who decides | Example |
|---|---|---|
| Which product the retailer means | Product lookup: aliases, sizes, fuzzy match | "Parachute chhoti bottle" → asks 200 ml or Advansed 200 ml |
| How many | Quantity reader, in 9 languages' scripts | "ढाई दर्जन" → 30; "10 peti" → asks pieces (no box size in the data) |
| Whether the number was actually said | Said-quantity check | refuses a quantity no one said ("same as last time" turned into 6) |
| Stock | Distributor stock check | 40 asked, 13 in stock → offers 13 |
| Price and order value | Billing price from the data | never a model-generated number |
| Confirmation | Order state machine | DRAFT → read-back → explicit yes → CONFIRMED; any change needs a new read-back |
| Do-not-call | Tool asks first, then records; the call can't end unconfirmed | "callback मत करना" ≠ "never call me" |

This is what made the testing results possible: in about 350 whole simulated calls (Phase 3)
the agent never put a wrong product or quantity on an order. The only wrong line in testing
came from a speech-to-text mishearing ("500 ml" heard as "1000 ml"), which only the read-back can
catch.

### Components

| Layer | Choice | Why | Measured |
|---|---|---|---|
| Voice transport | Pipecat 1.18 with WebRTC; Exotel/Plivo/Twilio supported by the same runner | Open source, Sarvam plugins, no vendor lock-in | — |
| Voice detection, turn-taking | Silero voice detection; the turn ends after 0.6 s of silence | Simple, language-independent | No cut-offs in tests; tune on real calls |
| Speech-to-text | Sarvam Saaras v4, code-mix mode, 28 brand/product hints. Each call starts on auto-detect; once the retailer's language is heard, Saaras is told it | Indian languages and code-mixing. The language hint prevents wrong-script output, but told the wrong language Saaras translates into it, hiding a wrong record, so the language is checked first | 0–17% character error on test calls (Hindi, Tamil, Bengali, Marathi); numbers right every time |
| Language model | Sarvam 105B "conversations" (no reasoning step); Sarvam 105B as fallback | Indian-language model; the fast variant answers in about 0.5 s | Phase 3: 92–96% of whole-call scenarios pass; 0.5 s median per turn |
| Text-to-speech | Sarvam Bulbul v3, retailer's language | Covers all 9 languages tested | First audio in about 0.26 s |
| Conversation logic | Our tool loop + instructions (prompt v3) | Same code in text and voice | — |
| Recommendations | Rule-based, explainable (deliverable C) | Every suggestion has a reason that can be said | Suggested basket ≈ typical order value |
| Data | Excel → SQLite (CSV/Excel in, SQLite store); production: distributor DMS and Marico OMS via APIs | Lightweight, as the PDF suggests | — |

**Response time.** From the retailer stopping to the agent's reply being ready: **1.2–1.4 s**,
measured on voice calls. The pieces are the 0.6 s silence wait, speech-to-text (about 0.3 s) and
the model plus tools (about 0.5 s). The voice adds about 0.26 s to first audio. With the slower,
reasoning variant of Sarvam 105B the model step alone is 2.3 s median and up to 20 s, so the fast
variant is the default.

**Languages.** Hindi, Marathi, Gujarati, Tamil, Telugu, Kannada, Malayalam, Bengali, Odia and
English, with mid-call switching. Tested in text in all of them, and by voice in Hindi, Tamil,
Bengali and Marathi. Assamese is deferred because Bulbul has no Assamese voice.

**When the language is unknown or the record is wrong.** The call opens in the language the shop
used before, else the workbook's, else the main language of its state (right for 95 of 100 shops),
else Hindi. If the retailer speaks another language, the agent switches to it within one line:
conversation, voice, quantity words and speech-to-text. Saaras auto-detect named the language
correctly on 127 of 139 short test lines, and its confident answers are almost always right. The
switch is logged so the next call opens correctly and the master data can be fixed. Languages
we don't take orders in (Punjabi, Urdu, Assamese by voice) get a polite handover to a person.
Details: [docs/voice.md](../voice.md).

**Data integration.** The workbook is loaded into SQLite with a data-quality report. It handles
traps found in the data: the PDF's sample retailer is do-not-call, 20 shop names are duplicated,
and there's no box size. Confirmed orders are written as JSON records with retailer, distributor,
lines (SKU, quantity, unit price, line value, source), total, confirmation status and time, and
stock snapshot date. That is the record an order-management system would receive. Callbacks,
complaints, escalations, do-not-call requests and market insights go to their own tables and
files, so sales teams can act on them.

## 3. Roadmap to 5 lakh outlets called in a day

### The arithmetic

| Quantity | Value | Basis |
|---|---|---|
| Outlets called per day | 5,00,000 | Target |
| Average connected call | 2.5 min [ASSUMPTION] | Our simulated voice calls took about 1.5 min with a brisk simulated retailer; real shopkeepers talk more |
| Share wanting the evening window (17:00–19:00) | 40% | Retailer_Preferences in the workbook (39 of 97 dialable shops) |
| Calls in that 2-hour window | 2,00,000 | 40% × 5 lakh |
| **Concurrent calls at the evening peak** | **about 4,200**, or about 5,000 with unanswered attempts | 2,00,000 × 2.5 min ÷ 120 min, +15% for ringing and retries [ASSUMPTION] |
| Concurrent calls if spread evenly over 10 hours | about 2,100 | 5 lakh × 2.5 ÷ 600 |
| Model calls per second at peak | about 290 | 4.3 agent turns per call, 2 model calls per turn (measured), 5,000 calls in progress |

The evening peak is the design point. Nudging shops towards other windows (they chose a
window; they could be offered alternatives) halves the hardware needed.

### What has to change from the prototype

| Area | Prototype | At 5 lakh a day |
|---|---|---|
| Calls | Browser WebRTC | SIP trunks from an Indian carrier (Exotel, Plivo, Tata) on approved 140/1600-series numbers (E), about 5,000 concurrent channels |
| Agent workers | One process | Stateless workers behind a queue (Kubernetes); one call = one worker task; autoscale on the evening window |
| Dialler | Call planner gives a ranked list | Queue per calling window with a rate limiter, retries for no-answer, callbacks at their booked time |
| Speech and model APIs | Sarvam standard tier: we hit rate limits (HTTP 429) at 4 parallel requests | An enterprise agreement with dedicated capacity, or self-hosting (below) |
| Data | Excel snapshot in SQLite | Postgres; live stock from the distributor DMS, with stock reserved at confirmation; orders posted to Marico's OMS by API |
| Monitoring | Test runs, call logs | Live dashboards: connect rate, conversion, average order value, latency, escalations; sampled call review; alerting |
| Quality | 25 scenarios × 9 languages, automated | The same test suite on every change (regression), plus weekly human review of sampled real calls per language |

**Self-hosting as the cost lever at scale.** Sarvam 105B is open-weight (Apache 2.0), and open
Indian-language speech models exist, including AI4Bharat's IndicConformer for speech-to-text.
At about 290 model calls a second, dedicated GPUs with prefix caching can cost less than
per-token pricing. This should be decided on a pilot's real volumes, not now [UNKNOWN: GPU count
and cost].

**The prompt is the other lever.** Each agent turn sends about 16,000 input tokens: instructions,
tool definitions and the call so far. 93% of that is served from Sarvam's cache today. A smaller
tool set per call stage and summarised history would cut both cost and latency.

### Cost per call at scale

| Item | Per 2.5-minute connected call | Source |
|---|---|---|
| Telephony | ₹2.0–2.5 | ₹0.80–1.00/min outbound, Exotel's own estimate (third-party range ₹0.50–1.50/min); no official rate card [ASSUMPTION] |
| Speech-to-text | ₹1.2 | Sarvam ₹0.49 per audio minute (pricing page, 8 Dec 2026), streamed for the whole call |
| Text-to-speech | ₹1.3–1.8 | Bulbul v3 ₹30 per 10,000 characters; 427 characters per call measured, 600 assumed for real calls |
| Language model | ₹0.07–0.40 | 64,000 input tokens (93% cached) and 344 output tokens per call, measured. ₹0.07 at the introductory price through 2026 (₹10/₹0.25/₹25 per million), ₹0.40 at the token-factory price (₹15/₹5/₹60) |
| **Total** | **about ₹5–6**, plus GST | |

At 5 lakh calls a day that is roughly **₹25–30 lakh a day** before volume discounts. Deliverable
D compares it with human telecalling, which costs about 4–5× more per connected call.

### Phasing

1. **Pilot** (one distributor, about 1,000 outlets, Hindi): real phone line, real stock feed,
   human review of every call for the first two weeks.
2. **Regional** (one language at a time, 10–50k outlets a day): native-speaker review of each
   language before launch, latency and conversion tracked per language.
3. **National** (5 lakh a day): enterprise speech and model capacity or self-hosting, the
   evening-window design point, and 24×7 monitoring.

Deliverable E covers what each step needs.
