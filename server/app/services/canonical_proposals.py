"""PR1 canonical proposal architecture (pivot team 1, precision).

Diagnosis (c38, GL): precision was capped by proposal *shape*, not
judge tuning. One facet was asserted on many surfaces at once --
deterministic texture structure + schedule-suffixed routine twin +
ask_pipeline card + structure_merge card + ratified entity +
life-area -- and every surface counted as a proposal while only
one could match. Oracle ceiling .369 with junk perfectly removed.

This module is the deterministic half of the arm-B-shaped rebuild:

- Raw-slice re-derivation: the model re-derives the whole canonical
  set from raw evidence slices (see ``build_canonical_prompt`` in
  model_layer; no L2 texture seed anchoring it), nightly.
- One canonical proposal per identity, across kinds: a project
  worked on at set times and its schedule-suffixed routine twin are
  ONE proposal. Identity is resolved here, deterministically, at
  proposal time -- not by minting merge/ask cards for the user to
  adjudicate duplicates the system created.
- Calibrated abstention: ``guessing`` never cards; ``possible``
  cards only with multi-ref support, else it becomes an ask.
  Uncertain identity (two people, namesakes) is never merged here.
- Correction ledger: ratified labels/kinds stick (re-derivation
  must not rename/re-kind them), rejected labels never re-propose,
  corrected labels win. Silence ratifies nothing: a pending or
  dismissed proposal is not a correction in either direction.

Deterministic walls are untouched: provenance/GK held-pile wall,
privacy partitions, sensitive screen, ledger and revocation all
live in the packet builder / card minting paths this feeds. Held
or unprovenanced evidence never enters the packet, so it cannot
egress via re-derivation either. This module only decides which
model proposals become the single canonical card per identity.

PR2 wires this into the nightly product path (``run_nightly``):
the model re-derives from the raw-slice packet (held/sensitive
evidence already excluded by the packet builder), this module
canonicalizes the result against the correction ledger, thin
abstentions become asks, and deterministic twins of a canonical
proposal are withdrawn into it instead of standing beside the
model card as duplicate surfaces judged nightly. Life-area echo
is deliberately not folded (product call pending).
"""
from __future__ import annotations

import re

CONFIDENCE_RANK = {"certain": 0, "likely": 1, "possible": 2,
                   "guessing": 3}
# Demotion reasons that are calibrated abstention: thin signal
# becomes an ask, never a card and never silent junk removal.
ABSTAIN_REASONS = frozenset({"abstain_guessing",
                             "abstain_possible_thin"})
# Product correction statuses that bind re-derivation. Pending /
# dismissed are silence (the user decided nothing) and bind
# nothing in either direction.
_BINDING_VERDICTS = {"accepted": "accepted", "rejected": "rejected",
                     "corrected": "corrected"}


def ledger_corrections(corrections: list[dict] | None) -> list[dict]:
    """Map product card statuses to the correction ledger.

    Only an explicit user verdict binds: accepted freezes the
    label/kind, rejected never returns. Pending/dismissed rows
    are dropped here so silence can never masquerade as either.
    """
    out = []
    for c in corrections or []:
        verdict = _BINDING_VERDICTS.get(
            str(c.get("verdict") or "").casefold())
        if verdict and c.get("label"):
            out.append({"kind": c.get("kind"), "label": c.get("label"),
                        "verdict": verdict})
    return out
# Kind preference when one identity is proposed under several kinds:
# the durable facet kind wins over its schedule/place restatement.
KIND_PREFERENCE = {"role": 0, "project": 1, "people": 2, "place": 3,
                   "routine": 4, "other": 5}
MAX_CANONICAL = 18

_STOP = {"the", "a", "an", "at", "of", "for", "and", "with", "in",
         "on", "to"}
# Schedule/app/place suffixes deterministic detectors append after
# "·" ("Acme Client · Mon/Tue 19:44-23:45 · Place 6811 · Figma").
_SUFFIX_SPLIT = re.compile(r"\s*[·|]\s*")
_TRAILING_KIND_WORD = re.compile(
    r"\s+(routine|meeting|session|sessions|work block|block)$",
    re.IGNORECASE)
_HASH_PLACE = re.compile(r"^place\s+[0-9a-f]{4,}$", re.IGNORECASE)


def core_label(label: str | None) -> str:
    """Label with detector suffixes stripped: the facet's own name."""
    text = " ".join(str(label or "").split())
    head = _SUFFIX_SPLIT.split(text)[0].strip() if text else ""
    head = _TRAILING_KIND_WORD.sub("", head).strip()
    return head or text


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(t for t in re.findall(r"[a-z0-9]+", text.casefold())
                 if t not in _STOP)


def identity_key(kind: str | None, label: str | None) -> tuple:
    """Cross-kind identity: same core name = same facet, except
    people, where identity is the full name and never merges with
    a non-person facet or a namesake."""
    core = core_label(label)
    toks = _tokens(core)
    if (kind or "").casefold() in ("people", "person", "person_circle"):
        return ("people", toks)
    return ("facet", toks)


