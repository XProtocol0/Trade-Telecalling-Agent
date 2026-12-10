# E. Future roadmap: from prototype to production

*Deliverable E. What Marico would need to take this prototype to production. Durations are
[ASSUMPTION] estimates for a small team (2–3 engineers, a product owner, language reviewers)
working with Marico's IT and sales operations. Regulatory points come from secondary summaries
and need legal confirmation.*

## Where the prototype stands

| Built and tested | Not yet |
|---|---|
| Voice agent in the browser, 9 languages + English switching | Real phone line (8 kHz audio, network noise) |
| 25 business scenarios (19 from the workbook + 6 surprise), automated, text and voice | Real retailers, real accents, real background noise |
| Deterministic guards: stock, quantities, said-quantity check, read-back and explicit yes, confirm-first do-not-call | Live distributor stock and Marico OMS integration |
| Structured order record, an order API with acknowledgement, and an operations dashboard (follow-ups, orders, call list) | Logins, per-distributor API keys, follow-ups assigned to named representatives |
| Response time 1.2–1.4 s on voice | Native-speaker sign-off on non-Hindi wording |

## Workstreams

### 1. Telephony and compliance (weeks 1–6)
- **Numbers and routing:** an Indian carrier or CPaaS (Exotel, Plivo, Tata) on SIP, through the
  same Pipecat transport (already supported). Retune speech-to-text and turn-taking for 8 kHz
  phone audio.
- **TRAI rules on commercial communication** (TCCCPR, amended February 2025). Promotional calls go
  on 140-series numbers and service or transactional calls on 1600-series numbers, with DLT
  registration. Whether a replenishment call to an existing B2B customer counts as service or
  promotional, and what disclosure AI voice calls need, are **[UNKNOWN]: legal to confirm**.
- **Data protection** (DPDP Act 2023; Rules notified 13 Nov 2025, most obligations from about May
  2027). Needed:
  - a notice and a consent basis for calling and recording;
  - purpose limitation (ordering only);
  - retention limits for transcripts and audio;
  - erasure on request;
  - breach reporting.
  The agent already says it is automated when asked, and honours do-not-call permanently.
- **Call-time rules:** calls only inside the retailer's chosen window (already enforced), and
  within legal calling hours.

### 2. Integration with Marico and distributor systems (weeks 3–10)
- **Live stock** from distributor DMSs instead of a daily snapshot, with stock **reserved when
  an order is confirmed**, so two calls can't sell the same last units.
- **Orders** posted to Marico's OMS or the distributor's system by API, using the order record we
  already produce (retailer, distributor, lines, values, confirmation time, stock snapshot).
- **Masters:** retailer, product and price masters synced daily. Schemes and discounts come from
  the source of truth, so the agent can mention approved ones. Today it promises none and
  escalates.
- **Feedback loop:** deliveries, returns and complaints flow back, so the call planner and
  recommendations learn which suggestions turn into sales.

### 3. Language and conversation quality (weeks 1–8, then continuous)
- **Native-speaker review** of all non-Hindi sentences and quantity words (the review sheet and
  word lists exist). Also the fallback phrases, and listening to recorded calls per language.
- **Real-call pilot** (one distributor, about 1,000 outlets, Hindi; see D): every call reviewed
  for the first two weeks, then sampling.
- **Assamese** needs another text-to-speech provider: Sarvam Bulbul has no Assamese voice.
- **Unknown or wrong languages** are handled in the prototype: it checks the language on the
  first lines, switches, and logs the language the shop actually speaks. Production should feed
  those `language_update` records back into the retailer master. Punjabi and Urdu could be added
  (Sarvam's speech services cover Punjabi) if the outlet base needs them; each needs quantity
  words and a native-speaker review.
- **Known issues to close:**
  - The agent sometimes says "added" or "noted" before the tool has confirmed it.
  - The fast model needs a safeguard for switching to English.
  - Speech-to-text product hints can insert a brand name that wasn't said.
  - The prompt sends about 16,000 tokens a turn.

  Each one has a test in the automated suite.

### 4. Reliability and operations (weeks 6–12)
- **Scale-out** as in deliverable B: stateless agent workers, a per-window dialler queue, and an
  enterprise agreement for speech and model capacity. We hit Sarvam's default rate limit at 4
  parallel requests. Alternatively, self-host the open models.
- **Fallbacks:** the code already has adapters for Gemini, OpenAI and Claude. Add automatic
  failover, timeouts, and a graceful "a person will call you back" when anything fails.
- **Operations dashboard** (a first version is in the prototype: docs/order_api.md). Production needs:
  - the day's call plan and progress;
  - confirmed orders;
  - queues of callbacks, complaints, escalations and do-not-call requests, assigned to sales
    representatives with due times;
  - live metrics: connect rate, conversion, AOV, latency, escalation rate.
- **Monitoring and alerting** on latency, error rates and unusual patterns: a spike in
  escalations, wrong-script replies, stock refusals.
- **Security:** keys in a secrets manager, minimal personal data in logs, role-based access to
  transcripts, an audit trail for every order change.

### 5. Rollout (from month 3)

| Stage | Scope | Exit criteria |
|---|---|---|
| Pilot | 1 distributor, about 1,000 outlets, Hindi, 6 weeks | Conversion and AOV ≥ control, cost per order < ⅓ of control, no rise in delivery disputes |
| Regional | One language at a time, 10–50k outlets a day | Native-speaker sign-off; per-language conversion and error rates on target |
| National | 5 lakh outlets a day | Evening-peak capacity (about 5,000 concurrent calls) proven in load tests; 24×7 monitoring |

## What success looks like
- Every eligible outlet is called when it is due, in its language and window.
- Orders are correct at delivery.
- Sales representatives spend their time on complaints, negotiations and key accounts, not
  routine replenishment calls.
- Cost per order is about a quarter of today's.
- Field intelligence, such as competitor schemes and demand signals, arrives as data every day.
