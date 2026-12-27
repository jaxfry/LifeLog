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

DG: there is no selection cap. The old §4.4 <=3/week budget
rationed a pull surface (Inbox) with interruption evidence and
starved ratification; quality stages above are the gate, value
ranking decides order, and the Inbox presents top-N + waiting.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import Awaitable, Callable, Literal

from app.services.brief_quality import matches_suppression
from app.services.stakes_gate import GateCandidate, Moment, lemons_gate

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
    # ED: the subject this ask is about, carried onto the card so
    # generation can refuse to duplicate a pending ask for the same
    # subject, the planner can group it with that subject's other
    # cards, and deciding it can act on the subject. A card without
    # a subject is undecidable noise (c28: unsupported-kind 409s).
    subject_type: str = ""  # inferred_structure | commitment
    subject_id: str = ""
    subject_label: str = ""
    subject_kind: str = ""  # structure kind, for proposal identity
    subject_value: str = ""  # e.g. the claimed due date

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
    # DW: content-free abstention class when the checker itself
    # failed (model_unconfigured / budget_cap / sensitive_withheld /
    # answered_check_unavailable), so queue/status labels are honest
    # instead of a generic unavailable for every cause.
    checker_error: str | None = None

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
            "deduped": sum(1 for d in self.dropped if d["stage"] == "dedupe"),
            "lint_failed": sum(1 for d in self.dropped if d["stage"] == "lint"),
        }


# Checker protocol: (evidence_summary, candidates) -> {id: answered_bool}.
# Implementations must only ever see suppression-filtered candidates.
AnsweredChecker = Callable[[str, list[AskCandidate]], Awaitable[dict[str, bool]]]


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
    moment_day: date | None = None,
    moment_at: time | None = None,
) -> AskPipelineResult:
    """Run lemons/suppression -> answered-check -> rank -> lint.

    Every survivor that passes the quality stages is selected, in
    value order (DG: uncapped ranked Inbox)."""

    result = AskPipelineResult()

    # Stage 0 (DP): near-identical candidates dedupe before any
    # model sees them -- one ask per decision, highest value kept,
    # the rest dropped named (never silently merged into a claim
    # the owner did not see).
    from app.services.ask_quality import title_tokens

    kept: list[AskCandidate] = []
    for candidate in sorted(candidates, key=lambda c: (-c.value, c.id)):
        tokens = title_tokens(candidate.claim)
        twin = None
        for other in kept:
            other_tokens = title_tokens(other.claim)
            if len(tokens) < 3 or len(other_tokens) < 3:
                if tokens and tokens == other_tokens:
                    twin = other
                    break
                continue
            shared = len(tokens & other_tokens)
            if shared / len(tokens | other_tokens) >= 0.8 or \
                    shared / min(len(tokens), len(other_tokens)) >= 0.9:
                twin = other
                break
        if twin is not None:
            result.dropped.append(
                {"id": candidate.id, "stage": "dedupe",
                 "reason": f"near_duplicate_of:{twin.id}"})
        else:
            kept.append(candidate)
    candidates = kept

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
        except Exception as exc:
            verdicts = {}
            result.checker_error = _checker_error_class(exc)
        if result.checker_error is None and not verdicts:
            result.checker_error = "answered_check_unavailable"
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

    # Stage 3+4: value rank, template phrasing, compound lint.
    survivors.sort(key=lambda c: (-c.value, c.id))
    for candidate in survivors:
        phrased = phrase_ask(candidate)
        errors = lint_ask(candidate, phrased)
        if errors:
            result.dropped.append(
                {"id": candidate.id, "stage": "lint", "reason": ",".join(errors)}
            )
            continue
        result.selected.append(phrased)
    return result


def _checker_error_class(exc: Exception) -> str:
    """Content-free abstention class for queue/status labels."""
    reason = getattr(exc, "reason", None)
    if isinstance(reason, str) and reason:
        return reason
    name = type(exc).__name__
    if name == "SensitiveEgressBlocked":
        return "sensitive_withheld"
    if name == "DailyBudgetReached":
        return "budget_cap"
    if name in {"ModelConfigurationError", "ModelProvidersUnavailable"}:
        return "model_unconfigured"
    return "answered_check_unavailable"


class AskCheckerUnavailable(RuntimeError):
    """Known abstention: no ask-checker transport configured."""

    def __init__(self, message: str) -> None:
        self.reason = "model_unconfigured"
        super().__init__(message)


def _parse_verdicts(content: str) -> dict[str, bool]:
    value = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip()))
    if not isinstance(value, dict):
        return {}
    return {str(k): bool(v) for k, v in value.items()}


