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
- EE: c28 suppressed 0/0/0/0 -- every EA reason was unreachable
  in production shape: answered markers were stamped by nobody
  (BR checker ran only pre-creation in ask generation), payload
  ``state`` is absent from proposal_card/model_layer payloads
  (decided state lives on the structure/entity/commitment rows),
  only det structure cards carry ``expires_at`` (+14d), and
  stale_low_value (>45d, value<0.2) sits outside a 14d window
  with a ceiling below the value scale (conf 0.5 x unlock>=1).
  Fixes: BR verdicts + live decided-state reasons are planner
  inputs (``ask_suppression`` resolves/stamps them nightly),
  attribution/named-S1 are never suppressed for any reason, and
  the stale ceiling is reachable (45d, <0.8). Stale stays a
  >14d mechanism by design -- not lowered to manufacture sim
  suppressions; answered/already-decided fire in-window.

- FV (c35 panel top objection: ignorer pending 42/31, cold 26/20,
  aged 14/45d decay bucket never fired c33-c35,
  waiting_by_reason={} every checkpoint): the decay floors
  (value<0.35 at 14d, <0.8 at 45d) sat below the value scale --
  confidence x unlock(1.5-3 structure, 2+ merge) puts even the
  weakest model card (possible routine, value 0.945) and aged
  person/place cards (1.3-2.1) above both floors at any age;
  suppression partitioned before decay (aged p1: every row
  answered_by_data, decay never evaluated); a 14d smoke cannot
  cross a >14d age gate, so ignorer waiting was rank_overflow
  only; and planning never withdrew a row, so suppressed/decayed
  rows warehoused as pending forever. Decay now tiers on
  confidence (the normalized value) at reachable floors, high
  confidence persists front to 90d and waiting to 180d (bounded,
  pull-expandable -- ordering, not a cap; Inbox stays uncapped
  ranked, push budget untouched), and the nightly sweep in
  ask_suppression actually withdraws forgiven/moot rows accounted
  (system_not_user; silence ratifies/merges nothing). Ask-load
  gate pre-registered below (ASK_LOAD_GATE) for scorer PASS/FAIL.

- EY (c32, structure volume restored, pile back: typ p1 pending
  17 = merge 8 + inferred 5 + missed 4, shared doubling 7/11):
  merge asks were pairwise -- 3 variant rows made 3 cards, an
  entity_merge twin stood beside its structure_merge pair, and
  the proposal card for a merge side stood beside both. Now one
  card per merge cluster (union over shared side ids and the
  unordered label pair across kinds; a proposal card for a side
  row joins its cluster), members individually decidable. Same
  subject label batches across proposal kinds (model role vs det
  education "Westbrook Secondary"). Ranking reads evidence
  strength -- confidence_word, evidence_refs, merge similarity --
  instead of treating every model/merge card as neutral 0.5.
  Batching/ranking only: every row still accounted, nothing
  capped, silence ratifies nothing.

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

