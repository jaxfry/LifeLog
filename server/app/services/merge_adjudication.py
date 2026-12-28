"""Merge adjudication (megaloop BO, from BJ + LLM-AUDIT rows 7/9/10).

The architecture BJ licensed: deterministic code generates candidate
pairs and pre-merges only exact identity; the nightly model
adjudicates every non-exact merge (same / different / conflict /
abstain); merges themselves stay user-decided consequential cards.
Similarity — Jaccard, containment, token-subset, same-phrase,
same-label — appears in this module only as a reason a pair exists,
never as a decision.

Conflict is first-class: a conflict verdict writes an open
``identity_conflict`` state onto both records and cards it; the
system can sit in conflict until the user resolves it, instead of
last-write-wins silently picking a due date or a status.

A "different" verdict (model, certain/likely) or a user rejection
writes a durable known-different constraint so the pair is never
re-flagged; abstain / possible / guessing change nothing.

EY (c32 ask pile): pairs are minted one card per merge cluster,
not one per variant pair. A pair sharing a side (or the unordered
label pair, entity twin vs structure pair) with a pending merge
card is accounted on that owning card (``cluster_pairs``) instead
of minting a twin; candidate generation skips clustered sides so
the model does not re-adjudicate what is already asked. Deciding
the owning card re-opens the next pair on the next nightly --
sequential batching, never a cap, silence merges nothing.
"""

import hashlib
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure, UserConstraint
from app.services.model_layer import MergePair, MergeVerdict

MERGE_CARD_KINDS = {
    "structure": "structure_merge",
    "person": "structure_merge",
    "routine": "structure_merge",
    "place": "structure_merge",
    "project": "structure_merge",
    "circle": "structure_merge",
    "commitment": "commitment_merge",
    "entity": "entity_merge",
}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def pair_key(pair_kind: str, left_id: object, right_id: object) -> str:
    ids = sorted((str(left_id), str(right_id)))
    return f"{pair_kind}:{ids[0]}:{ids[1]}"


def _pair_id(key: str) -> str:
    return "pair-" + hashlib.sha256(key.encode()).hexdigest()[:16]


async def known_different_keys(
        session: AsyncSession, owner_id: uuid.UUID) -> set[str]:
    rows = list((await session.execute(select(UserConstraint).where(
        UserConstraint.owner_user_id == owner_id,
        UserConstraint.constraint_type == "split",
        col(UserConstraint.active).is_(True),
    ))).scalars())
    keys = {
        str((r.payload or {}).get("pair_key"))
        for r in rows if (r.payload or {}).get("pair_key")
    }
    # A user-rejected merge/conflict card is also known-different.
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id,
        col(ReviewItem.kind).in_(
            ["structure_merge", "commitment_merge", "identity_conflict"]),
        ReviewItem.status == "rejected",
    ))).scalars())
    keys |= {
        str((c.payload or {}).get("pair_key"))
        for c in cards if (c.payload or {}).get("pair_key")
    }
    return keys


MERGE_CARD_KIND_SET = frozenset({
    "structure_merge", "commitment_merge", "entity_merge",
    "identity_conflict",
})


def _card_side_ids(card: ReviewItem) -> set[str]:
    payload = card.payload or {}
    return {str(payload[key]) for key in
            ("left_id", "right_id", "survivor_id", "merged_id")
            if payload.get(key)}


def _card_label_pair(card: ReviewItem) -> frozenset | None:
    payload = card.payload or {}
    left = payload.get("left_label") or payload.get("merged_name")
    right = payload.get("right_label") or payload.get("survivor_name")
    if not left or not right:
        return None
    # Whitespace-normalized (FF label matching) so "Coding  Club"
    # and "Coding Club" are the same label pair on every path.
    return frozenset({" ".join(str(left).casefold().split()),
                      " ".join(str(right).casefold().split())})


async def pending_merge_cards(
        session: AsyncSession, owner_id: uuid.UUID,
) -> list[ReviewItem]:
    return list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id,
        col(ReviewItem.kind).in_(list(MERGE_CARD_KIND_SET)),
        ReviewItem.status == "pending",
    ))).scalars())


async def clustered_pair_keys(
        session: AsyncSession, owner_id: uuid.UUID,
) -> set[str]:
    """Pair keys already accounted on a pending cluster card (EY)."""
    keys: set[str] = set()
    for card in await pending_merge_cards(session, owner_id):
        for entry in (card.payload or {}).get("cluster_pairs") or []:
            if isinstance(entry, dict) and entry.get("pair_key"):
                keys.add(str(entry["pair_key"]))
    return keys


