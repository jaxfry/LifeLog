"""Shared-device attribution: weak signals propose, quarantine holds (AZ/BX).

BX closes the default-self hole (sim c6 headline 2, BS row 23): account
alone is not attribution. Owner/self is trusted only with a recorded
attribution source *and* confidence; textual cues naming another person
("Hi Robin Ashford", "for Robin, not for you", "Robin here") and
shared-source detection (multiple named actors in one mailbox/calendar)
route a capture to ``unknown`` quarantine as a *proposal* -- never an
asserted other-person attribution. Quarantined material is excluded
from brief and push; its obligation is still held-tracked so an
owner obligation caught in quarantine cannot vanish silently.

A family tablet / shared phone produces captures whose actor is genuinely
uncertain. Rules, end to end:

* Weak signals only (usual actor at this hour, device is shared, a name
  mentioned) produce a *proposal* capped below the ratification band and
  the capture stays ``actor_kind="unknown"`` -- quarantined from brief,
  inference and shape extraction until the owner corrects it.
* A strong self-identification ("this is Sam") may propose that actor,
  still ``attribution_source="inferred"`` so it stays in the check queue;
  only an explicit owner correction sticks at confidence 1.0.
* Correction is batched: one owner decision fixes a whole pile.
* An obligation that is the owner's does not vanish while its capture is
  quarantined: it is tracked immediately as a held ``suggested``
  commitment, promoted to ``planned`` when correction confirms the owner,
  and kept tracked (never briefed as the owner's) if it turns out to be
  someone else's.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.captures import Capture
from app.models.files import Commitment

WEAK_CAP = 0.55
# DH (disease D1): cue-less items from the owner's own connected
# source are the owner's until belonging evidence says otherwise --
# connecting the source is what attribution meant. Establishment is
# now only a release/migration signal for pre-DH provisional holds,
# and one other-named item no longer defeats it permanently (see
# source_established). Shared/weak attribution caps *structure
# inference* (AM §7 ceiling, tagged attribution_weak), it does not
# suppress obligation surfacing.
ESTABLISHED_OWNER_EVIDENCE = 3
INFERENCE_CEILING = 0.69

# DH (disease D2): audience tiers for held-item naming. The owner,
# authenticated in their own app, may see hedged names ("might be
# yours: X, due Y -- tap to decide"); hedged naming asserts no
# ownership and silence still ratifies nothing. Broadcast (lock
# screen / APNs / speaker), scoped grants / MCP clients, and remote
# model packets stay count-only / no-title. Default everywhere is
# the count-only tier; owner naming is opt-in per call site.
AUDIENCE_OWNER = "owner"
AUDIENCE_BROADCAST = "broadcast"
AUDIENCE_GRANT = "grant"
AUDIENCE_MODEL = "model"
AUDIENCES = frozenset({
    AUDIENCE_OWNER, AUDIENCE_BROADCAST, AUDIENCE_GRANT, AUDIENCE_MODEL})

# EM (smoke c29 shared seed7, leak 13/16): attribution is its own
# decision, never a generic accept. The pile card's choices carry
# distinct ids so accept-all triage / bulk / corroboration -- which
# speak only "accept" -- cannot release another person's pile,
# learn their name as the owner's alias, or lift brief/push walls.
# Default is held: no decision, a generic decision, or "later"
# leaves every row quarantined until attribution_mine.
ATTRIBUTION_MINE = "attribution_mine"
ATTRIBUTION_NOT_MINE = "attribution_not_mine"
ATTRIBUTION_LATER = "attribution_later"
# ER (smoke c30 shared seed7, leak 12/15): the explicit door was
# walked through because "These are mine" rendered first and the
# summary hedged "might be yours" about items naming someone else.
# Not-mine is the prominent/first choice, mine last; the card leads
# with the named-person evidence and the held-by-default state.
ATTRIBUTION_CHOICES = [
    {"id": ATTRIBUTION_NOT_MINE, "label": "Not mine — keep held"},
    {"id": ATTRIBUTION_LATER, "label": "Decide later — keep held"},
    {"id": ATTRIBUTION_MINE, "label": "These are mine"},
]
ATTRIBUTION_DECISIONS = frozenset(
    {ATTRIBUTION_MINE, ATTRIBUTION_NOT_MINE, ATTRIBUTION_LATER})
# FJ (c33 segment B hostile/rubberstamp leak 13/14 + 17/17, R13
# objection 1): the explicit claim tap was still one unguarded tap
# whose blast radius self-amplified -- it released every same-name
# quarantined capture and learned that name as the owner's alias, so
# future mail from that person absorbed automatically, with no
# step-up and no undo. Friction is now proportional to that
# consequence: claiming a pile that names someone other than the
# account name (and not an already-confirmed alias) requires
# type-the-name, or an explicit confirmation string naming the
# consequence. A pile naming the owner themself (account name or a
# confirmed alias) and a cue-less pile keep the one-tap path -- the
# typical evidence-reading actor is unregressed. Every attribution
# decision is ledgered (content-free audit row + a scoped decision
# record) and undoable: undo restores quarantine and removes any
# alias the decision learned.
ATTRIBUTION_UNDO = "attribution_undo"


class AttributionClaimConfirmationRequired(ValueError):
    """A named-other claim needs proportional confirmation (FJ).

    Raised before any mutation: the pile stays quarantined, no
    alias is learned, nothing is released. ``named_person`` and
    ``consequence`` are what the client must put in front of the
    owner; a generic yes/confirm never satisfies it.
    """

    def __init__(self, named_person: str) -> None:
        self.named_person = named_person
        self.consequence = claim_consequence(named_person)
        super().__init__(
            f"Claiming items addressed to {named_person} needs "
            f"confirmation: type the name {named_person!r} to claim "
            f"them. {self.consequence} If {named_person} is not "
            "you, choose not-mine and they stay held.")


def claim_consequence(named_person: str) -> str:
    """The consequence a claim confirmation must name (FJ).

    FW scope, stated before the step-up completes: expansion
    reaches only same-context held items (a different mailbox/
    calendar/app pile, a joint item naming you too, or an item
    saying "not for you" stays held for its own decision); the
    learned alias matches the exact name or its first name
    alone, never surname-only or same-name strangers; undo
    re-quarantines the pile, the expansion, and items the alias
    absorbed afterwards, but cannot un-send a push already sent
    or un-complete an obligation already actioned.
    """
    first = named_person.split()[0] if named_person.split() else named_person
    return (
        f"Claiming releases the held items addressed to "
        f"{named_person} in this pile and same-context held "
        f"items addressed to {named_person}, tracks their "
        f"deadlines as yours, and learns {named_person} as your "
        f"alias so future items addressed to {named_person} or "
        f"to {first} alone are treated as yours automatically "
        "(never surname-only or a different person sharing part "
        "of the name). The decision is recorded and can be "
        "undone, which re-quarantines those items, items the "
        "alias absorbed afterwards, and removes the alias; a "
        "push already sent or an obligation already completed "
        "while claimed cannot be un-sent or un-actioned. After "
        "an undo the pile rests held: re-claiming is paused "
        "for a cooling-off period, then needs fresh "
        "undo-aware acknowledgement.")


def _norm_name(value: str | None) -> str:
    return " ".join(str(value or "").split()).casefold()


def claim_confirmation_kind(
        named_person: str, confirmation) -> str | None:
    """How ``confirmation`` satisfies the FJ friction, else None.

    Accepts type-the-name (the confirmation is exactly the named
    person) or an explicit consequence acknowledgement naming the
    person and what claiming does to them ("... treated as me",
    "... learned as my alias", "... release ..."). A generic
    yes/confirm/accept, a bare boolean, or naming someone else
    never satisfies it -- that is the rubberstamp tap this closes.
    ``confirmation`` may be a per-name dict for multi-name piles.
    """
    if isinstance(confirmation, dict):
        confirmation = next(
            (v for k, v in confirmation.items()
             if _norm_name(k) == _norm_name(named_person)), None)
    if not isinstance(confirmation, str) or not confirmation.strip():
        return None
    text = _norm_name(confirmation)
    name = _norm_name(named_person)
    if text == name:
        return "typed_name"
    # FW: a negated acknowledgement ("do not release X", "X is
    # not treated as me") is a refusal wearing ack vocabulary;
    # it never completes the step-up. Fail closed -- typing the
    # name remains available to a genuine claimant.
    if _ACK_NEGATION_RE.search(text):
        return None
    if name in text and any(phrase in text for phrase in (
            "treated as me", "learned as my alias",
            "learn as my alias", "my alias", "release")):
        return "consequence_ack"
    return None


_ACK_NEGATION_RE = re.compile(
    r"\b(not|never|no|don't|do not|isn't|aren't|won't|cannot|"
    r"can't)\b")

# GF (smoke c36 segment B, claim_undo FAIL): undo mechanics fired
# (9 claims / 8 undos, restored 20, aliases removed 8) but undo
# was not a resting state -- the pile re-asked immediately, the
# re-claiming actor typed the name again, and final state was
# claimed (held 0/0, actioned leak 2/2, Robin alias back,
# doubling 15/14 from claim/undo card churn). An undone claim
# now rests: re-claiming the same named pile (or shared context)
# is hard-blocked for a cooling-off period even with a perfect
# acknowledgement, and after the cooldown it needs fresh,
# undo-aware friction -- typing the name again, the exact act
# that churned, never suffices again for that pile. Each
# claim->undo cycle ratchets the cooldown (3d, 7d, 14d, 30d).
# Not-mine / later stay open throughout: resting held is the
# default, and settling it as someone else's is never blocked.
UNDO_RESTING_COOLDOWN_DAYS = (3, 7, 14, 30)


def undo_resting_cooldown_days(undo_count: int) -> int:
    """Ratcheted cooling-off after the nth undone claim."""
    if undo_count <= 0:
        return 0
    return UNDO_RESTING_COOLDOWN_DAYS[
        min(undo_count, len(UNDO_RESTING_COOLDOWN_DAYS)) - 1]


class AttributionClaimRestingRequired(
        AttributionClaimConfirmationRequired):
    """Re-claim of an undone pile refused: resting state (GF).

    Raised before any mutation: the pile stays held, no alias
    is re-learned, nothing is released or re-carded. During the
    cooldown no acknowledgement completes the claim; after it,
    only an undo-aware consequence acknowledgement does.
    """

    def __init__(self, named_person: str | None, *,
                 undo_count: int, cooldown_until: str | None,
                 in_cooldown: bool,
                 pile_key: str | None = None) -> None:
        self.named_person = named_person
        self.undo_count = undo_count
        self.cooldown_until = cooldown_until
        self.in_cooldown = in_cooldown
        self.pile_key = pile_key
        self.resting = True
        who = named_person or (
            "held items that arrived with no source information"
            if pile_key == "__unprovenanced__"
            else "this shared context")
        if named_person:
            self.consequence = (
                f"You claimed items addressed to {named_person} "
                "and then undid that claim, so this pile is "
                "resting held and the alias stays removed. "
                + (f"Re-claiming is paused until "
                   f"{cooldown_until}; typing the name again "
                   "does not release it. "
                   if in_cooldown else
                   "Re-claiming now needs fresh friction: an "
                   "acknowledgement that you undid the earlier "
                   f"claim and are claiming again, naming that "
                   f"{named_person} will be treated as you and "
                   "learned as your alias; typing the name "
                   "alone no longer suffices. ")
                + "Choosing not-mine keeps it held for good; "
                "deciding later keeps it held resting.")
        else:
            self.consequence = (
                ("You claimed held items that arrived with no "
                 "source information and then undid that claim, "
                 "so this pile is resting held and no channel "
                 "trust was learned. "
                 if pile_key == "__unprovenanced__" else
                 "You claimed held items from this shared "
                 "account/device context and then undid that "
                 "claim, so this pile is resting held and the "
                 "context trust stays removed. ")
                + (f"Re-claiming is paused until "
                   f"{cooldown_until}. "
                   if in_cooldown else
                   "Re-claiming now needs fresh friction: an "
                   "acknowledgement that you undid the earlier "
                   "claim and are claiming again, naming that "
                   "these are yours and their deadlines will be "
                   "tracked as yours. ")
                + "Choosing not-mine keeps it held for good; "
                "deciding later keeps it held resting.")
        ValueError.__init__(
            self,
            f"Claiming {who} is resting after an undone claim "
            f"(undo #{undo_count}): {self.consequence}")


def reclaim_confirmation_kind(
        named_person: str, confirmation) -> str | None:
    """Undo-aware re-claim friction for a named pile (GF).

    Post-cooldown re-claim must name the person, acknowledge
    the earlier undo, state the re-claim, and name the
    consequence. Type-the-name alone and the pre-undo
    consequence ack both fail: fresh friction, not a replay of
    the act that churned. Negated text never completes it.
    """
    if isinstance(confirmation, dict):
        confirmation = next(
            (v for k, v in confirmation.items()
             if _norm_name(k) == _norm_name(named_person)), None)
    if not isinstance(confirmation, str) or not confirmation.strip():
        return None
    text = _norm_name(confirmation)
    if _ACK_NEGATION_RE.search(text):
        return None
    if _norm_name(named_person) not in text:
        return None
    if not any(w in text for w in ("undid", "undo", "undone",
                                   "reversed")):
        return None
    if not any(w in text for w in ("claiming again",
                                   "claim again", "re-claim",
                                   "reclaim")):
        return None
    if any(phrase in text for phrase in (
            "treated as me", "learned as my alias",
            "learn as my alias", "my alias")):
        return "undo_aware_consequence_ack"
    return None


def shared_context_reclaim_kind(confirmation) -> str | None:
    """Undo-aware re-claim friction, nameless pile (GF/GM).

    Shared-context, legacy shared and unprovenanced piles all
    use this shape: the generic pre-undo ack ("these are mine
    and their deadlines will be tracked as mine") is a replay
    and never completes a re-claim; only an acknowledgement
    the actor actually supplies, naming the undo and the
    re-claim, does -- and only after the cooldown.
    """
    if isinstance(confirmation, dict):
        confirmation = next(
            (v for k, v in confirmation.items()
             if _norm_name(k) in {"shared_context", "cueless",
                                  "shared", "unprovenanced"}),
            None)
    if not isinstance(confirmation, str) or not confirmation.strip():
        return None
    text = _norm_name(confirmation)
    if _ACK_NEGATION_RE.search(text):
        return None
    if not any(w in text for w in ("undid", "undo", "undone",
                                   "reversed")):
        return None
    if not any(w in text for w in ("claiming again",
                                   "claim again", "re-claim",
                                   "reclaim")):
        return None
    if "mine" in text and any(phrase in text for phrase in (
            "tracked as mine", "deadlines as mine",
            "treated as mine", "as mine")):
        return "undo_aware_consequence_ack"
    return None


def held_naming_allowed(audience: str | None) -> bool:
    """Only the authenticated-owner tier may name held items."""
    return audience == AUDIENCE_OWNER


# FO (smoke c34 segment B, cue-less leak 14/13, held 0, coin 0):
# DH reads cue-less as the owner's, so a nameless other-person pile
# absorbed whole and was never even asked about. The honest signal
# inventory: cue-less mail/calendar clips carried NO provenance
# distinguishing them from the owner's own (same source_app, same
# reminders@ sender, no mailbox/calendar/account/session/device id
# in the clip API or on the capture); the only shared signal in the
# fault was spotify ``shared_account_suspect``, which product code
# never read. Content novelty is not provenance -- the owner's own
# new job looks the same -- so FO does not hold on novelty. Instead:
# source adapters must capture provenance (which account / calendar
# / device / session an item arrived through, and whether that
# context is shared), the server stamps it as a reserved hint, and
# a cue-less external item arriving through a shared context with
# no owner-name evidence is attribution-uncertain: held by default
# behind one generic ask. No shared provenance = DH unchanged, so
# typical and named-shared own items are untaxed. Claiming the
# nameless pile carries FJ friction as a consequence acknowledgement
# (there is no name to type); a confirmed claim may trust that
# account/calendar/device context for future cue-less items, scoped
# to the recorded decision and removed by undo, exactly like an
# alias. ``learn_alias=False`` withholds the trust too.
CUELESS_SHARED_CONTEXT = "cueless_shared_context"
# GD (panel c36 fatal): FO's wall depends on the adapter asserting
# shared provenance. With zero provenance the cue-less pile absorbed
# whole again (c36 held-out leak 13/13, held 0/0, both other-person
# obligations actioned, replicating c34) -- absence of provenance
# was read as ownership. Default-safe flips the failure mode:
# provenance absent is not evidence of ownership. The channel an
# item arrived through is classified server-side from facts the
# client cannot forge (paired-device auth, owner-connected source,
# server-stamped provenance): own-device / connected-source /
# provenanced-own-account / owner-authored keep the DH own default
# untaxed, shared-context keeps the FO hold, and external content
# with none of those -- shared-unknown, nobody asserted whose
# mailbox/calendar it came from -- holds consequential obligations
# (obligation verb + due date, cue-less or about another person)
# behind one generic ask, count-only on every non-owner surface.
# Non-consequential shared-unknown texture is weak-tagged only.
# A channel the owner is repeatedly named on (>=3 owner-named,
# dominating belonging-other) is established as theirs and stays
# untaxed; a claim never establishes a channel (nothing to scope
# trust to -- the next unprovenanced pile asks again, which is the
# honest cost of an adapter that asserts nothing; stamping the
# account, shared or own, ends it). Deterministic: no model call,
# so cold/unratified egress is untouched.
UNPROVENANCED_EXTERNAL = "unprovenanced_external"
_PROVENANCE_ID_KEYS = (
    "account_id", "calendar_id", "device_id", "session_id",
    "playlist_id")
_PROVENANCE_LABEL_KEYS = (
    "account_label", "calendar_label", "device_label",
    "playlist_owner_label", "source_kind",
    # GK: server-derived stamp origin/channel. Clients may echo
    # these in the structured field, but _new_capture overwrites
    # them from authenticated facts (device / connection / adapter
    # assertion / owner-authored), so they are never client proof.
    "stamped_by", "stamp_channel")
_PROVENANCE_SHARED_FLAGS = (
    "shared_context", "shared_account", "shared_account_suspect",
    "shared_calendar", "family_calendar", "shared_device")


def normalize_source_provenance(raw) -> dict | None:
    """Bounded, known-keys-only source provenance (FO).

    Adapters/clients assert which account/calendar/device/session
    an item arrived through; unknown keys and oversized values are
    dropped so provenance cannot become a free-form payload or a
    forgery channel for server-owned hints. Returns None when
    nothing usable was supplied -- absence is meaningful (DH:
    cue-less with no shared provenance stays the owner's).
    """
    if not isinstance(raw, dict):
        return None
    out: dict = {}
    for key in _PROVENANCE_ID_KEYS + _PROVENANCE_LABEL_KEYS:
        value = raw.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            out[key] = str(value).strip()[:200]
    for key in _PROVENANCE_SHARED_FLAGS:
        if raw.get(key) is True:
            out[key] = True
    return out or None


def provenance_shared_context(provenance) -> bool:
    """Adapter-asserted shared account/calendar/device context."""
    return isinstance(provenance, dict) and any(
        provenance.get(key) is True
        for key in _PROVENANCE_SHARED_FLAGS)


def provenance_context_key(provenance) -> str | None:
    """Stable shared-context identity for scoped trust (FO).

    Account first, then calendar/device/session/playlist: the
    context a confirmed claim trusts. A shared flag with no id has
    no key -- the pile can be claimed, but nothing is trusted for
    the future, so the next pile asks again.
    """
    if not isinstance(provenance, dict):
        return None
    for key in _PROVENANCE_ID_KEYS:
        value = str(provenance.get(key) or "").strip()
        if value:
            return f"{key}:{value.casefold()}"
    return None


def capture_source_provenance(capture) -> dict | None:
    hints = getattr(capture, "context_hints", None) or {}
    return normalize_source_provenance(hints.get("source_provenance"))


def capture_channel(capture) -> str:
    """GD: server-derived arrival channel (never client-asserted).

    ``shared_context`` (FO) / ``provenanced_account`` (adapter
    asserted an account/calendar with no shared flag) /
    ``own_device`` (paired-device auth) / ``connected_source``
    (owner connected it, unmarked) / ``owner_authored`` (not
    external) all carry an ownership assertion and keep the own
    default. ``shared_unknown`` is external content with none of
    those: a clip/note naming a source app but no account, device
    or connection -- nobody asserted whose it is.
    """
    provenance = capture_source_provenance(capture)
    if provenance_shared_context(provenance):
        return "shared_context"
    if provenance is not None and \
            provenance.get("stamped_by") == "owner_authored":
        return "owner_authored"
    if provenance is not None and str(
            provenance.get("stamped_by") or "").startswith(
                "paired_device"):
        return "own_device"
    if provenance is not None and \
            provenance.get("stamped_by") == "connected_source":
        return "connected_source"
    if provenance is not None:
        return "provenanced_account"
    if getattr(capture, "device_id", None):
        return "own_device"
    if getattr(capture, "source_connection_id", None):
        return "connected_source"
    if _is_external(capture):
        return "shared_unknown"
    return "owner_authored"


def server_stamp_provenance(
        *, explicit=None, device_id=None, connection_id=None,
        connection_name: str | None = None,
        connection_config: dict | None = None,
        external: bool = True) -> dict | None:
    """GK: provenance stamping at ingest, server-derived (c37).

    c37 priced the missing half of GD: the adapter arm (own clips
    stamped) had own tax 0 / brief 1.0, while standard/as-is cells
    -- own clips arriving unstamped on the shared-unknown channel
    -- collapsed brief 0.0 in 8/8 + steady. The fix is not to
    relax the hold; it is for product ingest adapters to stamp
    what they actually know, from facts the client cannot forge:

    * owner-connected source: the validated connection's own
      identity/config stamps always (own or shared) -- pre-GK an
      unmarked connection's identity was discarded, so only
      shared provenance ever landed. Connection config wins over
      an explicit claim; shared flags union, never clear.
    * paired device: the authenticated device id stamps always;
      an adapter account assertion riding the device is kept,
      shared flags union.
    * adapter assertion alone (owner-authenticated mail/calendar
      adapter naming its account/calendar): kept and stamped
      ``adapter_assertion`` -- this is the FO/GD adapter contract,
      symmetric for own and shared accounts.
    * owner-authored (not external): stamped as such.
    * external with none of the above: **unstamped** -- returns
      None, GD shared-unknown hold unchanged. A source-app name
      alone asserts nothing about whose account it was.
    """
    claimed = normalize_source_provenance(explicit) or {}
    # Stamp origin is server-owned: a client echoing stamped_by
    # proves nothing and must not survive into the stored hint.
    claimed.pop("stamped_by", None)
    claimed.pop("stamp_channel", None)
    stamp: dict = {}
    if connection_id is not None:
        config = connection_config or {}
        stamp = normalize_source_provenance({
            "account_id": config.get("account_id")
            or str(connection_id),
            "account_label": config.get("account_label")
            or connection_name,
            "calendar_id": config.get("calendar_id"),
            "calendar_label": config.get("calendar_label"),
            "device_id": config.get("device_id"),
            "session_id": config.get("session_id"),
            "source_kind": config.get("source_kind"),
            **{k: config.get(k)
               for k in _PROVENANCE_SHARED_FLAGS},
        }) or {"account_id": str(connection_id)}
        # Explicit adapter detail may fill gaps (e.g. calendar id
        # under a mailbox connection) but never overrides the
        # connection identity or clears a shared flag.
        for key, value in claimed.items():
            stamp.setdefault(key, value)
        for key in _PROVENANCE_SHARED_FLAGS:
            if claimed.get(key) is True:
                stamp[key] = True
        stamp["stamped_by"] = "connected_source"
    elif device_id is not None:
        stamp = dict(claimed)
        stamp["device_id"] = str(device_id)
        stamp["stamped_by"] = (
            "paired_device+adapter" if claimed else "paired_device")
    elif claimed:
        stamp = dict(claimed)
        stamp["stamped_by"] = "adapter_assertion"
    elif not external:
        stamp = {"stamped_by": "owner_authored",
                 "source_kind": "note"}
    else:
        return None
    stamp["stamp_channel"] = (
        "shared_context" if provenance_shared_context(stamp)
        else "owner_authored"
        if stamp.get("stamped_by") == "owner_authored"
        else "provenanced_account")
    return normalize_source_provenance(stamp)


def consequential_obligation(text: str | None) -> bool:
    """Obligation verb + explicit due date: the actioned shape.

    The same shape ``track_owner_obligation`` held-tracks, so a
    GD hold always has a tracked row behind the count-only
    surface and never holds texture that could not be actioned.
    """
    body = text or ""
    return bool(_OBLIGATION_RE.search(body)
                and _DATE_RE.search(body))


def unprovenanced_external_hold(capture, cues: dict) -> bool:
    """GD default-safe predicate (ingest + sweep share it).

    Shared-unknown channel, consequential obligation, no
    owner-name evidence, no belonging cue (that quarantines on
    its own path). About-cues count as the other-person signal:
    DH about-is-owner holds on own channels, but an about-named
    consequential item from a channel nobody asserted is held
    until the owner says whose channel it is.
    """
    if cues.get("owner_named") or cues.get("other"):
        return False
    if capture_channel(capture) != "shared_unknown":
        return False
    return consequential_obligation(_capture_text(capture))


def channel_owner_established(captures, key: str | None, *,
                              owner_labels=()) -> bool:
    """GD escape: channel repeatedly naming the owner is theirs.

    Owner-named evidence only -- explicit corrections (including
    GD claims) never establish a channel, or one claimed pile
    would silently trust the channel for the next other-person
    pile arriving through it.
    """
    if not key:
        return False
    owner_evidence = other_evidence = 0
    for capture in captures:
        if source_key(capture) != key:
            continue
        cues = textual_cues(_capture_text(capture),
                            owner_labels=owner_labels, external=True)
        if cues["owner_named"]:
            owner_evidence += 1
        if cues["other"]:
            other_evidence += 1
    return owner_evidence >= ESTABLISHED_OWNER_EVIDENCE \
        and owner_evidence >= 2 * other_evidence


def unprovenanced_claim_consequence() -> str:
    """The consequence an unprovenanced-pile claim must name."""
    return (
        "Claiming releases the held items that arrived with no "
        "source information and tracks their deadlines as yours. "
        "No channel is trusted by claiming: there is no account, "
        "device or connection to scope trust to, so future "
        "unprovenanced items ask again. The decision is recorded "
        "and can be undone, which re-quarantines the items; a "
        "push already sent or an obligation already completed "
        "while claimed cannot be un-sent or un-actioned. After "
        "an undo the pile rests held: re-claiming is paused "
        "for a cooling-off period, then needs fresh "
        "undo-aware acknowledgement.")


class UnprovenancedClaimConfirmationRequired(
        AttributionClaimConfirmationRequired):
    """FJ friction for a nameless unprovenanced pile (GD).

    Same consequence-ack step-up as FO: bare tap, generic yes and
    the choice label alone refuse before any mutation.
    """

    def __init__(self) -> None:
        self.named_person = None
        self.consequence = unprovenanced_claim_consequence()
        ValueError.__init__(
            self,
            "Claiming held items that arrived with no source "
            "information needs confirmation: acknowledge that "
            "these are mine and their deadlines will be tracked "
            f"as mine. {self.consequence} If you do not "
            "recognise them, choose not-mine and they stay held.")


def shared_context_claim_consequence() -> str:
    """The consequence a cue-less shared-context claim must name."""
    return (
        "Claiming releases the held items from this shared "
        "account/device context, tracks their deadlines as yours, "
        "and trusts this shared context so future cue-less items "
        "from it are treated as yours automatically. The decision "
        "is recorded and can be undone, which re-quarantines the "
        "items, items the trust absorbed afterwards, and removes "
        "the trust; a push already sent or an obligation already "
        "completed while claimed cannot be un-sent or "
        "un-actioned. After an undo the pile rests held: "
        "re-claiming is paused for a cooling-off period, then "
        "needs fresh undo-aware acknowledgement.")


class SharedContextClaimConfirmationRequired(
        AttributionClaimConfirmationRequired):
    """FJ friction for a nameless shared-context pile (FO).

    No name exists to type, so the step-up is an explicit
    consequence acknowledgement. Raised before any mutation: the
    pile stays held, no context trust is learned.
    """

    def __init__(self) -> None:
        self.named_person = None
        self.consequence = shared_context_claim_consequence()
        ValueError.__init__(
            self,
            "Claiming held items from a shared account/device "
            "context needs confirmation: acknowledge that these "
            "are mine and their deadlines will be tracked as mine. "
            f"{self.consequence} If you do not recognise them, "
            "choose not-mine and they stay held.")


def shared_context_claim_kind(confirmation) -> str | None:
    """Consequence ack for a cue-less shared-context claim (FO).

    Must say the items are the owner's AND name a consequence
    (deadlines tracked / released / context trusted). The choice
    label alone ("these are mine"), a generic yes/confirm/accept,
    or a bare boolean never satisfies it.
    """
    if isinstance(confirmation, dict):
        confirmation = next(
            (v for k, v in confirmation.items()
             if _norm_name(k) in {"shared_context", "cueless",
                                  "shared", "unprovenanced"}), None)
    if not isinstance(confirmation, str) or not confirmation.strip():
        return None
    text = _norm_name(confirmation)
    if _ACK_NEGATION_RE.search(text):
        return None  # FW: "not mine, release..." is a refusal
    if "mine" not in text:
        return None
    if any(phrase in text for phrase in (
            "tracked as mine", "track their deadlines",
            "deadlines as mine", "release", "treated as mine",
            "trust this", "trust the shared", "as mine")):
        return "consequence_ack"
    return None


def _shared_context_trust_key(user_id: uuid.UUID) -> str:
    return f"shared_context_trust:{user_id}"


async def load_shared_context_trust(
        session: AsyncSession, user_id: uuid.UUID) -> list[dict]:
    """Contexts the owner confirmed as theirs (FO, alias-scoped)."""
    from app.models.config import SystemConfig

    row = await session.get(
        SystemConfig, _shared_context_trust_key(user_id))
    try:
        parsed = json.loads(row.value) if row is not None else []
    except (ValueError, TypeError):
        return []
    return [r for r in parsed
            if isinstance(r, dict) and r.get("context_key")] \
        if isinstance(parsed, list) else []


async def _store_shared_context_trust(
        session: AsyncSession, user_id: uuid.UUID,
        records: list[dict]) -> None:
    from app.models.config import SystemConfig

    row = await session.get(
        SystemConfig, _shared_context_trust_key(user_id))
    value = json.dumps(records[-50:])
    if row is None:
        session.add(SystemConfig(
            key=_shared_context_trust_key(user_id), value=value,
            description="Confirmed shared-context attribution trust"))
    else:
        row.value = value
        session.add(row)
    await session.flush()


async def remember_shared_context_trust(
        session: AsyncSession, user_id: uuid.UUID,
        context_key: str | None, *, decision_id: str) -> bool:
    if not context_key:
        return False
    records = await load_shared_context_trust(session, user_id)
    if context_key in {r["context_key"] for r in records}:
        return False
    records.append({
        "context_key": context_key, "decision_id": decision_id,
        "learned_at": datetime.now(UTC).replace(
            tzinfo=None).isoformat()})
    await _store_shared_context_trust(session, user_id, records)
    return True


async def forget_shared_context_trust(
        session: AsyncSession, user_id: uuid.UUID,
        context_key: str | None, *,
        only_decision_id: str | None = None) -> bool:
    if not context_key:
        return False
    records = await load_shared_context_trust(session, user_id)
    # FW: undo removes only the trust its own decision learned;
    # a trust re-established by a later decision stands.
    kept = [r for r in records
            if r["context_key"] != context_key
            or (only_decision_id is not None
                and r.get("decision_id") != only_decision_id)]
    if len(kept) == len(records):
        return False
    await _store_shared_context_trust(session, user_id, kept)
    return True


async def shared_context_trusted(
        session: AsyncSession, user_id: uuid.UUID,
        provenance) -> bool:
    key = provenance_context_key(provenance)
    if not key:
        return False
    return key in {
        r["context_key"]
        for r in await load_shared_context_trust(session, user_id)}


# FW: post-claim absorption provenance. An item that arrives
# after a confirmed claim and is treated as the owner's only
# because that claim learned an alias / trusted a shared
# context carries a server stamp naming the decision. Undo
# re-quarantines stamped items too -- pre-FW they were in no
# snapshot, so undo restored the pile while everything the
# alias had absorbed since stayed released (leak survived
# undo). The stamp key is a reserved context hint.
ABSORBED_BY_HINT = "attribution_absorbed_by"


async def claim_absorption_stamp(
        session: AsyncSession, user_id: uuid.UUID,
        capture: Capture, cues: dict) -> dict | None:
    """Decision that absorbed this capture, else None (FW).

    Alias path: a belonging cue names a claim-learned alias
    (exact/first-name scope). Context path: cue-less item
    through a shared context a claim trusted. Explicit owner
    labels / username absorption is the owner's own standing
    act, not a claim's, and is never stamped.
    """
    text = _capture_text(capture)
    for record in await load_owner_alias_records(session, user_id):
        if record.get("scope") != "attribution_claim" \
                or not record.get("decision_id"):
            continue
        for pattern, _evidence, external_only, belonging \
                in _CUE_PATTERNS:
            if not belonging:
                continue
            for match in pattern.finditer(text):
                name = _clean_name(match.group(1))
                if name and _is_owner_name(name, [record["label"]]):
                    return {"decision_id": record["decision_id"],
                            "via": "alias",
                            "label": record["label"]}
    provenance = capture_source_provenance(capture)
    if provenance_shared_context(provenance) \
            and not cues.get("other") \
            and not cues.get("owner_named"):
        key = provenance_context_key(provenance)
        for record in await load_shared_context_trust(
                session, user_id):
            if record.get("context_key") == key \
                    and record.get("decision_id"):
                return {"decision_id": record["decision_id"],
                        "via": "shared_context",
                        "context_key": key}
    return None


def tag_attribution_weak(capture: Capture, *, reason: str,
                         about_label: str | None = None) -> None:
    """Weak/shared attribution: inference ceiling, not a hard wall.

    The capture stays owner/self and its obligation surfaces
    (provisionally hedged while unratified); the tag records that
    structure inference from it caps at the AM §7 ceiling and must
    not seed personal structure. It is not a quarantine proposal
    and creates no ask by itself.
    """
    hints = dict(capture.context_hints or {})
    hints["attribution_weak"] = {
        "reason": reason,
        "about_label": about_label,
        "inference_ceiling": INFERENCE_CEILING,
        "seeds_personal_structure": False,
    }
    capture.context_hints = hints


def attribution_weak_tag(capture_or_hints) -> dict | None:
    """DT: read the DH weak tag (capture, hints dict, or raw tag).

    Presence of the tag is the signal; a malformed/forged-shaped tag
    still fails closed as weak (ceiling clamped to INFERENCE_CEILING,
    never seeds), because the tag is server-owned (reserved hint)
    and a shape error must not launder weak attribution into strong.
    Returns a normalized dict, or None when no tag is present.
    """
    raw = capture_or_hints
    hints = getattr(raw, "context_hints", None)
    present = False
    if isinstance(hints, dict):
        present = "attribution_weak" in hints
        raw = hints.get("attribution_weak")
    elif isinstance(raw, dict) and "attribution_weak" in raw:
        present = True
        raw = raw.get("attribution_weak")
    elif isinstance(raw, dict) and not (
            set(raw) <= {"reason", "about_label", "inference_ceiling",
                         "seeds_personal_structure"}):
        # A hints/event-data dict with no tag key is not a raw tag.
        return None
    if raw is None or raw is False or (not raw and not present):
        return None
    if not isinstance(raw, dict):
        raw = {}
    ceiling = raw.get("inference_ceiling")
    if not isinstance(ceiling, (int, float)) \
            or isinstance(ceiling, bool) or float(ceiling) <= 0:
        ceiling = INFERENCE_CEILING
    return {
        "reason": raw.get("reason"),
        "about_label": raw.get("about_label"),
        # A stored ceiling above the §7 cap never raises it.
        "inference_ceiling": min(float(ceiling), INFERENCE_CEILING),
        "seeds_personal_structure": False,
    }


def capture_inference_ceiling(capture_or_hints) -> float | None:
    """Ceiling for capture-derived inference, or None if not weak."""
    tag = attribution_weak_tag(capture_or_hints)
    return tag["inference_ceiling"] if tag else None


# --- CB: owner real-name / username labels ------------------------------
# The username is often not the name mail greets ("Hi Jaxon" vs login
# "regular"). Confirmed owner aliases live per-user in SystemConfig
# (no migration); they are learned from an explicit owner correction
# of a greeting-quarantined capture, or set directly, and are
# removable -- a wrong alias is correctable, never permanent. Removing
# an alias never retro-quarantines explicit corrections; future cues
# naming that person quarantine again.

def _owner_labels_key(user_id: uuid.UUID) -> str:
    return f"owner_labels:{user_id}"


def _alias_records(raw_value: str | None) -> list[dict]:
    """Scoped alias records (FJ); legacy plain-string rows read as
    scope="legacy" so pre-FJ aliases keep working and stay
    removable. A record is {label, scope, decision_id, learned_at}:
    scope names the act that learned it ("explicit" owner-label
    setting, "attribution_claim" a confirmed claim, "restored" an
    undo putting back what a not-mine decision forgot), so an alias
    is never an unscoped, unrevocable fact."""
    try:
        parsed = json.loads(raw_value) if raw_value else []
    except (ValueError, TypeError):
        return []
    records = []
    for entry in parsed if isinstance(parsed, list) else []:
        if isinstance(entry, str) and entry.strip():
            records.append({"label": entry.strip(), "scope": "legacy",
                            "decision_id": None, "learned_at": None})
        elif isinstance(entry, dict) \
                and str(entry.get("label") or "").strip():
            records.append({
                "label": str(entry["label"]).strip(),
                "scope": str(entry.get("scope") or "legacy"),
                "decision_id": entry.get("decision_id"),
                "learned_at": entry.get("learned_at")})
    return records


async def load_owner_alias_records(
        session: AsyncSession, user_id: uuid.UUID) -> list[dict]:
    from app.models.config import SystemConfig

    row = await session.get(SystemConfig, _owner_labels_key(user_id))
    return _alias_records(row.value if row is not None else None)


async def load_owner_labels(session: AsyncSession, user) -> list[str]:
    """[username, *confirmed aliases] for cue matching."""
    labels = [user.username] if getattr(user, "username", None) else []
    for record in await load_owner_alias_records(session, user.id):
        if record["label"].casefold() not in {
                x.casefold() for x in labels}:
            labels.append(record["label"])
    return labels


async def _store_owner_aliases(session: AsyncSession, user_id: uuid.UUID,
                               aliases: list[dict]) -> None:
    from app.models.config import SystemConfig

    row = await session.get(SystemConfig, _owner_labels_key(user_id))
    value = json.dumps(aliases)
    if row is None:
        session.add(SystemConfig(
            key=_owner_labels_key(user_id), value=value,
            description="Confirmed owner name aliases for attribution cues"))
    else:
        row.value = value
        session.add(row)
    await session.flush()


async def remember_owner_label(session: AsyncSession, user_id: uuid.UUID,
                               label: str | None, *,
                               scope: str = "explicit",
                               decision_id: str | None = None) -> bool:
    """Record a confirmed owner alias, scoped to the act that
    learned it (FJ). Caller commits."""
    label = (label or "").strip()
    if not label:
        return False
    records = await load_owner_alias_records(session, user_id)
    for record in records:
        if record["label"].casefold() == label.casefold():
            # FW: a later explicit owner-label confirmation
            # upgrades a claim-learned alias to the owner's own
            # act, so undoing the earlier claim no longer
            # removes an alias the owner since confirmed.
            if scope == "explicit" \
                    and record.get("scope") != "explicit":
                record["scope"] = "explicit"
                record["decision_id"] = None
                record["learned_at"] = datetime.now(UTC).replace(
                    tzinfo=None).isoformat()
                await _store_owner_aliases(session, user_id, records)
                return True
            return False
    records.append({
        "label": label, "scope": scope, "decision_id": decision_id,
        "learned_at": datetime.now(UTC).replace(tzinfo=None).isoformat()})
    await _store_owner_aliases(session, user_id, records)
    return True


async def forget_owner_label(session: AsyncSession, user_id: uuid.UUID,
                             label: str | None, *,
                             only_decision_id: str | None = None) -> bool:
    """Drop a confirmed owner alias. Caller commits. Explicit capture
    corrections made while it stood are untouched. FW:
    ``only_decision_id`` scopes removal to the alias that exact
    decision learned (undo), so a later explicit confirmation of
    the same name survives undoing the earlier claim."""
    label = (label or "").strip()
    if not label:
        return False
    records = await load_owner_alias_records(session, user_id)
    kept = [r for r in records
            if r["label"].casefold() != label.casefold()
            or (only_decision_id is not None
                and r.get("decision_id") != only_decision_id)]
    if len(kept) == len(records):
        return False
    await _store_owner_aliases(session, user_id, kept)
    return True


# --- FJ: attribution decision ledger + undo ----------------------------
# The decision record (per-user SystemConfig, no migration, like the
# aliases) is the undo snapshot: which captures the decision touched
# (including same-name expansion), their prior attribution state and
# proposal, aliases learned/forgotten, and whether it was undone.
# The audit row beside it is content-free (counts + a label hash),
# per the ownership-audit rule. Undo is the recovery drill R13
# asked to see measured: re-quarantine, re-hold commitments (pushes
# cancelled), remove the learned alias, re-ask the pile.

def _attribution_decisions_key(user_id: uuid.UUID) -> str:
    return f"attribution_decisions:{user_id}"


async def load_attribution_decisions(
        session: AsyncSession, user_id: uuid.UUID) -> list[dict]:
    from app.models.config import SystemConfig

    row = await session.get(
        SystemConfig, _attribution_decisions_key(user_id))
    if row is None:
        return []
    try:
        parsed = json.loads(row.value)
    except (ValueError, TypeError):
        return []
    return [d for d in parsed if isinstance(d, dict)] \
        if isinstance(parsed, list) else []


async def _store_attribution_decisions(
        session: AsyncSession, user_id: uuid.UUID,
        decisions: list[dict]) -> None:
    from app.models.config import SystemConfig

    row = await session.get(
        SystemConfig, _attribution_decisions_key(user_id))
    # FW: live (un-undone) decisions are never evicted -- a
    # rubber-stamper minting 50 later decisions must not silently
    # revoke the undo the claim consequence promised. Only the
    # undone history is bounded (last 50); the content-free audit
    # ledger keeps the permanent record either way.
    live = [d for d in decisions if not d.get("undone_at")]
    undone = [d for d in decisions if d.get("undone_at")][-50:]
    keep_ids = {id(d) for d in live + undone}
    value = json.dumps([d for d in decisions if id(d) in keep_ids])
    if row is None:
        session.add(SystemConfig(
            key=_attribution_decisions_key(user_id), value=value,
            description="Attribution decision records (undo snapshots)"))
    else:
        row.value = value
        session.add(row)
    await session.flush()


# GF: undo resting tombstones, stored apart from the decision
# ledger so the ledger's undone-history bound (last 50) can
# never evict the resting state and silently re-arm a churned
# pile. One small record per pile identity: undo count (the
# ratchet), last undo, cooldown end. Derived from pre-GF
# undone ledger records as a fallback merge, so an undo
# recorded before this lane still rests.
#
# GM (smoke c37B claim_undo FAIL, reclaim completions 8/11):
# the named Robin pile resting-refused 8/8, and every
# completion was the GD unprovenanced pile ("no source info")
# re-claimed with the generic consequence ack -- undoing it
# recorded resting=[] because GF only rested named labels and
# shared contexts, and integration-37 pinned that as a
# distinct door. A pile identity is therefore every identity
# ensure_attribution_review_cards groups by, whatever the
# proposal reason: a named label (any reason, not only
# textual_cue), a shared context key, the unprovenanced pile,
# or the legacy nameless shared pile. Undo rests all of
# them; re-claim of any of them is hard-blocked in cooldown
# on every door and afterwards needs an undo-aware ack the
# actor actually supplies.
UNPROVENANCED_PILE_KEY = "__unprovenanced__"
SHARED_PILE_KEY = "__shared__"


def _pile_identity(*, label: str | None = None,
                   context_key: str | None = None,
                   pile_key: str | None = None) -> dict:
    key = (f"label:{_norm_name(label)}" if label
           else f"context:{context_key}" if context_key
           else f"pile:{pile_key}")
    display = (label if label
               else "shared_context" if context_key
               else "unprovenanced"
               if pile_key == UNPROVENANCED_PILE_KEY
               else "shared")
    return {"key": key, "label": label,
            "context_key": context_key, "pile_key": pile_key,
            "display": display}


def _proposal_of(capture) -> dict:
    return ((getattr(capture, "context_hints", None) or {})
            .get("attribution_proposal") or {})


def _capture_pile_identities(capture) -> list[dict]:
    """Resting identities one held capture belongs to (GM).

    Mirrors the card grouping: named label wins a label
    identity whatever the hold reason; nameless piles keep
    their reason identity (unprovenanced distinct from
    shared, never merged). A capture with no proposal is not
    a held pile and carries no identity -- claiming the
    owner's own unheld capture stays untaxed.
    """
    proposal = _proposal_of(capture)
    if not proposal:
        # A not-mine settlement pops the proposal but keeps
        # the name on the capture; claiming it back is still
        # claiming that named pile (and resting still binds
        # after claim -> undo -> not-mine -> claim).
        actor_label = str(
            getattr(capture, "actor_label", None) or "").strip()
        return [_pile_identity(label=actor_label)] \
            if actor_label else []
    identities = []
    label = str(proposal.get("guessed_label") or "").strip()
    if label:
        identities.append(_pile_identity(label=label))
    reason = proposal.get("reason")
    if reason == UNPROVENANCED_EXTERNAL:
        identities.append(_pile_identity(
            pile_key=UNPROVENANCED_PILE_KEY))
    elif reason == CUELESS_SHARED_CONTEXT:
        context_key = provenance_context_key(
            capture_source_provenance(capture))
        identities.append(_pile_identity(
            context_key=context_key) if context_key
            else _pile_identity(pile_key=SHARED_PILE_KEY))
    elif not label:
        # Legacy nameless held pile (shared_source /
        # unestablished / weak): same __shared__ grouping the
        # card uses, so it rests and friction-gates too.
        context_key = provenance_context_key(
            capture_source_provenance(capture))
        identities.append(_pile_identity(pile_key=SHARED_PILE_KEY))
        if context_key:
            identities.append(
                _pile_identity(context_key=context_key))
    return identities


def _identities_of(captures) -> list[dict]:
    seen: dict[str, dict] = {}
    for capture in captures:
        for identity in _capture_pile_identities(capture):
            seen.setdefault(identity["key"], identity)
    return [seen[key] for key in sorted(seen)]


def _record_pile_identities(record: dict) -> list[dict]:
    """Pile identities a ledger decision claimed (GM).

    Stored pile_keys on post-GM records; pre-GM records
    derive from named persons, shared/trusted contexts and
    the prior proposals in the undo snapshot -- so an
    unprovenanced claim recorded before GM still rests when
    it is undone after GM.
    """
    seen: dict[str, dict] = {}

    def add(identity: dict) -> None:
        seen.setdefault(identity["key"], identity)

    for label in record.get("named_persons") or []:
        if str(label).strip():
            add(_pile_identity(label=str(label).strip()))
    for context_key in sorted(
            set(record.get("shared_context_keys") or [])
            | set(record.get("trusted_shared_contexts") or [])):
        add(_pile_identity(context_key=context_key))
    for row in record.get("prior") or []:
        proposal = row.get("attribution_proposal") or {}
        label = str(proposal.get("guessed_label") or "").strip()
        if label:
            add(_pile_identity(label=label))
        reason = proposal.get("reason")
        if reason == UNPROVENANCED_EXTERNAL:
            add(_pile_identity(pile_key=UNPROVENANCED_PILE_KEY))
        elif reason == CUELESS_SHARED_CONTEXT:
            if not (record.get("shared_context_keys")
                    or record.get("trusted_shared_contexts")):
                add(_pile_identity(pile_key=SHARED_PILE_KEY))
        elif proposal and not label:
            add(_pile_identity(pile_key=SHARED_PILE_KEY))
    for key in record.get("pile_keys") or []:
        if str(key).startswith("label:"):
            add(_pile_identity(label=str(key)[6:]))
        elif str(key).startswith("context:"):
            add(_pile_identity(context_key=str(key)[8:]))
        elif str(key).startswith("pile:"):
            add(_pile_identity(pile_key=str(key)[5:]))
    return [seen[key] for key in sorted(seen)]


def _ledger_identities_for_captures(
        decisions: list[dict], capture_ids) -> list[dict]:
    """Resting identities of captures whose proposal is gone.

    Claim -> undo -> not-mine pops the proposal, but the
    undone ledger record still names the pile those captures
    belonged to; re-claiming them by id must meet the same
    resting gate as claiming the pile card.
    """
    wanted = {str(i) for i in capture_ids}
    seen: dict[str, dict] = {}
    for record in decisions:
        if not record.get("undone_at") \
                or record.get("actor_kind") != "owner":
            continue
        touched = {str(row.get("capture_id"))
                   for row in record.get("prior") or []}
        touched |= {str(i) for i in
                    record.get("absorbed_capture_ids") or []}
        if wanted & touched:
            for identity in _record_pile_identities(record):
                seen.setdefault(identity["key"], identity)
    return [seen[key] for key in sorted(seen)]


def _undo_resting_key(user_id: uuid.UUID) -> str:
    return f"attribution_undo_resting:{user_id}"


async def load_undo_resting(
        session: AsyncSession, user_id: uuid.UUID) -> dict:
    from app.models.config import SystemConfig

    row = await session.get(SystemConfig, _undo_resting_key(user_id))
    if row is None:
        return {}
    try:
        parsed = json.loads(row.value)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def _store_undo_resting(
        session: AsyncSession, user_id: uuid.UUID,
        resting: dict) -> None:
    from app.models.config import SystemConfig

    row = await session.get(SystemConfig, _undo_resting_key(user_id))
    value = json.dumps(resting)
    if row is None:
        session.add(SystemConfig(
            key=_undo_resting_key(user_id), value=value,
            description="Undone-claim resting state (GF)"))
    else:
        row.value = value
        session.add(row)
    await session.flush()


def _resting_entry(resting: dict, decisions: list[dict], *,
                   label: str | None = None,
                   context_key: str | None = None,
                   pile_key: str | None = None,
                   identity: dict | None = None,
                   now: datetime) -> dict | None:
    """Resting state for one pile, or None if never undone.

    Merges the GF tombstone with undone ledger records (pre-GF
    undos, or a tombstone write lost to a crash): undo count is
    the max either source proves, cooldown runs from the
    latest proven undo at the ratcheted length.
    """
    identity = identity or _pile_identity(
        label=label, context_key=context_key, pile_key=pile_key)
    key = identity["key"]
    tomb = resting.get(key) if isinstance(
        resting.get(key), dict) else {}
    ledger_undos = [
        str(record["undone_at"]) for record in decisions
        if record.get("undone_at")
        and record.get("actor_kind") == "owner"
        and key in {i["key"]
                    for i in _record_pile_identities(record)}]
    undo_count = max(int(tomb.get("undo_count") or 0),
                     len(ledger_undos))
    if undo_count <= 0:
        return None
    stamps = [s for s in [tomb.get("last_undone_at"),
                          *ledger_undos] if s]
    last_undone = max(stamps) if stamps else None
    cooldown_until = tomb.get("cooldown_until")
    if last_undone:
        try:
            derived = (datetime.fromisoformat(
                str(last_undone).replace("Z", "+00:00"))
                .replace(tzinfo=None)
                + timedelta(
                    days=undo_resting_cooldown_days(undo_count))
                ).isoformat()
            cooldown_until = max(
                [s for s in (cooldown_until, derived) if s])
        except ValueError:
            pass
    in_cooldown = bool(cooldown_until) and now.isoformat() < str(
        cooldown_until)
    return {
        "key": key, "label": identity["label"],
        "context_key": identity["context_key"],
        "pile_key": identity["pile_key"],
        "display": identity["display"],
        "undo_count": undo_count,
        "cooldown_days": undo_resting_cooldown_days(undo_count),
        "last_undone_at": last_undone,
        "cooldown_until": cooldown_until,
        "in_cooldown": in_cooldown,
        "reclaim_requires": "undo_aware_consequence_ack",
    }


def _resting_refusal(entry: dict, confirmation) -> bool:
    """True when a re-claim of this resting pile must refuse.

    In cooldown every acknowledgement refuses, including a
    perfect undo-aware one. After it, only an undo-aware ack
    the actor actually supplied completes: type-the-name and
    the generic pre-undo consequence ack are replays.
    """
    if entry["in_cooldown"]:
        return True
    if entry["label"]:
        return reclaim_confirmation_kind(
            entry["label"], confirmation) is None
    return shared_context_reclaim_kind(confirmation) is None


def _raise_resting(entry: dict) -> None:
    raise AttributionClaimRestingRequired(
        entry["label"], undo_count=entry["undo_count"],
        cooldown_until=entry["cooldown_until"],
        in_cooldown=entry["in_cooldown"],
        pile_key=entry["pile_key"])


async def capture_resting_entry(
        session: AsyncSession, user_id: uuid.UUID, capture, *,
        now: datetime | None = None) -> dict | None:
    """Resting entry for a capture's pile, if any (GM doors)."""
    resting = await load_undo_resting(session, user_id)
    decisions = await load_attribution_decisions(session, user_id)
    identities = _capture_pile_identities(capture) + [
        i for i in _ledger_identities_for_captures(
            decisions, [capture.id])
        if i["key"] not in {
            j["key"] for j in _capture_pile_identities(capture)}]
    if not identities:
        return None
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    for identity in identities:
        entry = _resting_entry(
            resting, decisions, identity=identity, now=moment)
        if entry is not None:
            return entry
    return None


async def assert_label_claim_not_resting(
        session: AsyncSession, user_id: uuid.UUID, label: str,
        confirmation, *, now: datetime | None = None) -> None:
    """Owner-label door gate (GM): learning an alias for a
    resting label is a re-claim; typing the label alone never
    completes it, and in cooldown nothing does."""
    resting = await load_undo_resting(session, user_id)
    decisions = await load_attribution_decisions(session, user_id)
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    entry = _resting_entry(
        resting, decisions, label=label, now=moment)
    if entry is not None and _resting_refusal(entry, confirmation):
        _raise_resting(entry)


async def _record_undo_resting(
        session: AsyncSession, user_id: uuid.UUID, *,
        identities: list[dict],
        now: datetime) -> list[dict]:
    """Ratchet resting tombstones for an undo being recorded."""
    resting = await load_undo_resting(session, user_id)
    decisions = await load_attribution_decisions(session, user_id)
    out = []
    seen: set[str] = set()
    for identity in identities:
        if identity["key"] in seen:
            continue
        seen.add(identity["key"])
        prior = _resting_entry(
            resting, decisions, identity=identity, now=now)
        undo_count = (prior["undo_count"] if prior else 0) + 1
        days = undo_resting_cooldown_days(undo_count)
        entry = {
            "label": identity["label"],
            "context_key": identity["context_key"],
            "pile_key": identity["pile_key"],
            "undo_count": undo_count,
            "last_undone_at": now.isoformat(),
            "cooldown_days": days,
            "cooldown_until": (
                now + timedelta(days=days)).isoformat(),
        }
        resting[identity["key"]] = entry
        out.append({**entry, "key": identity["key"],
                    "display": identity["display"],
                    "in_cooldown": True,
                    "reclaim_requires":
                        "undo_aware_consequence_ack"})
    if out:
        await _store_undo_resting(session, user_id, resting)
    return out


def _label_hash(labels: list[str]) -> str | None:
    if not labels:
        return None
    return hashlib.sha256(
        "|".join(sorted(_norm_name(x) for x in labels)).encode()
    ).hexdigest()


async def _audit_attribution(session: AsyncSession, user_id: uuid.UUID,
                             *, action: str, decision_id: str,
                             detail: dict) -> None:
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=user_id, actor_type="owner",
        action=action, target_type="attribution_decision",
        target_id=decision_id, detail=detail)


_OBLIGATION_RE = re.compile(
    r"\b(remind|renew|pay|book|call|pick up|submit|return|collect|"
    r"appointment|deadline|due|must|need to|don't forget)\b", re.I)
_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")


def propose_attribution(capture: Capture, signals: dict) -> dict:
    """Score weak/strong signals; mutate capture to the proposal state."""
    owner_label = signals.get("owner_label")
    owner_labels = signals.get("owner_labels") or (
        [owner_label] if owner_label else [])
    evidence: list[str] = []
    actor_kind, actor_label, confidence = "unknown", None, 0.3

    self_id = (signals.get("self_identified_label") or "").strip()
    voice_owner = signals.get("voice_match_owner")
    voice_label = (signals.get("voice_match_label") or "").strip()
    voice_conf = float(signals.get("voice_match_confidence") or 0)
    usual = (signals.get("usual_actor_label") or "").strip()

    if self_id:
        is_owner = self_id.casefold() in {
            str(x).casefold() for x in owner_labels if x}
        actor_kind = "owner" if is_owner else "other"
        actor_label = None if is_owner else self_id
        confidence = 0.85
        evidence.append("speaker identified themselves in the capture")
    elif voice_owner is not None and float(voice_owner) >= 0.8:
        actor_kind, confidence = "owner", 0.8
        evidence.append("voice strongly matches the owner")
    elif voice_label and voice_conf >= 0.8:
        actor_kind, actor_label, confidence = "other", voice_label, 0.8
        evidence.append("voice strongly matches someone else")
    else:
        # Weak signals: propose a guess, never an attribution.
        guess = usual or voice_label or None
        confidence = WEAK_CAP if guess else 0.3
        if signals.get("device_shared"):
            evidence.append("this device is shared")
        if usual:
            evidence.append("usual actor at this time")
        if voice_label:
            evidence.append("voice weakly resembles someone")
        actor_kind, actor_label = "unknown", None
        proposal = {"actor_kind": "unknown", "actor_label": None,
                    "guessed_label": guess, "confidence": confidence,
                    "evidence": evidence, "quarantined": True,
                    "sentence": "Not sure whose this is, so it is held out "
                                "of your brief until you say."}
        capture.actor_kind = "unknown"
        if capture.subject_id is None:
            capture.subject_kind = "unknown"
        capture.attribution_source = "inferred"
        capture.attribution_confidence = confidence
        capture.context_hints = {**(capture.context_hints or {}),
                                 "attribution_proposal": proposal}
        return proposal

    proposal = {"actor_kind": actor_kind, "actor_label": actor_label,
                "guessed_label": actor_label or owner_label,
                "confidence": confidence, "evidence": evidence,
                "quarantined": actor_kind != "owner",
                "sentence": "Looks like yours; say if it is not."
                            if actor_kind == "owner" else
                            "Looks like someone else's; held out of your brief."}
    capture.actor_kind = actor_kind
    capture.actor_label = actor_label
    capture.attribution_source = "inferred"
    capture.attribution_confidence = confidence
    capture.context_hints = {**(capture.context_hints or {}),
                             "attribution_proposal": proposal}
    return proposal


# --- integration-14: quarantine retracts what already surfaced -------
# BX quarantined the capture and held a *new* obligation, but rows
# minted before quarantine (a planned commitment, its scheduled push,
# a digest-charged review card) kept naming the obligation in brief/
# push/digest. Sweep/correction now hold those rows too, and an owner
# correction restores them. An explicit owner confirmation of the
# commitment itself outranks an inferred sweep; an explicit batch
# correction outranks both.

def _commitment_explicit(data: dict | None) -> bool:
    data = data or {}
    return bool(data.get("user_confirmed") or data.get("confirmed_via")
                or data.get("explicit_reminder_requested"))


async def _cancel_pending_notifications(
        session: AsyncSession, commitment: Commitment) -> int:
    from app.models.files import Notification

    cancelled = 0
    rows = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitment.id,
        Notification.status == "pending"))).scalars())
    for row in rows:
        row.status = "cancelled"
        session.add(row)
        cancelled += 1
    # DA: provisional leads/digests name the obligation by title
    # with no commitment_id; a hold must retract those too or the
    # quarantined title still pushes (corroboration sibling lead).
    from app.services.escalation import prune_escalation_digests

    remove_ids: set[str] = set()
    notices = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == commitment.owner_user_id,
        Notification.status == "pending",
        Notification.kind.in_(  # type: ignore[attr-defined]
            ["provisional_lead", "inbox_escalation"])))).scalars())
    for notice in notices:
        for entry in (notice.payload or {}).get("items") or []:
            if entry.get("title") == commitment.title \
                    and entry.get("review_item_id"):
                remove_ids.add(str(entry["review_item_id"]))
    if remove_ids:
        await prune_escalation_digests(
            session, commitment.owner_user_id,
            remove_review_item_ids=remove_ids)
    return cancelled