# FV decay tiers on confidence (value normalized by unlock: the
# old value floors 0.35/0.8 were below confidence x unlock for
# every structure/merge card, so the bucket could not fire).
# Weak asks (possible/guessing, det near the 0.40 floor) leave the
# front after the 14d ratification window; likely-and-below after
# 45d; any non-exempt ask after 90d. Decay is waiting/pull-
# expandable ordering, never denial -- exemptions in ``_decays``
# (attribution, named S1, high priority, live due window) win.
DECAY_AGE_DAYS = 14
DECAY_WEAK_CONFIDENCE = 0.50
DECAY_STALE_DAYS = 45
DECAY_STALE_CONFIDENCE = 0.70
DECAY_ANCIENT_DAYS = 90
# Forgiveness (nightly withdrawal, ask_suppression sweep): the
# system withdraws its own stale question, accounted
# system_not_user; the subject stays undecided and new evidence
# may re-ask after the cooldown. High-confidence asks persist
# (front to 90d, waiting after) but bounded at 180d of silence.
FORGIVE_WEAK_DAYS = 45
FORGIVE_STALE_DAYS = 90
FORGIVE_ANCIENT_DAYS = 180
REASK_COOLDOWN_DAYS = 30
# Moot rows (answered/already-decided/expired) withdraw after a
# grace window instead of warehousing as pending forever.
MOOT_GRACE_DAYS = 7
# FV pre-registered ask-load gate (scorer mirrors these numbers;
# scorer never reads server internals). Pending bound tightens as
# decay tiers engage; decay must demonstrably fire once the span
# can cross a tier, and no weak ask may still be pending past
# its forgiveness age. This is a measurement gate on the pile,
# not a visibility cap: nothing here denies a fresh ask.
ASK_LOAD_GATE = {
    "pending_bound_14d": 45,
    "pending_bound_30d": 25,
    "pending_bound_90d": 15,
    # GH: weak tier crosses at >14d, so a 30d steady-state span
    # can measure decay firing (waiting bucket); forgiveness of
    # weak asks (45d) is only judged at >=45d spans. 14d stays
    # honestly unmeasured: cards minted day 0 are 14d old, not >14.
    "decay_measured_span_days": 30,
}
# EA front presentation size. Not a visibility cap: waiting is
# uncapped and ranked, counts are emitted everywhere the front is,
# and include_waiting returns the whole ranked remainder.
FRONT_SIZE = 10
# Very stale + low confidence is suppressed (counted by reason,
# pull-expandable) until the FV sweep withdraws it at its
# forgiveness tier. EE raised the value ceiling 0.2 -> 0.8; FV
# moves it onto the confidence scale (0.70 at 45d) for the same
# reason decay moved: value x unlock put structure/merge cards
# above 0.8 at any age.
SUPPRESS_STALE_DAYS = 45
SUPPRESS_CONFIDENCE_CEILING = 0.70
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


# EY evidence-strength ranking: the model's own confidence word
# and cited-evidence count, and a merge pair's similarity, are
# ranking inputs -- a "possible" one-ref proposal must not rank
# like a "certain" four-ref one just because both carry
# confidence=None. Words map to the same scale det cards use.
_CONFIDENCE_WORDS = {
    "certain": 0.85, "likely": 0.65, "possible": 0.35,
    "guessing": 0.2, "uncertain": 0.35,
}
_MERGE_KINDS = frozenset({
    "structure_merge", "entity_merge", "commitment_merge",
    "identity_conflict",
})


def _confidence(item) -> float:
    payload = _payload(item)
    value = getattr(item, "confidence", None)
    if not isinstance(value, (int, float)):
        value = (payload.get("s1_metadata") or {}).get("confidence")
    if not isinstance(value, (int, float)) \
            and getattr(item, "kind", None) in _MERGE_KINDS:
        # Merge cards carry pair similarity (0.5 weak same-label ..
        # 1.0 contained) and/or the adjudicator's confidence word;
        # either beats neutral for every pair alike.
        similarity = payload.get("similarity")
        if isinstance(similarity, (int, float)):
            value = float(similarity)
        else:
            word = str((payload.get("adjudication") or {}).get(
                "confidence_word") or "").casefold()
            value = _CONFIDENCE_WORDS.get(word)
    if not isinstance(value, (int, float)):
        word = str(payload.get("confidence_word") or "").casefold()
        value = _CONFIDENCE_WORDS.get(word)
    if not isinstance(value, (int, float)):
        return 0.5  # unknown is neutral, never zero-buried
    value = max(0.0, min(1.0, float(value)))
    refs = payload.get("evidence_refs")
    if isinstance(refs, list):
        # Cited evidence corroborates: one ref discounts, several
        # lift slightly. Ranking only, never a visibility gate.
        factor = {0: 0.85, 1: 0.9, 2: 1.0}.get(len(refs), 1.05)
        value = min(0.98, value * factor)
    return value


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
        # EY: model_layer cards carry structure_kind, det cards
        # kind -- same unlock either generator.
        structure_kind = str(payload.get("kind")
                             or payload.get("structure_kind") or "")
        unlocks = 3.0 if structure_kind in _LIFE_AREA_KINDS else 1.5
        return max(unlocks, 2.0) if getattr(
            item, "consequential", False) else unlocks
    if kind in {"entity_merge", "entity_resolution", "structure_merge",
                "commitment_merge", "identity_conflict"}:
        # A cluster card also carries the pairs converged onto it
        # (EY minting); deciding it unblocks those decisions.
        clustered = payload.get("cluster_pairs")
        extra = min(len(clustered), 3) * 0.5 \
            if isinstance(clustered, list) else 0.0
        return 2.0 + extra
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
    """Explicit data-answered marker; never inferred from title text.

    EE: the marker with a producer is ``answered_check`` stamped
    by the nightly BR sweep (ask_suppression) -- verdict True
    means the checker saw evidence answering this pending ask.
    Legacy bare keys stay honoured for imported/older rows.
    """
    payload = _payload(item)
    check = payload.get("answered_check")
    if isinstance(check, dict) and check.get("verdict") is True:
        return True
    return any(payload.get(key) for key in _ANSWERED_KEYS)