def stamp_cluster_pair(
        card: ReviewItem, *, key: str, payload: dict) -> None:
    """Account a converged pair on its owning card (EY)."""
    existing = list((card.payload or {}).get("cluster_pairs") or [])
    if any(isinstance(e, dict) and e.get("pair_key") == key
           for e in existing):
        return
    existing.append({
        "pair_key": key,
        "left_id": payload.get("left_id"),
        "right_id": payload.get("right_id"),
        "left_label": payload.get("left_label"),
        "right_label": payload.get("right_label"),
        "reason": payload.get("reason"),
        "similarity": payload.get("similarity"),
    })
    card.payload = {**(card.payload or {}), "cluster_pairs": existing}
    card.updated_at = _now()


async def record_known_different(
        session: AsyncSession, owner_id: uuid.UUID, key: str,
        *, decided_by: str, note: str = "") -> None:
    existing = await known_different_keys(session, owner_id)
    if key in existing:
        return
    session.add(UserConstraint(
        owner_user_id=owner_id, constraint_type="split",
        payload={"pair_key": key, "verdict": "different",
                 "decided_by": decided_by, "note": note[:200]},
        fingerprint=hashlib.sha256(key.encode()).hexdigest(),
        active=True))
    await session.flush()


# --------------------------------------------------------------------------
# Candidate pair generation (deterministic, similarity = flag only)
# --------------------------------------------------------------------------

def _tokens(text: str) -> set[str]:
    import re

    return {t for t in re.findall(r"[a-z0-9]+", str(text).casefold())
            if len(t) >= 2}


def _structure_side(s: InferredStructure) -> dict:
    pattern = s.pattern or {}
    side = {
        "label": s.label, "kind": s.kind, "detector": s.detector,
        "state": s.state,
        "evidence_days": s.evidence_day_count,
        "source_kinds": list(s.source_kinds or []),
    }
    for key in ("semantic_phrase", "routine_signature", "place_key",
                "anchor_phrase", "anchor_token", "person",
                "median_start_hour", "weekday_fraction"):
        if pattern.get(key) is not None:
            side[key] = pattern[key]
    if pattern.get("person_forms"):
        side["person_forms"] = [str(f) for f in pattern["person_forms"]][:6]
    if pattern.get("people"):
        side["members"] = [str(p) for p in pattern["people"]][:8]
    return side


def _structure_pair_reason(
        a: InferredStructure, b: InferredStructure) -> tuple[str, float] | None:
    from app.services.inference import (
        _is_multi_person,
        _normalized_label,
        _project_containment_dup,
    )

    if a.kind != b.kind and (_is_multi_person(a) or _is_multi_person(b)):
        # I28 (DZ x EB): never propose merging a multi-person
        # grouping into a different kind -- the card's accept sets
        # explicit_identity_merge, which would collapse distinct
        # members into one identity. Circle+circle pairs still pair.
        return None
    pa, pb = a.pattern or {}, b.pattern or {}
    for pattern, other in ((pa, b), (pb, a)):
        mark = pattern.get("merge_candidate") or {}
        if mark.get("with_structure_id") == str(other.id):
            return str(mark.get("reason") or "merge_candidate"), \
                float(mark.get("similarity") or 0.5)
    if a.detector != b.detector:
        # Routine contained in a project/org is a duplicate-hat pair.
        mark = pa.get("merge_candidate") or pb.get("merge_candidate") or {}
        if mark:
            return str(mark.get("reason") or "contained"), \
                float(mark.get("similarity") or 0.5)
        # EB: cross-detector exact same label across life-area kinds
        # (employment + project "Sunshine Daycare") is a merge
        # proposal pair even without a reconcile mark -- ratified
        # rows are never marked, so this is the only path that can
        # surface the duplicate-area pair for a user decision.
        from app.services.inference import LIFE_AREA_KINDS

        if a.kind in LIFE_AREA_KINDS and b.kind in LIFE_AREA_KINDS \
                and _normalized_label(a.label) \
                and _normalized_label(a.label) \
                == _normalized_label(b.label):
            return "same_label_cross_detector", 0.8
        return None
    if a.detector == "person":
        tokens_a, tokens_b = _tokens(a.label), _tokens(b.label)
        if tokens_a and tokens_b and (
                tokens_a < tokens_b or tokens_b < tokens_a):
            return "person_name_subset", \
                len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
        import difflib

        ratio = difflib.SequenceMatcher(
            None, a.label.casefold(), b.label.casefold()).ratio()
        if ratio >= 0.82:
            return "person_name_near_identical", ratio
        forms_a = {str(f).casefold() for f in pa.get("person_forms") or []}
        forms_b = {str(f).casefold() for f in pb.get("person_forms") or []}
        if forms_a & forms_b:
            return "person_shared_name_form", 0.7
        return None
    if a.detector == "place":
        label_a, label_b = a.label.casefold(), b.label.casefold()
        if label_a != label_b and (label_a in label_b or label_b in label_a):
            # Chain branches: "Bean Cafe on Main" vs "Bean Cafe".
            return "place_name_containment", 0.6
        return None
    if a.detector == "project":
        words_a = set(str(pa.get("anchor_phrase")
                          or pa.get("anchor_token") or "").split())
        words_b = set(str(pb.get("anchor_phrase")
                          or pb.get("anchor_token") or "").split())
        if _project_containment_dup(words_a, words_b):
            return "project_containment", 0.7
    if a.detector == "person_circle":
        members_a = {str(p) for p in pa.get("people") or []}
        members_b = {str(p) for p in pb.get("people") or []}
        if members_a and members_b:
            jaccard = len(members_a & members_b) / len(members_a | members_b)
            if jaccard >= 0.5:
                return "circle_member_jaccard", jaccard
        return None
    if a.detector == "routine" and pa.get("semantic_phrase") and \
            pa.get("semantic_phrase") == pb.get("semantic_phrase"):
        return "same_routine_phrase", 0.7
    if _normalized_label(a.label) == _normalized_label(b.label):
        return "same_label", 0.8
    tokens_a, tokens_b = _tokens(a.label), _tokens(b.label)
    if tokens_a and tokens_b:
        jaccard = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
        if jaccard >= 0.5:
            return "label_token_jaccard", jaccard
    return None