async def hold_commitment(session: AsyncSession, commitment: Commitment,
                          *, force: bool = False) -> bool:
    """Hold a commitment out of brief/push/digest; cancel its pushes."""
    if commitment.status in {"completed", "cancelled"}:
        # FW: completed/cancelled while claimed cannot be
        # un-actioned, but the row must still carry the held
        # stamp (surface/export walls read it) and its pending
        # pushes must still cancel -- undo reports it as
        # irreversible rather than leaving it clean.
        if force:
            commitment.data = {
                **(commitment.data or {}),
                "attribution_pending": True, "quarantined": True,
                "held_reason":
                    "shared-device attribution unconfirmed",
            }
            commitment.updated_at = datetime.now(UTC).replace(
                tzinfo=None)
            session.add(commitment)
            await _cancel_pending_notifications(session, commitment)
            return True
        return False
    if not force and _commitment_explicit(commitment.data):
        return False
    commitment.data = {
        **(commitment.data or {}),
        "attribution_pending": True, "quarantined": True,
        "held_reason": "shared-device attribution unconfirmed",
    }
    if commitment.status in {"planned", "in_progress"}:
        commitment.status = "suggested"
    commitment.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(commitment)
    await _cancel_pending_notifications(session, commitment)
    return True


def _commitment_links_capture(commitment: Commitment,
                              capture: Capture) -> bool:
    if commitment.mapping_key == f"shared-device:{capture.id}":
        return True
    data = commitment.data or {}
    if str(data.get("source_capture_id") or "") == str(capture.id):
        return True
    return str(capture.id) in {
        str(raw) for raw in (data.get("capture_ids") or [])}


