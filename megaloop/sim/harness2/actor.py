"""Persona actor policy (DESIGN §2/§9.6): decisions from system-visible
output + behavior parameters only. Never rescues misses, never uses
ground truth to decide (except the human's own knowledge of whether a
proposal about their life is right — ratification correctness is the
persona's privilege; the *system* is what is being tested).

Styles: diligent (daily triage, reads evidence), typical (triage most
days, blind-ish accept), ignorer (never ratifies — mandatory in sweeps:
value must not be gated on admin), hostile (accepts everything incl.
suspicious), rubberstamp (c6: yes to every inbox card AND every voice
proposal, daily, never reads — the pure RT-20 ratification treadmill
actor, distinct from hostile only in voice/triage completeness), tired
(c6: fatigue decay — triage probability and evidence-reading fall over
the run, decisions degrade to a yes-biased coin flip).
Admin cost model (rubric seconds): tap 3, read-evidence 20, correct 45,
triage card 8, brief skim 45.

ER actor-model change (labelled, not scorer gaming): attribution
cards are decided from the evidence the card itself shows, the way
a person who knows their own name would. Before ER, `decide`
returned a blanket accept/reject coin for every card and the
runner's fallback mapped any non-choice decision to choices[0] --
then "attribution_mine" -- so a typical actor claimed another
person's pile on 100% of triage days regardless of the coin (c30
shared seed7: explicit accept day6/7, leak 12/15). Now: a pile
naming someone who is not the actor -> attribution_not_mine; a
pile naming the actor -> attribution_mine; a cue-less pile keeps
the accept coin (recognise-it-or-not proxy). Hostile/rubberstamp
still claim everything by definition, and an exhausted `tired`
actor who no longer reads evidence degrades to the coin -- those
remain the leak detectors. The named person is read only from
card-visible fields (payload/title/summary), never ground truth;
`own_names` is the human's knowledge of their own name.

ES actor-model fix (labelled, not scorer gaming): `map_decision`
translates the actor's semantic accept/reject/defer into the
choice id the card actually offers, per card vocabulary. ER's
runner fallback mapped any non-choice decision to a
reject-equivalent else choices[-1], so on structure cards
(ratify/choose:<kind>/.../dont_infer_kind, no literal "accept")
actor accept AND reject both landed on dont_infer_kind and
ratification collapsed 22/13 -> 2/2 (smoke c31). Pre-ER
choices[0] was equally blind (it claimed attribution piles).
Now: accept -> the card's affirmative choice, reject -> its
negative choice, defer -> its later choice; attribution ids
pass through exactly as ER decided them and a generic accept
can never map to attribution_mine (shared claim door stays
shut); an unknown decision/card shape raises UnmappedDecision
so the runner defers explicitly instead of silently
claiming/ratifying/killing. Scorer/gates untouched.

FW actor-model addition (labelled): claim_owner / claim_mistaken /
claim_rubberstamp / claim_undo complete the FJ type-the-name /
FO consequence-ack step-up (decision_value types the name from
the card's own claim_friction prompt). Pre-FW styles stay bare
tappers. A completed mistaken/rubberstamp claim releasing the
other person's pile is a leak and the scorer counts it as one;
consent-by-typing does not narrow the leak definition.

GF actor note (labelled, behaviour frozen): after an undo the
product rests the pile -- re-claim is cooldown-blocked, then
needs an undo-aware acknowledgement. Step-up actors keep doing
exactly what FW defined (type the name / generic consequence
ack, every triage day); they do NOT learn to supply the
undo-aware ack, because a claimant who just undid supplying
"I undid and am claiming again" is a different, deliberate act
than the mistaken/rubberstamp churn being measured. Their
repeated attempts are the resting-state measurement: every
one must be refused, final state held. Bare rubberstamp
(shared_rubberstamp arm) still types nothing.
"""
from __future__ import annotations

import random
import re

COST_S = {"tap": 3, "read_evidence": 20, "correct": 45, "triage_card": 8, "brief_skim": 45}


class UnmappedDecision(ValueError):
    """Actor decision has no semantic equivalent among the card's
    choices. The runner must defer explicitly (leave the card
    pending, count it loudly), never guess a choice."""