async def structure_candidate_pairs(
        session: AsyncSession, owner_id: uuid.UUID,
        *, limit: int = 25) -> list[tuple[str, MergePair, tuple]]:
    # FF: only structures that passed the quality gate to a live
    # assertion (proposed/dormant/ratified) earn a merge ask.
    # Candidate rows are tentative holds (descriptive-only,
    # label-below-floor, weak attribution) and withdrawn rows are
    # below-floor history; pairing them minted c32 cards like
    # 'Are "Place F1EF" and "Mon/Tue... Place F1EF" the same?' --
    # a merge decision about junk neither side was ever asked to
    # ratify. If the candidate later earns proposed, the pair
    # re-forms then; nothing is merged or ratified by abstaining.
    rows = list((await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == owner_id,
        col(InferredStructure.state).in_(
            ["proposed", "dormant", "ratified"]),
    ))).scalars())
    known = await known_different_keys(session, owner_id)
    # EY: sides already in a pending merge card are asked; do not
    # re-adjudicate the cluster pair by pair every night.
    pending_cards = await pending_merge_cards(session, owner_id)
    asked_sides = set().union(
        *(_card_side_ids(c) for c in pending_cards)) \
        if pending_cards else set()
    clustered = {
        str(e["pair_key"]) for c in pending_cards
        for e in (c.payload or {}).get("cluster_pairs") or []
        if isinstance(e, dict) and e.get("pair_key")}
    out: list[tuple[str, MergePair, tuple]] = []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            found = _structure_pair_reason(a, b)
            if found is None:
                continue
            reason, similarity = found
            # EC: pair identity must not depend on row order -- c28
            # carded "Coding Club" vs "Coding Club" twice, once as
            # routine: and once as project:, because kind came from
            # whichever detector happened to be `a`. Cross-detector
            # pairs are canonically "structure" (also matching the
            # life-area duplicate card's pair_key).
            kind = ({"person": "person", "routine": "routine",
                     "place": "place", "project": "project",
                     "person_circle": "circle"}.get(a.detector, "structure")
                    if a.detector == b.detector else "structure")
            key = pair_key(kind, a.id, b.id)
            if key in known or key in clustered:
                continue
            if asked_sides & {str(a.id), str(b.id)}:
                continue  # EY: cluster already asked, sequential
            out.append((key, MergePair(
                pair_id=_pair_id(key), pair_kind=kind,
                left=_structure_side(a), right=_structure_side(b),
                reason=reason, similarity=round(similarity, 3),
            ), (a, b)))
            if len(out) >= limit:
                return out
    return out


def _commitment_side(c: Commitment) -> dict:
    data = c.data or {}
    return {
        "title": c.title, "status": c.status,
        "due_date": data.get("due_date") or data.get("due_local_date"),
        "context": str(data.get("action_context")
                       or c.description or "")[:160],
        # BN x BO: extraction uncertainty rides the pair, so neither the
        # adjudicator nor the user merge card can silently commit a
        # candidate date by merging it into a dated twin.
        "extraction_uncertain": bool(data.get("extraction_uncertain")),
        "date_needs_review": bool(data.get("date_needs_review")),
        "date_candidates": list(data.get("date_candidates") or []),
    }