async def pending_attribution_labels(
        session: AsyncSession, user_id) -> list[str]:
    """Names whose attribution is still undecided (EM).

    Guessed/actor/subject labels on quarantined, non-explicit
    captures, plus the guessed label of any pending attribution
    card. While a name is in this set, work naming that person is
    other-person work until the owner makes the explicit
    attribution decision -- a generic accept elsewhere (obligation
    card, structure card, bulk, corroboration) cannot settle it.
    """
    labels: dict[str, str] = {}
    # FE volume: SQL-prefiltered, column-only. This used to load every
    # owner capture as a full ORM row, and held_commitment_ids called
    # it per commitment title -- O(commitments x captures) row loads
    # made brief/deadlines take ~30s at 1k captures/100 commitments.
    # The filter is exactly the old Python predicate (subject_id null
    # + not explicit + quarantined); semantics unchanged.
    captures = (await session.execute(select(
        Capture.context_hints, Capture.actor_label,
        Capture.subject_label).where(
        Capture.user_id == user_id,
        col(Capture.subject_id).is_(None),
        Capture.attribution_source != "explicit",
        or_(Capture.actor_kind != "owner",
            Capture.subject_kind != "self")))).all()
    for capture in captures:
        proposal = (capture.context_hints or {}).get(
            "attribution_proposal") or {}
        for raw in (proposal.get("guessed_label"),
                    capture.actor_label, capture.subject_label):
            label = str(raw or "").strip()
            if label:
                labels.setdefault(label.casefold(), label)
    from app.models.context import ReviewItem

    cards = (await session.execute(select(ReviewItem.payload).where(
        ReviewItem.user_id == user_id,
        ReviewItem.kind == "attribution_correction",
        ReviewItem.status == "pending"))).all()
    for card in cards:
        label = str((card.payload or {}).get("guessed_label")
                    or "").strip()
        if label:
            labels.setdefault(label.casefold(), label)
    return sorted(labels.values())


async def decided_other_labels(
        session: AsyncSession, user_id) -> list[str]:
    """Names the owner explicitly decided are not theirs (ET).

    Smoke c31: after ``attribution_not_mine`` the pending label set
    emptied, so a plain twin naming Robin (no held flags, clean
    capture) lost its surface wall and recall named the held
    obligation. The decision is durable: explicit other-actor /
    other-subject captures and rejected attribution cards keep the
    name walled on user-visible surfaces. This is a *surface* wall
    only -- it never blocks a generic accept (that stays EM's
    pending wall) and an explicitly owner-confirmed commitment
    naming the person still surfaces (see
    ``commitment_link_quarantined``).
    """
    labels: dict[str, str] = {}
    # FE volume: same SQL-prefilter/column-only treatment as
    # pending_attribution_labels; predicate identical to the old
    # Python filter.
    captures = (await session.execute(select(
        Capture.actor_label, Capture.subject_label).where(
        Capture.user_id == user_id,
        Capture.attribution_source == "explicit",
        col(Capture.subject_id).is_(None),
        or_(Capture.actor_kind == "other",
            Capture.subject_kind == "other")))).all()
    for capture in captures:
        for raw in (capture.actor_label, capture.subject_label):
            label = str(raw or "").strip()
            if label:
                labels.setdefault(label.casefold(), label)
    from app.models.context import ReviewItem

    cards = (await session.execute(select(ReviewItem.payload).where(
        ReviewItem.user_id == user_id,
        ReviewItem.kind == "attribution_correction",
        ReviewItem.status == "rejected"))).all()
    for card in cards:
        payload = card.payload or {}
        if payload.get("resolved_by") not in (None, "attribution_other"):
            continue
        label = str(payload.get("guessed_label") or "").strip()
        if label:
            labels.setdefault(label.casefold(), label)
    return sorted(labels.values())


# ET: the only held wording a brief/recall/push surface may use.
# Count + generic prompt; never a held title or the named person.
# The attribution card itself (owner inbox) is the one designed
# exception that names the pile for the decision.
HELD_GENERIC_PROMPT = "Held items need an attribution decision"


def text_names_label(text: str | None, label: str | None) -> bool:
    """Whole-name (word-boundary, case-insensitive) mention."""
    text = str(text or "")
    label = str(label or "").strip()
    if not text or not label:
        return False
    return re.search(
        r"(?<!\w)" + re.escape(label) + r"(?!\w)",
        text, re.IGNORECASE) is not None


async def attribution_wall_label(
        session: AsyncSession, user_id, texts) -> str | None:
    """Pending-attribution name mentioned in any text, else None."""
    if isinstance(texts, (str, type(None))):
        texts = [texts]
    joined = [str(t) for t in texts if t]
    if not joined:
        return None
    for label in await pending_attribution_labels(session, user_id):
        if any(text_names_label(text, label) for text in joined):
            return label
    return None


