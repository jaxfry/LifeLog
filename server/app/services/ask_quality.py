"""DP ask quality: presentation planning for the uncapped Inbox.

DG removed visibility caps; the panel then showed the cost of raw
volume (34 cards, precision ~0.2, pile 40). This module improves
*which cards* the owner sees first and how many decisions a card
carries -- never whether an ask may exist:

- near-identical asks dedupe to one card (members named, expandable);
- same-structure decisions batch to one card (decisions listed);
- ranking is value x unlock (attribution, then named S1, then
  value x unlock x urgency), not lexicographic priority;
- asks the data already answered are suppressed from cards
  (counted in a header, rows untouched, nothing deleted);
- stale low-value asks decay to a waiting bucket: visible count,
  pull-expandable via ``include_waiting`` -- decay is ordering,
  not a cap, and fresh/high-value asks never decay;
- EA: the front list itself is presentation-sized (FRONT_SIZE
  ranked cards; attribution/named-S1 always front). Ranked cards
  beyond it wait visibly (``rank_overflow``) -- uncapped, ordered,
  pull-expandable, never denied. c27 showed front30/waiting0:
  a 30-card front is the pile, renamed.
- EA: suppression derives from row data (explicit answered
  markers were set by nobody, so suppressed was always 0):
  answered markers, expired non-consequential cards, payload
  state already decided (ratified/rejected/merged/withdrawn),
  and very-stale very-low-value. Every suppressed row is counted
  by reason and pull-expandable (``include_suppressed``); rows
  are never deleted or decided by planning.
- EA: LLM (model_layer, title=label) and deterministic
  (inferred_structure, title=claim sentence) proposals of the
  same structure dedupe by (structure kind, label tokens) --
  title-token dedupe could never match those two phrasings.

Pure functions over duck-typed review items; no DB, no model.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from app.services.amendments import (
    DUE_ESCALATION_WINDOW,
    obligation_title,
    review_ask_class,
    review_item_due_at,
)

# Decay: an ask older than this whose value x unlock is below the
# floor leaves the front list for the waiting bucket. Both bounds
# must hold, and the exemptions in ``_decays`` always win.
DECAY_AGE_DAYS = 14
DECAY_VALUE_FLOOR = 0.35
# Very stale asks decay at a higher floor unless consequential.
DECAY_STALE_DAYS = 45
DECAY_STALE_FLOOR = 0.8
# EA front presentation size. Not a visibility cap: waiting is
# uncapped and ranked, counts are emitted everywhere the front is,
# and include_waiting returns the whole ranked remainder.
FRONT_SIZE = 10
# Very stale + very low value leaves waiting for suppressed
# (counted by reason, pull-expandable, row untouched).
SUPPRESS_STALE_DAYS = 45
SUPPRESS_VALUE_CEILING = 0.2
_DECIDED_STATES = frozenset({
    "ratified", "rejected", "merged", "withdrawn", "split",
    "dismissed", "accepted", "ended", "dormant_ended",
})

_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "to", "of", "for",
    "on", "in", "at", "by", "with", "and", "or", "this", "that",
    "it", "its", "be", "do", "does", "did", "you", "your", "yours",
    "please", "confirm", "check", "track", "review", "looks", "like",
    "still", "thing", "one", "count",
})
_TOKEN_RE = re.compile(r"[a-z0-9]+")

_ANSWERED_KEYS = (
    "answered_by_data", "data_answered", "already_answered",
    "resolved_by_data", "superseded_by", "duplicate_of",
)

# Unlock: how many downstream decisions one answer settles.
_LIFE_AREA_KINDS = frozenset({
    "employment", "education", "household", "place", "routine",
    "project", "client", "relationship",
})


def _payload(item) -> dict:
    return getattr(item, "payload", None) or {}


def title_tokens(title: str | None) -> frozenset[str]:
    text = unicodedata.normalize("NFKD", obligation_title(title or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return frozenset(
        t for t in _TOKEN_RE.findall(text.casefold())
        if t not in _STOPWORDS and (len(t) > 1 or t.isdigit())
    )


def _confidence(item) -> float:
    value = getattr(item, "confidence", None)
    if not isinstance(value, (int, float)):
        value = (_payload(item).get("s1_metadata") or {}).get("confidence")
    if not isinstance(value, (int, float)):
        return 0.5  # unknown is neutral, never zero-buried
    return max(0.0, min(1.0, float(value)))


def unlock_score(item) -> float:
    payload = _payload(item)
    explicit = payload.get("unlocks")
    if isinstance(explicit, (int, float)) and explicit > 0:
        return float(explicit)
    kind = str(getattr(item, "kind", "") or "")
    if kind == "attribution_correction":
        held = payload.get("held_count") or payload.get("count") or 1
        return 1.0 + min(float(held) if isinstance(
            held, (int, float)) else 1.0, 10.0)
    if kind == "inferred_structure":
        structure_kind = str(payload.get("kind") or "")
        unlocks = 3.0 if structure_kind in _LIFE_AREA_KINDS else 1.5
        return max(unlocks, 2.0) if getattr(
            item, "consequential", False) else unlocks
    if kind in {"entity_merge", "entity_resolution", "structure_merge",
                "commitment_merge", "identity_conflict"}:
        return 2.0
    unlocks = 1.0
    if getattr(item, "consequential", False):
        unlocks += 1.0
    return unlocks


def _urgency(item, now: datetime) -> float:
    due = review_item_due_at(item)
    factor = 1.0
    if due is not None:
        delta = due - now
        if delta < timedelta(days=-30):
            factor = 0.5  # ancient overdue: counted, not front-ranked
        elif delta <= timedelta(hours=48):
            factor = 2.0
        elif delta <= timedelta(days=7):
            factor = 1.5
        elif delta <= timedelta(days=14):
            factor = 1.2
    priority = str(getattr(item, "priority", "normal") or "normal")
    if priority == "high":
        factor *= 1.5
    elif priority == "low":
        factor *= 0.6
    return factor


def value_unlock(item, *, now: datetime | None = None) -> float:
    """Ranking value: P(right) x unlocks x urgency."""
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    payload = _payload(item)
    explicit = payload.get("value_score")
    base = float(explicit) if isinstance(
        explicit, (int, float)) and explicit > 0 else (
        _confidence(item) * unlock_score(item))
    return round(base * _urgency(item, moment), 4)


def is_named_s1(item, *, now: datetime) -> bool:
    payload = _payload(item)
    if (payload.get("ask_ledger") or {}).get("s1_named"):
        return True
    meta = payload.get("s1_metadata") or {}
    due = review_item_due_at(item)
    return bool(meta.get("eligible_named_s1") and due is not None
                and due <= now + DUE_ESCALATION_WINDOW)


def rank_key(item, *, now: datetime | None = None) -> tuple:
    """Attribution > named S1 > value x unlock > oldest.

    Priority/consequential fold into value (urgency/unlock) instead
    of outranking a far more valuable ask lexicographically.
    """
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    created = getattr(item, "created_at", None) or moment
    return (
        0 if getattr(item, "kind", None) == "attribution_correction" else 1,
        0 if is_named_s1(item, now=moment) else 1,
        -value_unlock(item, now=moment),
        created,
        str(getattr(item, "id", "")),
    )


def answered_by_data(item) -> bool:
    """Explicit data-answered marker; never inferred from title text."""
    payload = _payload(item)
    return any(payload.get(key) for key in _ANSWERED_KEYS)


def suppression_reason(item, *, now: datetime) -> str | None:
    """Why this row is not a live decision, from row data only.

    Explicit answered markers win for any card. Derived reasons
    (expired / decided-state / stale-low-value) never suppress
    attribution, named S1, consequential or high-priority cards:
    those stay decidable however old they get.
    """
    if answered_by_data(item):
        return "answered_by_data"
    if getattr(item, "kind", None) == "attribution_correction":
        return None
    if getattr(item, "consequential", False):
        return None
    if str(getattr(item, "priority", "normal")) == "high":
        return None
    if is_named_s1(item, now=now):
        return None
    payload = _payload(item)
    state = str(payload.get("state") or payload.get("structure_state")
                or "")
    if state in _DECIDED_STATES:
        return f"already_{state}"
    expires = getattr(item, "expires_at", None)
    if expires is not None and expires <= now:
        return "expired"
    created = getattr(item, "created_at", None)
    if created is not None:
        age_days = (now - created).total_seconds() / 86400
        if age_days > SUPPRESS_STALE_DAYS and \
                value_unlock(item, now=now) < SUPPRESS_VALUE_CEILING:
            return "stale_low_value"
    return None


def _proposal_key(item) -> tuple[str, frozenset[str]] | None:
    """Identity of a structure proposal across generators.

    Deterministic cards carry payload {kind, label}; LLM
    model_layer cards carry {structure_kind, label}. Same kind +
    same label tokens = same proposal, whoever phrased the title.
    """
    payload = _payload(item)
    label = payload.get("label")
    kind = payload.get("structure_kind") or (
        payload.get("kind")
        if getattr(item, "kind", None) == "inferred_structure"
        else None)
    if (not label or not kind) \
            and getattr(item, "kind", None) == "ask_pipeline":
        # ED legacy ask-lane cards carried no label/kind (EA
        # residual); their title is our own claim template
        # "<label> is a real <kind> in your life", so the proposal
        # identity is recoverable and the card groups with the
        # det/LLM card instead of standing as a second decision.
        match = re.match(
            r"^(?P<label>.+?) is a real (?P<kind>[a-z_]+) in your life\.?$",
            str(getattr(item, "title", "") or "").strip())
        if match:
            label, kind = match.group("label"), match.group("kind")
    if not label or not kind:
        return None
    tokens = title_tokens(str(label))
    if str(kind) == "person_circle":
        # I28 (EA x DZ): DZ grouping framing ("Circle: a, b") and a
        # bare LLM enumeration ("a, b") are the same proposal.
        tokens = tokens - {"circle", "group"}
    return (str(kind), tokens) if tokens else None


def _structure_key(item) -> str | None:
    payload = _payload(item)
    for key in ("structure_id", "proposal_id", "same_structure_id"):
        if payload.get(key):
            return str(payload[key])
    if getattr(item, "source_type", None) == "inferred_structure" \
            and getattr(item, "source_id", None):
        return str(item.source_id)
    return None


def _digest_batch(item) -> str | None:
    ledger = _payload(item).get("ask_ledger") or {}
    if ledger.get("digest") and ledger.get("digest_batch_id"):
        return str(ledger["digest_batch_id"])
    return None


def _groupable(item, *, now: datetime) -> bool:
    """Attribution, named S1 and sensitive asks always stand alone."""
    if getattr(item, "kind", None) == "attribution_correction":
        return False
    if _payload(item).get("sensitive_category"):
        return False
    return not is_named_s1(item, now=now)


def _near_duplicate(a, b) -> bool:
    if getattr(a, "kind", None) != getattr(b, "kind", None):
        return False
    due_a, due_b = review_item_due_at(a), review_item_due_at(b)
    if (due_a is None) != (due_b is None):
        return False
    if due_a is not None and due_a.date() != due_b.date():
        return False
    tokens_a = title_tokens(getattr(a, "title", ""))
    tokens_b = title_tokens(getattr(b, "title", ""))
    if len(tokens_a) < 3 or len(tokens_b) < 3:
        return tokens_a == tokens_b and bool(tokens_a)
    shared = len(tokens_a & tokens_b)
    jaccard = shared / len(tokens_a | tokens_b)
    containment = shared / min(len(tokens_a), len(tokens_b))
    return jaccard >= 0.8 or containment >= 0.9


def _decays(item, *, now: datetime) -> bool:
    if getattr(item, "kind", None) == "attribution_correction":
        return False
    if is_named_s1(item, now=now):
        return False
    if str(getattr(item, "priority", "normal")) == "high":
        return False
    due = review_item_due_at(item)
    if due is not None and now - timedelta(days=30) <= due \
            <= now + timedelta(days=14):
        return False  # live deadline, however low the score
    created = getattr(item, "created_at", None)
    if created is None:
        return False
    age_days = (now - created).total_seconds() / 86400
    value = value_unlock(item, now=now)
    if age_days > DECAY_AGE_DAYS and value < DECAY_VALUE_FLOOR:
        return True
    return bool(age_days > DECAY_STALE_DAYS
                and value < DECAY_STALE_FLOOR
                and not getattr(item, "consequential", False))


@dataclass
class AskCard:
    """One card the owner sees; members stay individually decidable."""

    representative: object
    members: list = field(default_factory=list)
    # single|digest|same_structure|near_duplicate|same_proposal
    reason: str = "single"
    bucket_reason: str = "front"  # front|decayed|rank_overflow

    @property
    def member_count(self) -> int:
        return len(self.members)

    def payload_override(self) -> dict | None:
        if self.member_count <= 1:
            return None
        rep = self.representative
        group = {
            "reason": self.reason,
            "member_count": self.member_count,
            "member_ids": [str(m.id) for m in self.members],
            "member_titles": [str(m.title) for m in self.members],
            "decisions": [
                {"id": str(m.id), "kind": str(m.kind),
                 "title": str(m.title),
                 "source_type": str(getattr(m, "source_type", ""))}
                for m in self.members
            ],
            "expand": f"expand_group={rep.id}",
        }
        override = {**_payload(rep), "ask_group": group}
        if self.reason == "digest":
            override["digest_card"] = {
                "batch_id": _digest_batch(rep),
                "member_count": self.member_count,
                "member_ids": group["member_ids"],
                "member_titles": group["member_titles"],
            }
        return override


@dataclass
class AskPlan:
    cards: list[AskCard] = field(default_factory=list)
    waiting: list[AskCard] = field(default_factory=list)
    suppressed: list = field(default_factory=list)
    suppressed_reasons: dict = field(default_factory=dict)
    input_rows: int = 0

    @property
    def total_cards(self) -> int:
        return len(self.cards) + len(self.waiting)

    @property
    def member_rows(self) -> int:
        return sum(c.member_count for c in self.cards + self.waiting)

    def accounting(self) -> dict:
        """EA emitted accounting: every input row exactly once.

        front_rows + waiting_rows + suppressed_rows == pending_rows
        is the invariant evidence/brief/API all report; a pile can
        no longer read as front-only with waiting unmeasured.
        """
        def rows(cards):
            return sum(c.member_count for c in cards)
        waiting_by: dict[str, int] = {}
        for card in self.waiting:
            waiting_by[card.bucket_reason] = \
                waiting_by.get(card.bucket_reason, 0) + 1
        suppressed_by: dict[str, int] = {}
        for reason in self.suppressed_reasons.values():
            suppressed_by[reason] = suppressed_by.get(reason, 0) + 1
        grouped = sum(c.member_count - 1
                      for c in self.cards + self.waiting)
        return {
            "pending_rows": self.input_rows,
            "front_cards": len(self.cards),
            "front_rows": rows(self.cards),
            "waiting_cards": len(self.waiting),
            "waiting_rows": rows(self.waiting),
            "waiting_by_reason": waiting_by,
            "suppressed_rows": len(self.suppressed),
            "suppressed_by_reason": suppressed_by,
            "grouped_member_rows": grouped,
            "accounted_rows": rows(self.cards) + rows(self.waiting)
            + len(self.suppressed),
        }


def plan_asks(items, *, now: datetime | None = None,
              front_size: int = FRONT_SIZE) -> AskPlan:
    """Dedupe/batch/rank/decay a pending pile into cards.

    Every input item lands in exactly one of cards, waiting or
    suppressed -- planning never drops an ask silently. The front
    list is presentation-sized (front_size ranked cards plus any
    attribution/named-S1 beyond it); the ranked remainder waits
    visibly and pull-expandably. front_size=None disables the
    presentation split (decay-only waiting, DP behaviour).
    """
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    items = list(items)
    suppressed, reasons, live = [], {}, []
    for item in items:
        reason = suppression_reason(item, now=moment)
        if reason is None:
            live.append(item)
        else:
            suppressed.append(item)
            reasons[str(getattr(item, "id", ""))] = reason
    live.sort(key=lambda i: rank_key(i, now=moment))

    cards: list[AskCard] = []
    by_digest: dict[str, AskCard] = {}
    by_structure: dict[str, AskCard] = {}
    by_proposal: dict[tuple, AskCard] = {}
    by_pair: dict[tuple, AskCard] = {}
    for item in live:
        batch = _digest_batch(item)
        if batch is not None and _groupable(item, now=moment):
            card = by_digest.get(batch)
            if card is None:
                card = AskCard(item, [item], "digest")
                by_digest[batch] = card
                cards.append(card)
            else:
                card.members.append(item)
            continue
        structure = _structure_key(item)
        if structure is not None and _groupable(item, now=moment):
            card = by_structure.get(structure)
            proposal = _proposal_key(item)
            if card is None and proposal is not None:
                # I28 (EA x DZ): rank order must not defeat dedupe --
                # an llm card ranked first registers the proposal, so
                # the det structure card joins it instead of minting
                # a second card for the same circle/proposal.
                card = by_proposal.get(proposal)
                if card is not None:
                    by_structure[structure] = card
            if card is None:
                card = AskCard(item, [item], "same_structure")
                by_structure[structure] = card
                cards.append(card)
                if proposal is not None:
                    by_proposal.setdefault(proposal, card)
            else:
                card.members.append(item)
                if card.reason == "single":
                    card.reason = "same_proposal"
            continue
        # I28 (EA x EB): the EB duplicate-area card and the nightly
        # adjudication card for the same pair_key are one decision,
        # however their titles phrase it. Same kind only: a conflict
        # card and a merge card for one pair stay separate choices.
        pair_key = _payload(item).get("pair_key")
        if pair_key and _groupable(item, now=moment):
            pair_slot = (getattr(item, "kind", None), str(pair_key))
            card = by_pair.get(pair_slot)
            if card is not None:
                card.members.append(item)
                if card.reason == "single":
                    card.reason = "same_proposal"
                continue
            cards.append(AskCard(item, [item]))
            by_pair[pair_slot] = cards[-1]
            continue
        proposal = _proposal_key(item)
        if proposal is not None and _groupable(item, now=moment):
            card = by_proposal.get(proposal)
            if card is not None:
                card.members.append(item)
                if card.reason == "single":
                    card.reason = "same_proposal"
                continue
            # fall through to create the card, then register it
            duplicate = None
            cards.append(AskCard(item, [item]))
            by_proposal[proposal] = cards[-1]
            continue
        duplicate = None
        if _groupable(item, now=moment):
            for card in cards:
                if card.reason in {"single", "near_duplicate"} \
                        and _groupable(card.representative, now=moment) \
                        and _near_duplicate(card.representative, item):
                    duplicate = card
                    break
        if duplicate is not None:
            duplicate.members.append(item)
            duplicate.reason = "near_duplicate"
        else:
            cards.append(AskCard(item, [item]))

    # A group ranks by its best member (the representative, since
    # input was rank-sorted); a card decays only if every member is
    # stale low-value, so one live decision keeps the card front.
    cards.sort(key=lambda c: rank_key(c.representative, now=moment))
    ranked, waiting = [], []
    for card in cards:
        if all(_decays(m, now=moment) for m in card.members):
            card.bucket_reason = "decayed"
            waiting.append(card)
        else:
            ranked.append(card)
    front = []
    for index, card in enumerate(ranked):
        rep = card.representative
        always_front = (
            getattr(rep, "kind", None) == "attribution_correction"
            or is_named_s1(rep, now=moment))
        if front_size is None or index < front_size or always_front:
            card.bucket_reason = "front"
            front.append(card)
        else:
            card.bucket_reason = "rank_overflow"
            waiting.append(card)
    waiting.sort(key=lambda c: rank_key(c.representative, now=moment))
    return AskPlan(cards=front, waiting=waiting, suppressed=suppressed,
                   suppressed_reasons=reasons, input_rows=len(items))


def ask_class_of(item) -> str | None:
    return review_ask_class(item)