async def commitment_candidate_pairs(
        session: AsyncSession, owner_id: uuid.UUID,
        *, limit: int = 25) -> list[tuple[str, MergePair, tuple]]:
    from app.services.commitments import (
        commitment_identity_tokens,
        status_history,
        title_similarity,
    )

    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_id,
        col(Commitment.status).in_(
            ["suggested", "planned", "in_progress", "cancelled"]),
    ))).scalars())
    rows = [r for r in rows
            if not (r.data or {}).get("merged_into")
            and not (r.data or {}).get("source_withdrawn")]
    known = await known_different_keys(session, owner_id)
    # EY: sides already in a pending merge card are asked; do not
    # re-adjudicate the cluster pair by pair every night.
    pending_cards = await pending_merge_cards(session, owner_id)
    asked_sides = set().union(
        *(_card_side_ids(c) for c in pending_cards)) \
        if pending_cards else set()
    clustered = {
        str(e["pair_key"]) for c in pending_cards
        for e in (c.payload or {}).get("cluster_pairs") or []
        if isinstance(e, dict) and e.get("pair_key")}
    out: list[tuple[str, MergePair, tuple]] = []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if a.subject_id != b.subject_id:
                continue  # walls: never pair across partitions
            exact = commitment_identity_tokens(a.title) == \
                commitment_identity_tokens(b.title)
            similarity = title_similarity(a.title, b.title)
            possible = str((a.data or {}).get("possible_duplicate_of")) \
                == str(b.id) or str(
                    (b.data or {}).get("possible_duplicate_of")) == str(a.id)
            # EL (c29 p2): non-exact lookalikes at different known
            # dues, or with differing instance numbers, are distinct
            # work ("Pay daycare invoice" Jan 8 vs "...invoice 2"
            # Jan 15) -- never a merge card. Accepting that card
            # swallowed the S1 invoice 2 into the stale duplicate
            # and its pushes vanished. Exact-title pairs keep the
            # moved-deadline adjudication below.
            _due_a = (a.data or {}).get("due_date") or \
                (a.data or {}).get("due_local_date")
            _due_b = (b.data or {}).get("due_date") or \
                (b.data or {}).get("due_local_date")
            _nums_a = {t for t in a.title.casefold().split()
                       if t.isdigit()}
            _nums_b = {t for t in b.title.casefold().split()
                       if t.isdigit()}
            if not exact and (
                    (_due_a and _due_b and _due_a != _due_b)
                    or (_nums_a and _nums_b and _nums_a != _nums_b)):
                continue
            if exact:
                # Two existing records, one exact title: rename/move,
                # conflict, or same-title distinct work. Adjudicate.
                reason = "same_title_two_records"
            elif possible:
                reason = "possible_duplicate_flag"
            elif similarity >= 0.55:
                reason = "title_similarity"
            else:
                continue
            key = pair_key("commitment", a.id, b.id)
            if key in known or key in clustered:
                continue
            if asked_sides & {str(a.id), str(b.id)}:
                continue  # EY: cluster already asked, sequential
            timeline = tuple(sorted(
                [{**e, "side": "left"} for e in status_history(a)]
                + [{**e, "side": "right"} for e in status_history(b)],
                key=lambda e: str(e.get("observed_at") or "")))
            refs = tuple(
                f"capture:{cid}"
                for c in (a, b)
                for cid in ((c.data or {}).get("capture_ids") or [])[:3])
            out.append((key, MergePair(
                pair_id=_pair_id(key), pair_kind="commitment",
                left=_commitment_side(a), right=_commitment_side(b),
                reason=reason, similarity=round(similarity, 3),
                evidence_refs=refs, status_timeline=timeline,
            ), (a, b)))
            if len(out) >= limit:
                return out
    return out


async def entity_candidate_pairs(
        session: AsyncSession, owner_id: uuid.UUID,
        *, limit: int = 15) -> list[tuple[str, MergePair, tuple]]:
    """Non-exact entity lookalikes (exact canonical keys stay T0/user)."""
    import difflib

    from app.models.kernel import Entity

    rows = list((await session.execute(select(Entity).where(
        Entity.owner_user_id == owner_id,
        col(Entity.is_superseded).is_(False),
    ).limit(2000))).scalars())
    known = await known_different_keys(session, owner_id)
    # EY: sides already in a pending merge card are asked; do not
    # re-adjudicate the cluster pair by pair every night.
    pending_cards = await pending_merge_cards(session, owner_id)
    asked_sides = set().union(
        *(_card_side_ids(c) for c in pending_cards)) \
        if pending_cards else set()
    clustered = {
        str(e["pair_key"]) for c in pending_cards
        for e in (c.payload or {}).get("cluster_pairs") or []
        if isinstance(e, dict) and e.get("pair_key")}
    out: list[tuple[str, MergePair, tuple]] = []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if a.entity_type != b.entity_type or not a.name or not b.name:
                continue
            if a.canonical_key and a.canonical_key == b.canonical_key:
                continue  # exact: existing entity_merge card path
            tokens_a, tokens_b = _tokens(a.name), _tokens(b.name)
            containment = bool(tokens_a and tokens_b and (
                tokens_a < tokens_b or tokens_b < tokens_a))
            ratio = difflib.SequenceMatcher(
                None, a.name.casefold(), b.name.casefold()).ratio()
            if not containment and ratio < 0.82:
                continue
            key = pair_key("entity", a.id, b.id)
            if key in known or key in clustered:
                continue
            if asked_sides & {str(a.id), str(b.id)}:
                continue  # EY: cluster already asked, sequential
            out.append((key, MergePair(
                pair_id=_pair_id(key), pair_kind="entity",
                left={"label": a.name, "kind": a.entity_type},
                right={"label": b.name, "kind": b.entity_type},
                reason="name_containment" if containment else "name_similarity",
                similarity=round(ratio, 3),
            ), (a, b)))
            if len(out) >= limit:
                return out
    return out