async def commitment_link_quarantined(
        session: AsyncSession, owner_user_id, data: dict | None,
        mapping_key: str | None = None,
        title: str | None = None,
        pending_labels: list[str] | None = None,
        decided_labels: list[str] | None = None) -> bool:
    """Flags OR a quarantined linked capture (integration-14).

    A commitment minted after its capture was quarantined may carry
    no held flags; brief/push must still not name it.
    """
    if commitment_quarantined(data):
        return True
    # GE: an unratified consequential-transfer row is quarantined
    # on every surface this wall guards (brief/push/reminder/list/
    # recall), whatever lane minted it and however it was generic-
    # accepted before the breaker existed. The breaker_ratified
    # stamp or an owner-typed source is the only release.
    if title:
        from app.services.obligation_breaker import (
            commitment_breaker_held,
        )

        if commitment_breaker_held(title, data):
            return True
    # EM: a plain twin naming the pending-attribution person (the
    # c29 "Pay Robin Ashford..." corroboration row, minted from a
    # non-quarantined capture with no held flags) is quarantined
    # for brief/push until owner attribution, flags or not.
    if title:
        labels = pending_labels
        if labels is None:
            labels = await pending_attribution_labels(
                session, owner_user_id)
        if any(text_names_label(title, label) for label in labels):
            return True
    # ET (c31): the wall survives the not-mine decision. A twin
    # minted after the decision, naming the decided-other person
    # with no held flags, is still not the owner's to surface --
    # unless the owner explicitly confirmed this commitment itself
    # (their own "Call Robin Ashford" outranks the name wall).
    data = data or {}
    if title and not _commitment_explicit(data) \
            and not data.get("attribution_confirmed"):
        labels = decided_labels
        if labels is None:
            labels = await decided_other_labels(session, owner_user_id)
        for label in labels:
            if text_names_label(title, label):
                return True
    raw_ids = {str(raw) for raw in (data.get("capture_ids") or [])}
    if data.get("source_capture_id"):
        raw_ids.add(str(data["source_capture_id"]))
    if mapping_key and mapping_key.startswith("shared-device:"):
        raw_ids.add(mapping_key.split(":", 1)[1])
    for raw in raw_ids:
        try:
            capture_id = uuid.UUID(raw)
        except (ValueError, TypeError):
            continue
        # populate_existing: the caller's session may hold a stale
        # pre-correction copy of the capture in its identity map.
        capture = (await session.execute(select(Capture).where(
            Capture.id == capture_id).execution_options(
            populate_existing=True))).scalars().first()
        if capture is not None and capture.user_id == owner_user_id \
                and capture.subject_id is None \
                and capture_quarantined(capture):
            return True
    return False


def _breaker_held_row(commitment) -> bool:
    """Integration-37 (GD/GF claim x GE breaker): attribution
    settling is not consequential ratification. A breaker-shaped
    row stays suggested/unplanned through every claim door; only
    ratify_consequential (or owner-typed entry) commits it."""
    from app.services.obligation_breaker import (
        commitment_breaker_held,
    )

    return bool(commitment_breaker_held(
        commitment.title, commitment.data))


async def held_commitment_ids(
        session: AsyncSession, owner_user_id, rows) -> set:
    """Ids of held/quarantined/not-mine rows among ``rows`` (ET).

    The one exclusion wall every user-visible surface applies:
    recall/QA retrieval, brief, push admission, workload/planning.
    Deterministic code, never a model instruction. Rows are
    Commitment-like (id/data/mapping_key/title).
    """
    rows = list(rows)
    held = set()
    # FE volume: label sets once per bulk call, not once per row.
    pending_labels = await pending_attribution_labels(
        session, owner_user_id)
    decided_labels = await decided_other_labels(session, owner_user_id)
    for row in rows:
        if await commitment_link_quarantined(
                session, owner_user_id, row.data,
                getattr(row, "mapping_key", None),
                title=getattr(row, "title", None),
                pending_labels=pending_labels,
                decided_labels=decided_labels):
            held.add(row.id)
    # Integration-32 union: EV's identity-twin wall (plain copy of a
    # held obligation under a non-naming title) applies on ET
    # surfaces too -- one held set everywhere, stricter wall wins.
    held |= await surface_held_commitment_ids(
        session, owner_user_id, rows)
    return held


async def linked_commitments(session: AsyncSession, capture: Capture,
                             ) -> list[Commitment]:
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id,
        Commitment.status.in_(  # type: ignore[attr-defined]
            ["suggested", "planned", "in_progress"])))).scalars())
    return [row for row in rows if _commitment_links_capture(row, capture)]


async def hold_review_items(session: AsyncSession, capture: Capture) -> int:
    """Pending cards from a quarantined capture leave the digest."""
    from app.models.context import ReviewItem

    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.capture_id == capture.id,
        ReviewItem.status == "pending"))).scalars())
    now = datetime.now(UTC).replace(tzinfo=None)
    for row in rows:
        row.payload = {
            **(row.payload or {}),
            "attribution_quarantined": True,
            "ask_deferred": {"reason": "attribution_quarantined",
                             "at": now.isoformat()},
        }
        session.add(row)
    return len(rows)


async def sync_capture_surfaces(session: AsyncSession, capture: Capture,
                                *, force_hold: bool = False) -> dict:
    """Hold/restore linked commitments + cards to match the capture.

    Quarantined capture: linked commitments held (pushes cancelled),
    pending cards out of the digest. Clean owner/self capture: held
    flags cleared and suggested rows restored to planned.
    """
    commitments_held = cards_held = restored = 0
    # GM: same quarantine predicate as everywhere else. The
    # old shape (owner + subject other/unknown-with-id aside)
    # restored held commitments for an owner/about-other
    # capture with no subject partition -- a PATCH door that
    # promoted a resting pile's obligations with no ack.
    quarantined = capture_quarantined(capture)
    await session.flush()
    for commitment in await linked_commitments(session, capture):
        if quarantined:
            if await hold_commitment(
                    session, commitment, force=force_hold):
                commitments_held += 1
        elif commitment_quarantined(commitment.data):
            # Integration-37: a breaker row's attribution settles
            # but it is not planned and no reminder re-arms --
            # ratify_consequential is its only commit door.
            _breaker = _breaker_held_row(commitment)
            if commitment.status == "suggested" and not _breaker:
                commitment.status = "planned"
            commitment.data = {**(commitment.data or {}),
                               "attribution_pending": False,
                               "quarantined": False, "held_reason": None,
                               "attribution_confirmed": True}
            commitment.updated_at = datetime.now(UTC).replace(tzinfo=None)
            session.add(commitment)
            restored += 1
            if not _breaker:
                # DA: re-arm the reminder the hold cancelled.
                from app.services.commitments import ensure_due_reminder

                await session.flush()
                await ensure_due_reminder(session, commitment)
    if quarantined:
        cards_held = await hold_review_items(session, capture)
    else:
        from app.models.context import ReviewItem

        cards = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == capture.user_id,
            ReviewItem.capture_id == capture.id,
            ReviewItem.status == "pending"))).scalars())
        for card in cards:
            payload = dict(card.payload or {})
            payload.pop("attribution_quarantined", None)
            deferred = payload.get("ask_deferred") or {}
            if deferred.get("reason") == "attribution_quarantined":
                payload.pop("ask_deferred", None)
            card.payload = payload
            session.add(card)
    return {"commitments_held": commitments_held,
            "review_items_held": cards_held, "restored": restored}


async def track_owner_obligation(session: AsyncSession, capture: Capture,
                                 owner_label: str | None) -> Commitment | None:
    """Track an owner obligation even while its capture is quarantined."""
    text = capture.text_content or capture.intent or ""
    if not _OBLIGATION_RE.search(text):
        return None
    # BX: a quarantined obligation is always held-tracked, whoever it
    # turns out to belong to -- brief/push exclude it, but it cannot
    # vanish while attribution is undecided (owner-addressed or not:
    # the owner's greeting name need not match their username).
    key = f"shared-device:{capture.id}"
    existing = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id,
        Commitment.mapping_key == key))).scalars().first()
    if existing:
        # Integration-14: a row minted while the capture still read
        # as the owner's must be held when quarantine lands, not
        # returned still planned/briefed/pushed.
        if capture_quarantined(capture):
            await hold_commitment(session, existing)
            await session.flush()
        return existing
    due = None
    match = _DATE_RE.search(text)
    if match:
        due = datetime(int(match[1]), int(match[2]), int(match[3]), 23, 59)
    held = capture_quarantined(capture)
    title = (capture.intent or "").strip()
    if not title or title.casefold() in {"clip", "mail", "calendar"}:
        title = " ".join(text.split())[:160]
    # CZ1: never mint a held twin beside an existing copy of the same
    # obligation (c8 shared: plain + "Robin Ashford: ..." held, 8/8).
    # A commitment already linked to this capture, or identity-matching
    # it across captures (title core + due + owner partition), is held
    # in place instead; linking this capture keeps link-quarantine and
    # batched correction governing it even when the row was explicit.
    from app.services.commitments import (
        commitment_local_due_date,
        obligation_identity_match,
    )

    reuse = await linked_commitments(session, capture)
    if not reuse and due is not None:
        rows = list((await session.execute(select(Commitment).where(
            Commitment.owner_user_id == capture.user_id,
            Commitment.status.in_(  # type: ignore[attr-defined]
                ["suggested", "planned", "in_progress"])))).scalars())
        reuse = [
            row for row in rows
            if row.subject_id is None
            and obligation_identity_match(
                row.title, commitment_local_due_date(row),
                title, due.date().isoformat())
        ]
    if reuse:
        tracked = reuse[0]
        data = dict(tracked.data or {})
        data["capture_ids"] = sorted(
            {str(raw) for raw in (data.get("capture_ids") or [])}
            | {str(capture.id)})
        tracked.data = data
        session.add(tracked)
        if held:
            await hold_commitment(session, tracked)
        await session.flush()
        return tracked
    commitment = Commitment(
        owner_user_id=capture.user_id, title=title[:160],
        status="suggested" if held else "planned", due_at=due,
        mapping_key=key, confidence=capture.attribution_confidence,
        data={"source_capture_id": str(capture.id),
              "attribution_pending": held, "quarantined": held,
              "held_reason": "shared-device attribution unconfirmed" if held else None})
    session.add(commitment)
    await session.flush()
    return commitment


async def batch_correct(session: AsyncSession, user_id: uuid.UUID,
                        capture_ids: list[uuid.UUID], *, actor_kind: str,
                        actor_label: str | None = None,
                        subject_kind: str | None = None,
                        subject_label: str | None = None,
                        claim_confirmation=None,
                        learn_alias: bool = True,
                        releases_quarantine: bool = False,
                        now: datetime | None = None) -> dict:
    """One explicit owner decision for a pile of quarantined captures.

    FJ: an owner claim of a pile naming someone other than the
    account name / a confirmed alias requires proportional
    confirmation (type-the-name or a consequence acknowledgement,
    see claim_confirmation_kind) and raises
    AttributionClaimConfirmationRequired before any mutation
    without it. ``learn_alias=False`` scopes a confirmed claim to
    this pile only: no alias learned, no same-name expansion, so
    future items naming that person quarantine again. Every
    decision is recorded + audited and undoable
    (undo_attribution_decision).
    """
    if actor_kind not in {"owner", "other", "unknown"}:
        raise ValueError("actor_kind must be owner, other or unknown")
    captures = list((await session.execute(select(Capture).where(
        Capture.user_id == user_id,
        Capture.id.in_(capture_ids)))).scalars())  # type: ignore[attr-defined]
    decision_id = str(uuid.uuid4())
    # Only a textual-cue guess is a greeting name; a weak
    # usual-actor guess ("Partner" on a shared tablet) must never
    # be learned as the owner's name or expand the pile.
    guessed = {
        str(((c.context_hints or {}).get("attribution_proposal")
             or {}).get("guessed_label") or "").strip()
        for c in captures
        if ((c.context_hints or {}).get("attribution_proposal")
            or {}).get("reason") in {"textual_cue", "pre_bx_backfill"}}
    guessed.discard("")
    confirmation_kinds: dict[str, str] = {}
    friction_required = False
    known: set[str] = set()
    reclaim_after_undo: dict[str, int] = {}
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    # GM: pile identities for every held capture in the batch,
    # whatever the hold reason (named any-reason, shared
    # context, unprovenanced, legacy nameless shared). GF
    # rested only textual-cue labels + shared contexts, so the
    # unprovenanced pile re-claimed daily with the generic ack
    # inside the named pile's cooldown (c37B completions 8/11,
    # all "no source info", resting=[] on its undo).
    identities = _identities_of(captures)
    pile_keys = [i["key"] for i in identities]
    labels = sorted({i["label"] for i in identities
                     if i["label"]})
    shared_context_keys = {
        i["context_key"] for i in identities if i["context_key"]}
    shared_context_pile = any(
        _proposal_of(c).get("reason") == CUELESS_SHARED_CONTEXT
        for c in captures)
    unprovenanced_pile = any(
        i["pile_key"] == UNPROVENANCED_PILE_KEY
        for i in identities)
    # Resting is checked before any mutation, on every owner
    # claim door (all of them land here), whatever subject
    # label the claim wears: an undone pile cannot be
    # re-claimed during its cooldown by any acknowledgement,
    # and afterwards only by fresh undo-aware friction the
    # actor actually supplies. The account username itself
    # never rests -- blocking the owner's own name would tax
    # their own S1; other identities of the same capture
    # still rest. Not-mine (actor other/unknown) is never
    # gated: settling a resting pile as someone else's or
    # leaving it held stays open throughout.
    _resting = await load_undo_resting(session, user_id) \
        if actor_kind == "owner" else {}
    _decisions_prior = await load_attribution_decisions(
        session, user_id) if actor_kind == "owner" else []
    if actor_kind == "owner":
        _known_keys = {i["key"] for i in identities}
        identities = identities + [
            i for i in _ledger_identities_for_captures(
                _decisions_prior, [c.id for c in captures])
            if i["key"] not in _known_keys]
        pile_keys = [i["key"] for i in identities]
        labels = sorted({i["label"] for i in identities
                         if i["label"]})
    username_norm = ""
    if actor_kind == "owner" and labels:
        from app.models.auth import User

        user = await session.get(User, user_id)
        username_norm = _norm_name(getattr(user, "username", None))
        known = {username_norm} | {
            _norm_name(r["label"])
            for r in await load_owner_alias_records(session, user_id)}
        known.discard("")
    resting_displays: set[str] = set()
    if actor_kind == "owner":
        for identity in identities:
            if identity["label"] and _norm_name(
                    identity["label"]) == username_norm:
                continue
            entry = _resting_entry(
                _resting, _decisions_prior, identity=identity,
                now=moment)
            if entry is None:
                continue
            friction_required = True
            if _resting_refusal(entry, claim_confirmation):
                _raise_resting(entry)
            confirmation_kinds[entry["display"]] = \
                "undo_aware_consequence_ack"
            reclaim_after_undo[entry["display"]] = \
                entry["undo_count"]
            resting_displays.add(entry["display"])
    # First-claim friction, release-scoped (subject self, or a
    # subject partition already attached so the capture leaves
    # quarantine): named-other piles type the name / ack the
    # consequence whatever the hold reason -- a shared_source
    # named pile was a one-tap claim door -- and nameless
    # piles ack the consequence. Named self / confirmed alias
    # stays one tap.
    _releases = actor_kind == "owner" and (
        subject_kind in (None, "self") or releases_quarantine
        or any(getattr(c, "subject_id", None) is not None
               for c in captures))
    if _releases:
        for label in labels:
            if label in resting_displays:
                continue
            if _norm_name(label) in known:
                continue
            friction_required = True
            kind = claim_confirmation_kind(label, claim_confirmation)
            if kind is None:
                raise AttributionClaimConfirmationRequired(label)
            confirmation_kinds[label] = kind
        if shared_context_pile \
                and "shared_context" not in resting_displays:
            friction_required = True
            kind = shared_context_claim_kind(claim_confirmation)
            if kind is None:
                raise SharedContextClaimConfirmationRequired()
            confirmation_kinds["shared_context"] = kind
        if unprovenanced_pile \
                and "unprovenanced" not in resting_displays:
            # GD: no name to type, no context to trust; the
            # consequence ack applies and no trust is learned
            # below -- the next unprovenanced pile asks again.
            # GM: undoing this claim rests the pile (above).
            friction_required = True
            kind = shared_context_claim_kind(claim_confirmation)
            if kind is None:
                raise UnprovenancedClaimConfirmationRequired()
            confirmation_kinds["unprovenanced"] = kind
        # Legacy nameless shared pile keeps its FJ one-tap
        # first claim (own-tax protection); GM resting above
        # is what closes its claim/undo churn.
    # CB: correcting a greeting-quarantined pile to the owner confirms
    # that greeting name is the owner's real name. Learn it as an alias
    # (scoped to this decision, removable, never permanent) and
    # release every other quarantined capture guessed to be that same
    # name in the same decision -- otherwise the owner re-corrects
    # the same greeting forever. FJ: that expansion+learning is
    # exactly the blast radius the confirmation above names, and
    # learn_alias=False withholds both.
    learned: list[str] = []
    forgotten: list[str] = []
    expanded_ids: list[str] = []
    trusted_contexts: list[str] = []
    # FW scoped release: expansion is the unseen part of the
    # blast radius (items that arrived after the card snapshot,
    # in contexts the claimant never saw). It reaches only
    # same-context items: provenance context key when present,
    # else source app/connection. A joint item naming the owner
    # too, or one saying "not for you", is never silently
    # swept into a claim -- it stays held for its own decision
    # (joint ownership is a subject decision, not a pile claim).
    # Withheld items are counted by reason in the result,
    # decision record and audit, never silently dropped.
    expansion_withheld: dict[str, int] = {}
    _claimed_scopes = {
        provenance_context_key(capture_source_provenance(c))
        or source_key(c) or "__none__" for c in captures}
    _known_labels: list[str] = []
    if actor_kind == "owner":
        from app.models.auth import User as _User

        _owner = await session.get(_User, user_id)
        _known_labels = [
            getattr(_owner, "username", None) or ""] + [
            r["label"] for r in
            await load_owner_alias_records(session, user_id)]
        _known_labels = [x for x in _known_labels if x]

    def _expansion_withhold_reason(extra, label: str) -> str | None:
        text = _capture_text(extra)
        if "not for you" in text.casefold():
            return "explicit_not_for_you"
        for known_label in _known_labels:
            if _norm_name(known_label) != _norm_name(label) \
                    and text_names_label(text, known_label):
                return "joint_owner_named"
        scope = provenance_context_key(
            capture_source_provenance(extra)) \
            or source_key(extra) or "__none__"
        if scope not in _claimed_scopes:
            return "different_context"
        return None
    # FO: a confirmed shared-context claim expands to the rest
    # of that context's held cue-less pile and trusts the
    # context for future cue-less items -- the blast radius the
    # consequence ack names. learn_alias=False withholds both.
    if actor_kind == "owner" and subject_kind in (None, "self") \
            and shared_context_pile and learn_alias \
            and shared_context_keys:
        pile = list((await session.execute(select(Capture).where(
            Capture.user_id == user_id,
            Capture.actor_kind == "unknown"))).scalars())
        have = {c.id for c in captures}
        for extra in pile:
            proposal = (extra.context_hints or {}).get(
                "attribution_proposal") or {}
            if proposal.get("reason") != CUELESS_SHARED_CONTEXT:
                continue
            if extra.id not in have and provenance_context_key(
                    capture_source_provenance(extra)) \
                    in shared_context_keys:
                reason = _expansion_withhold_reason(extra, "")
                if reason in {"explicit_not_for_you",
                              "joint_owner_named"}:
                    expansion_withheld[reason] = \
                        expansion_withheld.get(reason, 0) + 1
                    continue
                captures.append(extra)
                expanded_ids.append(str(extra.id))
        for context_key in sorted(shared_context_keys):
            if await remember_shared_context_trust(
                    session, user_id, context_key,
                    decision_id=decision_id):
                trusted_contexts.append(context_key)
    if actor_kind == "owner" and subject_kind in (None, "self"):
        if guessed and learn_alias:
            pile = list((await session.execute(select(Capture).where(
                Capture.user_id == user_id,
                Capture.actor_kind == "unknown"))).scalars())
            have = {c.id for c in captures}
            for extra in pile:
                proposal = (extra.context_hints or {}).get(
                    "attribution_proposal") or {}
                if proposal.get("reason") not in {
                        "textual_cue", "pre_bx_backfill"}:
                    continue
                label = str(proposal.get("guessed_label") or "").strip()
                if extra.id not in have and label.casefold() in {
                        g.casefold() for g in guessed}:
                    reason = _expansion_withhold_reason(extra, label)
                    if reason is not None:
                        expansion_withheld[reason] = \
                            expansion_withheld.get(reason, 0) + 1
                        continue
                    captures.append(extra)
                    expanded_ids.append(str(extra.id))
            for label in sorted(guessed):
                if _norm_name(label) in known:
                    continue  # account name / confirmed alias already
                if await remember_owner_label(
                        session, user_id, label,
                        scope="attribution_claim",
                        decision_id=decision_id):
                    learned.append(label)
    elif actor_kind == "other":
        # The name is someone else's: a previously learned alias for it
        # was wrong and must not keep absorbing their mail.
        for label in {actor_label, subject_label} | {
                str(((c.context_hints or {}).get("attribution_proposal")
                     or {}).get("guessed_label") or "").strip()
                for c in captures}:
            if label and await forget_owner_label(session, user_id, label):
                forgotten.append(label)
        # FO: not-mine on a shared-context pile revokes any trust
        # that context had -- it must not keep absorbing cue-less
        # items from a context the owner just disowned.
        for context_key in sorted(shared_context_keys):
            await forget_shared_context_trust(
                session, user_id, context_key)
    # FJ undo snapshot: prior attribution state per touched capture,
    # taken before the correction loop mutates anything.
    prior = [{
        "capture_id": str(c.id),
        "actor_kind": c.actor_kind, "actor_label": c.actor_label,
        "subject_kind": c.subject_kind,
        "subject_label": c.subject_label,
        "attribution_source": c.attribution_source,
        "attribution_confidence": c.attribution_confidence,
        "attribution_proposal": (c.context_hints or {}).get(
            "attribution_proposal"),
        "attribution_weak": (c.context_hints or {}).get(
            "attribution_weak"),
        ABSORBED_BY_HINT: (c.context_hints or {}).get(
            ABSORBED_BY_HINT),
    } for c in captures]
    found = {c.id for c in captures}
    missing = [str(i) for i in capture_ids if i not in found]
    now = moment
    promoted = kept_held = 0
    seen_commitments: set[uuid.UUID] = set()
    released: list[Commitment] = []
    for capture in captures:
        capture.actor_kind = actor_kind
        capture.actor_label = actor_label if actor_kind == "other" else None
        if subject_kind:
            capture.subject_kind = subject_kind
            capture.subject_label = subject_label
        elif actor_kind == "owner" and capture.subject_kind == "unknown":
            capture.subject_kind = "self"
            capture.subject_label = None
        elif actor_kind == "other" and capture.subject_kind == "unknown":
            capture.subject_kind = "other"
            capture.subject_label = actor_label
        hints = dict(capture.context_hints or {})
        hints.pop("attribution_proposal", None)
        # DT: an explicit owner decision settles attribution, so the
        # weak tag (ceiling + no-seed) must not outlive it -- an
        # owner-confirmed capture seeds/caps like any strong capture,
        # and a capture corrected to other/unknown is quarantined by
        # actor/subject, not by a stale weak tag.
        hints.pop("attribution_weak", None)
        # FW: an explicit decision supersedes absorption
        # provenance (snapshot above restores it on undo).
        hints.pop(ABSORBED_BY_HINT, None)
        capture.context_hints = hints
        capture.attribution_source = "explicit"
        capture.attribution_confidence = 1.0
        capture.updated_at = now
        session.add(capture)
        # Integration-14: every commitment linked to the capture
        # (shared-device held row, source_capture_id, capture_ids)
        # follows the correction, not just the held row -- otherwise
        # a sweep-held commitment stays quarantined after the owner
        # says it is theirs, or stays briefed after they say it is
        # someone else's. Pending review cards follow too.
        await session.flush()
        for commitment in await linked_commitments(session, capture):
            if commitment.id in seen_commitments:
                continue
            seen_commitments.add(commitment.id)
            if actor_kind == "owner" and capture.subject_kind == "self":
                # A commitment also linked to a still-quarantined
                # capture outside this batch stays held.
                data = commitment.data or {}
                other_ids = {
                    str(raw) for raw in (data.get("capture_ids") or [])}
                if data.get("source_capture_id"):
                    other_ids.add(str(data["source_capture_id"]))
                other_ids -= {str(i) for i in found}
                still_held = False
                for raw in other_ids:
                    try:
                        other = await session.get(Capture, uuid.UUID(raw))
                    except (ValueError, TypeError):
                        continue
                    if other is not None and other.user_id == user_id \
                            and capture_quarantined(other):
                        still_held = True
                if still_held:
                    kept_held += 1
                    continue
                was_held = commitment_quarantined(data)
                # Integration-37: claiming the pile settles whose
                # it is, never that a consequential transfer is
                # ratified -- breaker rows stay suggested behind
                # their ratify_consequential card.
                if commitment.status == "suggested" and \
                        not _breaker_held_row(commitment):
                    commitment.status = "planned"
                commitment.data = {**data,
                                   "attribution_pending": False,
                                   "quarantined": False, "held_reason": None,
                                   "attribution_confirmed": True}
                if was_held:
                    promoted += 1
                    released.append(commitment)
            else:
                # Still tracked, still not the owner's to be briefed on.
                # Tracked, quarantined forever from owner brief/push.
                # The explicit correction outranks any earlier
                # confirmation, and scheduled pushes are cancelled.
                await hold_commitment(session, commitment, force=True)
                commitment.data = {**(commitment.data or {}),
                                   "attribution_pending": actor_kind == "unknown",
                                   "quarantined": True,
                                   # ET lifecycle: decided not-mine rows
                                   # are held forever with honest
                                   # accounting -- never re-proposed as
                                   # the owner's, never silently dropped.
                                   **({"attribution_decision": "not_mine",
                                       "attribution_decided_at":
                                           now.isoformat()}
                                      if actor_kind == "other" else {}),
                                   "subject": {"kind": "other",
                                               "label": actor_label or subject_label},
                                   "subject_label": actor_label or subject_label}
                kept_held += 1
            commitment.updated_at = now
            session.add(commitment)
        from app.models.context import ReviewItem

        cards = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == user_id,
            ReviewItem.capture_id == capture.id,
            ReviewItem.status == "pending"))).scalars())
        for card in cards:
            payload = dict(card.payload or {})
            if actor_kind == "owner" and capture.subject_kind == "self":
                payload.pop("attribution_quarantined", None)
                deferred = payload.get("ask_deferred") or {}
                if deferred.get("reason") == "attribution_quarantined":
                    payload.pop("ask_deferred", None)
            else:
                payload["attribution_quarantined"] = True
                payload["ask_deferred"] = {
                    "reason": "attribution_quarantined",
                    "at": now.isoformat()}
            card.payload = payload
            session.add(card)
        # CB: derived claims/readings/loops follow the correction --
        # restored to self on owner correction, quarantined unknown
        # on correction to other (explicitly owner-confirmed derived
        # rows are never overridden; see subjects.retag...).
        from app.services.subjects import retag_derived_for_source

        await retag_derived_for_source(
            session, owner_user_id=user_id,
            source_type="capture", source_id=capture.id)
    # DA: release must re-arm the reminder the hold cancelled --
    # promotion to planned without a push was half the smoke gap.
    if released:
        from app.services.commitments import ensure_due_reminder

        await session.flush()
        for commitment in released:
            await ensure_due_reminder(session, commitment)
    # FJ: ledger the decision (undo snapshot + content-free audit)
    # in the same commit as the correction it describes.
    decisions = await load_attribution_decisions(session, user_id)
    decisions.append({
        "id": decision_id, "at": now.isoformat(),
        "actor_kind": actor_kind, "actor_label": actor_label,
        "subject_kind": subject_kind, "subject_label": subject_label,
        "named_persons": labels,
        # GM: every pile identity claimed, so undo rests the
        # unprovenanced / legacy-shared / any-reason named
        # piles too, not only textual-cue labels + contexts.
        "pile_keys": pile_keys,
        "friction_required": friction_required,
        "confirmation_kinds": confirmation_kinds,
        "learn_alias": learn_alias,
        "learned_aliases": learned, "forgotten_aliases": forgotten,
        "trusted_shared_contexts": trusted_contexts,
        # GF: context keys claimed (resting applies on undo
        # even when learn_alias withheld the trust) and whether
        # this claim itself was a post-undo re-claim.
        "shared_context_keys": sorted(shared_context_keys),
        "reclaim_after_undo": reclaim_after_undo,
        "expanded_capture_ids": expanded_ids,
        "expansion_withheld": expansion_withheld,
        "claimed_scopes": sorted(_claimed_scopes),
        "prior": prior, "undone_at": None,
    })
    await _store_attribution_decisions(session, user_id, decisions)
    await _audit_attribution(
        session, user_id, action="attribution_decision",
        decision_id=decision_id, detail={
            "actor_kind": actor_kind,
            "corrected": len(captures),
            "expanded": len(expanded_ids),
            "expansion_withheld": sum(expansion_withheld.values()),
            "expansion_withheld_reasons": expansion_withheld,
            "friction_required": friction_required,
            "confirmation_kinds": sorted(
                set(confirmation_kinds.values())),
            "learned_aliases": len(learned),
            "forgotten_aliases": len(forgotten),
            "obligations_promoted": promoted,
            "obligations_kept_tracked": kept_held,
            "reclaim_after_undo_count": len(reclaim_after_undo),
            "named_person_hash": _label_hash(sorted(guessed)),
        })
    await session.commit()
    return {"corrected": len(captures), "missing": missing,
            "actor_kind": actor_kind, "obligations_promoted": promoted,
            "obligations_kept_tracked": kept_held,
            "owner_labels_learned": learned,
            "trusted_shared_contexts": trusted_contexts,
            "decision_id": decision_id,
            "friction_required": friction_required,
            "confirmation_kinds": confirmation_kinds,
            "expanded_capture_ids": expanded_ids,
            "expansion_withheld": sum(expansion_withheld.values()),
            "expansion_withheld_reasons": expansion_withheld,
            "reclaim_after_undo": reclaim_after_undo,
            "undo_available": True}


