# D. Business impact assessment

*Deliverable D. How the agent could improve retailer engagement, calling productivity, order
conversion, average order value, assortment penetration and cost per order. The prototype has
only been tested against simulated retailers, so conversion and uplift numbers below are
**assumptions to be measured in a pilot** (section 3), not results. Costs use measured usage
and published prices. [ASSUMPTION] and [UNKNOWN] mark what is not measured.*

## 1. Cost per call and per order

### AI agent

| Item | Per connected call (2.5 min) [ASSUMPTION on length] |
|---|---|
| Telephony, ₹0.80–1.00/min (Exotel's estimate; no official rate card) | ₹2.0–2.5 |
| Speech-to-text, Sarvam Saaras ₹0.49/min | ₹1.2 |
| Voice, Sarvam Bulbul ₹30 per 10,000 characters, 430–600 characters | ₹1.3–1.8 |
| Language model, measured 64,000 input (93% cached) and 344 output tokens | ₹0.07–0.40 |
| **Total** | **₹5–6** + GST |

### Human telecaller [ASSUMPTION: an Indian tele-sales seat]

| Item | Value |
|---|---|
| Salary | ₹17,000–25,000 a month (Payscale/Indeed, 2026) |
| Loaded cost (PF, seat, supervision, systems) | ×1.4 → ₹24,000–35,000 [ASSUMPTION] |
| Connected conversations a day | 60 [ASSUMPTION], 22 days a month |
| Cost per connected call | ₹18–27, + ₹2–2.5 telephony → **₹20–29** |

### Per order

| | AI agent | Human telecaller |
|---|---|---|
| Cost per connected call | ₹5–6 | ₹20–29 |
| If 50% of connected calls end in an order [ASSUMPTION, same for both] | **₹10–12 per order** | **₹40–58 per order** |
| As a share of a median order (₹6,118, typical order value in the data) | about 0.2% | about 0.7–0.9% |
| To call 5 lakh outlets a day | about 5,000 concurrent lines in the evening peak | about 8,300 telecallers |

**About 4–5× cheaper per connected call**, and the gap holds at any conversion rate. The
bigger difference is capacity: thousands of calls run at once inside each shop's own window, in
its own language, with no hiring or training lead time.

## 2. The six metrics

| Metric | What the agent does that moves it | What the prototype shows | Expected effect [ASSUMPTION; measure in the pilot] |
|---|---|---|---|
| **Retailer engagement** | Calls every eligible shop, in its chosen window and language, with a personal reason (what is due for that shop) instead of a generic pitch. Remembers callbacks and do-not-call requests. | 97 of 100 shops have a reason to be called on the snapshot day. Works in 9 languages plus mid-call switching to English. | More shops contacted per cycle, especially the long tail a field rep rarely visits |
| **Calling productivity** | Calls in parallel; humans handle only escalations (complaints, discounts, "talk to a person"). | Each call fully logged: order, outcomes, transcript. No after-call admin. | Telecallers redeployed to escalations and high-value accounts |
| **Order conversion** | Stock-aware: never sells what can't be delivered, offers an in-stock alternative instead of losing the line. Calls when the shop is due, not on a fixed roster. | No order line was ever out of stock or above stock in testing. The out-of-stock scenarios (CS03, S2) passed in all 9 languages, with the tool's alternative offered. | Fewer lost orders on out-of-stock items; calls timed to need |
| **Average order value** | Suggests the due products the retailer didn't mention, then one extra product. | Suggested due basket ≈ typical order (median ₹6,112 vs ₹6,118). One relevant extra product for 71% of shops, median ₹608 (11% of a typical order). | If 20–30% accept the extra product: +2–3% AOV from it alone, plus recovered due items |
| **Assortment penetration** | The extra product is chosen to fill a gap: a product line the shop doesn't carry, or a pack trade-up (Parachute 200 ml → 500 ml). Products never bought before are suggested at a trial quantity of 3. | Cross-sell is driven by the data's tag and the shop's own history, with a spoken reason. | More SKUs per outlet over successive cycles |
| **Cost per order** | Section 1. | Measured usage per call. | ₹10–12 vs ₹40–58 per order |

**Also captured:** market intelligence. Competitor promotions and demand signals that retailers
mention ("Dabur is giving buy 10 get 1 free") are logged as structured records (scenario CS19).
That gives sales a field signal that today stays in a telecaller's head.

## 3. Proving it: pilot design

A 6-week pilot with one distributor, about 1,000 outlets, in Hindi:

| Group | Calls by | Purpose |
|---|---|---|
| A (500 outlets) | AI agent | Treatment |
| B (500 outlets, matched on segment, order value and cycle) | Current process (telecaller or field rep) | Control |

**Measured weekly per group:**
- connect rate;
- order conversion per connected call;
- average order value;
- SKUs per order and per outlet over 6 weeks;
- share of orders with the extra product;
- cost per order;
- complaints and escalations;
- retailer satisfaction (a one-question follow-up);
- wrong order lines found at delivery. The target is zero; the read-back is the control.

**Go/no-go for the next stage:**
- conversion and AOV at least equal to control;
- cost per order under a third of control;
- no rise in delivery disputes;
- escalations handled within a day.

## 4. Risks to the impact

- **Retailers may not want to talk to a machine.** The agent says it is automated when asked,
  keeps calls short, and hands over to a person on request. Measure it: the pilot's connect
  rate and early hang-ups.
- **Speech-to-text errors.** In testing, "500 ml" was once heard as "1000 ml". The read-back with
  pack sizes is the safety net. Wrong lines at delivery are a pilot metric.
- **Language quality.** Non-Hindi wording was written by us. A native-speaker review is needed
  before each language goes live.
- **Regulation.** Commercial-call rules (TRAI, 140/1600-series numbers) and data protection (DPDP
  Rules, most obligations from May 2027). See E.
- **Usage pricing.** Sarvam's model price is introductory until the end of 2026. The higher listed
  price changes the AI cost per call by about ₹0.30, which doesn't change the conclusion.