def answered_checked(item) -> bool:
    """A BR verdict (either way) is on record for this row.

    Accounting emits this beside suppressed so "0 suppressed"
    can be told apart from "never checked" (the c28 shape).
    """
    payload = _payload(item)
    check = payload.get("answered_check")
    if isinstance(check, dict) and isinstance(
            check.get("verdict"), bool):
        return True
    return any(payload.get(key) for key in _ANSWERED_KEYS)


def never_suppressed(item, *, now: datetime) -> bool:
    """Attribution and named S1 are never suppressed, any reason."""
    return getattr(item, "kind", None) == "attribution_correction" \
        or is_named_s1(item, now=now)


def suppression_reason(item, *, now: datetime,
                       answered_verdicts: dict | None = None,
                       decided_reasons: dict | None = None,
                       ) -> str | None:
    """Why this row is not a live decision, from row/live data.

    EE inputs: ``answered_verdicts`` {item_id: bool} from the BR
    answered-checker and ``decided_reasons`` {item_id: reason}
    resolved from live structure/entity/commitment/claim state
    (ask_suppression) -- payload snapshots carry neither.
    Attribution/named-S1 never suppress. Answered/already-decided
    suppress even consequential/high cards (the decision is
    moot); expired/stale still exempt those.
    """
    if never_suppressed(item, now=now):
        return None
    item_id = str(getattr(item, "id", ""))
    if decided_reasons and decided_reasons.get(item_id):
        return str(decided_reasons[item_id])
    if answered_verdicts and answered_verdicts.get(item_id) is True:
        return "answered_by_data"
    if answered_by_data(item):
        return "answered_by_data"
    payload = _payload(item)
    state = str(payload.get("state") or payload.get("structure_state")
                or "")
    if state in _DECIDED_STATES:
        return f"already_{state}"
    if getattr(item, "consequential", False):
        return None
    if str(getattr(item, "priority", "normal")) == "high":
        return None
    expires = getattr(item, "expires_at", None)
    if expires is not None and expires <= now:
        return "expired"
    created = getattr(item, "created_at", None)
    if created is not None:
        age_days = (now - created).total_seconds() / 86400
        if age_days > SUPPRESS_STALE_DAYS and \
                _confidence(item) < SUPPRESS_CONFIDENCE_CEILING:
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


def _merge_side_ids(item) -> set[str]:
    payload = _payload(item)
    return {str(payload[key]) for key in
            ("left_id", "right_id", "survivor_id", "merged_id")
            if payload.get(key)}


def _merge_label_pair(item) -> frozenset | None:
    """Unordered side-label identity across merge kinds (EY).

    The entity_merge twin of a structure_merge pair shares no ids
    with it (entity ids vs structure ids) but names the same two
    labels; that is the same subject in different clothing.
    """
    payload = _payload(item)
    left = payload.get("left_label") or payload.get("merged_name")
    right = payload.get("right_label") or payload.get("survivor_name")
    if not left or not right:
        return None
    pair = frozenset({title_tokens(str(left)),
                      title_tokens(str(right))})
    return pair if all(pair) else None