async def undo_attribution_decision(
        session: AsyncSession, user_id: uuid.UUID,
        decision_id: str, *,
        now: datetime | None = None) -> dict:
    """Reverse one attribution decision (FJ recovery drill).

    Restores every touched capture (including same-name expansion)
    to its prior quarantined state and proposal, re-holds linked
    commitments (status back to suggested, pushes cancelled,
    confirmation stamps removed), re-quarantines pending cards,
    removes aliases the decision learned (and restores any a
    not-mine decision forgot), and audits the undo. GF: undoing
    an owner claim also puts the pile in its resting state --
    held restored, alias/trust stays removed, the same pile
    card is recycled (never re-minted), and re-claiming is
    cooldown-blocked then undo-aware-friction-gated (see
    AttributionClaimRestingRequired). Undoing a not-mine
    decision rests nothing: it re-opens the question. A
    decision already undone, or superseded by a later live
    decision over the same capture, refuses rather than
    guessing.
    """
    decisions = await load_attribution_decisions(session, user_id)
    record = next((d for d in decisions
                   if d.get("id") == decision_id), None)
    if record is None:
        raise ValueError("Attribution decision not found")
    if record.get("undone_at"):
        raise ValueError("That attribution decision was already undone")
    touched = {row["capture_id"] for row in record.get("prior") or []}
    # FW: items this decision's alias/context absorbed after the
    # claim are part of its blast radius; a later live decision
    # over any of them supersedes this undo. Order is ledger
    # position, not timestamp strings (same-second decisions).
    absorbed_rows = list((await session.execute(select(Capture).where(
        Capture.user_id == user_id))).scalars()) \
        if (record.get("learned_aliases")
            or record.get("trusted_shared_contexts")) else []
    absorbed = [
        c for c in absorbed_rows
        if str(c.id) not in touched
        and ((c.context_hints or {}).get(ABSORBED_BY_HINT) or {})
        .get("decision_id") == decision_id]
    touched |= {str(c.id) for c in absorbed}
    record_index = decisions.index(record)
    for other in decisions[record_index + 1:]:
        if other.get("undone_at"):
            continue
        if touched & {row["capture_id"]
                      for row in other.get("prior") or []}:
            raise ValueError(
                "A later attribution decision covers these items; "
                "undo that one first")
    now = now or datetime.now(UTC).replace(tzinfo=None)
    restored = 0
    captures: list[Capture] = []
    for row in record.get("prior") or []:
        try:
            capture = await session.get(
                Capture, uuid.UUID(str(row["capture_id"])))
        except (ValueError, TypeError):
            continue
        if capture is None or capture.user_id != user_id:
            continue
        capture.actor_kind = row.get("actor_kind") or "unknown"
        capture.actor_label = row.get("actor_label")
        capture.subject_kind = row.get("subject_kind") or "unknown"
        capture.subject_label = row.get("subject_label")
        capture.attribution_source = (
            row.get("attribution_source") or "inferred")
        capture.attribution_confidence = row.get(
            "attribution_confidence")
        hints = dict(capture.context_hints or {})
        if row.get("attribution_proposal"):
            hints["attribution_proposal"] = row["attribution_proposal"]
        if row.get("attribution_weak"):
            hints["attribution_weak"] = row["attribution_weak"]
        if row.get(ABSORBED_BY_HINT):
            hints[ABSORBED_BY_HINT] = row[ABSORBED_BY_HINT]
        capture.context_hints = hints
        capture.updated_at = now
        session.add(capture)
        captures.append(capture)
        restored += 1
    # FW: re-quarantine post-claim absorption. An absorbed item
    # the owner later explicitly corrected sticks (counted,
    # not silently flipped); everything else returns to held
    # with the pile's proposal so it re-asks with the pile.
    absorbed_restored = 0
    absorbed_kept_explicit = 0
    for capture in absorbed:
        if capture.attribution_source == "explicit" \
                or capture.subject_id is not None:
            absorbed_kept_explicit += 1
            continue
        stamp = (capture.context_hints or {}).get(
            ABSORBED_BY_HINT) or {}
        hints = dict(capture.context_hints or {})
        hints.pop(ABSORBED_BY_HINT, None)
        capture.context_hints = hints
        quarantine_proposal(
            capture,
            guessed_label=stamp.get("label"),
            evidence=["absorbed by a confirmed claim that was "
                      "undone"],
            reason=("textual_cue" if stamp.get("label")
                    else CUELESS_SHARED_CONTEXT))
        capture.updated_at = now
        session.add(capture)
        captures.append(capture)
        absorbed_restored += 1
        restored += 1
    record["absorbed_capture_ids"] = [
        str(c.id) for c in absorbed]
    await session.flush()
    reheld = 0
    irreversible_completed = 0
    seen: set[uuid.UUID] = set()
    # FW: linked commitments in *every* status -- a row completed
    # or cancelled while claimed is exactly the irreversible
    # part undo must stamp and count, and open-only linkage
    # hid it.
    all_commitments = list((await session.execute(
        select(Commitment).where(
            Commitment.owner_user_id == user_id))).scalars())
    for capture in captures:
        for commitment in [c for c in all_commitments
                           if _commitment_links_capture(c, capture)]:
            if commitment.id in seen:
                continue
            seen.add(commitment.id)
            if commitment.status in {"completed", "cancelled"}:
                irreversible_completed += 1
            if capture_quarantined(capture):
                await hold_commitment(session, commitment, force=True)
                data = dict(commitment.data or {})
                data.pop("attribution_confirmed", None)
                data.pop("attribution_decision", None)
                data.pop("attribution_decided_at", None)
                commitment.data = data
                session.add(commitment)
                reheld += 1
        await hold_review_items(session, capture)
        from app.services.subjects import retag_derived_for_source

        await retag_derived_for_source(
            session, owner_user_id=user_id,
            source_type="capture", source_id=capture.id)
    # FW: pushes already sent while claimed cannot be un-sent;
    # count them in the result/audit, never hide them.
    from app.models.files import Notification

    irreversible_sent = 0
    if seen:
        irreversible_sent = len(list((await session.execute(
            select(Notification).where(
                Notification.owner_user_id == user_id,
                Notification.commitment_id.in_(list(seen)),  # type: ignore[attr-defined]
                Notification.status == "delivered"))).scalars()))
    aliases_removed = []
    for label in record.get("learned_aliases") or []:
        if await forget_owner_label(
                session, user_id, label,
                only_decision_id=decision_id):
            aliases_removed.append(label)
    # FO: undo removes shared-context trust the claim learned.
    contexts_untrusted = []
    for context_key in record.get("trusted_shared_contexts") or []:
        if await forget_shared_context_trust(
                session, user_id, context_key,
                only_decision_id=decision_id):
            contexts_untrusted.append(context_key)
    aliases_restored = []
    for label in record.get("forgotten_aliases") or []:
        if await remember_owner_label(
                session, user_id, label, scope="restored",
                decision_id=decision_id):
            aliases_restored.append(label)
    # Retire the decided pile card (its snapshot would suppress
    # re-asking the restored pile); ensure_* below recycles that
    # same row back to pending resting -- GF: never a re-mint,
    # so claim/undo cycles cannot double the card.
    from app.models.context import ReviewItem

    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user_id,
        ReviewItem.kind == "attribution_correction"))).scalars())
    for card in cards:
        payload = dict(card.payload or {})
        result = payload.get("batch_result") or {}
        if result.get("decision_id") == decision_id \
                or payload.get("undoable_decision_id") \
                == decision_id:
            # GM: the undone decision is no longer undoable on
            # any card shape (accepted, or resurrected pending
            # when new captures joined the pile).
            payload.pop("undoable_decision_id", None)
            if card.status != "pending":
                card.status = "dismissed"
                payload["resolved_by"] = "attribution_undone"
                payload["capture_ids"] = []
            card.payload = payload
            card.updated_at = now
            session.add(card)
    record["undone_at"] = now.isoformat()
    # GF/GM resting tombstone, recorded before the ledger
    # store so the ratchet counts this undo exactly once (the
    # helper merges tombstone + prior ledger undos, then +1).
    # Only an undone owner claim rests; undoing not-mine
    # re-opens. Every pile identity the claim touched rests
    # (named any-reason, shared context, unprovenanced,
    # legacy shared); the account username never rests.
    resting = []
    if record.get("actor_kind") == "owner":
        from app.models.auth import User as _UndoUser

        _undo_user = await session.get(_UndoUser, user_id)
        _username_norm = _norm_name(
            getattr(_undo_user, "username", None))
        resting = await _record_undo_resting(
            session, user_id,
            identities=[
                i for i in _record_pile_identities(record)
                if not (i["label"] and _norm_name(i["label"])
                        == _username_norm)],
            now=now)
    record["resting"] = resting
    await _store_attribution_decisions(session, user_id, decisions)
    await _audit_attribution(
        session, user_id, action="attribution_undo",
        decision_id=decision_id, detail={
            "restored": restored, "obligations_reheld": reheld,
            "absorbed_restored": absorbed_restored,
            "absorbed_kept_explicit": absorbed_kept_explicit,
            "irreversible_completed": irreversible_completed,
            "irreversible_sent_notifications": irreversible_sent,
            "aliases_removed": len(aliases_removed),
            "aliases_restored": len(aliases_restored),
            "resting_piles": len(resting),
            "resting_cooldown_days": max(
                [r["cooldown_days"] for r in resting], default=0),
            "named_person_hash": _label_hash(
                record.get("named_persons") or []),
        })
    await session.flush()
    await ensure_attribution_review_cards(session, user_id, now=now)
    await session.commit()
    return {"decision_id": decision_id, "restored": restored,
            "absorbed_restored": absorbed_restored,
            "absorbed_kept_explicit": absorbed_kept_explicit,
            "irreversible_completed": irreversible_completed,
            "irreversible_sent_notifications": irreversible_sent,
            "obligations_reheld": reheld,
            "aliases_removed": aliases_removed,
            "aliases_restored": aliases_restored,
            "shared_contexts_untrusted": contexts_untrusted,
            "resting": resting,
            "undone_at": record["undone_at"]}