def _is_texture(kind: str, label: str) -> bool:
    """GL texture floor, proposal-time: hash places and digit
    handles name nothing the user could ratify."""
    head = core_label(label)
    if not head or _HASH_PLACE.match(head):
        return True
    if kind in ("people", "person") and " " not in head and any(
            ch.isdigit() for ch in head):
        return True
    try:
        from app.services.inference import texture_shape
    except Exception:  # pragma: no cover - standalone measure use
        return False
    return bool(texture_shape(
        "person" if kind == "people" else kind, label))


def _support(entry: dict) -> int:
    refs = entry.get("evidence") or entry.get("evidence_refs") or []
    return len({str(r) for r in refs})


def canonicalize_structures(
    structures: list[dict],
    *,
    corrections: list[dict] | None = None,
    max_canonical: int = MAX_CANONICAL,
) -> tuple[list[dict], list[dict]]:
    """One canonical proposal per identity; abstain, don't card junk.

    ``corrections`` is the ledger: dicts with kind/label/verdict in
    {accepted, rejected, corrected} (pending/dismissed are silence
    and bind nothing). Returns (kept, demoted) where demoted rows
    carry a reason; possible/guessing demotions are ask material,
    duplicates/texture/rejected are silent system-side resolution.
    """
    rejected_keys: set[tuple] = set()
    ratified: dict[tuple, dict] = {}
    for c in corrections or []:
        verdict = str(c.get("verdict") or "").casefold()
        key = identity_key(c.get("kind"), c.get("label"))
        if verdict == "rejected":
            rejected_keys.add(key)
        elif verdict in ("accepted", "corrected"):
            ratified[key] = c

    demoted: list[dict] = []
    by_identity: dict[tuple, dict] = {}
    for entry in structures or []:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "").casefold()
        label = " ".join(str(entry.get("label") or "").split())
        confidence = str(entry.get("confidence") or "").casefold()
        if not label or kind not in KIND_PREFERENCE:
            demoted.append({"kind": kind, "label": label,
                            "reason": "bad_kind_or_label"})
            continue
        if confidence not in CONFIDENCE_RANK:
            demoted.append({"kind": kind, "label": label,
                            "reason": "confidence_not_a_word"})
            continue
        key = identity_key(kind, label)
        if key in rejected_keys:
            demoted.append({"kind": kind, "label": label,
                            "reason": "correction_rejected"})
            continue
        if _is_texture(kind, label):
            demoted.append({"kind": kind, "label": label,
                            "reason": "texture_shape"})
            continue
        if confidence == "guessing":
            demoted.append({"kind": kind, "label": label,
                            "reason": "abstain_guessing"})
            continue
        if confidence == "possible" and _support(entry) < 2:
            demoted.append({"kind": kind, "label": label,
                            "reason": "abstain_possible_thin"})
            continue
        # Ratified identity sticks: keep the user's label/kind,
        # re-derivation only refreshes evidence/confidence.
        if key in ratified:
            entry = {**entry,
                     "kind": str(ratified[key].get("kind") or kind),
                     "label": str(ratified[key].get("label") or label)}
            kind = entry["kind"].casefold()
            label = entry["label"]
        candidate = {**entry, "kind": kind, "label": core_label(label)
                     if kind != "people" else label,
                     "confidence": confidence}
        existing = by_identity.get(key)
        if existing is None:
            by_identity[key] = candidate
            continue
        # Same identity, second surface: keep the better assertion
        # (confidence, then kind preference, then support) and fold
        # the loser's evidence into the winner. No merge card.
        def rank(e: dict) -> tuple:
            return (CONFIDENCE_RANK[e["confidence"]],
                    KIND_PREFERENCE[e["kind"]], -_support(e))

        winner, loser = ((candidate, existing)
                         if rank(candidate) < rank(existing)
                         else (existing, candidate))
        merged_refs = list(dict.fromkeys(
            [str(r) for r in (winner.get("evidence")
                              or winner.get("evidence_refs") or [])]
            + [str(r) for r in (loser.get("evidence")
                                or loser.get("evidence_refs") or [])]))
        winner = {**winner, "evidence": merged_refs[:5],
                  "aliases": sorted({loser["label"]}
                                    | set(winner.get("aliases") or []))}
        by_identity[key] = winner
        demoted.append({"kind": loser["kind"], "label": loser["label"],
                        "reason": "duplicate_identity_folded",
                        "into": winner["label"]})

    kept = sorted(
        by_identity.values(),
        key=lambda e: (CONFIDENCE_RANK[e["confidence"]],
                       KIND_PREFERENCE[e["kind"]], -_support(e)))
    if len(kept) > max_canonical:
        for extra in kept[max_canonical:]:
            demoted.append({"kind": extra["kind"],
                            "label": extra["label"],
                            "reason": "over_canonical_cap"})
        kept = kept[:max_canonical]
    return kept, demoted