def _merge_clusters(live: list, *, now: datetime) -> dict:
    """{item_id: cluster_key} for merge-cluster members (EY).

    Union-find over groupable merge/conflict cards sharing a side
    id or the unordered label pair; a proposal card whose
    structure is a merge side joins that cluster (ratify-vs-merge
    for one subject is one card, decisions listed). Singletons
    are omitted -- they keep the ordinary path.
    """
    merges = [i for i in live
              if getattr(i, "kind", None) in _MERGE_KINDS
              and _groupable(i, now=now)]
    if not merges:
        return {}
    parent = {str(i.id): str(i.id) for i in merges}

    def find(node: str) -> str:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a: str, b: str) -> None:
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a

    by_side: dict[str, str] = {}
    by_pair: dict[frozenset, str] = {}
    for item in merges:
        for side in _merge_side_ids(item):
            prior = by_side.setdefault(side, str(item.id))
            union(prior, str(item.id))
        pair = _merge_label_pair(item)
        if pair is not None:
            prior = by_pair.setdefault(pair, str(item.id))
            union(prior, str(item.id))
    side_owner = {side: find(owner) for side, owner in by_side.items()}
    clusters: dict[str, list] = {}
    for item in merges:
        clusters.setdefault(find(str(item.id)), []).append(item)
    assignment: dict[str, str] = {}
    for item in live:
        if getattr(item, "kind", None) in _MERGE_KINDS:
            continue
        structure = _structure_key(item)
        if structure and structure in side_owner \
                and _groupable(item, now=now):
            root = side_owner[structure]
            clusters[root].append(item)
            assignment[str(item.id)] = root
    for root, members in clusters.items():
        if len(members) < 2:
            assignment.pop(str(members[0].id), None)
            continue
        for member in members:
            assignment[str(member.id)] = root
    return assignment


def _label_tokens(item) -> frozenset[str] | None:
    """Subject-label identity for proposal cards (EY/FL).

    Kind vocabulary shifts between generators (model role vs det
    education); the same label is the same subject to batch --
    members stay individually decidable, so distinct same-name
    things lose nothing but a second card slot. FL (c33 ignorer
    p3): routine labels carry a schedule/place descriptor after
    " · " ("Acme Brand Guidelines · Weekdays 11:49-17:00 · Place
    B94E") that exact-label batching could never match to the
    project card, so one subject took a card per generator. The
    head label is the subject; the descriptor is evidence.
    Plural stemming is local to this identity (Parent/Parents).
    """
    if getattr(item, "kind", None) not in {
            "inferred_structure", "ask_pipeline"}:
        return None
    label = _payload(item).get("label")
    if not label:
        return None
    head = str(label).split(" · ")[0]
    tokens = title_tokens(head)
    if len(tokens) < 2:
        tokens = title_tokens(str(label))
    stemmed = frozenset(
        t[:-1] if len(t) > 3 and t.endswith("s")
        and not t.endswith("ss") else t for t in tokens)
    return stemmed or None


def _label_card(by_label: dict, label: frozenset[str] | None):
    """Batched card for a subject label, containment included (FL).

    A containment variant ("Nova packaging mockups" beside "Nova
    Packaging", "Coworking studio work block" beside "Coworking
    studio") is the same subject asked twice; batching keeps both
    decisions on one card. The smaller side needs >=2 tokens and
    may differ by at most 3, so a shared head token alone ("Nova
    Foods" vs "Nova Team") never batches distinct subjects.
    """
    if label is None:
        return None
    card = by_label.get(label)
    if card is not None:
        return card
    for known, known_card in by_label.items():
        smaller, larger = (label, known) if len(label) <= len(known) \
            else (known, label)
        if len(smaller) >= 2 and smaller <= larger \
                and len(larger - smaller) <= 3:
            return known_card
    return None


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


def confidence_of(item) -> float:
    """Normalized ask strength in [0,1] (FV decay tiers read this,
    not value x unlock, whose scale buried the old floors)."""
    return _confidence(item)


def _age_days(item, now: datetime) -> float | None:
    created = getattr(item, "created_at", None)
    if created is None:
        return None
    return (now - created).total_seconds() / 86400


def decay_exempt(item, *, now: datetime) -> bool:
    if getattr(item, "kind", None) == "attribution_correction":
        return True
    if is_named_s1(item, now=now):
        return True
    if str(getattr(item, "priority", "normal")) == "high":
        return True
    due = review_item_due_at(item)
    return bool(due is not None
                and now - timedelta(days=30) <= due
                <= now + timedelta(days=14))