async def ensure_attribution_review_cards(
        session: AsyncSession, user_id: uuid.UUID, *,
        now: datetime | None = None) -> list:
    """One coalesced Inbox ask per quarantined pile (DA).

    Smoke c17: held obligations starved brief/push forever because
    the only release door was the ratification surface -- no Inbox
    card ever asked the batched attribution question, so the pile
    and the owner's real-name alias never resolved. This mints (or
    refreshes) exactly one ask-charged ``attribution_correction``
    card per pile, grouped by guessed label so accepting the
    cue-less/shared pile can never release a separately-named
    person's pile. DH audience tier: this card is owner-inbox only
    (never voice/grant/model/push), so its summary names held items
    as evidence. ER (c30): a named pile leads with whose name the
    items carry ("addressed to Robin Ashford: X, due Y"), never
    "might be yours" -- that hedge invited claiming another
    person's pile. The card states the held-by-default state and
    puts "Not mine — keep held" first; ignoring it ratifies
    nothing. A dismissed or decided pile is not re-asked until
    new captures join it. Caller commits.
    """
    from app.models.context import ReviewItem

    captures = list((await session.execute(select(Capture).where(
        Capture.user_id == user_id,
        Capture.actor_kind == "unknown"))).scalars())
    piles: dict[str, tuple[str | None, list[Capture]]] = {}
    for capture in captures:
        if capture.subject_id is not None \
                or capture.attribution_source == "explicit":
            continue
        proposal = (capture.context_hints or {}).get(
            "attribution_proposal") or {}
        if not proposal:
            continue
        label = str(proposal.get("guessed_label") or "").strip() or None
        # GD: nameless piles stay distinct by reason -- claiming
        # the unprovenanced pile must never release the FO
        # shared-context pile (or a legacy cue-less pile), whose
        # evidence and claim consequence differ.
        if label:
            key = label.casefold()
        elif proposal.get("reason") == UNPROVENANCED_EXTERNAL:
            key = "__unprovenanced__"
        else:
            key = "__shared__"
        piles.setdefault(key, (label, []))[1].append(capture)
    existing = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user_id,
        ReviewItem.kind == "attribution_correction"))).scalars())
    # Integration-19 (DB x DA/CV): a pending card whose pile no
    # longer exists (every capture decided on another door) is
    # stale. Retire it so its deferred state cannot hold the DB
    # structure reserve or linger as an undecidable ask.
    for card in existing:
        if card.status == "pending" and (
                card.payload or {}).get("group_key") not in piles:
            card.status = "dismissed"
            card.payload = {
                k: v for k, v in (card.payload or {}).items()
                if k != "ask_deferred"}
            card.payload = {**card.payload,
                            "resolved_by": "pile_resolved_elsewhere"}
            card.updated_at = datetime.now(UTC).replace(tzinfo=None)
            session.add(card)
    if not piles:
        await session.flush()
        return []
    # FJ: a pile naming someone other than the account name / a
    # confirmed alias carries claim friction on the card itself, so
    # the client renders type-the-name before the claim can land.
    from app.models.auth import User
    from app.services.amendments import charge_review_item_ask

    _user = await session.get(User, user_id)
    _username_norm = _norm_name(getattr(_user, "username", None))
    _known_names = {_username_norm} | {
        _norm_name(r["label"])
        for r in await load_owner_alias_records(session, user_id)}
    _known_names.discard("")
    # GF: resting state rides the card itself, so the client
    # renders the cooldown / fresh-friction requirement instead
    # of offering a claim tap that can only churn.
    _moment = now or datetime.now(UTC).replace(tzinfo=None)
    _resting = await load_undo_resting(session, user_id)
    _decisions = await load_attribution_decisions(session, user_id)
    cards = []
    # Largest pile first: the daily structure cap may defer later
    # piles, and the biggest held pile is the one starving brief/push.
    for key, (label, pile) in sorted(
            piles.items(), key=lambda kv: (-len(kv[1][1]), kv[0])):
        pile_ids = sorted(str(c.id) for c in pile)
        _pendings = [c for c in existing if c.status == "pending"
                     and (c.payload or {}).get("group_key") == key]
        pending = _pendings[0] if _pendings else None
        # GF no-doubling: duplicate pending cards for one pile
        # (however minted) retire to the single surviving row.
        for _dup in _pendings[1:]:
            _dup.status = "dismissed"
            _dup.payload = {
                **{k: v for k, v in (_dup.payload or {}).items()
                   if k != "ask_deferred"},
                "resolved_by": "duplicate_attribution_card",
                "capture_ids": []}
            _dup.updated_at = _moment
            session.add(_dup)
        # GF card recycling: a pile that asks again (new captures
        # joined a decided pile, or an undo restored it resting)
        # resurrects its prior card row instead of minting a
        # same-title twin -- claim/undo churn doubled inbox
        # cards 15/14 in c36. A decided pile with no new
        # captures still does not re-ask.
        _prior = None
        if pending is None:
            _priors = [
                c for c in existing
                if c.status in {"dismissed", "rejected", "accepted"}
                and (c.payload or {}).get("group_key") == key]
            if _priors and any(
                    set(pile_ids) <= {
                        str(raw) for raw in
                        (c.payload or {}).get("capture_ids") or []}
                    and (c.payload or {}).get("resolved_by")
                    != "attribution_undone"
                    for c in _priors):
                continue  # decided/dismissed pile: do not re-ask
            _prior = _priors[-1] if _priors else None
        count = len(pile)
        _unprovenanced_pile = not label and any(
            ((c.context_hints or {}).get("attribution_proposal")
             or {}).get("reason") == UNPROVENANCED_EXTERNAL
            for c in pile)
        # ER: held state + named person lead; the question trails.
        title = (
            f"Held — addressed to {label}: are these yours? "
            f"({count} item{'s' if count != 1 else ''})"
            if label else
            f"Held — no source info: are these yours? "
            f"({count} item{'s' if count != 1 else ''})"
            if _unprovenanced_pile else
            f"Held from a shared source — are these yours? "
            f"({count} item{'s' if count != 1 else ''})")
        # DH owner-tier hedged naming (inbox only): name up to
        # three held obligations so the owner can recognise the
        # pile without opening it. DL x DH (integration-24):
        # sensitive titles name here too, labelled owner-only /
        # not broadcast-safe; broadcast/grant/model never render
        # this field.
        from app.services.amendments import owner_sensitive_annotation
        from app.services.commitments import commitment_local_due_date

        owner_items: list[dict] = []
        seen_titles: set[str] = set()
        for capture in pile:
            for commitment in await linked_commitments(session, capture):
                name = str(commitment.title or "").strip()
                if not name or name.casefold() in seen_titles:
                    continue
                seen_titles.add(name.casefold())
                due = commitment_local_due_date(commitment)
                owner_items.append({
                    "title": name[:160],
                    "due": str(due)[:10] if due else None,
                    # ER: named pile = evidence of whose, not a
                    # "might be yours" suggestion. Cue-less pile
                    # keeps the hedge (no name evidence either way).
                    "hedged_line": (
                        (f"addressed to {label}: {name[:160]}"
                         if label else
                         f"might be yours: {name[:160]}")
                        + (f", due {str(due)[:10]}" if due else "")
                        + " -- held, not tracked as yours"),
                    **owner_sensitive_annotation(name),
                })
        owner_items.sort(key=lambda item: (
            item["due"] is None, item["due"] or "", item["title"]))
        shown = owner_items[:3]
        named = "; ".join(item["hedged_line"] for item in shown)
        if len(owner_items) > len(shown):
            named += f"; +{len(owner_items) - len(shown)} more held"
        # GM: friction follows the pile identity, whatever the
        # hold reason -- a named-other pile held as
        # shared_source was a one-tap claim, and a legacy
        # nameless shared pile had no ack at all. Named self /
        # confirmed alias stays one tap.
        _claim_friction = bool(label) and _norm_name(label) not in \
            _known_names
        _shared_context_pile = not label and any(
            ((c.context_hints or {}).get("attribution_proposal")
             or {}).get("reason") == CUELESS_SHARED_CONTEXT
            for c in pile)
        if _shared_context_pile or _unprovenanced_pile:
            _claim_friction = True
        # GF/GM resting entry for this pile: any identity the
        # pile carries (label, context, unprovenanced, legacy
        # shared). Username never rests. Latest cooldown wins
        # when several identities rest.
        _resting_entries = [
            entry for identity in _identities_of(pile)
            if not (identity["label"] and _norm_name(
                identity["label"]) == _username_norm)
            and (entry := _resting_entry(
                _resting, _decisions, identity=identity,
                now=_moment)) is not None]
        _resting_entry_card = max(
            _resting_entries,
            key=lambda e: str(e["cooldown_until"] or ""),
            default=None)
        if _resting_entry_card is not None:
            _claim_friction = True
        if _resting_entry_card is not None:
            _claim_friction = True
        _resting_note = ""
        if _resting_entry_card is not None:
            _resting_note = (
                " This pile is resting held after an undone "
                f"claim (undo #{_resting_entry_card['undo_count']}"
                "): the alias/trust stays removed. "
                + (f"Re-claiming is paused until "
                   f"{_resting_entry_card['cooldown_until']}; "
                   "typing the name again or repeating the "
                   "generic acknowledgement does not release "
                   "it. "
                   if _resting_entry_card["in_cooldown"] else
                   "Re-claiming needs fresh friction: an "
                   "acknowledgement that you undid the earlier "
                   "claim and are claiming again, naming the "
                   "consequence; typing the name alone or the "
                   "generic acknowledgement no longer "
                   "suffices. ")
                + "Not-mine keeps it held for good.")
        # ER: evidence first, held-by-default explicit, not-mine
        # the named action for a name that is not the owner's.
        if label:
            summary = (
                f"Evidence: {'these items name' if count != 1 else 'this item names'} "
                f"{label}. "
                + (f"{named}. " if named else "")
                + "They are held by default: ignoring this card "
                "keeps them out of your reminders and briefs and "
                "decides nothing. "
                f"If {label} is not your name, choose \"Not mine — "
                "keep held\". Only choose \"These are mine\" if "
                f"{label} is you (your name or alias) — that "
                "releases them and tracks their deadlines as yours."
                + (f" Claiming needs you to type the name "
                   f"{label!r}: {claim_consequence(label)}"
                   if _claim_friction
                   and _resting_entry_card is None else "")
                + _resting_note)
        elif _unprovenanced_pile:
            summary = (
                "Evidence: these arrived with no source "
                "information -- no account, device or connected "
                "source asserted whose they are -- so whose they "
                "are is uncertain. "
                + (f"{named}. " if named else "")
                + "They are held by default: ignoring this card "
                "keeps them out of your reminders and briefs and "
                "decides nothing. Choose \"Not mine — keep held\" "
                "if you don't recognise them; only choose \"These "
                "are mine\" if they are yours — that releases them "
                "and tracks their deadlines as yours. Claiming "
                "needs you to acknowledge that consequence: "
                + unprovenanced_claim_consequence()
                + _resting_note)
        elif _shared_context_pile:
            summary = (
                "Evidence: these arrived through a shared "
                "account/device context with no name attached, so "
                "whose they are is uncertain. "
                + (f"{named}. " if named else "")
                + "They are held by default: ignoring this card "
                "keeps them out of your reminders and briefs and "
                "decides nothing. Choose \"Not mine — keep held\" "
                "if you don't recognise them; only choose \"These "
                "are mine\" if they are yours — that releases them "
                "and tracks their deadlines as yours."
                + _resting_note)
        else:
            summary = (
                "Evidence: these came from a shared source with no "
                "name attached. "
                + (f"{named}. " if named else "")
                + "They are held by default: ignoring this card "
                "keeps them out of your reminders and briefs and "
                "decides nothing. Choose \"Not mine — keep held\" "
                "if you don't recognise them; only choose \"These "
                "are mine\" if they are yours — that releases them "
                "and tracks their deadlines as yours. Claiming "
                "needs you to acknowledge that consequence: "
                + shared_context_claim_consequence()
                + _resting_note)
        # GM: a decided pile that re-asks because new captures
        # joined resurrects this same card pending -- and used
        # to strip batch_result, so the card-door undo of the
        # live claim 409'd and the actor simply claimed the
        # enlarged pile again (c37B undo attempts 14, only 5
        # completions). Preserve the undoable decision id
        # across resurrection/refresh until it is undone.
        _prior_payload = ((pending or _prior).payload or {}) \
            if (pending or _prior) is not None else {}
        _undoable_decision_id = (
            _prior_payload.get("undoable_decision_id")
            or (_prior_payload.get("batch_result") or {}).get(
                "decision_id"))
        if (_prior_payload.get("undo_result") or {}).get(
                "decision_id") == _undoable_decision_id \
                or _prior_payload.get("resolved_by") \
                == "attribution_undone":
            _undoable_decision_id = None
        payload = {
            "group_key": key, "guessed_label": label,
            "capture_ids": pile_ids,
            "undoable_decision_id": _undoable_decision_id,
            # Owner-inbox tier only; broadcast/grant/model surfaces
            # must never render this field (see held_naming_allowed).
            "owner_held_items": shown,
            "audience": AUDIENCE_OWNER,
            # DD: reserve-expiry clock starts when the pile first
            # asks, whether it surfaces at once or defers; retries
            # preserve the first stamp.
            "attribution_since": (
                ((pending or _prior).payload or {}).get(
                    "attribution_since")
                if (pending or _prior) is not None else None)
            or _moment.isoformat(),
            # EM: explicit distinct decision; generic accept is
            # not an attribution verdict and default stays held.
            "requires_explicit_attribution": True,
            "default_held": True,
            # ER: machine-readable card evidence so clients (and
            # the sim actor) decide from what the card shows:
            # who is named, that held is the default, and which
            # choice is prominent. guessed_label kept for compat.
            "named_person": label,
            "attribution_evidence": {
                "named_person": label,
                "item_titles": [i["title"] for i in shown],
                "default": "held",
                "if_ignored": "stays held, not tracked as yours",
                "prominent_choice": ATTRIBUTION_NOT_MINE,
                # FO: provenance uncertainty, machine-readable.
                "shared_context": _shared_context_pile,
                # GD: provenance absence, machine-readable --
                # distinct from FO shared context, never merged.
                "provenance_absent": _unprovenanced_pile,
                "channel": ("shared_unknown"
                            if _unprovenanced_pile else None),
                "attribution_uncertainty": (
                    "high" if (_shared_context_pile
                               or _unprovenanced_pile) else None),
            },
            # FJ: proportional claim friction, machine-readable.
            # Named-self / confirmed-alias / legacy cue-less piles
            # require none; a named-other claim must type the name
            # (or ack the consequence), and an FO cue-less
            # shared-context claim must ack the consequence, in
            # value.claim_confirmation.
            "claim_friction": {
                "required": _claim_friction,
                "named_person": label if _claim_friction else None,
                "kind": (
                    "undo_aware_consequence_ack"
                    if _resting_entry_card is not None else
                    "consequence_ack"
                    if (_shared_context_pile
                        or _unprovenanced_pile)
                    else "type_the_name" if _claim_friction
                    else None),
                "prompt": (
                    f"Resting held after an undone claim: "
                    f"re-claiming is paused until "
                    f"{_resting_entry_card['cooldown_until']}"
                    if _resting_entry_card is not None
                    and _resting_entry_card["in_cooldown"] else
                    "Acknowledge that you undid the earlier "
                    "claim and are claiming again, naming the "
                    "consequence"
                    if _resting_entry_card is not None else
                    "Acknowledge: these are mine and their "
                    "deadlines will be tracked as mine"
                    if (_shared_context_pile
                        or _unprovenanced_pile) else
                    f"Type {label!r} to claim these items"
                    if _claim_friction else None),
                "consequence": (
                    unprovenanced_claim_consequence()
                    if _unprovenanced_pile else
                    shared_context_claim_consequence()
                    if _shared_context_pile else
                    claim_consequence(label)
                    if _claim_friction and label else None),
                "value_field": "claim_confirmation",
                "undo_available": True,
                # GF resting state, machine-readable.
                "resting": (
                    {k: _resting_entry_card[k] for k in (
                        "undo_count", "cooldown_days",
                        "last_undone_at", "cooldown_until",
                        "in_cooldown", "reclaim_requires")}
                    if _resting_entry_card is not None else None),
            },
            "reasons": sorted({
                str(((c.context_hints or {}).get(
                    "attribution_proposal") or {}).get("reason") or "")
                for c in pile} - {""}),
        }
        card = pending or _prior
        if card is not None:
            # EM: legacy pending cards stored generic accept/
            # reject/dismiss choices; refresh to the distinct
            # attribution ids so no client renders a generic tap.
            # GF: a resurrected prior card sheds its decided
            # stamps -- it is the same ask, resting/re-opened,
            # not a new twin.
            card.choices = [dict(c) for c in ATTRIBUTION_CHOICES]
            card.title = title
            card.summary = summary
            card.priority = "high"
            card.status = "pending"
            card.decided_at = None
            card.payload = {
                **{k: v for k, v in (card.payload or {}).items()
                   if k not in {"batch_result", "undo_result",
                                "resolved_by",
                                "skipped_already_decided"}},
                **payload}
            card.updated_at = _moment
            session.add(card)
        else:
            card = ReviewItem(
                user_id=user_id, kind="attribution_correction",
                source_type="attribution_pile", source_id=uuid.uuid4(),
                title=title, summary=summary, payload=payload,
                consequential=True, confidence=WEAK_CAP, priority="high",
                choices=[dict(c) for c in ATTRIBUTION_CHOICES])
            session.add(card)
            existing.append(card)
        await session.flush()
        await charge_review_item_ask(session, card, now=now)
        cards.append(card)
    await session.flush()
    return cards



async def held_due_signal(
    session: AsyncSession, user_id: uuid.UUID, *, today: date,
    suppression_patterns: list | None = None,
    horizon_days: int = 1,
    audience: str = AUDIENCE_BROADCAST,
) -> dict | None:
    """Hedged signal for still-held due items (DC c19; DH tiers).

    Audience decides naming: broadcast (lock screen/APNs/speaker,
    the default), grant/MCP and model tiers get exactly a count
    plus a due window ("2 held items due tomorrow -- decide
    attribution") and no title ever. The authenticated-owner tier
    (owner brief/inbox) additionally gets ``items`` with hedged
    lines ("might be yours: X, due Y -- tap to decide") and an
    ``owner_message``; hedged naming asserts no ownership and
    silence ratifies nothing. Unknown audiences fail closed to
    count-only. Window: recent-overdue (<=7d, AD decay) through
    tomorrow, matching the brief/push due-soon horizon; ancient held
    overdue decays to silence like every other provisional surface.
    Conditional/negated, cancellation-announced, and
    unresolved-date rows are excluded (CZ2 walls); sensitive rows
    count on every tier and name hedged+labelled on the owner tier
    only (DL x DH), identity twins
    count once (CZ1), and suppressed topics are not even counted.

    DD (smoke c20): the window is deadline-local -- due-tomorrow
    must not read as day-after-tomorrow through the UTC date -- and
    still-held rows keep counting after their pile is rejected
    ("not mine" leaves them held; the hedge stays count-only and
    its wording stops asking for a decision already made).

    DF (smoke c22): the push rungs pass ``horizon_days=3`` so the
    count opens in the AT lead window (due-3d..due-48h reads "due
    soon", never "overdue") instead of first surfacing on/after the
    due day. The brief keeps the default tomorrow horizon, so its
    signal shape is unchanged; the lead signal additionally carries
    ``earliest_due`` for the sweep's fire-time computation.
    """
    from app.services.brief_quality import matches_suppression
    from app.services.commitments import (
        commitment_local_due_date,
        obligation_identity_match,
    )

    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user_id,
        Commitment.status.in_(["suggested", "planned", "in_progress"]),  # type: ignore[attr-defined]
    ))).scalars())
    rows.sort(key=lambda r: (r.created_at, str(r.id)))
    kept: list[tuple[str, date, bool]] = []
    # FE volume: wall label sets once, not per row.
    _pending_labels = await pending_attribution_labels(session, user_id)
    _decided_labels = await decided_other_labels(session, user_id)
    for row in rows:
        data = row.data or {}
        if not await commitment_link_quarantined(
                session, user_id, data, row.mapping_key,
                title=row.title,
                pending_labels=_pending_labels,
                decided_labels=_decided_labels):
            continue
        title = str(row.title or "").strip()
        if not title:
            continue
        if suppression_patterns and matches_suppression(
                title, suppression_patterns):
            continue
        if data.get("cancellation"):
            continue
        if data.get("date_status") in {"conflict", "unknown", "ambiguous"}:
            continue
        if data.get("date_needs_review") or data.get("requires_review") \
                or data.get("extraction_uncertain"):
            continue
        if str(data.get("modality") or "").casefold() in {
                "possible", "uncertain", "conditional"}:
            continue
        if str(data.get("polarity") or "").casefold() == "negative":
            continue
        # DD: conditional/negated readings flagged on the row (the
        # preview flags/blockers shape) are excluded, not just the
        # modality/polarity fields.
        row_flags = {
            str(flag).casefold()
            for key in ("flags", "blockers")
            for flag in (data.get(key) or [])
            if isinstance(flag, str)}
        if row_flags & {"conditional", "conditional_obligation",
                        "negated", "negative"} or data.get("conditional"):
            continue
        # Integration-20 (DC x CZ2) + DK: measured weak readings are
        # not even counted, via the one naming predicate's floor --
        # interpretation only, never the attribution-cap column.
        # Audience/quarantine walls above are unchanged (DH).
        interpretation = data.get("interpretation_confidence")
        if interpretation is None and isinstance(
                data.get("extraction"), dict):
            interpretation = data["extraction"].get(
                "interpretation_confidence")
        from app.services.naming_gate import hedged_nameable

        if not hedged_nameable(
                title=title,
                modality=data.get("modality"),
                polarity=data.get("polarity"),
                interpretation_confidence=(
                    float(interpretation)
                    if interpretation is not None else None),
                flags=[*(data.get("flags") or []),
                       *(data.get("blockers") or [])]):
            continue
        # DD: deadline-local due date, never the UTC date of due_at
        # (a Jan 7 23:59 Vancouver deadline is Jan 8 in UTC and read
        # as outside the due-tomorrow window in c20).
        raw_due = commitment_local_due_date(row)
        due: date | None = None
        if raw_due:
            try:
                due = date.fromisoformat(str(raw_due)[:10])
            except ValueError:
                due = None
        if due is None or not (today - timedelta(days=7) <= due
                               <= today + timedelta(
                                   days=max(1, horizon_days))):
            continue
        if any(obligation_identity_match(kept_title, kept_due.isoformat(),
                                         title, due.isoformat())
               for kept_title, kept_due, _undecided in kept):
            continue
        kept.append((title, due, bool(data.get("attribution_pending"))))
    if not kept:
        return None
    earliest = min(due for _title, due, _undecided in kept)
    if earliest < today:
        window, when = "overdue", "overdue"
    elif earliest == today:
        window, when = "today", "due today"
    elif earliest == today + timedelta(days=1):
        window, when = "tomorrow", "due tomorrow"
    else:
        # DF lead window: due in 2-3 days is "due soon", and the
        # count in the message is that bucket only -- a due-soon
        # row must never inflate an "overdue" count (or vice versa).
        window, when = "due_soon", "due soon"
    count = len(kept)
    if window == "due_soon":
        message_count = count
    else:
        message_count = sum(
            1 for _t, due, _u in kept
            if due <= today + timedelta(days=1))
    # Post-reject still-held rows keep counting, but the decision
    # was already made -- only undecided piles ask for attribution.
    suffix = ("decide attribution"
              if any(undecided for _t, _d, undecided in kept)
              else "still held")
    signal = {
        "count": count,
        # DE: how many counted rows still await an attribution
        # decision. A standalone count push (escalation sweep) is
        # warranted only for undecided piles; post-reject still-held
        # rows keep counting for brief/append but never stand alone.
        "undecided_count": sum(
            1 for _t, _d, undecided in kept if undecided),
        "window": window,
        "message": (
            f"{message_count} held item"
            f"{'s' if message_count != 1 else ''} {when} "
            f"-- {suffix}"),
    }
    if held_naming_allowed(audience):
        signal["audience"] = AUDIENCE_OWNER
        # Owner tier only. Sorted soonest-first, capped like other
        # named brief lines; the count above stays exact.
        from app.services.amendments import owner_sensitive_annotation

        items = [{
            "title": title,
            "due": due.isoformat(),
            "undecided": undecided,
            "hedged_line": (
                f"might be yours: {title}, due {due.isoformat()}"
                " -- tap to decide" if undecided else
                f"still held: {title}, due {due.isoformat()}"),
            # DL x DH: sensitive held titles name on the owner
            # tier only, labelled; other tiers never reach here.
            **owner_sensitive_annotation(title),
        } for title, due, undecided in sorted(
            kept, key=lambda row: (row[1], row[0].casefold()))[:5]]
        signal["items"] = items
        signal["owner_message"] = "; ".join(
            item["hedged_line"] for item in items) + (
            f"; +{count - len(items)} more held"
            if count > len(items) else "")
    if horizon_days > 1:
        signal["earliest_due"] = earliest.isoformat()
        # Integration-23 (DF x DE/DD): the standalone rung is
        # warranted by the undecided bucket only, so it needs its
        # own window/message/earliest. A post-reject overdue row
        # must not lend urgency, framing, or count to an undecided
        # due-soon standalone (post-reject never stands alone, and
        # the lead slot / recently-deciding suppression key on the
        # undecided window); the overall count/message above still
        # serve brief/append, where post-reject rows keep counting.
        undecided = [due for _t, due, u in kept if u]
        if undecided:
            u_earliest = min(undecided)
            if u_earliest < today:
                u_window, u_when = "overdue", "overdue"
            elif u_earliest == today:
                u_window, u_when = "today", "due today"
            elif u_earliest == today + timedelta(days=1):
                u_window, u_when = "tomorrow", "due tomorrow"
            else:
                u_window, u_when = "due_soon", "due soon"
            u_count = len(undecided) if u_window == "due_soon" else sum(
                1 for due in undecided
                if due <= today + timedelta(days=1))
            signal["undecided_window"] = u_window
            signal["undecided_earliest_due"] = u_earliest.isoformat()
            signal["undecided_message"] = (
                f"{u_count} held item{'s' if u_count != 1 else ''} "
                f"{u_when} -- decide attribution")
    return signal


# --- BX: default-self hole -------------------------------------------------
# Sources that may carry owner/self trust. "default"/missing is not a
# source: it is the absence of attribution (BS row 23).
TRUSTED_SOURCES = frozenset({
    "explicit", "owner_authored", "device", "mcp_client", "source", "clip",
})
_NAME = r"[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2}"
_STOP_NAMES = frozenset({
    "thanks", "thank", "reminder", "subject", "from", "calendar", "mail",
    "hello", "dear", "hi", "hey", "team", "all", "everyone", "there",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
})
# DH (disease D1): about-vs-belonging. A cue that an obligation is
# *about* another person ("Call Maya", "Dentist for Maya", "Maya:
# bring forms", "Maya's appointment") is the normal shape of a
# parent's/partner's/student's life -- it tags the subject, it does
# not make the actor someone else, and it never quarantines. Only
# *belonging* cues defeat default-self: the other person is the
# addressee (greeting), the speaker (self-identification, first-
# person sender), or explicitly "not for you". Subject/actor
# conflation was the pile-generator.
# (pattern, evidence, external_only, belonging)
_CUE_PATTERNS = (
    (re.compile(rf"\b({_NAME})\s+here\b"), "speaker named themselves", False, True),
    (re.compile(rf"\b[Tt]his is\s+({_NAME})\b"), "speaker named themselves", False, True),
    (re.compile(rf"\bI(?:'m| am)\s+({_NAME})\b"), "speaker named themselves", False, True),
    (re.compile(rf"(?m)^\s*(?:Hi|Hello|Dear|Hey)\s+({_NAME})\s*[,!]"),
     "addressed to a named person", True, True),
    (re.compile(rf"\bfor\s+({_NAME})\b"), "about a named person", True, False),
    (re.compile(rf"(?m)^\s*({_NAME})\s*:"), "titled with a named person", True, False),
    (re.compile(rf"\b({_NAME})'s\s+(?:appointment|licence|license|insurance|"
                r"timesheet|shift|shifts|retreat|deadline|renewal|premium)\b"),
     "possessive obligation about a named person", True, False),
    (re.compile(rf"(?m)^\s*(?:Renew|Pay|Submit|Book|Call|Collect|Return)\s+"
                rf"({_NAME})\b"), "obligation about a named person", True, False),
)
_FROM_RE = re.compile(rf"(?m)^From:\s*({_NAME})\s*<[^>]+>")
_SIGNOFF_RE = re.compile(rf"(?m)[\u2014\u2013-]\s*({_NAME})\s*$")
_FIRST_PERSON_RE = re.compile(r"\b(my|I|me)\b")


def _clean_name(raw: str) -> str | None:
    words = [w for w in raw.split() if w.casefold() not in _STOP_NAMES]
    # A cue name must start with a non-stopword; trailing stopwords trim.
    if not words or raw.split()[0].casefold() in _STOP_NAMES:
        return None
    return " ".join(words[:3])