async def all_candidate_pairs(
        session: AsyncSession, owner_id: uuid.UUID,
) -> list[tuple[str, MergePair, tuple]]:
    pairs: list[tuple[str, MergePair, tuple]] = []
    pairs += await commitment_candidate_pairs(session, owner_id)
    pairs += await structure_candidate_pairs(session, owner_id)
    pairs += await entity_candidate_pairs(session, owner_id)
    return pairs[:40]


# --------------------------------------------------------------------------
# Applying verdicts
# --------------------------------------------------------------------------

async def _card(
        session: AsyncSession, owner_id: uuid.UUID, *, kind: str,
        key: str, title: str, summary: str, payload: dict,
        choices: list[dict], model_snapshot: dict, verdict: MergeVerdict,
        now: datetime | None = None) -> ReviewItem | None:
    """Idempotent consequential card, ask-ledger recorded with snapshot."""
    from app.services.amendments import check_and_record_ask

    moment = now or _now()
    source_id = uuid.uuid5(
        uuid.NAMESPACE_URL, f"merge-adjudication:{key}:{kind}")
    existing = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id,
        ReviewItem.source_type == "merge_adjudication",
        ReviewItem.source_id == source_id))).scalars().first()
    if existing is not None:
        return None  # already asked or decided; never re-ask
    # EC: one card per unordered pair across every minting path --
    # c28 p2 got both the adjudication card and the life-area
    # duplicate card for the same "Sunshine Daycare" pair.
    pair_ids = {str(payload.get("left_id")), str(payload.get("right_id"))}
    if len(pair_ids) == 2 and "None" not in pair_ids:
        siblings = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == owner_id,
            col(ReviewItem.kind).in_(
                ["structure_merge", "commitment_merge", "entity_merge",
                 "identity_conflict"])))).scalars())
        if any({str((c.payload or {}).get("left_id")),
                str((c.payload or {}).get("right_id"))} == pair_ids
               for c in siblings):
            return None
        # EY cluster convergence: a pending merge card already
        # asks about one of these sides (or names the same label
        # pair across kinds). Account this pair on the owning
        # card instead of minting the next pairwise twin; it
        # re-opens as its own card once the owner is decided.
        label_pair = frozenset({
            str(payload.get("left_label") or "").strip().casefold(),
            str(payload.get("right_label") or "").strip().casefold()})
        for sibling in siblings:
            if sibling.status != "pending":
                continue
            if _card_side_ids(sibling) & pair_ids or (
                    all(label_pair)
                    and _card_label_pair(sibling) == label_pair):
                stamp_cluster_pair(sibling, key=key, payload=payload)
                session.add(sibling)
                await session.flush()
                return None
    item = ReviewItem(
        user_id=owner_id, kind=kind, source_type="merge_adjudication",
        source_id=source_id, title=title, summary=summary,
        consequential=True,
        payload={**payload, "pair_key": key,
                 "adjudication": {
                     "verdict": verdict.verdict,
                     "confidence_word": verdict.confidence,
                     "status": verdict.status,
                     "note": verdict.note,
                     "evidence_refs": verdict.evidence_refs,
                     "source_refs": verdict.source_refs,
                     "model_snapshot": model_snapshot,
                 },
                 "auto_apply": False,
                 "decision_authority": "user_only"},
        choices=choices)
    session.add(item)
    await session.flush()
    entry, reason = await check_and_record_ask(
        session, owner_id, ask_class="merge_split",
        subject_type="review_item", subject_id=item.id, surface="inbox",
        batch_id=uuid.uuid5(uuid.NAMESPACE_URL,
                            str(model_snapshot.get("packet_hash") or key)),
        now=moment,
        snapshot={"kind": verdict.pair_kind,
                  "confidence_word": verdict.confidence,
                  "verdict": verdict.verdict,
                  "provider": model_snapshot.get("provider"),
                  "model": model_snapshot.get("model"),
                  "prompt_version": model_snapshot.get("prompt_version"),
                  "prompt_hash": model_snapshot.get("prompt_hash"),
                  "packet_hash": model_snapshot.get("packet_hash")})
    if entry is None:
        item.payload = {**item.payload,
                        "ask_deferred": {"reason": reason,
                                         "at": moment.isoformat()}}
        session.add(item)
        await session.flush()
    return item