def make_llm_answered_checker(
    session,
    *,
    owner_user_id=None,
) -> AnsweredChecker:
    """Production checker: one small scoped call per candidate batch.

    Evidence summary + candidate claims only; suppression-filtered
    upstream, so no suppressed topic can reach the model here.

    DW: a configured Fireworks helper serves the check (pinned
    model; sensitive-consent screen, caps before ledger, egress
    ledger before call, measured usage). Else the general provider
    via call_llm as before. Neither configured = typed abstention,
    queued once by the caller -- never a silent reroute.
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
        user_prompt = (
            f"Evidence summary:\n{evidence_summary[:6000]}\n\n"
            f"Candidates:\n{json.dumps(payload)}\n\n"
            "Return one JSON object mapping each candidate id to true "
            "if the evidence already answers it, else false. JSON only."
        )
        system_prompt = (
            "You check whether existing evidence already answers a "
            "candidate question. Answer from the evidence only."
        )
        from app.services.fireworks_client import fireworks_configured
        from app.services.model_lanes import lane_model_configured

        if fireworks_configured():
            return await _check_via_fireworks(
                session, owner_user_id=owner_user_id,
                system_prompt=system_prompt, user_prompt=user_prompt,
                candidates=candidates)
        if not lane_model_configured("ask_pipeline"):
            raise AskCheckerUnavailable(
                "ask checker abstains: no Fireworks helper and no "
                "general deployment configured; nothing egressed")
        content = await call_llm(
            db_session=session,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            session_context={
                "operation": "ask_answered_check",
                "owner_user_id": owner_user_id,
            },
            max_tokens=512,
            response_format={"type": "json_object"},
            role=ModelRole.GENERAL,
        )
        return _parse_verdicts(content)

    return check


async def _check_via_fireworks(
        session, *, owner_user_id, system_prompt: str,
        user_prompt: str,
        candidates: list[AskCandidate]) -> dict[str, bool]:
    """Pinned-helper answered-check under the lane walls.

    Consent screen first (blocked = withheld row + abstain, zero
    helper calls), caps before the egress-ledger row, ledger before
    the call, measured usage after. One attempt; transport failure
    abstains loudly via ModelUnavailable."""
    from app.services.egress_ledger import (
        SensitiveEgressBlocked,
        record_model_egress,
        record_model_withheld,
        sensitive_egress_decision,
    )
    from app.services.fireworks_client import FireworksHelperModelClient
    from app.services.model_layer import EvidencePacket

    client = FireworksHelperModelClient()  # pinned; router refused
    consent = None
    if session is not None and owner_user_id is not None:
        from app.services.amendments import sensitive_consent

        consent = await sensitive_consent(session, owner_user_id)
    detected, blocked = sensitive_egress_decision(
        [user_prompt], consent)
    if blocked:
        await record_model_withheld(
            session, owner_user_id, purpose="ask_pipeline",
            provider="fireworks", model=client.model, remote=True,
            sensitive_categories=blocked,
            fallback="no_model_asks",
            operation="ask_answered_check",
            excluded_items=len(candidates),
            aggregate_window_hours=24.0)
        raise SensitiveEgressBlocked(blocked)
    if session is not None and owner_user_id is not None:
        from app.services.model_lanes import lane_budget_gate

        capped = await lane_budget_gate(
            session, owner_user_id, "ask_pipeline",
            provider="fireworks")
        if capped is not None:
            from app.services.cost_controls import DailyBudgetReached

            raise DailyBudgetReached(str(capped.get("cap") or "daily"))
    prompt = system_prompt + "\n\n" + user_prompt
    await record_model_egress(
        session, owner_user_id, purpose="ask_pipeline",
        provider="fireworks", model=client.model, remote=True,
        payload=prompt.encode(), evidence_items=len(candidates),
        role="general", operation="ask_answered_check",
        sensitive_screening="consent_checked",
        sensitive_categories=detected)
    packet = EvidencePacket(scope_subject_id=None, items=[],
                            candidates=[], corrections=[], excluded={})
    response = await client.complete(
        packet, prompt=prompt, purpose="ask_pipeline")
    if session is not None and owner_user_id is not None:
        from app.services.model_lanes import record_lane_usage

        await record_lane_usage(
            session, owner_user_id, "ask_pipeline",
            provider="fireworks", model=client.model,
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cost_usd=response.cost_usd,
            latency_ms=response.latency_ms,
            served_model=response.served_model)
    return _parse_verdicts(response.raw_text)