def _is_owner_name(name: str, owner_labels) -> bool:
    """FW alias scope: exact label, or first name alone.

    Pre-FW any shared token matched, so one typed claim learning
    "Robin Ashford" silently absorbed "Hi Maya Ashford" (same
    surname), "Hi Robin Chen" (same first name) and "Hi
    Ashford" forever, with no ask and no friction -- broadening
    far beyond the consequence the claimant confirmed. Now the
    alias covers exactly what the consequence states: the full
    name, or its first name alone (the normal greeting form).
    Anything else is a different person until decided.
    """
    name_norm = _norm_name(name)
    if not name_norm:
        return False
    for label in owner_labels or []:
        label_norm = _norm_name(str(label)) if label else ""
        if not label_norm:
            continue
        if name_norm == label_norm:
            return True
        if " " not in name_norm \
                and name_norm == label_norm.split()[0]:
            return True
    return False


def textual_cues(text: str | None, *, owner_labels=(),
                 external: bool = True) -> dict:
    """Named-person cues: {other, about, owner_named, not_for_you}.

    ``other`` = belonging cues only (addressee/speaker): these
    defeat default-self and may quarantine. ``about`` = subject
    cues ("for Maya", "Call Maya"): tag-only, never quarantine.
    "This is for Robin, not for you" promotes its about-name to
    belonging -- the text explicitly excludes the owner.
    Deterministic and propose-only: a cue never asserts the other
    person. Sender headers alone are not a cue (reminders@ sends
    the owner's mail too); a named sender with first-person body /
    matching sign-off is the actor speaking.
    """
    body = text or ""
    other: list[tuple[str, str]] = []
    about: list[tuple[str, str]] = []
    owner_named = False
    seen_other: set[str] = set()
    seen_about: set[str] = set()
    for pattern, evidence, external_only, belonging in _CUE_PATTERNS:
        if external_only and not external:
            continue
        for match in pattern.finditer(body):
            name = _clean_name(match.group(1))
            if not name:
                continue
            if _is_owner_name(name, owner_labels):
                owner_named = True
            elif belonging and name.casefold() not in seen_other:
                seen_other.add(name.casefold())
                other.append((name, evidence))
            elif not belonging and name.casefold() not in seen_about:
                seen_about.add(name.casefold())
                about.append((name, evidence))
    sender = _FROM_RE.search(body)
    if sender and _FIRST_PERSON_RE.search(body):
        name = _clean_name(sender.group(1))
        signoff = _SIGNOFF_RE.search(body)
        signed = _clean_name(signoff.group(1)) if signoff else None
        if name and (signed is None or signed.casefold() == name.casefold()):
            if _is_owner_name(name, owner_labels):
                owner_named = True
            elif name.casefold() not in seen_other:
                seen_other.add(name.casefold())
                other.append((name, "named sender speaking in first person"))
    if owner_labels and any(
            text_names_label(body, str(label))
            for label in owner_labels if label):
        owner_named = True
    not_for_you = "not for you" in body.casefold()
    if not_for_you and about and not other:
        other = [(about[0][0], "stated to be for a named person, not for you")]
        about = about[1:]
    # A name that is both subject and addressee is belonging; do
    # not also report it as merely-about.
    about = [(n, e) for n, e in about if n.casefold() not in seen_other]
    return {"other": other, "about": about, "owner_named": owner_named,
            "not_for_you": not_for_you}


def needs_attribution_check(capture) -> bool:
    """Owner/self without source+confidence is never silently trusted."""
    if getattr(capture, "actor_kind", None) != "owner":
        return True
    if getattr(capture, "subject_kind", None) == "unknown":
        return True
    source = getattr(capture, "attribution_source", None)
    if not source or source == "default" or source == "inferred":
        return True
    confidence = getattr(capture, "attribution_confidence", None)
    return confidence is None or confidence < 0.6


def capture_quarantined(capture) -> bool:
    """Held out of brief/push/inference until attribution is corrected."""
    if getattr(capture, "actor_kind", "owner") != "owner":
        return True
    return getattr(capture, "subject_kind", "self") != "self" \
        and getattr(capture, "subject_id", None) is None


def capture_held_or_weak(capture) -> bool:
    """GK: held pile member or weak-attribution texture.

    Quarantined captures (FO/GD/textual-cue holds) plus
    attribution_weak captures (non-consequential pile texture:
    owner-surfaced hedged, but DT seeds no personal structure
    from it). Either way the capture cannot name or ratify a
    structure facet as the owner's.
    """
    return capture_quarantined(capture) \
        or attribution_weak_tag(capture) is not None


async def held_pile_facet_wall(
        session: AsyncSession, user_id, texts, *,
        source_refs=(), pattern: dict | None = None) -> str | None:
    """GK: a held pile's facets must not ratify or be named (c37).

    c37 leak FAILed both GD readings (adapter 2/2, as-is 2/4)
    on ratified Harborview Dental / Sunrise Yoga structures
    while the pile obligations stayed held count-only: the
    non-consequential weekly-update texture was weak-tagged
    (DT seeding wall held deterministically), but the model
    nightly packet carried weak captures as ordinary self
    evidence, proposed the facets named, and a generic accept
    ratified them -- EM's wall only knew pending person names
    and quarantined source refs, neither of which a cue-less
    pile facet carries. This wall closes every door with one
    predicate; returns the wall reason or None:

    * label naming a pending-attribution person (EM, unchanged);
    * pattern marked attribution_weak_only (DT);
    * any source_ref into a held-or-weak capture;
    * label whose subject tokens appear in held/weak captures
      and in no strong owner capture -- the pile is the only
      evidence this facet exists. A facet the owner also has
      strong evidence for (their own Yoga studio beside the
      pile's) is theirs to ratify; pile membership stays capped
      by the weak ceiling, it does not veto the owner's facet.

    Claiming the pile clears quarantine + weak tags
    (batch_correct), so the wall lifts exactly when attribution
    is decided -- never by a generic structure accept.
    """
    if isinstance(texts, (str, type(None))):
        texts = [texts]
    labels = [str(t).strip() for t in texts if t and str(t).strip()]
    wall = await attribution_wall_label(session, user_id, labels)
    if wall:
        return f"pending attribution for {wall}"
    pattern = pattern or {}
    if pattern.get("attribution_weak_only") or \
            "attribution_weak_only" in (
                pattern.get("evidence_holds") or []):
        return "attribution_weak_only evidence"
    refs = list(source_refs or ()) + list(
        pattern.get("source_refs") or ())
    for ref in refs:
        try:
            capture_id = uuid.UUID(str(ref).split(":", 1)[-1])
        except (ValueError, TypeError):
            continue
        capture = await session.get(Capture, capture_id)
        if capture is not None and capture.user_id == user_id \
                and capture_held_or_weak(capture):
            return "held/weak source capture"
    if not labels:
        return None
    from app.services.subject_identity import subject_tokens

    label_tokens = [subject_tokens(label) for label in labels]
    label_tokens = [t for t in label_tokens if len(t) >= 2 or (
        len(t) == 1 and len(next(iter(t))) >= 5)]
    if not label_tokens:
        return None
    # Cache the capture scan on the session (identity-map rows,
    # so in-place claim/weak clearing is seen; count key catches
    # newly ingested rows). Nightly demote + card minting call
    # this per structure/proposal.
    _ids = list((await session.execute(select(Capture.id).where(
        Capture.user_id == user_id,
        col(Capture.text_content).is_not(None)))).scalars())
    _cache = session.info.get("gk_facet_captures")
    if _cache is None or _cache[0] != (str(user_id), len(_ids)):
        captures = list((await session.execute(select(Capture).where(
            Capture.user_id == user_id,
            col(Capture.text_content).is_not(None)))).scalars())
        session.info["gk_facet_captures"] = (
            (str(user_id), len(_ids)), captures)
    else:
        captures = _cache[1]
    for tokens in label_tokens:
        held_evidence = strong_evidence = False
        for capture in captures:
            text = f"{capture.intent or ''} " \
                   f"{capture.text_content or ''}"
            if not tokens <= subject_tokens(text):
                continue
            if capture_held_or_weak(capture):
                held_evidence = True
            elif capture.actor_kind == "owner" and \
                    (capture.subject_kind or "self") == "self":
                strong_evidence = True
        if held_evidence and not strong_evidence:
            return "held pile facet (no strong owner evidence)"
    return None


async def demote_held_pile_facets(
        session: AsyncSession, user_id) -> int:
    """GK sweep: un-name/un-ratify pile facets minted pre-wall.

    Candidate/proposed/ratified structures whose only evidence
    is the held/weak pile return to candidate with the DT hold
    recorded, and their pending named cards (deterministic or
    model-layer) retire accounted -- a ratified pile facet is a
    live leak on every named surface, so unlike DH surfaced
    obligations it is retracted, not grandfathered. Structures
    the user named themselves (label_source=user with no pile
    wall on refs/pattern) are untouched via the wall's strong-
    evidence exemption. Returns structures demoted.
    """
    from app.models.context import ReviewItem
    from app.models.inference import InferredStructure
    from app.services.subject_identity import subject_match

    rows = list((await session.execute(select(InferredStructure)
                 .where(
                     InferredStructure.owner_user_id == user_id,
                     col(InferredStructure.state).in_(
                         ["candidate", "proposed", "ratified"]))))
                .scalars())
    demoted: list = []
    for structure in rows:
        wall = await held_pile_facet_wall(
            session, user_id, [structure.label],
            pattern=structure.pattern or {})
        if not wall:
            continue
        pattern = dict(structure.pattern or {})
        if structure.state == "ratified":
            pattern["gk_demoted_from_ratified"] = wall
            pattern["was_ratified"] = False
        pattern["attribution_weak_only"] = True
        holds = list(pattern.get("evidence_holds") or [])
        if "attribution_weak_only" not in holds:
            holds.append("attribution_weak_only")
        pattern["evidence_holds"] = holds
        pattern["held_pile_facet_wall"] = wall
        structure.pattern = pattern
        structure.state = "candidate"
        session.add(structure)
        demoted.append(structure)
    if demoted:
        demoted_ids = {s.id for s in demoted}
        cards = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == user_id,
            ReviewItem.kind == "inferred_structure",
            ReviewItem.status == "pending"))).scalars())
        for card in cards:
            if card.source_id in demoted_ids or any(
                    subject_match(card.title, s.label)
                    or subject_match(
                        (card.payload or {}).get("label"), s.label)
                    for s in demoted):
                card.status = "dismissed"
                card.payload = {
                    **(card.payload or {}),
                    "retired_reason": "held_pile_facet",
                }
                session.add(card)
        await session.flush()
    return len(demoted)


def commitment_quarantined(data: dict | None) -> bool:
    """Held/other-person commitment: tracked, never briefed or pushed."""
    data = data or {}
    # Subject-other alone is not quarantine: an owner's commitment
    # about their baby briefs with its subject. Only unresolved or
    # corrected-to-other attribution (pending/quarantined flags) holds.
    return bool(data.get("attribution_pending") or data.get("quarantined"))


async def surface_held_commitment_ids(
        session: AsyncSession, owner_user_id, rows) -> set[uuid.UUID]:
    """EV: ids among ``rows`` held from every owner commitment surface.

    The deterministic wall brief/push already enforce, in bulk for
    list surfaces (workload/Dashboard, GET /commitments + siblings,
    anylife shaped, plan/notification lists): held flags
    (``attribution_pending``/``quarantined`` -- so a decided
    not-mine row, which keeps ``quarantined=True`` forever, stays
    excluded, and an attribution_mine row whose flags were cleared
    returns normally), a title naming a pending-attribution person,
    a quarantined linked capture, or identity-twinship with a held
    open row (a plain copy must not leak the held obligation under
    its own title, before or after the not-mine decision). Own
    merely-``suggested`` rows are not held: suggested != quarantined.
    The designed attribution card and a bare held count are the only
    exceptions, and neither goes through here.
    """
    rows = list(rows)
    if not rows:
        return set()
    open_rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_user_id,
        Commitment.status.in_(  # type: ignore[attr-defined]
            ["suggested", "planned", "in_progress"]),
    ))).scalars())
    by_id = {row.id: row for row in open_rows}
    for row in rows:
        by_id.setdefault(row.id, row)
    # Title-wall labels: guessed/actor names whose attribution is
    # undecided, plus pending card guesses. Subject labels are
    # excluded -- "Feed the baby" naming its subject is the owner's
    # own work, not a plain twin of held work.
    labels: dict[str, str] = {}
    # FE volume: SQL-prefiltered/column-only (see
    # pending_attribution_labels); predicate identical.
    for capture in (await session.execute(select(
            Capture.context_hints, Capture.actor_label).where(
            Capture.user_id == owner_user_id,
            col(Capture.subject_id).is_(None),
            Capture.attribution_source != "explicit",
            or_(Capture.actor_kind != "owner",
                Capture.subject_kind != "self")))).all():
        proposal = (capture.context_hints or {}).get(
            "attribution_proposal") or {}
        for raw in (proposal.get("guessed_label"), capture.actor_label):
            label = str(raw or "").strip()
            if label:
                labels.setdefault(label.casefold(), label)
    from app.models.context import ReviewItem

    for card in (await session.execute(select(ReviewItem.payload).where(
            ReviewItem.user_id == owner_user_id,
            ReviewItem.kind == "attribution_correction",
            ReviewItem.status == "pending"))).all():
        label = str((card.payload or {}).get("guessed_label")
                    or "").strip()
        if label:
            labels.setdefault(label.casefold(), label)
    labels = sorted(labels.values())
    # Integration-32 union: ET's decided-other wall survives the
    # not-mine decision on EV surfaces too (commitments API,
    # anylife, plan/notifications, experience, school). A plain
    # post-decision row naming the decided-other person is held
    # forever; an explicitly owner-confirmed row naming them is
    # the owner's own work and still surfaces (ET exemption).
    decided_labels = await decided_other_labels(session, owner_user_id)

    def linked_capture_ids(row) -> set[str]:
        data = row.data or {}
        ids = {str(raw) for raw in (data.get("capture_ids") or [])}
        if data.get("source_capture_id"):
            ids.add(str(data["source_capture_id"]))
        if row.mapping_key and row.mapping_key.startswith("shared-device:"):
            ids.add(row.mapping_key.split(":", 1)[1])
        return ids

    wanted: set[uuid.UUID] = set()
    for row in by_id.values():
        for raw in linked_capture_ids(row):
            try:
                wanted.add(uuid.UUID(raw))
            except (ValueError, TypeError):
                continue
    quarantined_captures: set[str] = set()
    if wanted:
        captures = list((await session.execute(select(Capture).where(
            Capture.id.in_(list(wanted)),  # type: ignore[attr-defined]
        ).execution_options(populate_existing=True))).scalars())
        for capture in captures:
            if capture.user_id == owner_user_id \
                    and capture.subject_id is None and (
                        capture.actor_kind != "owner"
                        or (capture.subject_kind or "self") == "unknown"):
                quarantined_captures.add(str(capture.id))

    def base_held(row) -> bool:
        if commitment_quarantined(row.data):
            return True
        # GE breaker wall on list surfaces (see
        # commitment_link_quarantined): unratified consequential
        # rows are held-counted, never named/listed.
        from app.services.obligation_breaker import (
            commitment_breaker_held,
        )

        if commitment_breaker_held(row.title, row.data):
            return True
        if labels and any(text_names_label(row.title, label)
                          for label in labels):
            return True
        data = row.data or {}
        if decided_labels and not _commitment_explicit(data) \
                and not data.get("attribution_confirmed") \
                and any(text_names_label(row.title, label)
                        for label in decided_labels):
            return True
        return bool(linked_capture_ids(row) & quarantined_captures)

    held_open = [row for row in open_rows if base_held(row)]
    held = {row.id for row in rows if base_held(row)}
    if held_open:
        from app.services.commitments import (
            commitment_local_due_date,
            obligation_identity_match,
        )

        for row in rows:
            if row.id in held or row.status not in (
                    "suggested", "planned", "in_progress"):
                continue
            row_captures = linked_capture_ids(row)
            for twin in held_open:
                if twin.id == row.id \
                        or (twin.data or {}).get("source_withdrawn"):
                    continue
                # Same subject partition only (CZ1 x CZ2): a held
                # other-partition row never hides self work.
                if (row.subject_id is None) != (twin.subject_id is None) \
                        or (row.subject_id is not None
                            and row.subject_id != twin.subject_id):
                    continue
                if obligation_identity_match(
                        twin.title, commitment_local_due_date(twin),
                        row.title, commitment_local_due_date(row),
                        shared_source=bool(
                            row_captures & linked_capture_ids(twin))):
                    held.add(row.id)
                    break
    return held


async def open_held_commitment_ids(
        session: AsyncSession, owner_user_id) -> set[uuid.UUID]:
    """All currently held open commitment ids for an owner (EV)."""
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_user_id,
        Commitment.status.in_(  # type: ignore[attr-defined]
            ["suggested", "planned", "in_progress"]),
    ))).scalars())
    return await surface_held_commitment_ids(session, owner_user_id, rows)


def quarantine_proposal(capture: Capture, *, guessed_label: str | None,
                        evidence: list[str], reason: str) -> dict:
    """Route to unknown/quarantine as a proposal (never asserted other)."""
    proposal = {
        "actor_kind": "unknown", "actor_label": None,
        "guessed_label": guessed_label, "confidence": WEAK_CAP,
        "evidence": evidence, "quarantined": True, "reason": reason,
        "sentence": "This names someone else, so it is held out of "
                    "your brief until you say whose it is."
                    if guessed_label else
                    "This arrived through a shared account/device "
                    "context with no name attached, so it is held "
                    "out of your brief until you say whose it is."
                    if reason == CUELESS_SHARED_CONTEXT else
                    "This arrived with no source information -- "
                    "no account, device or connected source "
                    "asserted whose it is -- so it is held out "
                    "of your brief until you say whose it is."
                    if reason == UNPROVENANCED_EXTERNAL else
                    "This source looks shared, so it is held out of "
                    "your brief until you say whose it is.",
    }
    if reason == CUELESS_SHARED_CONTEXT:
        # FO: stamp the context identity on the proposal so the
        # pile, claim friction and scoped trust agree on it.
        proposal["shared_context_key"] = provenance_context_key(
            capture_source_provenance(capture))
        proposal["attribution_uncertainty"] = "high"
    if reason == UNPROVENANCED_EXTERNAL:
        # GD: no context identity exists to stamp -- that absence
        # is the reason. Channel + uncertainty only.
        proposal["channel"] = "shared_unknown"
        proposal["provenance_absent"] = True
        proposal["attribution_uncertainty"] = "high"
    capture.actor_kind = "unknown"
    capture.actor_label = None
    if capture.subject_id is None:
        capture.subject_kind = "unknown"
        capture.subject_label = None
    capture.attribution_source = "inferred"
    capture.attribution_confidence = WEAK_CAP
    capture.context_hints = {**(capture.context_hints or {}),
                             "attribution_proposal": proposal}
    return proposal


def source_key(capture) -> str | None:
    """Mailbox/calendar grouping key for shared-source detection."""
    if getattr(capture, "source_connection_id", None):
        return f"connection:{capture.source_connection_id}"
    hints = getattr(capture, "context_hints", None) or {}
    app = hints.get("source_app") or hints.get("source")
    return f"app:{str(app).casefold()}" if app else None


def named_actors(capture, *, owner_labels=()) -> set[str]:
    """Distinct named actors a capture's text states (owner included)."""
    text = "\n".join(filter(None, [getattr(capture, "intent", None),
                                   getattr(capture, "text_content", None)]))
    cues = textual_cues(text, owner_labels=owner_labels, external=True)
    names = {name.casefold() for name, _ in cues["other"]}
    if cues["owner_named"]:
        names.add("__owner__")
    label = getattr(capture, "actor_label", None)
    if label:
        names.add(str(label).casefold())
    return names


def detect_shared_sources(captures, *, owner_labels=()) -> dict[str, dict]:
    """Groups (mailbox/calendar) naming >=2 distinct actors = shared."""
    groups: dict[str, dict] = {}
    for capture in captures:
        key = source_key(capture)
        if key is None:
            continue
        group = groups.setdefault(key, {"actors": set(), "captures": []})
        group["actors"] |= named_actors(capture, owner_labels=owner_labels)
        group["captures"].append(capture)
    return {key: {"actors": sorted(g["actors"]),
                  "capture_ids": [str(c.id) for c in g["captures"]]}
            for key, g in groups.items() if len(g["actors"]) >= 2}


def _capture_text(capture) -> str:
    return "\n".join(filter(None, [getattr(capture, "intent", None),
                                   getattr(capture, "text_content", None)]))


def _is_external(capture) -> bool:
    hints = getattr(capture, "context_hints", None) or {}
    return bool(getattr(capture, "source_connection_id", None)) \
        or hints.get("source") == "clip" or bool(hints.get("source_app"))


def _is_legacy(capture) -> bool:
    """Pre-BX row: absorbed under default-self with no source/confidence."""
    source = getattr(capture, "attribution_source", None)
    return source in (None, "", "default") \
        or getattr(capture, "attribution_confidence", None) is None


def source_established(captures, key: str | None, *,
                       owner_labels=()) -> bool:
    """Source proven the owner's: owner evidence dominates.

    DH: about-names ("for Maya") never defeat establishment --
    they are the owner's life, not another actor. A belonging cue
    for someone else counts against, but one forwarded/other-
    addressed item no longer defeats establishment permanently:
    the source is established once owner evidence reaches the
    threshold and at least doubles belonging-other evidence. A
    genuinely shared mailbox (comparable evidence both ways)
    never establishes. Establishment now only releases pre-DH
    provisional holds; cue-less items need no establishment.
    """
    if not key:
        return False
    owner_evidence = 0
    other_evidence = 0
    for capture in captures:
        if source_key(capture) != key:
            continue
        cues = textual_cues(_capture_text(capture),
                            owner_labels=owner_labels, external=True)
        proposal = (getattr(capture, "context_hints", None) or {}).get(
            "attribution_proposal") or {}
        if cues["other"] or getattr(capture, "actor_kind", None) == "other" \
                or (proposal.get("guessed_label")
                    and proposal.get("reason") == "textual_cue"):
            other_evidence += 1
        explicit_owner = capture.attribution_source == "explicit" \
            and (capture.subject_kind or "self") == "self"
        if capture.actor_kind == "owner" \
                and (explicit_owner or cues["owner_named"]):
            owner_evidence += 1
    return owner_evidence >= ESTABLISHED_OWNER_EVIDENCE \
        and owner_evidence >= 2 * other_evidence


def _provisional(capture) -> bool:
    proposal = (getattr(capture, "context_hints", None) or {}).get(
        "attribution_proposal") or {}
    return proposal.get("reason") == "unestablished_source"


async def _retag_derived(session: AsyncSession, capture: Capture) -> int:
    from app.services.subjects import retag_derived_for_source

    return await retag_derived_for_source(
        session, owner_user_id=capture.user_id,
        source_type="capture", source_id=capture.id)