def _set_conflict_state(record, key: str, other_id, verdict) -> None:
    state = {
        "pair_key": key, "with_id": str(other_id), "status": "open",
        "verdict_status": verdict.status, "note": verdict.note,
        "since": _now().isoformat(),
    }
    if isinstance(record, Commitment):
        record.data = {**(record.data or {}), "identity_conflict": state}
    else:
        record.pattern = {**(record.pattern or {}),
                          "identity_conflict": state}
    record.updated_at = _now()


def _clear_conflict_state(record) -> None:
    if isinstance(record, Commitment):
        data = dict(record.data or {})
        if "identity_conflict" in data:
            data["identity_conflict"] = {
                **data["identity_conflict"], "status": "resolved",
                "resolved_at": _now().isoformat()}
            record.data = data
    else:
        pattern = dict(record.pattern or {})
        if "identity_conflict" in pattern:
            pattern["identity_conflict"] = {
                **pattern["identity_conflict"], "status": "resolved",
                "resolved_at": _now().isoformat()}
            record.pattern = pattern
    record.updated_at = _now()


async def apply_merge_verdicts(
        session: AsyncSession, owner_id: uuid.UUID,
        pairs: list[tuple[str, MergePair, tuple]],
        verdicts: list[MergeVerdict], *, model_snapshot: dict,
        now: datetime | None = None) -> dict:
    """Same -> user merge card; conflict -> first-class conflict card +
    state; different -> durable split; abstain/low-word -> nothing."""
    by_pair_id = {pair.pair_id: (key, pair, records)
                  for key, pair, records in pairs}
    counts = {"merge_cards": 0, "conflict_cards": 0, "different": 0,
              "abstained": 0, "skipped": 0}
    # FF: one outstanding merge/conflict ask per record. c32 carded
    # transitive triangles whole (Hartman x3, Willow Creek x4): each
    # extra card asks the user to re-decide a record already awaiting
    # a merge decision, and accepting one moots the others. Strongest
    # pair (similarity desc) cards first; the rest abstain recorded
    # and re-form next run if the first decision leaves them live.
    # This is per-record ask dedupe, not a numeric cap: disjoint
    # pairs all card, and "different" verdicts always apply.
    pending_cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id,
        col(ReviewItem.kind).in_(
            ["structure_merge", "commitment_merge", "entity_merge",
             "identity_conflict"]),
        ReviewItem.status == "pending",
    ))).scalars())
    busy_records: set[str] = set()
    for card in pending_cards:
        payload = card.payload or {}
        for key_name in ("left_id", "right_id", "survivor_id", "merged_id"):
            if payload.get(key_name):
                busy_records.add(str(payload[key_name]))

    def _similarity(verdict: MergeVerdict) -> float:
        found = by_pair_id.get(verdict.pair_id)
        return found[1].similarity if found else 0.0

    verdicts = sorted(verdicts, key=_similarity, reverse=True)
    for verdict in verdicts:
        found = by_pair_id.get(verdict.pair_id)
        if found is None:
            counts["skipped"] += 1
            continue
        key, pair, (left, right) = found
        if not verdict.actionable:
            counts["abstained"] += 1
            continue
        # PR2: a side already folded into a canonical proposal
        # (or otherwise merged/withdrawn/rejected) is settled --
        # minting a merge card for it resurrects the duplicate
        # surface the fold retired.
        if any(isinstance(record, InferredStructure)
               and record.state in {"merged", "withdrawn",
                                    "rejected", "split"}
               for record in (left, right)):
            counts["skipped"] += 1
            continue
        left_label = str(pair.left.get("label")
                         or pair.left.get("title") or "one record")
        right_label = str(pair.right.get("label")
                          or pair.right.get("title") or "another record")
        if verdict.verdict == "different":
            await record_known_different(
                session, owner_id, key, decided_by="model",
                note=verdict.note)
            for record in (left, right):
                if isinstance(record, InferredStructure):
                    pattern = dict(record.pattern or {})
                    pattern.pop("merge_candidate", None)
                    pattern["merge_adjudication"] = {
                        "verdict": "different", "pair_key": key,
                        "confidence_word": verdict.confidence,
                        "model_snapshot": model_snapshot}
                    record.pattern = pattern
                    record.updated_at = _now()
                    session.add(record)
                elif isinstance(record, Commitment):
                    data = dict(record.data or {})
                    if str(data.get("possible_duplicate_of")) in {
                            str(left.id), str(right.id)}:
                        data.pop("possible_duplicate_of", None)
                        data.pop("possible_duplicate_similarity", None)
                        record.data = data
                        record.updated_at = _now()
                        session.add(record)
            counts["different"] += 1
            continue
        if verdict.verdict in {"same", "conflict"} and (
                str(left.id) in busy_records
                or str(right.id) in busy_records):
            counts["abstained"] += 1
            for record in (left, right):
                if isinstance(record, InferredStructure):
                    record.pattern = {
                        **(record.pattern or {}),
                        "merge_adjudication_abstention": {
                            "reason": "record_already_has_merge_ask",
                            "pair_key": key,
                            "verdict": verdict.verdict,
                        },
                    }
                    record.updated_at = _now()
                    session.add(record)
            from app.services.gate_log import log_gate_outcome

            log_gate_outcome(
                "proposal_surface", "abstained",
                blockers=["record_already_has_merge_ask"],
                item_kind=MERGE_CARD_KINDS.get(
                    verdict.pair_kind, "structure_merge"),
                via="merge_adjudication", subject_type="structure_pair",
                subject_id=key)
            continue
        uncertain_sides = [
            side for side in (pair.left, pair.right)
            if side.get("extraction_uncertain")
            or side.get("date_needs_review")]
        payload = {
            "pair_kind": verdict.pair_kind,
            "left_id": str(left.id), "right_id": str(right.id),
            "left_label": left_label, "right_label": right_label,
            "reason": pair.reason, "similarity": pair.similarity,
            "extraction_uncertain": bool(uncertain_sides),
            "date_candidates": sorted({
                str(c) for side in uncertain_sides
                for c in side.get("date_candidates") or []}),
        }
        uncertain_note = (
            " One side's date is uncertain"
            + (f" (candidates: {', '.join(payload['date_candidates'])})"
               if payload["date_candidates"] else "")
            + "; merging keeps it uncertain and picks no date."
            if uncertain_sides else "")
        if verdict.verdict == "conflict":
            for record, other in ((left, right), (right, left)):
                if isinstance(record, (Commitment, InferredStructure)):
                    _set_conflict_state(record, key, other.id, verdict)
                    session.add(record)
            item = await _card(
                session, owner_id, kind="identity_conflict", key=key,
                title=f"Conflicting records: {left_label} / {right_label}",
                summary=(
                    f"These look like one thing whose records disagree"
                    f"{f' ({verdict.note})' if verdict.note else ''}. "
                    f"{uncertain_note.strip()} "
                    "Nothing was merged or overwritten; keep both, "
                    "merge them, or decide later."),
                payload=payload,
                choices=[{"id": "keep_both", "label": "Keep both separate"},
                         {"id": "merge", "label": "Merge into one"},
                         {"id": "defer", "label": "Not now"}],
                model_snapshot=model_snapshot, verdict=verdict, now=now)
            counts["conflict_cards"] += int(item is not None)
            if item is not None:
                busy_records.update({str(left.id), str(right.id)})
            continue
        # same: a merge proposal the user decides, never auto-applied.
        kind = MERGE_CARD_KINDS.get(verdict.pair_kind, "structure_merge")
        if kind == "entity_merge":
            payload = {**payload, "survivor_id": str(left.id),
                       "merged_id": str(right.id),
                       "survivor_name": left_label,
                       "merged_name": right_label,
                       "matched": f"llm_adjudicated:{pair.reason}"}
        item = await _card(
            session, owner_id, kind=kind, key=key,
            title=f'Are "{left_label}" and "{right_label}" the same?',
            summary=(
                f"Nightly adjudication says these are one thing"
                f"{f' ({verdict.note})' if verdict.note else ''}."
                f"{uncertain_note} "
                "Merging is your call; rejecting keeps both and "
                "stops this pair being flagged."),
            payload=payload,
            choices=[{"id": "accept", "label": "Merge"},
                     {"id": "reject", "label": "Keep separate"},
                     {"id": "defer", "label": "Not now"}],
            model_snapshot=model_snapshot, verdict=verdict, now=now)
        counts["merge_cards"] += int(item is not None)
        if item is not None:
            busy_records.update({str(left.id), str(right.id)})
    await session.flush()
    return counts