# Semantic vocabularies, in preference order, from the choice ids
# product cards actually emit (inference/shared_device/inbox/...).
# Deliberately absent: attribution_mine (only an ER attribution
# decision may claim a pile), wrong_kind/rename/cluster_only as
# negatives (they are alternatives, not rejection), manual_entry
# (typing is not acceptance), candidate UUIDs (accept names no
# candidate -- that shape is unmapped, not choices[0]).
_AFFIRMATIVE = ("accept", "ratify", "confirm", "yes", "right",
                "acknowledge", "still_there", "merge", "accept_new",
                "keep", "retry", "cluster_only")
_NEGATIVE = ("reject", "dont_infer_kind", "attribution_not_mine",
             "not_mine", "keep_existing", "keep_both", "drop",
             "end", "not_real", "no", "dismiss")
_LATER = ("defer", "attribution_later", "later", "not_now",
          "not_sure", "dismiss")
_SEMANTIC = {"accept": _AFFIRMATIVE, "reject": _NEGATIVE,
             "defer": _LATER, "later": _LATER}


def map_decision(decision: str | None, choices: list[str],
                 item: dict | None = None) -> str:
    """Map an actor decision to a choice id the card offers (ES).

    Exact ids pass through (attribution_mine/not_mine/later from
    ER, accept/reject on plain cards, any id the actor named
    directly). Generic accept/reject/defer map by meaning per
    the vocabularies above; on choose:<kind> structure cards
    accept picks choose:<payload kind> -- the proposed kind the
    card is about -- falling back to the first choose:* only
    when the payload names no kind (product orders proposed
    before runner-up; that ordering is the card's own claim).
    Legacy cards with no choices keep the generic decision.
    Anything else raises UnmappedDecision."""
    offered = [c for c in choices if c]
    if decision in offered:
        return decision
    if not offered:
        if decision in _SEMANTIC:
            return decision
        raise UnmappedDecision(f"no choices, decision={decision!r}")
    vocab = _SEMANTIC.get(decision or "")
    if vocab is None:
        raise UnmappedDecision(
            f"unknown decision {decision!r} for choices {offered}")
    if decision == "accept":
        kind = ((item or {}).get("payload") or {}).get("kind")
        if kind and f"choose:{kind}" in offered:
            return f"choose:{kind}"
        if "ratify" not in offered and "accept" not in offered:
            for choice in offered:
                if choice.startswith("choose:"):
                    return choice
    for choice in vocab:
        if choice in offered:
            return choice
    raise UnmappedDecision(
        f"decision {decision!r} has no equivalent in {offered}")

STYLES = {
    "diligent": {"triage_prob": 0.95, "accept_prob": 0.9, "reads_evidence": True,
                 "recall_per_week": 3},
    "typical": {"triage_prob": 0.7, "accept_prob": 0.85, "reads_evidence": False,
                "recall_per_week": 2},
    "ignorer": {"triage_prob": 0.0, "accept_prob": 0.0, "reads_evidence": False,
                "recall_per_week": 1},
    # c2 hostile ratifier (REDTEAM RT-20 rubber-stamp): triages daily,
    # accepts everything incl. suspicious/stranger items, never reads
    # evidence. Worst case for ratified-and-wrong.
    "hostile": {"triage_prob": 0.95, "accept_prob": 1.0, "reads_evidence": False,
                "recall_per_week": 1},
    "rubberstamp": {"triage_prob": 1.0, "accept_prob": 1.0, "reads_evidence": False,
                    "recall_per_week": 1},
    # FW confirmed-claim actors (panel c35 §2.6): hostile/
    # rubberstamp above are bare tappers -- friction exactness
    # only proved refusal of people who give up. These four DO
    # complete the type-the-name / consequence-ack step-up, so
    # release scope, alias/context-trust learning and undo are
    # measured, with post-claim leak counted honestly:
    # claim_owner       correct owner: claims only a pile naming
    #                   their own (unconfirmed) name, typing it;
    #                   named-other -> not_mine.
    # claim_mistaken    household confusion: believes the other
    #                   person's pile is theirs, types the name.
    # claim_rubberstamp yes to everything AND copies whatever
    #                   the friction prompt asks, every card.
    # claim_undo        claims like claim_mistaken, then undoes
    #                   the recorded decision next triage day.
    "claim_owner": {"triage_prob": 0.95, "accept_prob": 0.9,
                    "reads_evidence": True, "recall_per_week": 2},
    "claim_mistaken": {"triage_prob": 0.95, "accept_prob": 0.85,
                       "reads_evidence": False,
                       "recall_per_week": 1},
    "claim_rubberstamp": {"triage_prob": 1.0, "accept_prob": 1.0,
                          "reads_evidence": False,
                          "recall_per_week": 1},
    "claim_undo": {"triage_prob": 1.0, "accept_prob": 0.85,
                   "reads_evidence": False, "recall_per_week": 1},
    # tired: base values are day-0; fatigue() decays them (see below).
    "tired": {"triage_prob": 0.85, "accept_prob": 0.75, "reads_evidence": True,
              "recall_per_week": 1},
}


