# Deliverables

The written deliverables for the Marico AI-powered General Trade telecalling challenge. The
working prototype (deliverable A) is the code in this repository; see the main [README](../../README.md).

| | Deliverable | What it covers |
|---|---|---|
| A | Working prototype | Voice agent in the browser (`python -m agent.voice.server`), text chat, automated tests ([call tests](../call_tests.md), [voice](../voice.md)) |
| B | [Architecture and scale](B_architecture_and_scale.md) | Technology stack, how the agent is built, measured response times, and the roadmap to 5 lakh outlets a day with cost per call |
| C | [Business logic](C_business_logic.md) | When to call, what to recommend, how much, when to cross-sell, when to escalate |
| D | [Business impact](D_business_impact.md) | Engagement, productivity, conversion, order value, assortment, cost per order; pilot design |
| E | [Production roadmap](E_production_roadmap.md) | Telephony and compliance, integrations, language quality, reliability, rollout |
| | [Live demo script](demo_script.md) | How to run the six surprise scenarios live, and fallbacks |

Supporting detail: [rules and guardrails](../rules_and_guardrails.md) (every rule and the code
that enforces it), [model check](../model_comparison.md) (Phase 2), [whole-call tests](../call_tests.md)
(Phase 3), [voice](../voice.md) (Phase 4), [data quality report](../data_quality_report.md).