# --------------------------------------------------------------------------
# User decisions on adjudication cards (called from inbox decide)
# --------------------------------------------------------------------------

async def _records_for_item(session, item: ReviewItem):
    payload = item.payload or {}
    pair_kind = str(payload.get("pair_kind") or "")
    model = Commitment if pair_kind == "commitment" else InferredStructure
    left = await session.get(model, uuid.UUID(str(payload["left_id"])))
    right = await session.get(model, uuid.UUID(str(payload["right_id"])))
    if left is None or right is None:
        raise ValueError("One side of this pair no longer exists")
    owner = getattr(left, "owner_user_id", None)
    if owner != item.user_id or getattr(right, "owner_user_id", None) \
            != item.user_id:
        raise ValueError("Pair does not belong to this owner")
    return pair_kind, left, right


async def _merge_commitments(session, item, left, right) -> None:
    from app.services.commitments import (
        append_status_event,
        ensure_due_reminder,
    )

    adjudication = (item.payload or {}).get("adjudication") or {}
    # Survivor: the open record, else the earlier-created one.
    open_sides = [c for c in (left, right)
                  if c.status in {"suggested", "planned", "in_progress"}]
    survivor = open_sides[0] if open_sides else left
    weaker = right if survivor is left else left
    weaker.superseded_by = survivor.id
    weaker.status = "cancelled"
    weaker.data = {**(weaker.data or {}), "merged_into": str(survivor.id),
                   "merged_via_review_item": str(item.id)}
    append_status_event(
        weaker, "merged", observed_at=_now().isoformat(),
        source="user_merge_decision")
    survivor.data = {
        **(survivor.data or {}),
        "merged_from": sorted(set(
            (survivor.data or {}).get("merged_from") or [])
            | {str(weaker.id)}),
        "capture_ids": sorted(set(
            (survivor.data or {}).get("capture_ids") or [])
            | set((weaker.data or {}).get("capture_ids") or [])),
    }
    # BN x BO: uncertain never committed, including by merge. If either
    # side's extraction/date was uncertain, the survivor stays dateless
    # with the union of candidates until the user picks one explicitly.
    sides = [left, right]
    if any((c.data or {}).get("extraction_uncertain")
           or (c.data or {}).get("date_needs_review") for c in sides):
        candidates = sorted({
            str(d) for c in sides
            for d in (c.data or {}).get("date_candidates") or []})
        survivor.data = {
            **survivor.data,
            "extraction_uncertain": any(
                (c.data or {}).get("extraction_uncertain") for c in sides),
            "date_needs_review": True,
            "date_candidates": candidates,
            "due_date": None, "due_local_date": None, "due_at": None,
        }
    if adjudication.get("status") == "cancelled":
        # Last event wins, as adjudicated and user-confirmed: the
        # merged obligation is cancelled, not resurrected.
        survivor.status = "cancelled"
        append_status_event(
            survivor, "cancelled", observed_at=_now().isoformat(),
            source="user_merge_decision")
    _clear_conflict_state(survivor)
    _clear_conflict_state(weaker)
    survivor.updated_at = weaker.updated_at = _now()
    session.add(survivor)
    session.add(weaker)
    await session.flush()
    await ensure_due_reminder(session, weaker)
    await ensure_due_reminder(session, survivor)