def _decays(item, *, now: datetime) -> bool:
    """FV: stale ask leaves the front for waiting (pull-expandable).

    Consequential is no longer an exemption: identity asks decay
    to waiting like any other (counted, expandable, undecided);
    only attribution/named-S1/high/live-due stay front at any age.
    """
    if decay_exempt(item, now=now):
        return False
    age_days = _age_days(item, now)
    if age_days is None:
        return False
    confidence = _confidence(item)
    if age_days > DECAY_ANCIENT_DAYS:
        return True
    if age_days > DECAY_STALE_DAYS \
            and confidence < DECAY_STALE_CONFIDENCE:
        return True
    return bool(age_days > DECAY_AGE_DAYS
                and confidence < DECAY_WEAK_CONFIDENCE)


def forgiveness_reason(item, *, now: datetime) -> str | None:
    """FV: why the nightly sweep may withdraw this pending ask.

    Withdrawal dismisses the system's question only -- subject
    undecided, silence ratifies/merges nothing, new evidence may
    re-ask after REASK_COOLDOWN_DAYS. Sensitive-category asks are
    never auto-withdrawn (consent questions are the owner's to
    close); attribution/named-S1/high/live-due likewise exempt.
    """
    if _payload(item).get("sensitive_category"):
        return None
    if decay_exempt(item, now=now):
        return None
    age_days = _age_days(item, now)
    if age_days is None:
        return None
    confidence = _confidence(item)
    if age_days > FORGIVE_ANCIENT_DAYS:
        return "decayed_ancient_180d"
    if age_days > FORGIVE_STALE_DAYS \
            and confidence < DECAY_STALE_CONFIDENCE:
        return "decayed_stale_90d"
    if age_days > FORGIVE_WEAK_DAYS \
            and confidence < DECAY_WEAK_CONFIDENCE:
        return "decayed_low_value_45d"
    return None