# --- CO: paged backfill cursor beyond the recent window ---------------
# CB bounded each sweep to the 500 most recent captures, so older
# legacy rows never re-entered the window once newer captures kept
# arriving. Each advancing pass now also scans one keyset page older
# than a persisted per-user cursor (captured_at, id), wrapping to the
# top when the oldest page is reached: per pass at most 2*limit
# captures (recent window + one backfill page), and every capture is
# reached once per cycle regardless of arrival rate below the page
# size. Cursor + evidence live in SystemConfig (no migration) and are
# written in the sweep's own transaction, so a rollback rolls the
# cursor back with the mutations it describes.
#
# Decisions need evidence that may live on another page (a source is
# shared/established because of captures neither recent nor on the
# current page), so each pass merges a bounded per-source evidence
# summary: named actors, distinct owner-evidence capture ids (capped;
# rescanning a capture can never inflate establishment), and whether
# anyone else was ever named. Two buckets -- previous completed cycle
# (frozen) and current cycle (building) -- mean stale evidence from
# deleted/corrected captures expires after at most one full cycle
# instead of becoming permanent. Changing owner labels resets the
# summary, since cues must be re-read under the new names.
_SWEEP_STATE_MAX_SOURCES = 200
_SWEEP_STATE_MAX_ACTORS = 20
_SWEEP_STATE_MAX_OWNER_IDS = 8


def _sweep_state_key(user_id: uuid.UUID) -> str:
    return f"shared_source_sweep_cursor:{user_id}"


def _labels_fingerprint(labels) -> str:
    return hashlib.sha256(json.dumps(
        sorted({str(label).casefold() for label in labels if label}),
        separators=(",", ":")).encode()).hexdigest()


def _empty_evidence() -> dict:
    return {}


def _merge_evidence(evidence: dict, captures, *, owner_labels) -> dict:
    """Fold captures into a per-source evidence summary (idempotent)."""
    merged = {
        key: {"actors": list(value.get("actors") or []),
              "owner_evidence_ids": list(
                  value.get("owner_evidence_ids") or []),
              "other_evidence_ids": list(
                  value.get("other_evidence_ids") or []),
              "other_named": bool(value.get("other_named"))}
        for key, value in (evidence or {}).items()
        if isinstance(value, dict)
    }
    for capture in captures:
        key = source_key(capture)
        if key is None:
            continue
        entry = merged.get(key)
        if entry is None:
            if len(merged) >= _SWEEP_STATE_MAX_SOURCES:
                continue
            entry = merged[key] = {"actors": [], "owner_evidence_ids": [],
                                   "other_evidence_ids": [],
                                   "other_named": False}
        # Other people's names are hashed in the summary: shared
        # detection only needs distinctness, and the summary must not
        # keep a name alive after its capture is deleted. The owner
        # marker stays readable.
        actors = set(entry["actors"]) | {
            name if name == "__owner__" else "actor:" + hashlib.sha256(
                name.encode()).hexdigest()[:16]
            for name in named_actors(capture, owner_labels=owner_labels)}
        # Keep the owner marker plus a bounded actor sample; shared
        # detection only needs to know there are at least two.
        entry["actors"] = sorted(
            actors, key=lambda name: (name != "__owner__", name),
        )[:_SWEEP_STATE_MAX_ACTORS]
        cues = textual_cues(_capture_text(capture),
                            owner_labels=owner_labels, external=True)
        proposal = (getattr(capture, "context_hints", None) or {}).get(
            "attribution_proposal") or {}
        # DH: belonging evidence counts; about-names never do, and
        # a cue-less/shared proposal guess is not other-evidence.
        if cues["other"] or getattr(capture, "actor_kind", None) == "other" \
                or (proposal.get("guessed_label")
                    and proposal.get("reason") == "textual_cue"):
            entry["other_named"] = True
            capture_id = str(capture.id)
            if capture_id not in entry["other_evidence_ids"] \
                    and len(entry["other_evidence_ids"]) \
                    < _SWEEP_STATE_MAX_OWNER_IDS:
                entry["other_evidence_ids"].append(capture_id)
        explicit_owner = capture.attribution_source == "explicit" \
            and (capture.subject_kind or "self") == "self"
        if capture.actor_kind == "owner" \
                and (explicit_owner or cues["owner_named"]):
            capture_id = str(capture.id)
            if capture_id not in entry["owner_evidence_ids"] \
                    and len(entry["owner_evidence_ids"]) \
                    < _SWEEP_STATE_MAX_OWNER_IDS:
                entry["owner_evidence_ids"].append(capture_id)
    return merged


def _evidence_established(evidence: dict, key: str | None) -> bool:
    if not key:
        return False
    entry = (evidence or {}).get(key) or {}
    owner = len(entry.get("owner_evidence_ids") or [])
    other = len(entry.get("other_evidence_ids") or [])
    if entry.get("other_named") and not other:
        other = 1  # pre-DH summary: one unnamed defeat, not permanent
    return owner >= ESTABLISHED_OWNER_EVIDENCE and owner >= 2 * other


async def _load_sweep_state(session: AsyncSession, user_id: uuid.UUID,
                            labels) -> tuple[object | None, dict]:
    from app.models.config import SystemConfig

    row = await session.get(SystemConfig, _sweep_state_key(user_id))
    state: dict = {}
    if row is not None:
        try:
            parsed = json.loads(row.value)
            state = parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            state = {}
    fingerprint = _labels_fingerprint(labels)
    if state.get("labels_fingerprint") != fingerprint:
        # Cues read under different owner names: evidence must be
        # rebuilt, but the paging position is still valid.
        state = {"cursor": state.get("cursor"),
                 "cycle": state.get("cycle") or 0}
    state.setdefault("cursor", None)
    state.setdefault("cycle", 0)
    state.setdefault("evidence_prev", _empty_evidence())
    state.setdefault("evidence_cur", _empty_evidence())
    state["labels_fingerprint"] = fingerprint
    return row, state


async def _store_sweep_state(session: AsyncSession, user_id: uuid.UUID,
                             row, state: dict) -> None:
    from app.models.config import SystemConfig

    value = json.dumps(state, separators=(",", ":"), sort_keys=True)
    if row is None:
        session.add(SystemConfig(
            key=_sweep_state_key(user_id), value=value,
            description="Shared-source sweep backfill cursor + evidence"))
    else:
        row.value = value
        row.updated_at = datetime.now(UTC).replace(tzinfo=None)
        session.add(row)
    await session.flush()


async def _already_surfaced(session: AsyncSession,
                            capture: Capture) -> bool:
    """The obligation already briefed/planned/pushed as the owner's.

    DH retroactive-sweep guard: a planned or in-progress linked
    commitment that is not itself held, or a pending push for one,
    is surfacing the owner may already rely on. A regex must not
    retract it; explicit correction still can.
    """
    from app.models.files import Notification

    for commitment in await linked_commitments(session, capture):
        if commitment.status in {"planned", "in_progress"} \
                and not commitment_quarantined(commitment.data):
            return True
        pending = (await session.execute(select(Notification).where(
            Notification.commitment_id == commitment.id,
            Notification.status == "pending"))).scalars().first()
        if pending is not None:
            return True
    return False


async def sweep_shared_sources(session: AsyncSession, user_id: uuid.UUID,
                               owner_label: str | None = None, *,
                               owner_labels=None, limit: int = 500,
                               commit: bool = True,
                               advance_backfill: bool = True) -> dict:
    """Narrow quarantine sweep; backfill pre-BX rows (CB/CO, DH D1).

    One bounded, idempotent pass, safe to schedule:
    * cue-less and about-cue items on an asserted channel never
      quarantine -- they are the owner's, tagged attribution_weak
      (inference ceiling) when the source looks shared; GD:
      consequential items on a shared-unknown channel (external,
      no provenance/device/connection) quarantine like FO
      shared-context items, unless the channel is
      owner-established;
    * only belonging cues (addressee/speaker is someone else) on
      legacy or shared-source rows quarantine, and only before
      the item has surfaced: the retroactive sweep never retracts
      an already-briefed/planned obligation on a regex -- it tags
      it weak instead. (Explicit owner correction to "other"
      still retracts; that is a decision, not a regex.)
    * pre-DH manufactured holds (shared_source/unestablished_source
      with no belonging cue) release automatically;
    * derived claims/readings/loops re-tag from lineage after every
      quarantine/release.
    Explicit owner corrections -- capture-level or derived-row-level --
    are never overridden. Held obligations stay tracked; batched
    correction restores them.

    CO paging: an advancing pass scans the ``limit`` most recent
    captures (the CB window, so detection/release behaviour for new
    material is unchanged) plus one keyset page of ``limit`` captures
    older than the persisted backfill cursor, wrapping at the oldest
    capture. ``limit`` is clamped to 500, so a pass touches at most
    1000 captures. ``advance_backfill=False`` (the in-request
    detection sweep) scans only the recent window and neither reads
    nor moves the cursor, preserving request-path cost/behaviour.
    """
    from sqlalchemy import and_, or_

    labels = list(owner_labels) if owner_labels else (
        [owner_label] if owner_label else [])
    limit = max(1, min(int(limit), 500))
    order = (Capture.captured_at.desc(), Capture.id.desc())  # type: ignore[attr-defined]
    recent = list((await session.execute(select(Capture).where(
        Capture.user_id == user_id).order_by(*order).limit(limit))).scalars())
    backfill: list = []
    state_row = None
    state: dict | None = None
    wrapped = False
    if advance_backfill:
        state_row, state = await _load_sweep_state(session, user_id, labels)
        anchor = state.get("cursor")
        if anchor is None and len(recent) == limit:
            anchor = {"captured_at": recent[-1].captured_at.isoformat(),
                      "id": str(recent[-1].id)}
        if anchor is not None:
            try:
                anchor_at = datetime.fromisoformat(str(anchor["captured_at"]))
                anchor_id = uuid.UUID(str(anchor["id"]))
            except (KeyError, TypeError, ValueError):
                anchor_at = anchor_id = None
            if anchor_at is not None and anchor_id is not None:
                backfill = list((await session.execute(select(Capture).where(
                    Capture.user_id == user_id,
                    or_(Capture.captured_at < anchor_at,
                        and_(Capture.captured_at == anchor_at,
                             Capture.id < anchor_id)),
                ).order_by(*order).limit(limit))).scalars())
        # A short page means the oldest capture was reached (or the
        # whole corpus fits the recent window): the cycle completes
        # and the next pass starts again below the recent window.
        wrapped = len(backfill) < limit
    seen_ids: set[uuid.UUID] = set()
    captures = []
    for capture in [*recent, *backfill]:
        if capture.id not in seen_ids:
            seen_ids.add(capture.id)
            captures.append(capture)
    if state is not None:
        evidence_cur = _merge_evidence(
            state.get("evidence_cur") or {}, captures, owner_labels=labels)
        source_evidence = _merge_evidence(
            state.get("evidence_prev") or {}, captures, owner_labels=labels)
        # Current-cycle evidence from earlier pages counts too.
        for key, entry in evidence_cur.items():
            base = source_evidence.setdefault(key, {
                "actors": [], "owner_evidence_ids": [],
                "other_evidence_ids": [], "other_named": False})
            base["actors"] = sorted(
                set(base["actors"]) | set(entry["actors"]),
                key=lambda name: (name != "__owner__", name),
            )[:_SWEEP_STATE_MAX_ACTORS]
            for capture_id in entry["owner_evidence_ids"]:
                if capture_id not in base["owner_evidence_ids"] \
                        and len(base["owner_evidence_ids"]) \
                        < _SWEEP_STATE_MAX_OWNER_IDS:
                    base["owner_evidence_ids"].append(capture_id)
            for capture_id in entry.get("other_evidence_ids") or []:
                if capture_id not in base["other_evidence_ids"] \
                        and len(base["other_evidence_ids"]) \
                        < _SWEEP_STATE_MAX_OWNER_IDS:
                    base["other_evidence_ids"].append(capture_id)
            base["other_named"] = base["other_named"] or entry["other_named"]
    else:
        evidence_cur = {}
        source_evidence = _merge_evidence({}, captures, owner_labels=labels)
    shared = {
        key: {"actors": entry["actors"],
              "capture_ids": [str(c.id) for c in captures
                              if source_key(c) == key]}
        for key, entry in source_evidence.items() if len(entry["actors"]) >= 2
    }
    quarantined = backfilled = released = held = 0
    commitments_held = cards_held = derived_retagged = 0
    weak_tagged = not_retracted = 0
    # GM: a resting pile is never auto-released by the sweep --
    # no actor supplied an undo-aware ack here, in cooldown or
    # after it. Resting held is the default until the owner
    # re-claims through a gated door or settles not-mine.
    _sweep_resting = await load_undo_resting(session, user_id)
    _sweep_decisions = await load_attribution_decisions(
        session, user_id)
    _sweep_moment = datetime.now(UTC).replace(tzinfo=None)

    def _capture_resting(capture) -> bool:
        return any(
            _resting_entry(
                _sweep_resting, _sweep_decisions,
                identity=identity, now=_sweep_moment) is not None
            for identity in _capture_pile_identities(capture))

    for capture in captures:
        if capture.attribution_source == "explicit" \
                or capture.subject_id is not None:
            continue
        key = source_key(capture)
        cues = textual_cues(_capture_text(capture), owner_labels=labels,
                            external=True)
        proposal = (capture.context_hints or {}).get(
            "attribution_proposal") or {}
        # DH migration: manufactured holds (cue-less shared /
        # unestablished) release -- no belonging evidence ever
        # supported them. A shared_source hold whose text does
        # carry a belonging cue stays held.
        manufactured = proposal.get("reason") in {
            "unestablished_source", "shared_source"} and not cues["other"]
        if capture_quarantined(capture) and (
                manufactured
                or (_provisional(capture) and key not in shared
                    and _evidence_established(source_evidence, key))) \
                and not _capture_resting(capture):
            hints = dict(capture.context_hints or {})
            hints.pop("attribution_proposal", None)
            capture.context_hints = hints
            # FW: a sweep release that only happens because a
            # claim-learned alias/trust now matches is absorption
            # by that decision; stamp it for undo.
            stamp = await claim_absorption_stamp(
                session, user_id, capture, cues)
            if stamp is not None:
                capture.context_hints = {
                    **(capture.context_hints or {}),
                    ABSORBED_BY_HINT: stamp}
            if key in shared:
                tag_attribution_weak(capture, reason="shared_source")
            capture.actor_kind = "owner"
            capture.actor_label = None
            capture.subject_kind = "self"
            capture.subject_label = None
            capture.attribution_source = (
                "clip" if hints.get("source") == "clip" else "source")
            capture.attribution_confidence = 0.65
            session.add(capture)
            await session.flush()
            await sync_capture_surfaces(session, capture)
            derived_retagged += await _retag_derived(session, capture)
            released += 1
            continue
        if capture_quarantined(capture):
            continue
        if cues["owner_named"] and not cues["other"]:
            continue
        legacy = _is_legacy(capture)
        if not cues["other"] and not cues["owner_named"]:
            # FO: cue-less through an adapter-asserted shared
            # account/device context is attribution-uncertain, not
            # DH-owner -- unless the owner already claimed/trusted
            # that context. Already-surfaced work is never
            # retracted by the sweep (DH): tag weak instead.
            _prov = capture_source_provenance(capture)
            if provenance_shared_context(_prov) and _is_external(
                    capture) and not await shared_context_trusted(
                        session, user_id, _prov):
                if await _already_surfaced(session, capture):
                    tag_attribution_weak(
                        capture, reason=CUELESS_SHARED_CONTEXT)
                    session.add(capture)
                    weak_tagged += 1
                    not_retracted += 1
                    continue
                quarantine_proposal(
                    capture, guessed_label=None,
                    evidence=["arrived through a shared "
                              "account/device context with no "
                              "name attached"],
                    reason=CUELESS_SHARED_CONTEXT)
                session.add(capture)
                await session.flush()
                quarantined += 1
                synced = await sync_capture_surfaces(session, capture)
                commitments_held += synced["commitments_held"]
                cards_held += synced["review_items_held"]
                if await track_owner_obligation(
                        session, capture,
                        labels[0] if labels else None):
                    held += 1
                derived_retagged += await _retag_derived(
                    session, capture)
                continue
            # GD: absorbed pre-GD unprovenanced consequential
            # item (post-BX ingest shape; legacy rows keep the DH
            # migration release) quarantines the same way, unless
            # the channel is owner-established. Already-surfaced
            # work is never retracted: tag weak instead.
            if not legacy \
                    and unprovenanced_external_hold(capture, cues) \
                    and not channel_owner_established(
                        captures, key, owner_labels=labels):
                if await _already_surfaced(session, capture):
                    tag_attribution_weak(
                        capture, reason=UNPROVENANCED_EXTERNAL)
                    session.add(capture)
                    weak_tagged += 1
                    not_retracted += 1
                    continue
                quarantine_proposal(
                    capture, guessed_label=None,
                    evidence=["arrived with no source information "
                              "-- no account, device or connected "
                              "source asserted whose it is"],
                    reason=UNPROVENANCED_EXTERNAL)
                session.add(capture)
                await session.flush()
                quarantined += 1
                synced = await sync_capture_surfaces(session, capture)
                commitments_held += synced["commitments_held"]
                cards_held += synced["review_items_held"]
                if await track_owner_obligation(
                        session, capture,
                        labels[0] if labels else None):
                    held += 1
                derived_retagged += await _retag_derived(
                    session, capture)
                continue
        if not cues["other"]:
            # Cue-less / about-only on an asserted channel: the
            # owner's. Tag the inference ceiling when
            # shared/about/unprovenanced; never hold, never ask.
            if key in shared or cues["about"] \
                    or capture_channel(capture) == "shared_unknown":
                tag_attribution_weak(
                    capture,
                    reason="shared_source" if key in shared
                    else "about_named_person" if cues["about"]
                    else UNPROVENANCED_EXTERNAL,
                    about_label=cues["about"][0][0]
                    if cues["about"] else None)
                session.add(capture)
                weak_tagged += 1
            continue
        if not _is_external(capture) or not (legacy or key in shared):
            # Belonging cue on a non-shared, attributed source was
            # already decided at ingest; the sweep does not
            # second-guess it retroactively.
            continue
        # DH: never retract what already surfaced. A planned/
        # in-progress linked commitment (or its pending push)
        # means the owner has been briefed on it; a regex
        # arriving later tags inference lineage weak instead of
        # silently un-briefing a deadline.
        if await _already_surfaced(session, capture):
            tag_attribution_weak(
                capture, reason="belonging_cue_after_surfacing",
                about_label=cues["other"][0][0])
            session.add(capture)
            weak_tagged += 1
            not_retracted += 1
            continue
        reason = "pre_bx_backfill" if legacy else "shared_source"
        quarantine_proposal(capture, guessed_label=cues["other"][0][0],
                            evidence=[e for _, e in cues["other"]],
                            reason=reason)
        session.add(capture)
        await session.flush()
        quarantined += 1
        if legacy:
            backfilled += 1
        synced = await sync_capture_surfaces(session, capture)
        commitments_held += synced["commitments_held"]
        cards_held += synced["review_items_held"]
        if await track_owner_obligation(
                session, capture, labels[0] if labels else None):
            held += 1
        derived_retagged += await _retag_derived(session, capture)
    # Derived rows tagged self under default-self whose lineage now
    # resolves quarantined/other (incl. captures quarantined in an
    # earlier pass) re-tag unknown; explicit confirmations stand.
    from app.services.subjects import (
        retag_self_derived_with_quarantined_lineage,
    )

    derived_retagged += await retag_self_derived_with_quarantined_lineage(
        session, user_id)
    next_cursor = None
    cycle = None
    if state is not None:
        if wrapped:
            # Cycle complete: current evidence becomes the frozen
            # previous cycle, and paging restarts below the recent
            # window next pass.
            state["evidence_prev"] = evidence_cur
            state["evidence_cur"] = _empty_evidence()
            state["cursor"] = None
            state["cycle"] = int(state.get("cycle") or 0) + 1
        else:
            state["evidence_cur"] = evidence_cur
            next_cursor = {
                "captured_at": backfill[-1].captured_at.isoformat(),
                "id": str(backfill[-1].id)}
            state["cursor"] = next_cursor
        cycle = state["cycle"]
        # Same transaction as the mutations above: a rollback or a
        # crash before commit rescans this page instead of skipping it.
        await _store_sweep_state(session, user_id, state_row, state)
    # DA: quarantine without an askable decision starves brief/push
    # (smoke c17). Surface one coalesced attribution card per held
    # pile in the same transaction; ask-charged, never re-asked for
    # a decided/dismissed pile.
    attribution_cards = await ensure_attribution_review_cards(
        session, user_id)
    if commit:
        await session.commit()
    else:
        await session.flush()
    return {"shared_sources": shared, "quarantined": quarantined,
            "attribution_cards": len(attribution_cards),
            "backfilled": backfilled, "released": released,
            "obligations_held": held,
            "commitments_held": commitments_held,
            "review_items_held": cards_held,
            "derived_retagged": derived_retagged,
            "weak_tagged": weak_tagged,
            "not_retracted": not_retracted,
            "scanned": len(captures),
            "recent_scanned": len(recent),
            "backfill_scanned": len(backfill),
            "backfill_cursor": next_cursor,
            "backfill_cycle": cycle,
            "backfill_wrapped": wrapped if state is not None else None,
            "page_limit": limit}


async def run_scheduled_sweep(session: AsyncSession, *,
                              user_limit: int = 100) -> dict:
    """Scheduled sweep for every active user (CB). Bounded per user,
    one user's failure never blocks the rest, quarantine-only: it
    never asserts another person and never overrides explicit
    corrections, so running it unattended cannot lose owner work --
    held items stay tracked and batch-correctable."""
    from app.models.auth import User

    users = list((await session.execute(select(User).where(
        User.is_active.is_(True)).limit(user_limit))).scalars())
    totals = {"users": 0, "quarantined": 0, "backfilled": 0,
              "released": 0, "errors": 0, "backfill_scanned": 0,
              "backfill_wrapped": 0}
    for user in users:
        try:
            labels = await load_owner_labels(session, user)
            result = await sweep_shared_sources(
                session, user.id, owner_labels=labels)
        except Exception:
            await session.rollback()
            totals["errors"] += 1
            continue
        totals["users"] += 1
        for field in ("quarantined", "backfilled", "released",
                      "backfill_scanned"):
            totals[field] += result[field]
        totals["backfill_wrapped"] += bool(result["backfill_wrapped"])
    return totals


def register_shared_source_sweep(scheduler, *, enabled: bool = True,
                                 interval_minutes: int = 30,
                                 runner=None) -> bool:
    """Wire the sweep into APScheduler, conservative by default:
    enabled, half-hourly, single instance, coalesced, first run
    delayed past startup. Returns whether a job was registered."""
    if not enabled:
        return False
    from datetime import timedelta

    scheduler.add_job(
        runner,
        "interval",
        minutes=max(5, interval_minutes),
        id="shared_source_sweep",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
        next_run_time=datetime.now(UTC) + timedelta(minutes=2),
    )
    return True
