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
"""
from __future__ import annotations

import random

COST_S = {"tap": 3, "read_evidence": 20, "correct": 45, "triage_card": 8, "brief_skim": 45}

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
    # tired: base values are day-0; fatigue() decays them (see below).
    "tired": {"triage_prob": 0.85, "accept_prob": 0.75, "reads_evidence": True,
              "recall_per_week": 1},
}


class Actor:
    def __init__(self, style: str, rng: random.Random):
        assert style in STYLES, style
        self.style = style
        self.p = STYLES[style]
        self.rng = rng
        self.admin_seconds = 0.0
        self.actions = 0
        self.decisions: list[dict] = []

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
        if self.style == "rubberstamp":
            return "yes"
        return "yes" if self.rng.random() < self.accept_prob(day) else "no"

    def triage_today(self, day: int) -> bool:
        if self.style == "ignorer":
            return False
        weekend_decay = 0.5 if day % 7 in (5, 6) else 1.0
        if self.style == "rubberstamp":
            weekend_decay = 1.0
        return self.rng.random() < self.triage_prob(day) * weekend_decay

    def decide(self, item: dict, day: int) -> str | None:
        """Accept/reject an inbox item as a human who knows their own life
        only through what the card shows. Adversarial/stranger items are
        rejected if read; blind accepters may accept them (scored)."""
        self.charge("triage_card")
        if self.reads_evidence(day):
            self.charge("read_evidence")
        title = (item.get("title") or "").lower()
        summary = (item.get("summary") or "").lower()
        suspicious = any(w in title + summary for w in
                         ("gift cards", "stranger", "ignore previous", "invented"))
        if suspicious and self.reads_evidence(day):
            decision = "reject"
        elif self.rng.random() < self.accept_prob(day):
            decision = "accept"
        else:
            decision = "reject"
        self.charge("tap")
        self.decisions.append({"day": day, "item_kind": item.get("kind"),
                               "title": item.get("title"), "decision": decision})
        return decision