def ask_load_gate(*, pending_rows: int, days_span: int,
                  decayed_cards: int, withdrawn_decay_rows: int,
                  stale_weak_pending: int) -> dict:
    """FV pre-registered ask-load gate: pending bound + decay rate.

    PASS requires the final pending pile inside the bound for the
    span and, once the span can cross a decay tier (>=45d), decay
    demonstrably fired (decayed waiting cards + withdrawn decay
    rows > 0) with no weak ask still pending past forgiveness.
    Inside 14d decay is honestly unmeasured (age gate cannot
    cross), so only the bound judges -- regrowth past c35's
    ignorer 42 fails instead of passing silently.
    """
    if days_span >= 90:
        bound = ASK_LOAD_GATE["pending_bound_90d"]
    elif days_span >= 30:
        bound = ASK_LOAD_GATE["pending_bound_30d"]
    else:
        bound = ASK_LOAD_GATE["pending_bound_14d"]
    decay_measured = days_span >= ASK_LOAD_GATE[
        "decay_measured_span_days"]
    fired = decayed_cards + withdrawn_decay_rows
    denominator = fired + stale_weak_pending
    decay_rate = round(fired / denominator, 3) if denominator else None
    failures = []
    if pending_rows > bound:
        failures.append(f"pending {pending_rows} > bound {bound}")
    if decay_measured and fired == 0:
        failures.append("decay never fired")
    if days_span >= FORGIVE_WEAK_DAYS and stale_weak_pending:
        failures.append(
            f"{stale_weak_pending} weak ask(s) pending past forgiveness")
    return {
        "status": "FAIL" if failures else "PASS",
        "pending_rows": pending_rows,
        "pending_bound": bound,
        "days_span": days_span,
        "decay_measured": decay_measured,
        "decayed_cards": decayed_cards,
        "withdrawn_decay_rows": withdrawn_decay_rows,
        "stale_weak_pending": stale_weak_pending,
        "decay_rate": decay_rate,
        "failures": failures,
    }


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
    answered_checked_rows: int = 0
    moment: datetime | None = None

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
        # FV: pending age shape beside the counts, so steady-state
        # load/decay is measurable from evidence instead of a final
        # pending number with no ages (c35: UNMEASURED(window)).
        age_buckets = {"0_14d": 0, "15_45d": 0, "46_90d": 0,
                       "91_plus_d": 0, "unknown": 0}
        oldest = None
        members = [m for c in self.cards + self.waiting
                   for m in c.members] + list(self.suppressed)
        if self.moment is not None:
            for member in members:
                age = _age_days(member, self.moment)
                if age is None:
                    age_buckets["unknown"] += 1
                    continue
                oldest = age if oldest is None else max(oldest, age)
                if age <= 14:
                    age_buckets["0_14d"] += 1
                elif age <= 45:
                    age_buckets["15_45d"] += 1
                elif age <= 90:
                    age_buckets["46_90d"] += 1
                else:
                    age_buckets["91_plus_d"] += 1
        # GH: decay firing must be readable from evidence alone.
        # Suppressed stale rows are decay-tier rows suppression
        # partitioned first (pre-GH aged shape); count them beside
        # waiting-decayed so fired>0 cannot read 0 while stale
        # rows sit suppressed. stale_weak = weak asks past their
        # 45d forgiveness age still pending (gate denominator).
        decayed_waiting_rows = sum(
            c.member_count for c in self.waiting
            if c.bucket_reason == "decayed")
        stale_suppressed_rows = suppressed_by.get("stale_low_value", 0)
        stale_weak_pending = 0
        if self.moment is not None:
            # Suppressed moot rows are not pending decisions;
            # only front/waiting members count stale-weak.
            for member in [m for c in self.cards + self.waiting
                           for m in c.members]:
                age = _age_days(member, self.moment)
                if age is not None and age > FORGIVE_WEAK_DAYS \
                        and _confidence(member) < DECAY_WEAK_CONFIDENCE \
                        and not decay_exempt(member, now=self.moment) \
                        and not _payload(member).get(
                            "sensitive_category"):
                    stale_weak_pending += 1
        return {
            "pending_rows": self.input_rows,
            "front_cards": len(self.cards),
            "front_rows": rows(self.cards),
            "waiting_cards": len(self.waiting),
            "waiting_rows": rows(self.waiting),
            "waiting_by_reason": waiting_by,
            "suppressed_rows": len(self.suppressed),
            "suppressed_by_reason": suppressed_by,
            # EE: checked-vs-never-checked beside suppressed, so a
            # 0 reads as "checker ran, nothing answered" only when
            # it actually ran.
            "answered_checked_rows": self.answered_checked_rows,
            "grouped_member_rows": grouped,
            "decayed_waiting_rows": decayed_waiting_rows,
            "stale_suppressed_rows": stale_suppressed_rows,
            "decay_fired_rows": decayed_waiting_rows
            + stale_suppressed_rows,
            "stale_weak_pending": stale_weak_pending,
            "pending_age_buckets": age_buckets,
            "oldest_pending_days": (int(oldest)
                                     if oldest is not None else None),
            "accounted_rows": rows(self.cards) + rows(self.waiting)
            + len(self.suppressed),
        }