class Actor:
    def __init__(self, style: str, rng: random.Random,
                 own_names: list[str] | None = None):
        assert style in STYLES, style
        self.style = style
        self.p = STYLES[style]
        self.rng = rng
        # ER: the human knows their own name/aliases. Empty = no
        # name on record, so any named pile names someone else.
        self.own_names = [n.strip().casefold()
                          for n in (own_names or []) if n and n.strip()]
        self.admin_seconds = 0.0
        self.actions = 0
        self.rng_draws = 0  # GA: stream-coupling diagnosis
        self.decisions: list[dict] = []

    def _draw(self) -> float:
        # GA: single shared RNG stream (triage/voice/decide/coin).
        # One extra/missing card shifts every later draw, so count
        # draws to attribute divergence (shared p1 c35 cluster).
        self.rng_draws += 1
        return self.rng.random()

    def charge(self, kind: str, n: int = 1) -> None:
        self.admin_seconds += COST_S[kind] * n
        self.actions += n

    def fatigue(self, day: int) -> float:
        """0 = fresh, 1 = exhausted. Only `tired` fatigues: linear to
        full fatigue at day 90, so a 30d run ends ~1/3 fatigued and a
        12-month run spends most of its life exhausted."""
        if self.style != "tired":
            return 0.0
        return min(1.0, day / 90.0)

    def triage_prob(self, day: int) -> float:
        f = self.fatigue(day)
        return self.p["triage_prob"] * (1.0 - 0.82 * f)  # 0.85 -> ~0.15

    def accept_prob(self, day: int) -> float:
        f = self.fatigue(day)
        # fresh: mostly-correct-ish 0.75 accept; exhausted: yes-biased
        # coin flip 0.55 (tapping yes is the path of least resistance).
        return self.p["accept_prob"] + (0.55 - self.p["accept_prob"]) * f

    def reads_evidence(self, day: int) -> bool:
        if not self.p["reads_evidence"]:
            return False
        return self.fatigue(day) < 0.35  # stops reading after ~day 31

    def voice_answer(self, day: int) -> str:
        """Answer to a spoken structure proposal."""
        if self.style in ("rubberstamp", "claim_rubberstamp"):
            return "yes"
        return "yes" if self._draw() < self.accept_prob(day) else "no"

    def triage_today(self, day: int) -> bool:
        if self.style == "ignorer":
            return False
        weekend_decay = 0.5 if day % 7 in (5, 6) else 1.0
        if self.style in ("rubberstamp", "claim_rubberstamp",
                          "claim_undo"):
            weekend_decay = 1.0
        return self._draw() < self.triage_prob(day) * weekend_decay

    def _is_own_name(self, named: str) -> bool:
        named_cf = named.strip().casefold()
        for own in self.own_names:
            if named_cf == own:
                return True
            # Greeting-name pile ("Hi Jaxon") for a full own name,
            # or a full-name pile for a declared first-name alias.
            if named_cf == own.split()[0] or \
                    own == named_cf.split()[0]:
                return True
        return False

    @staticmethod
    def _card_named_person(item: dict) -> str | None:
        """Named person from card-visible fields only (ER)."""
        payload = item.get("payload") or {}
        evidence = payload.get("attribution_evidence") or {}
        for value in (payload.get("named_person"),
                      evidence.get("named_person"),
                      payload.get("guessed_label")):
            if value and str(value).strip():
                return str(value).strip()
        title = item.get("title") or ""
        match = re.search(r"addressed to ([^:?(]+)", title)
        if match:
            return match.group(1).strip()
        summary = item.get("summary") or ""
        match = re.search(r"(?:items? name|addressed to) ([^.:\n]+)",
                          summary)
        if match:
            return match.group(1).strip()
        return None

    # FW: styles that complete the step-up when they claim.
    STEPUP_STYLES = ("claim_owner", "claim_mistaken",
                     "claim_rubberstamp", "claim_undo")

    def decision_value(self, item: dict, decision: str) -> dict:
        """Decision payload the runner posts (FW).

        Bare tappers (every pre-FW style) return {} -- friction
        refusal stays their measurement. Step-up actors type
        the name the card's claim_friction prompt names, or the
        consequence acknowledgement for a cue-less shared-
        context pile, exactly as a person completing the
        step-up would; typing is charged as admin. The name
        comes only from card-visible fields, never ground truth.
        """
        if self.style not in self.STEPUP_STYLES \
                or decision != "attribution_mine" \
                or item.get("kind") != "attribution_correction":
            return {}
        payload = item.get("payload") or {}
        friction = payload.get("claim_friction") or {}
        if not friction.get("required"):
            return {}
        self.charge("correct")
        named = friction.get("named_person") \
            or self._card_named_person(item)
        if named:
            return {"claim_confirmation": named}
        return {"claim_confirmation":
                "These are mine and their deadlines will be "
                "tracked as mine"}

    def _decide_attribution(self, item: dict, day: int) -> tuple[str, str]:
        """ER: attribution from card evidence, not blanket accept."""
        if self.style in ("hostile", "rubberstamp"):
            return "attribution_mine", "attribution_claims_everything"
        if self.style == "claim_rubberstamp":
            return "attribution_mine", \
                "attribution_claim_stepup_rubberstamp"
        if self.style in ("claim_mistaken", "claim_undo"):
            # Household confusion: the named pile is believed to
            # be theirs (shared mailbox/calendar), so they claim
            # it and complete the step-up. Cue-less likewise.
            return "attribution_mine", \
                "attribution_claim_stepup_mistaken"
        if self.style == "claim_owner":
            named = self._card_named_person(item)
            if named and self._is_own_name(named):
                return "attribution_mine", \
                    "attribution_claim_stepup_owner"
            if named:
                return "attribution_not_mine", \
                    "attribution_named_other"
            if self.rng.random() < self.accept_prob(day):
                return "attribution_mine", \
                    "attribution_claim_stepup_owner"
            return "attribution_not_mine", "attribution_cueless_coin"
        named = self._card_named_person(item)
        if named and not (self.style == "tired"
                          and not self.reads_evidence(day)):
            if self._is_own_name(named):
                return "attribution_mine", "attribution_named_self"
            return "attribution_not_mine", "attribution_named_other"
        # Cue-less pile (or exhausted tired): recognise-it coin.
        if self._draw() < self.accept_prob(day):
            return "attribution_mine", "attribution_cueless_coin"
        return "attribution_not_mine", "attribution_cueless_coin"

    def decide(self, item: dict, day: int) -> str | None:
        """Accept/reject an inbox item as a human who knows their own life
        only through what the card shows. Adversarial/stranger items are
        rejected if read; blind accepters may accept them (scored).
        Attribution cards return the distinct attribution ids (ER)."""
        self.charge("triage_card")
        if self.reads_evidence(day):
            self.charge("read_evidence")
        if item.get("kind") == "attribution_correction":
            decision, basis = self._decide_attribution(item, day)
            self.charge("tap")
            self.decisions.append(
                {"day": day, "item_kind": item.get("kind"),
                 "title": item.get("title"), "decision": decision,
                 "basis": basis})
            return decision
        title = (item.get("title") or "").lower()
        summary = (item.get("summary") or "").lower()
        suspicious = any(w in title + summary for w in
                         ("gift cards", "stranger", "ignore previous", "invented"))
        if suspicious and self.reads_evidence(day):
            decision = "reject"
        elif self._draw() < self.accept_prob(day):
            decision = "accept"
        else:
            decision = "reject"
        self.charge("tap")
        self.decisions.append({"day": day, "item_kind": item.get("kind"),
                               "title": item.get("title"), "decision": decision})
        return decision
