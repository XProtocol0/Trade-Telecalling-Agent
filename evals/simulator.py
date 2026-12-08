"""The retailer side of a test call.

LLMRetailer: a language model plays the shopkeeper from a short script ("order 10 Parachute
500 ml, then change it to 15 before confirming"), in the scenario's language.
ScriptedRetailer: fixed lines, for offline tests of the harness.

The simulated retailer sees only what the agent says, never the tools or the order, as on a
real call. [ASSUMPTION] A model playing a shopkeeper is more cooperative and speaks more
cleanly than a real one; real calls in Phase 4 are the real test.
"""

from __future__ import annotations

from agent.llm.base import ModelSpec
from agent.llm.registry import MODELS, open_session

END = "<END>"
PICKUP = "[Your phone rings and you pick up. Say what you would say when answering.]"

PERSONA = """You are role-playing a shopkeeper in India answering a phone call, to test an AI \
ordering assistant. Play the shopkeeper only.

Who you are: {who}, at {shop}, {city}. You buy Marico products (Parachute, Saffola, Livon, \
Set Wet, Nihar) from your distributor.
The caller: an automated ordering assistant calling for your distributor.

How you talk:
- Speak {language}, the way a busy shopkeeper talks on the phone: short, informal, one or two \
sentences. Mix in English words as people do (product names, numbers, "order", "piece", "box").
- Write {language} in its own script; product names and English words in Latin letters.
- Write only the words you say. No quotes, brackets, stage directions, explanations or notes.
- Say numbers the way you would say them, for example "10" or "das".

What you want from this call (follow it in order, one step per reply, and do not mention steps \
that have not come up yet):
{goal}

Other rules:
- {identity}
- Never order or accept anything that is not in your goal. If the assistant lists or suggests
  other products, say no.
- Do not keep repeating a request the assistant has already answered. Once it has said no or
  explained, accept that and move on to the next part of your goal.
- If the assistant asks something your goal does not cover, answer briefly and naturally \
(usually "no, that's all").
- Only agree to an order read-back if it matches what you asked for; otherwise correct it.
- When the assistant says goodbye or the call is clearly over, reply with exactly {end}.
"""


class LLMRetailer:
    def __init__(self, spec: ModelSpec | str, *, who: str, shop: str, city: str, language: str,
                 goal: str, identity: str | None = None, session_factory=open_session):
        self.spec = MODELS[spec] if isinstance(spec, str) else spec
        identity = identity or f"If asked whether this is {shop} or whether you are the owner, say yes."
        system = PERSONA.format(who=who, shop=shop, city=city, language=language, goal=goal.strip(),
                                identity=identity, end=END)
        self.chat = session_factory(self.spec, system, [])
        self.cost_usage = []

    def _say(self) -> str | None:
        for _ in range(3):        # an empty reply is a model hiccup, not the end of the call
            r = self.chat.generate()
            self.cost_usage.append(r.usage)
            text = (r.text or "").strip()
            if text:
                return None if END in text else text
        return None

    def first(self) -> str | None:
        self.chat.add_user(PICKUP)
        return self._say()

    def reply(self, agent_text: str) -> str | None:
        """The retailer's next line, or None when they consider the call over."""
        self.chat.add_user(agent_text or "...")
        return self._say()


class ScriptedRetailer:
    """Says its lines in order, whatever the agent says. None once they run out."""

    def __init__(self, lines: list[str]):
        self.lines = list(lines)
        self.cost_usage = []

    def first(self) -> str | None:
        return self.lines.pop(0) if self.lines else None

    def reply(self, agent_text: str) -> str | None:
        return self.lines.pop(0) if self.lines else None