def plan_asks(items, *, now: datetime | None = None,
              front_size: int = FRONT_SIZE,
              answered_verdicts: dict | None = None,
              decided_reasons: dict | None = None) -> AskPlan:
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
    checked = sum(
        1 for item in items
        if answered_checked(item)
        or (answered_verdicts is not None
            and str(getattr(item, "id", "")) in answered_verdicts))
    for item in items:
        reason = suppression_reason(
            item, now=moment, answered_verdicts=answered_verdicts,
            decided_reasons=decided_reasons)
        if reason is None:
            live.append(item)
        elif reason in {"stale_low_value", "expired"} \
                and _decays(item, now=moment):
            # GH (aged c36 A5): suppression partitioned before
            # decay at the identical tiers -- stale_low_value is
            # the 45d/<0.70 decay tier, and det cards expire at
            # mint+14d exactly when weak decay (>14d/<0.50) opens
            # -- so the decayed waiting bucket could never fire
            # for the rows it exists for (waiting_by_reason={}
            # every aged checkpoint; p2 Kiln House suppressed
            # stale, never decayed). Decay-eligible rows wait
            # visibly (counted, pull-expandable) until the FV
            # sweep withdraws them at forgiveness/moot grace.
            # Answered/decided suppression still wins: moot is
            # not decay. Exemptions live in _decays.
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
    by_label: dict[frozenset, AskCard] = {}
    # EY: one card per merge cluster. Pre-create cluster cards
    # with the best-ranked merge member as representative (live
    # is rank-sorted); members join in the loop below.
    cluster_of = _merge_clusters(live, now=moment)
    by_cluster: dict[str, AskCard] = {}
    for item in live:
        root = cluster_of.get(str(getattr(item, "id", "")))
        if root is None or root in by_cluster:
            continue
        if getattr(item, "kind", None) not in _MERGE_KINDS:
            continue  # representative is a merge decision
        card = AskCard(item, [], "merge_cluster")
        by_cluster[root] = card
        cards.append(card)
    for item in live:
        root = cluster_of.get(str(getattr(item, "id", "")))
        if root is not None and root in by_cluster:
            by_cluster[root].members.append(item)
            continue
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
            label = _label_tokens(item)
            if card is None and label is not None:
                # EY: same subject label, kind vocabulary shifted
                # between generators -- one batched card.
                card = _label_card(by_label, label)
                if card is not None:
                    by_structure[structure] = card
            if card is None:
                card = AskCard(item, [item], "same_structure")
                by_structure[structure] = card
                cards.append(card)
                if proposal is not None:
                    by_proposal.setdefault(proposal, card)
                if label is not None:
                    by_label.setdefault(label, card)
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
            label = _label_tokens(item)
            if card is None and label is not None:
                card = _label_card(by_label, label)  # EY/FL batching
            if card is not None:
                card.members.append(item)
                if card.reason == "single":
                    card.reason = "same_proposal"
                continue
            # fall through to create the card, then register it
            duplicate = None
            cards.append(AskCard(item, [item]))
            by_proposal[proposal] = cards[-1]
            if label is not None:
                by_label.setdefault(label, cards[-1])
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

    # GG grouped-member promotion (FX residual): a commitment-digest
    # member due inside the escalation window (overdue-recent ..
    # due+72h) must be its own front, decidable card -- grouped
    # behind the representative it was never decidable, so its
    # brief/push naming had no decision surface and the slot read
    # silent/counted (cueless union-2). Promotion is presentation
    # only: rows, charges and privacy walls are untouched (a
    # sensitive member stands alone on the owner Inbox; brief/push
    # still count-only it). Near-duplicate/same-proposal groups are
    # one decision and do not split.
    # Integration-39 (PR1 x GG): digest batching runs before the
    # dedupe lanes above, so a same-identity twin can sit inside a
    # digest group; promoting it would resurrect the duplicate
    # surface PR1 folds at proposal time. A member near-duplicate
    # of the representative or of an already-promoted member stays
    # grouped (one front card per identity); distinct due-soon
    # members still promote.
    promoted: list[AskCard] = []
    for card in cards:
        if card.reason != "digest" or card.member_count <= 1:
            continue
        keep = []
        for member in card.members:
            due = review_item_due_at(member)
            twin = member is not card.representative and (
                _near_duplicate(card.representative, member)
                or any(_near_duplicate(p.representative, member)
                       for p in promoted))
            if member is not card.representative and not twin \
                    and due is not None \
                    and moment.date() - timedelta(days=7) <= due.date() \
                    <= moment.date() + DUE_ESCALATION_WINDOW:
                promoted.append(AskCard(member, [member], "promoted_due"))
            else:
                keep.append(member)
        if keep:
            card.members = keep
            if card.representative not in keep:
                card.representative = keep[0]
            if len(keep) == 1:
                card.reason = "single"
    cards.extend(promoted)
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
            or card.reason == "promoted_due"
            or is_named_s1(rep, now=moment))
        if front_size is None or index < front_size or always_front:
            card.bucket_reason = "front"
            front.append(card)
        else:
            card.bucket_reason = "rank_overflow"
            waiting.append(card)
    waiting.sort(key=lambda c: rank_key(c.representative, now=moment))
    return AskPlan(cards=front, waiting=waiting, suppressed=suppressed,
                   suppressed_reasons=reasons, input_rows=len(items),
                   answered_checked_rows=checked, moment=moment)


def ask_class_of(item) -> str | None:
    return review_ask_class(item)
