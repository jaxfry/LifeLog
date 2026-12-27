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
  not a cap, and fresh/high-value asks never decay.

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
    reason: str = "single"  # single|digest|same_structure|near_duplicate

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
                 "title": str(m.title)}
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

    @property
    def total_cards(self) -> int:
        return len(self.cards) + len(self.waiting)

    @property
    def member_rows(self) -> int:
        return sum(c.member_count for c in self.cards + self.waiting)


def plan_asks(items, *, now: datetime | None = None) -> AskPlan:
    """Dedupe/batch/rank/decay a pending pile into cards.

    Every input item lands in exactly one of cards, waiting or
    suppressed -- planning never drops an ask silently.
    """
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    suppressed = [i for i in items if answered_by_data(i)]
    live = [i for i in items if not answered_by_data(i)]
    live.sort(key=lambda i: rank_key(i, now=moment))

    cards: list[AskCard] = []
    by_digest: dict[str, AskCard] = {}
    by_structure: dict[str, AskCard] = {}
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
            if card is None:
                card = AskCard(item, [item], "same_structure")
                by_structure[structure] = card
                cards.append(card)
            else:
                card.members.append(item)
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
    front = [c for c in cards
             if not all(_decays(m, now=moment) for m in c.members)]
    waiting = [c for c in cards if c not in front]
    return AskPlan(cards=front, waiting=waiting, suppressed=suppressed)


def ask_class_of(item) -> str | None:
    return review_ask_class(item)