async def _merge_structures(session, item, left, right) -> None:
    from app.services.inference import _is_multi_person, decide_structure

    if left.kind != right.kind and (
            _is_multi_person(left) or _is_multi_person(right)):
        # I28 (DZ x EB): a stale/pre-existing merge card (duplicate-
        # area or adjudication) is not an explicit identity-merge
        # decision for circle members. Refuse before any mutation;
        # the owner can still reject/keep both, and a genuine
        # identity merge needs the explicit decide_structure flag.
        raise ValueError(
            "merging a multi-person person_circle grouping into a "
            "different kind needs an explicit identity merge decision")

    # Survivor: ratified/dormant first, then more evidence days.
    rank = {"ratified": 3, "dormant": 2, "proposed": 1, "candidate": 0}
    survivor, weaker = sorted(
        (left, right),
        key=lambda s: (rank.get(s.state, 0), s.evidence_day_count),
        reverse=True)
    _clear_conflict_state(survivor)
    session.add(survivor)
    await decide_structure(
        session, owner_user_id=item.user_id, structure_id=weaker.id,
        decision="merge",
        value={"into_structure_id": str(survivor.id),
               "explicit_identity_merge": True},
        review_item_id=item.id)


async def decide_merge_card(
        session: AsyncSession, item: ReviewItem, decision: str) -> str:
    """Apply accept/reject/defer (or keep_both/merge) and return status."""
    from app.services.amendments import record_ask_verdict

    payload = item.payload or {}
    key = str(payload.get("pair_key") or "")
    pair_kind, left, right = await _records_for_item(session, item)
    if decision in {"defer", "dismiss", "not_now"}:
        await record_ask_verdict(
            session, item.user_id, subject_type="review_item",
            subject_id=item.id, verdict="deferred")
        return "dismissed"
    if decision in {"reject", "keep_both"}:
        await record_known_different(
            session, item.user_id, key, decided_by="user")
        for record in (left, right):
            _clear_conflict_state(record)
            if isinstance(record, InferredStructure):
                pattern = dict(record.pattern or {})
                pattern.pop("merge_candidate", None)
                pattern["merge_adjudication"] = {
                    "verdict": "different", "pair_key": key,
                    "decided_by": "user"}
                record.pattern = pattern
            session.add(record)
        await record_ask_verdict(
            session, item.user_id, subject_type="review_item",
            subject_id=item.id, verdict="rejected")
        return "rejected"
    if decision in {"accept", "merge"}:
        if pair_kind == "commitment":
            await _merge_commitments(session, item, left, right)
        else:
            await _merge_structures(session, item, left, right)
        await record_ask_verdict(
            session, item.user_id, subject_type="review_item",
            subject_id=item.id, verdict="ratified")
        return "accepted"
    raise ValueError(f"Unknown merge decision: {decision!r}")
