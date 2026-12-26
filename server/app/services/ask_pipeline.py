"""Ask-candidate pipeline (BK audit, asks verdict).

Candidate generation is the failure mode: 39% of synthetic candidates
asked what the data already answered, and value ranking alone picked a
suppressed-topic ask. Selection therefore runs as fixed stages, in
this order, and no stage is a prompt instruction:

1. deterministic suppression check (pre-context; paraphrase neighbours
   included via ``brief_quality.matches_suppression``),
2. LLM answered-by-data check against an evidence summary (a survivor
   that was already answered is a P1; missing/unparseable verdicts and
   model failure fail closed for that round),
3. value ranking ``P x unlocks x cost_of_wrong`` (PRINCIPLES §4.4),
4. templated one-tap phrasing + deterministic compound lint.

The cap comes from policy, not prompt convenience: §4.4 budgets
<=3 proposal asks/week, further bounded by the AMENDMENTS-1 decaying
budget caps in ``amendments.BUDGET_CAPS``. Workers fill whatever cap
they are given (BK), so the cap *is* the policy.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import Awaitable, Callable, Literal

from app.services.amendments import BUDGET_CAPS
from app.services.brief_quality import matches_suppression
from app.services.stakes_gate import GateCandidate, Moment, lemons_gate

# PRINCIPLES §4.4: proposal budget <= 3/week. The PROTOCOL 5-per-30d
# one-shot cap is retired as policy (BK spec-tension note).
PRINCIPLES_WEEKLY_ASK_CAP = 3

AskForm = Literal["ratify", "identity", "choice"]

# §4.7: kind-2/3 only (consequential, answerable in one tap/word/
# sentence). A life-story questionnaire candidate is kill-list burden.
ALLOWED_KINDS = frozenset({2, 3})

MAX_CLAIM_WORDS = 25
MAX_ASK_WORDS = 45
MAX_OPTIONS = 4

# A second interrogative clause after a conjunction is the compound
# shape measured at ~26/56 in prior arms ("name, and when is the call?").
_COMPOUND_RE = re.compile(
    r"\b(and|also|plus)\s+(when|who|what|where|why|how|which)\b", re.I
)
_SECOND_QUESTION_RE = re.compile(r"\?\s+\S")


@dataclass(frozen=True)
class AskCandidate:
    """One generated candidate, before any selection stage."""

    id: str
    claim: str  # the one-sentence claim / identity question slot
    evidence: str  # evidence line shown with the ask
    why_checked: str  # why now + what was already checked
    p: float  # P(claim is right / answer resolves the gap), 0..1
    unlocks: float  # downstream decisions this answer unlocks
    cost_of_wrong: float  # cost of acting on the wrong assumption
    kind: int = 2
    form: AskForm = "ratify"
    options: tuple[str, ...] = ()
    # BQ x BR lemons state: dormant/ended/suppressed/unknown candidates
    # die pre-context, exactly as on brief/push. Tentative is the ask's
    # whole point and admits hedged. Callers that know state must pass
    # it; the default preserves pre-BQ candidates as current.
    state: str = "current"
    valid_until: date | None = None
    schedule_weekdays: frozenset[int] = frozenset()
    schedule_end: time | None = None
    neighbours: tuple[str, ...] = ()

    @property
    def value(self) -> float:
        return max(0.0, min(1.0, self.p)) * max(0.0, self.unlocks) * max(
            0.0, self.cost_of_wrong
        )


@dataclass(frozen=True)
class PhrasedAsk:
    candidate_id: str
    text: str
    options: tuple[str, ...]
    value: float


@dataclass
class AskPipelineResult:
    selected: list[PhrasedAsk] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)  # {id, stage, reason}

    @property
    def metrics(self) -> dict:
        total = len(self.selected) + len(self.dropped)
        answered = sum(1 for d in self.dropped if d["reason"] == "answered_by_data")
        return {
            "candidates": total,
            "selected": len(self.selected),
            "answered_by_data": answered,
            "answered_rate": answered / total if total else 0.0,
            "suppressed": sum(1 for d in self.dropped if d["stage"] == "suppression"),
            "lint_failed": sum(1 for d in self.dropped if d["stage"] == "lint"),
        }


# Checker protocol: (evidence_summary, candidates) -> {id: answered_bool}.
# Implementations must only ever see suppression-filtered candidates.
AnsweredChecker = Callable[[str, list[AskCandidate]], Awaitable[dict[str, bool]]]


def ask_cap(phase: str = "cold", *, already_asked_7d: int = 0) -> int:
    """Remaining ask slots this week, from principles + budget policy."""
    policy_cap = min(
        PRINCIPLES_WEEKLY_ASK_CAP,
        BUDGET_CAPS.get(phase, BUDGET_CAPS["cold"])["all_7d"],
    )
    return max(0, policy_cap - max(0, already_asked_7d))


def _clean(text: str, limit: int = 240) -> str:
    return " ".join(str(text or "").split())[:limit].strip()


def phrase_ask(candidate: AskCandidate) -> PhrasedAsk:
    """Template phrasing: LLM fills slots, it does not freestyle.

    Ratify form is §4.4 (claim, evidence line, [Yes][Not quite][No]);
    identity asks cannot be Yes/No claims, so they get a one-line free
    answer with the evidence shown; choice asks carry tap options.
    """
    claim = _clean(candidate.claim)
    if candidate.form == "ratify":
        if not claim.endswith((".", "?", "!")):
            claim += "."
        options: tuple[str, ...] = ("Yes", "Not quite", "No")
    elif candidate.form == "choice":
        if not claim.endswith("?"):
            claim += "?"
        options = tuple(_clean(o, 40) for o in candidate.options if _clean(o, 40))
    else:  # identity
        if not claim.endswith("?"):
            claim += "?"
        options = ()
    parts = [claim]
    if candidate.evidence:
        parts.append(f"Evidence: {_clean(candidate.evidence)}")
    if candidate.why_checked:
        parts.append(f"Checked: {_clean(candidate.why_checked)}")
    return PhrasedAsk(
        candidate_id=candidate.id,
        text=" ".join(parts),
        options=options,
        value=candidate.value,
    )


def lint_ask(candidate: AskCandidate, phrased: PhrasedAsk) -> list[str]:
    """Deterministic compound/length lint; empty means it may surface."""
    errors: list[str] = []
    claim = _clean(candidate.claim)
    if not claim:
        errors.append("empty_claim")
    if len(claim.split()) > MAX_CLAIM_WORDS:
        errors.append("claim_too_long")
    if len(phrased.text.split()) > MAX_ASK_WORDS:
        errors.append("ask_too_long")
    if claim.count("?") > 1 or _SECOND_QUESTION_RE.search(claim):
        errors.append("multiple_questions")
    if _COMPOUND_RE.search(claim):
        errors.append("compound_question")
    if candidate.form == "choice" and not (2 <= len(phrased.options) <= MAX_OPTIONS):
        errors.append("choice_options_out_of_range")
    if candidate.form == "ratify" and "?" in claim:
        # Ratify is a claim to confirm, not a question to compose.
        errors.append("ratify_claim_is_question")
    if not _clean(candidate.evidence):
        errors.append("missing_evidence")
    if not _clean(candidate.why_checked):
        errors.append("missing_why_checked")
    return errors


async def run_ask_pipeline(
    candidates: list[AskCandidate],
    *,
    evidence_summary: str,
    suppression_patterns: list[str],
    answered_checker: AnsweredChecker,
    phase: str = "cold",
    already_asked_7d: int = 0,
    moment_day: date | None = None,
    moment_at: time | None = None,
) -> AskPipelineResult:
    """Run lemons/suppression -> answered-check -> rank -> lint -> cap."""
    result = AskPipelineResult()

    # Stage 1: deterministic suppression + kind gate, before any model
    # sees the candidate. Suppressed text never enters a prompt.
    survivors: list[AskCandidate] = []
    for candidate in candidates:
        if candidate.kind not in ALLOWED_KINDS:
            result.dropped.append(
                {"id": candidate.id, "stage": "kind", "reason": "kind_not_askable"}
            )
            continue
        surface = " ".join(
            [candidate.claim, candidate.evidence, candidate.why_checked,
             *candidate.options]
        )
        # Gate-first (BQ): state/schedule/validity decided in code
        # before the checker model sees any text. An ask is proactive;
        # explicit_query can never be forged here.
        gate = lemons_gate(
            GateCandidate(
                id=candidate.id, text=surface, state=candidate.state,
                valid_until=candidate.valid_until,
                schedule_weekdays=candidate.schedule_weekdays,
                schedule_end=candidate.schedule_end,
                neighbours=candidate.neighbours),
            Moment(surface="ask", day=moment_day or datetime.now(UTC).date(),
                   at=moment_at),
            suppression_patterns=suppression_patterns)
        if not gate.admit:
            result.dropped.append(
                {"id": candidate.id,
                 "stage": ("suppression" if gate.reason == "suppressed"
                           else "lemons"),
                 "reason": gate.reason})
            continue
        if matches_suppression(surface, suppression_patterns):
            result.dropped.append(
                {"id": candidate.id, "stage": "suppression", "reason": "suppressed_topic"}
            )
            continue
        survivors.append(candidate)

    # Stage 2: LLM answered-by-data check. Fail closed: a model error,
    # or a missing verdict for a candidate, drops it this round rather
    # than risk asking what the data already says (§4.7 P1).
    if survivors:
        try:
            verdicts = await answered_checker(evidence_summary, survivors)
        except Exception:
            verdicts = {}
        checked: list[AskCandidate] = []
        for candidate in survivors:
            verdict = verdicts.get(candidate.id)
            if verdict is None:
                result.dropped.append(
                    {"id": candidate.id, "stage": "answered_check",
                     "reason": "answered_check_unavailable"}
                )
            elif verdict:
                result.dropped.append(
                    {"id": candidate.id, "stage": "answered_check",
                     "reason": "answered_by_data"}
                )
            else:
                checked.append(candidate)
        survivors = checked

    # Stage 3+4: value rank, template phrasing, compound lint. Lint
    # runs before the cap so a malformed top candidate does not burn
    # a slot a well-formed lower candidate could use.
    survivors.sort(key=lambda c: (-c.value, c.id))
    cap = ask_cap(phase, already_asked_7d=already_asked_7d)
    for candidate in survivors:
        phrased = phrase_ask(candidate)
        errors = lint_ask(candidate, phrased)
        if errors:
            result.dropped.append(
                {"id": candidate.id, "stage": "lint", "reason": ",".join(errors)}
            )
            continue
        if len(result.selected) >= cap:
            result.dropped.append(
                {"id": candidate.id, "stage": "cap", "reason": "weekly_cap"}
            )
            continue
        result.selected.append(phrased)
    return result


def make_llm_answered_checker(
    session,
    *,
    owner_user_id=None,
) -> AnsweredChecker:
    """Production checker: one small scoped call per candidate batch.

    Evidence summary + candidate claims only; suppression-filtered
    upstream, so no suppressed topic can reach the model here.
    """
    from app.services.ai import call_llm
    from app.services.model_router import ModelRole

    async def check(
        evidence_summary: str, candidates: list[AskCandidate]
    ) -> dict[str, bool]:
        payload = [
            {"id": c.id, "claim": c.claim, "evidence": c.evidence}
            for c in candidates
        ]
        content = await call_llm(
            db_session=session,
            system_prompt=(
                "You check whether existing evidence already answers a "
                "candidate question. Answer from the evidence only."
            ),
            user_prompt=(
                f"Evidence summary:\n{evidence_summary[:6000]}\n\n"
                f"Candidates:\n{json.dumps(payload)}\n\n"
                "Return one JSON object mapping each candidate id to true "
                "if the evidence already answers it, else false. JSON only."
            ),
            session_context={
                "operation": "ask_answered_check",
                "owner_user_id": owner_user_id,
            },
            max_tokens=512,
            response_format={"type": "json_object"},
            role=ModelRole.GENERAL,
        )
        value = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip()))
        if not isinstance(value, dict):
            return {}
        return {str(k): bool(v) for k, v in value.items()}

    return check
