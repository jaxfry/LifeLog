"""Life-structure inference: deterministic candidate generation,
ranked quality-gated proposals (DK, DISEASES-gates §2/§8).

Pipeline: Events -> facets/units (inference_signals) -> deterministic
detectors (place, routine, project, people/circles, org-role) ->
candidate structures scored by log-odds over capped independent
evidence groups for RANKING -> proposals in the ReviewItem Inbox in
value order only when the §1 ask ledger budget allows, the §6 card
is complete, and sensitive consent holds -> explicit ratification
projects into Entity/Relation/LifeArea/ContextLink + accepted
MemoryClaim -> corrections persist as UserConstraints checked before
every future run.

Detectors generate candidates; they do not veto. The old stack --
0.70/0.80 propose bars, 0.69 ceilings (inbound/label/merge/
descriptive), label-quality 0.55 eligibility, below-0.35 deletion --
is removed: weaknesses are named holds on the structure/card, weak
labels persist tentative and recoverable, and the model
labeller (structure_labelling, DQ-wired in surface_proposals for
ratified owners) adjudicates labels of
ranked candidates before the quality gate, with deterministic
fallback when absent.
Silence never ratifies, engagement never ratifies, dwelling never
ratifies: only an explicit user verdict moves a structure to ratified.
Home/places are never auto-ratified and keep mechanical labels until
the user names them. Unratified structure never enters brief, voice,
push, or grant payloads, and never projects into a MemoryClaim.
Sensitive categories (§4) are off by default and screened in code.
Reject is permanent (§9): stronger evidence never re-proposes.
"""

import hashlib
import math
import re
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from statistics import median

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.claims import ClaimEvidence, FactEvidence, MemoryClaim
from app.models.context import ContextLink, LifeArea, ReviewDecision, ReviewItem
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    StructureEvidence,
    UserConstraint,
)
from app.models.ingest import Event
from app.models.kernel import Entity, EntityAlias, Relation
from app.models.processing import Session as LifeSession
from app.services.amendments import (
    CONSEQUENTIAL_KINDS as _AMENDMENT_CONSEQUENTIAL_KINDS,
)
from app.services.amendments import (
    LABEL_GATE_MIN,
    TENTATIVE_THRESHOLD,
    check_and_record_ask,
    evidence_holds,
    is_consequential_kind,
    label_gate_passes,
    propose_threshold_for,
    provenance_from_units,
    record_ask_verdict,
    record_existing_ask,
    sensitive_category_for,
    sensitive_consent,
    validate_proposal_card,
)
from app.services.inference_calibration import (
    CalibrationFit,
    apply_calibration,
    fit_calibration,
)
from app.services.inference_signals import (
    GENERIC_TOKENS,
    UnitFeatures,
    build_units,
    is_people_bearing_source,
)
from app.services.structure_labelling import (
    Labeller,
    label_enumerated_people,
    resolve_production_labeller,
    run_labelling_batch,
)
from app.services.subject_identity import subject_match, subject_tokens
from app.services.textnorm import canonical_key as _canonical_key
from app.services.textnorm import slugify as _slugify
from app.services.textnorm import tokens as _unicode_tokens

# v3 (megaloop c2 finding 3): stable anchor identity (seed drift no
# longer mints duplicate structures), label-quality gate, calibrated
# existence caps. Derivation keys changed shape; run_inference
# reconciles legacy rows by identity/label and merges duplicates.
# v4 (lane AQ, sim c5): clip-title/texture phrase projects suppressed
# or capped tentative, near-duplicate structures merged (routine
# semantic phrase, project containment, circle permutations, person
# name forms). Derivation keys unchanged; identity keys widened.
DETECTOR_VERSION = 4
# Deterministic pattern recurrence is never 0.99-certain identity:
# unratified existence caps here whatever the log-odds sum says.
EXISTENCE_CAP = 0.95
# app_domain + lexical are the same window texture measured twice;
# their combined contribution caps at one group's worth.
TEXTURE_GROUP_CAP = 0.8
# DK: label quality below this is a quality HOLD, not deletion --
# the candidate persists tentative with its reason (generic token,
# transit stop as person, single-initial client) so a wrong floor
# judgement is recoverable and auditable, and a model labeller /
# later evidence can lift it. At/above it a candidate may be asked
# (ranked); LABEL_GATE_MIN only governs assertive card phrasing.
LABEL_QUALITY_FLOOR = 0.35
# Lane AQ: a project anchor carried by one corroborating source kind
# only (clip titles, one chat server, one calendar) scores label
# quality at this cap for ranking/phrasing (c5 clip-title echo); it
# is no longer a proposal veto.
SINGLE_SOURCE_LABEL_CAP = 0.5
# Lane BZ (sim c7 parent project 0.29 -> 0): texture cannot *originate*
# a project identity, but a texture channel can *corroborate* an anchor
# already carried by a non-texture source when the anchor recurs
# sustainedly. AQ counted texture as non-corroborating outright, so a
# contractor named in work titles for weeks and paid through banking
# stayed single-source tentative forever (deterministic ceiling: the
# model that could promote it is default-off). Weak channel, so the
# recurrence bar is above the detector minimum.
TEXTURE_CORROBORATION_MIN_DAYS = 4
# Source kinds that are consumption/transaction texture, never project
# identity evidence on their own (playlist titles, payees, trips).
TEXTURE_SOURCE_MARKERS = (
    "transit", "banking", "bank", "health", "spotify", "gps",
    "location", "fitness", "weather", "media", "music", "podcast",
    "video", "streaming",
)
# Generic organisational suffixes: "Community Garden Association" is
# the Community Garden with a suffix, not a second project.
GENERIC_SUFFIX_WORDS = frozenset({
    "association", "committee", "team", "group", "club", "society",
    "crew", "centre", "center", "unit", "chapter", "branch",
})
# DK: one quality floor for every kind (the forming band). Below it
# withdrawn history; at/above it candidate/proposed by quality holds,
# asked in value rank under the ask budget.
WITHDRAW_THRESHOLD = TENTATIVE_THRESHOLD
# DG: no outstanding-depth cap. Proposals surface uncapped, ranked
# by value; the Inbox presents top-N plus a waiting count.
STALE_DAYS = 45
# BZ lemons: staleness is cadence-relative, not a flat 45d. A facet
# evidenced every few days that goes silent for three missed cycles
# (floor 14d, so a holiday does not end it) is dormant/ended-likely;
# a monthly facet keeps the full 45d. Flat 45d asserted ended weekly
# facets as present-tense for six weeks (schedule-blind state gate).
STALE_MIN_DAYS = 14
STALE_MISSED_CYCLES = 3


def _stale_threshold_days(pattern: dict | None) -> int:
    """Days of silence before a structure reads dormant/ended-likely."""
    pattern = pattern or {}
    try:
        cadence = float(pattern.get("cadence_days") or 0)
        distinct = int(pattern.get("distinct_days") or 0)
    except (TypeError, ValueError):
        return STALE_DAYS
    if cadence <= 0 or distinct < 4:
        return STALE_DAYS
    return max(
        STALE_MIN_DAYS,
        min(STALE_DAYS, int(STALE_MISSED_CYCLES * cadence + 0.999)),
    )

GROUP_CAPS = {
    "schedule": 2.2,
    "place_dwell": 1.8,
    "calendar": 1.6,
    "email_domain": 1.4,
    "people": 1.2,
    "app_domain": 0.8,
    "lexical": 0.8,
    "claims": 2.5,
}
KIND_PRIORS = {
    "employment": -1.5,
    "education": -1.5,
    "client": -1.2,
    "course": -1.2,
    "project": -1.0,
    "routine": -1.0,
    "place": -0.5,
    "person": -1.0,
    "person_circle": -1.2,
    "household": -1.0,
    "recurring_context": -1.0,
}
CONSEQUENTIAL_KINDS = set(_AMENDMENT_CONSEQUENTIAL_KINDS)
LIFE_AREA_KINDS = {"employment", "education", "client", "project", "course"}
KIND_PREDICATES = {
    "employment": "works_at",
    "education": "attends",
    "client": "client_of",
    "course": "enrolled_in",
    "project": "participates_in",
    "routine": "has_routine",
    "place": "located_at",
    "household": "lives_at",
    "person": "relates_to",
    "person_circle": "member_of",
    "recurring_context": "participates_in",
}
KIND_ENTITY_TYPES = {
    "employment": "organization",
    "education": "organization",
    "client": "organization",
    "course": "course",
    "project": "project",
    "routine": "routine",
    "place": "place",
    "household": "household",
    "person": "person",
    "person_circle": "person_circle",  # DO: a circle is not a person/concept identity
    "recurring_context": "concept",
}
# Weak label priors only; never membership rules. The total keyword /
# domain-hint contribution to any one kind is capped at
# KEYWORD_LOGIT_CAP (REAUDIT-c3 N3): hints are one weak signal, and
# stacking LMS + .edu + course-code + "class" must not mint a confident
# label no model ever saw. Structural evidence (schedule, duration,
# people, place, anchor) is scored separately and uncapped by this.
KEYWORD_LOGIT_CAP = 1.0
LMS_DOMAIN_HINTS = ("canvas", "classroom", "moodle", "blackboard", "schoology",
                    "instructure", "brightspace")
EDUCATION_DOMAIN_HINTS = ("school", "university", "college", "academy", ".edu")
WORK_APP_HINTS = ("slack", "jira", "teams", "outlook", "epic", "linear",
                  "asana", "confluence", "salesforce")
COURSE_CODE_RE = re.compile(r"\b[A-Z]{2,5}\s?\d{2,3}\b")
DOW_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _sigmoid(logit: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, logit))))


def confidence_band(p: float) -> str:
    """Plain-language band; a bare % is fake precision (STUPIDITY #26)."""
    if p >= 0.85:
        return "confident"
    if p >= 0.70:  # wording band only, never a gate (DK)
        return "likely"
    return "forming"


def score_confidence(
    kind: str,
    group_strengths: dict[str, float],
    *,
    source_kind_count: int,
    contradiction: float = 0.0,
    staleness_penalty: float = 0.0,
) -> tuple[float, dict]:
    """Log-odds over independent evidence groups, each capped.

    Per-source-per-day capping happens upstream: strengths are functions of
    distinct days, never raw event volume. DK: no single-source ceiling
    clamp -- single-source is a named evidence hold, and this score is
    for ranking, so clamping it only destroyed calibration signal.
    """
    components: dict = {"prior": KIND_PRIORS.get(kind, -1.0)}
    logit = components["prior"]
    contributions: dict[str, float] = {}
    for group, cap in GROUP_CAPS.items():
        strength = max(0.0, min(1.0, group_strengths.get(group, 0.0)))
        contribution = round(min(cap, strength * cap), 4)
        if contribution:
            contributions[group] = contribution
    # Correlated texture: app share and token share over the same units
    # are one signal, not two independent groups (c2: both 0.7895).
    texture = contributions.get("app_domain", 0.0) + contributions.get(
        "lexical", 0.0)
    if texture > TEXTURE_GROUP_CAP:
        excess = texture - TEXTURE_GROUP_CAP
        cut = min(excess, contributions.get("lexical", 0.0))
        if cut:
            contributions["lexical"] = round(
                contributions["lexical"] - cut, 4)
            excess -= cut
        if excess > 0 and contributions.get("app_domain"):
            contributions["app_domain"] = round(
                contributions["app_domain"] - excess, 4)
        contributions = {k: v for k, v in contributions.items() if v > 0}
        components["texture_group_cap"] = TEXTURE_GROUP_CAP
    for group, contribution in contributions.items():
        components[group] = contribution
        logit += contribution
    if contradiction:
        components["contradiction"] = -round(contradiction, 4)
        logit -= contradiction
    if staleness_penalty:
        components["staleness"] = -round(staleness_penalty, 4)
        logit -= staleness_penalty
    p = _sigmoid(logit)
    if p > EXISTENCE_CAP:
        p = EXISTENCE_CAP
        components["existence_cap"] = EXISTENCE_CAP
    components["logit"] = round(logit, 4)
    components["band"] = confidence_band(p)
    return round(p, 4), components


# --------------------------------------------------------------------------
# Candidate + pattern helpers (pure, unit-testable on synthetic personas)
# --------------------------------------------------------------------------


@dataclass
class Candidate:
    detector: str
    kind: str
    label: str
    label_confidence: float
    units: list[UnitFeatures]
    seed_features: set[str]
    group_strengths: dict[str, float] = field(default_factory=dict)
    pattern_extra: dict = field(default_factory=dict)
    contradiction: float = 0.0
    # Claim-derived evidence fed into the "claims" signal group (impl J):
    # [{claim_id, role, weight, occurred_at, detail}] — never the structure's
    # own inferred claim (that would be the engine citing itself).
    claim_evidence: list[dict] = field(default_factory=list)

    @property
    def identity_key(self) -> str:
        """Stable identity: the anchor, nothing that drifts.

        The old derivation key hashed seed_features (top-3 tokens,
        modal place, top people), so the same Playlist/Alder St Stop/
        Westbrook Secondary minted a new structure every time the
        top-token order flipped (c2: 11-34 duplicate labels/persona).
        Identity is detector + anchor only; seed_features remain for
        suppression-overlap matching, never for identity.
        """
        extra = self.pattern_extra or {}
        if self.detector == "place":
            anchor = f"place:{extra.get('place_key')}"
        elif self.detector == "org_role":
            anchor = f"org:{extra.get('anchor_domain') or extra.get('place_key')}"
        elif self.detector == "project":
            anchor = (
                f"project:{extra.get('anchor_phrase') or extra.get('anchor_token')}"
            )
        elif self.detector == "person":
            anchor = f"person:{extra.get('person')}"
        elif self.detector == "person_circle":
            anchor = "circle:" + ",".join(sorted(extra.get("people") or []))
        elif self.detector == "routine":
            anchor = f"routine:{extra.get('routine_signature')}"
        else:
            anchor = "|".join(sorted(self.seed_features))
        return f"{self.detector}:{anchor}"

    @property
    def derivation_key(self) -> str:
        digest = hashlib.sha256(self.identity_key.encode()).hexdigest()[:24]
        return f"inference:{self.detector}:{digest}"

    @property
    def fingerprint(self) -> str:
        seed = "|".join(sorted(self.seed_features))
        return hashlib.sha256(seed.encode()).hexdigest()


def _distinct_days(units: list[UnitFeatures]) -> int:
    return len({u.day for u in units})


def _weeks_spanned(units: list[UnitFeatures]) -> float:
    if not units:
        return 1.0
    span_days = (max(u.end for u in units) - min(u.start for u in units)).days + 1
    return max(1.0, span_days / 7.0)


def _counter_top(units: list[UnitFeatures], attr: str, n: int = 8) -> list[str]:
    total: Counter = Counter()
    for unit in units:
        total.update(getattr(unit, attr))
    return [key for key, _ in total.most_common(n)]


def pattern_for(units: list[UnitFeatures], extra: dict | None = None) -> dict:
    units = sorted(units, key=lambda u: u.start)
    dow = Counter(u.start.weekday() for u in units)
    hours: Counter = Counter()
    for unit in units:
        hour = unit.start.hour
        end_hour = unit.end.hour + (24 if unit.end.date() > unit.start.date() else 0)
        for h in range(hour, min(end_hour + 1, hour + 16)):
            hours[h % 24] += 1
    places = Counter(u.place_key for u in units if u.place_key)
    people = Counter(p for u in units for p in u.people)
    org_domains = Counter(d for u in units for d in u.org_domains)
    durations_h = [u.duration_seconds / 3600 for u in units]
    pattern = {
        "dow_histogram": {str(k): dow.get(k, 0) for k in range(7)},
        "hour_histogram": {str(k): hours.get(k, 0) for k in range(24)},
        "median_start_hour": median([u.start.hour + u.start.minute / 60 for u in units]),
        "median_end_hour": median([u.end.hour + u.end.minute / 60 for u in units]),
        "median_duration_hours": round(median(durations_h), 3),
        "place_key": places.most_common(1)[0][0] if places else None,
        "top_apps": _counter_top(units, "apps"),
        "top_domains": _counter_top(units, "domains"),
        "top_tokens": _counter_top(units, "tokens"),
        "top_people": [p for p, _ in people.most_common(8)],
        "org_domains": [d for d, _ in org_domains.most_common(4)],
        "session_count": len(units),
        "distinct_days": _distinct_days(units),
        "days_per_week": round(_distinct_days(units) / _weeks_spanned(units), 3),
        "weekday_fraction": round(
            sum(1 for u in units if u.start.weekday() < 5) / max(1, len(units)), 3
        ),
        "first_seen": units[0].start.isoformat() if units else None,
        "last_seen": units[-1].end.isoformat() if units else None,
        "cadence_days": round(
            _weeks_spanned(units) * 7 / max(1, _distinct_days(units)), 3
        ),
    }
    pattern.update(extra or {})
    return pattern


def _descriptive(pattern: dict) -> str:
    """Descriptive-before-semantic: the provable pattern, before the label."""
    dow = pattern.get("dow_histogram") or {}
    active = [int(k) for k, v in dow.items() if v]
    if active and set(active) <= {0, 1, 2, 3, 4} and len(active) >= 4:
        days = "Weekdays"
    elif len(active) == 1:
        days = f"{DOW_NAMES[active[0]]}s"
    elif active:
        days = "/".join(DOW_NAMES[d] for d in sorted(active)[:4])
    else:
        days = "Recurring"
    start = pattern.get("median_start_hour")
    end = pattern.get("median_end_hour")
    when = ""
    if start is not None and end is not None:
        when = f" {int(start)}:{int((start % 1) * 60):02d}-{int(end)}:{int((end % 1) * 60):02d}"
    # Unratified places keep mechanical labels on every surface (§3.2):
    # the descriptive pattern never carries a semantic place name.
    place_text = ""
    if pattern.get("place_key"):
        place_text = f" · {mechanical_place_label(str(pattern['place_key']))}"
    apps = [a for a in (pattern.get("top_apps") or [])[:2]]
    app_text = f" · {'/'.join(apps)}" if apps else ""
    return f"{days}{when}{place_text}{app_text}"


def _group_strengths(units: list[UnitFeatures], *, anchor_domain: str | None = None) -> dict:
    days = _distinct_days(units)
    day_factor = 1.0 - math.exp(-days / 6.0)
    dow = Counter(u.start.weekday() for u in units)
    dow_concentration = max(dow.values()) / max(1, len(units)) if dow else 0
    start_hours = [u.start.hour for u in units]
    hour_concentration = (
        Counter(start_hours).most_common(2)[0][1] / max(1, len(units))
        if start_hours else 0
    )
    regularity = max(dow_concentration, hour_concentration)
    calendar_units = [u for u in units if u.is_calendar]
    email_units = [u for u in units if "email" in u.source_kinds or u.org_domains]
    people_days = len({u.day for u in units if u.people})
    dwell_hours = sum(u.duration_seconds for u in units if u.place_key) / 3600
    apps = _counter_top(units, "apps", 1)
    app_share = 0.0
    if apps:
        app_share = sum(1 for u in units if apps[0] in u.apps) / max(1, len(units))
    tokens = _counter_top(units, "tokens", 1)
    token_share = (
        sum(1 for u in units if tokens and tokens[0] in u.tokens) / max(1, len(units))
    )
    return {
        "schedule": day_factor * (0.45 + 0.55 * regularity),
        "place_dwell": min(1.0, dwell_hours / 60 + days / 25) if dwell_hours else 0.0,
        "calendar": (1 - math.exp(-_distinct_days(calendar_units) / 5))
        if calendar_units else 0.0,
        "email_domain": (1 - math.exp(-_distinct_days(email_units) / 5))
        if (email_units and (anchor_domain or any(u.org_domains for u in units)))
        else 0.0,
        "people": (1 - math.exp(-people_days / 6)) if people_days >= 2 else 0.0,
        "app_domain": app_share * day_factor,
        "lexical": token_share * day_factor,
        "claims": 0.0,
    }


def _seed(units: list[UnitFeatures], *anchors: str) -> set[str]:
    seed = set(anchors)
    pattern = pattern_for(units)
    if pattern["place_key"]:
        seed.add(f"place:{pattern['place_key']}")
    for domain in pattern["org_domains"][:2]:
        seed.add(f"domain:{domain}")
    for token in pattern["top_tokens"][:3]:
        seed.add(f"token:{token}")
    for person in pattern["top_people"][:2]:
        seed.add(f"person:{person}")
    return seed


def _place_label(place_key: str) -> str:
    if place_key.startswith("place:"):
        return place_key[6:].title()
    return f"Place {place_key[4:]}"


def mechanical_place_label(place_key: str) -> str:
    """Opaque label for an unratified place/home cluster (§3.2).

    Deterministic per place key so the same cluster keeps the same
    mechanical label across runs; carries no semantic name ("home",
    "the clinic") until the user explicitly names it.
    """
    digest = hashlib.sha256(place_key.encode()).hexdigest()[:4].upper()
    return f"Place {digest}"


def _org_label(domain: str) -> str:
    parts = [p for p in domain.split(".") if p not in {"www", "mail", "email"}]
    stem = parts[0] if parts else domain
    return stem.replace("-", " ").replace("_", " ").title()


# --------------------------------------------------------------------------
# Label quality (c2 finding 3): existence of a recurring cluster is not
# evidence its label names a real facet. Generic tokens, place-shaped
# "people", and single-initial "clients" are dropped before persistence;
# weak-but-real labels propose ranked with hedged phrasing (DK).
# --------------------------------------------------------------------------

_PLACE_LIKE_SUFFIXES = frozenset({
    "stop", "station", "terminal", "depot", "platform", "centre",
    "center", "hall", "gym", "school", "hospital", "clinic", "office",
    "building", "tower", "plaza", "mall", "park", "street", "st",
    "avenue", "ave", "road", "rd", "drive", "dr", "crescent", "lane",
    "library", "museum", "cafe", "restaurant", "store", "shop",
    "airport", "harbour", "harbor", "bridge", "campus", "secondary",
    "elementary", "university", "college", "academy", "coworking",
})


def _is_place_like_name(name: str) -> bool:
    tokens = [t for t in re.split(r"[^a-z0-9]+", str(name).casefold()) if t]
    return bool(tokens) and tokens[-1] in _PLACE_LIKE_SUFFIXES


def _normalized_label(label: object) -> str:
    return re.sub(r"\s+", " ", str(label or "").casefold()).strip(" .")


def label_text_quality(kind: str, label: str) -> float:
    """Quality of the label text alone (legacy-row sweep + gate)."""
    text = _normalized_label(label)
    if not text:
        return 0.0
    if kind == "person":
        if _is_place_like_name(text):
            return 0.0
        if "@" in text:
            return 0.85
        parts = [p for p in text.split(" ") if p]
        if all(len(p) <= 1 for p in parts):
            return 0.1
        return 0.75 if len(parts) >= 2 else 0.5
    if kind == "person_circle":
        members = text.removeprefix("circle:").split(",")
        if any(_is_place_like_name(m.strip()) for m in members):
            return 0.0
        return 0.5
    if kind in {"employment", "education", "client", "course",
                "organization", "org_role"}:
        if len(text.replace(" ", "")) <= 2:
            return 0.0  # client "C" / "M": an initial, not an org
        return 0.8
    if kind == "project":
        if text in GENERIC_TOKENS:
            return 0.1
        return 0.6
    if kind in {"place", "household"}:
        return 0.4  # mechanical by design (§3.2); exempt from ceiling
    if kind == "routine":
        return 0.55  # descriptive pattern label: provable, not semantic
    return 0.55


def _concentration(units: list[UnitFeatures], attr: str) -> float:
    """Share of units carrying the modal value of a Counter attr."""
    if not units:
        return 0.0
    totals: Counter = Counter()
    for unit in units:
        value = getattr(unit, attr)
        if isinstance(value, Counter):
            totals.update(value.keys())
        elif value:
            totals[value] += 1
    return max(totals.values()) / len(units) if totals else 0.0


def _is_texture_kind(source_kind: str) -> bool:
    kind = str(source_kind or "").casefold()
    return any(marker in kind for marker in TEXTURE_SOURCE_MARKERS)


def _single_source_cap(
    anchor_kinds: set[str], *, path_backed: bool, anchor_days: int = 0,
) -> float | None:
    """Cap for a project anchor with <=1 corroborating source kind.

    Clip titles (capture), one chat server, or one calendar naming a
    phrase is an echo of obligations/channels, not yet a project the
    user should be asked to ratify (c5 clip-title projects). The
    candidate persists tentative and promotes when a second source
    kind corroborates. File-path backing is user-side work signal and
    exempts. Unknown provenance (no anchor kinds) is not capped:
    absence of provenance data is not evidence of single-source.

    BZ: a texture kind (banking payee, media title) corroborates --
    never originates -- when a non-texture kind already carries the
    anchor and it recurs on >= TEXTURE_CORROBORATION_MIN_DAYS days.
    Texture-only anchors stay capped here and are killed earlier by
    the texture-only rule; one non-texture kind with no texture
    partner (clip-title echo) stays tentative.
    """
    if not anchor_kinds or path_backed:
        return None
    corroborating = {k for k in anchor_kinds if not _is_texture_kind(k)}
    if len(corroborating) >= 2:
        return None
    texture = anchor_kinds - corroborating
    if (
        corroborating and texture
        and anchor_days >= TEXTURE_CORROBORATION_MIN_DAYS
    ):
        return None
    return SINGLE_SOURCE_LABEL_CAP


def label_quality(candidate: Candidate) -> tuple[float, list[str]]:
    """(score, reasons) for a candidate's label naming a real facet."""
    kind, label, units = candidate.kind, candidate.label, candidate.units
    base = label_text_quality(kind, label)
    reasons: list[str] = []
    if base < LABEL_QUALITY_FLOOR:
        return base, ["label_text_below_floor"]
    if candidate.detector == "routine":
        # AF: a semantically named routine is ratifiable; a descriptive-
        # only one (schedule + mechanical place + apps) persists as
        # tentative between floor and gate, capped and never surfaced.
        if candidate.pattern_extra.get("descriptive_only"):
            return 0.4, ["descriptive_only_routine"]
        if candidate.pattern_extra.get("semantic_phrase"):
            return 0.8, ["semantic_routine_phrase"]
        return base, reasons
    if candidate.detector == "project":
        phrase = str(candidate.pattern_extra.get("anchor_phrase") or "").strip()
        if phrase and len(phrase.split()) >= 2:
            # AF phrase project ("community garden"): credit the phrase
            # anchor itself, verified against the units' titles, instead
            # of scoring an absent single anchor_token as junk (which
            # returned c3 school/retiree recall to zero). Evidence-scaled:
            # the detector's declared quality counts only when the phrase
            # really recurs on >=3 days in these units.
            phrase_units = [
                u for u in units
                if any(
                    phrase in " ".join(w for w, _ in _phrase_words(t))
                    for t in u.titles
                )
            ]
            if phrase_units:
                days = _distinct_days(phrase_units)
                kinds: set[str] = set()
                for unit in phrase_units:
                    for word in phrase.split():
                        kinds |= unit.token_source_kinds.get(word, set())
                # Phrase form of the token texture rule: a phrase
                # carried only by media/transit/banking/health titles
                # ("Bus Ride", "Tim Hortons", "Translink Pass") is
                # consumption/payee texture, not a project (c5).
                if kinds and all(_is_texture_kind(k) for k in kinds):
                    return 0.1, ["phrase_only_from_texture_sources"]
                declared = float(
                    candidate.pattern_extra.get("label_quality") or 0.0)
                computed = (
                    0.45 + 0.04 * min(days, 5)
                    + (0.08 if len(kinds) >= 2 else 0.0)
                    + 0.03 * (len(phrase.split()) - 2)
                )
                score = min(0.9, max(computed, declared if days >= 3 else 0.0))
                reasons.append("anchor_phrase_recurs_in_titles")
                if len(kinds) >= 2:
                    reasons.append("anchor_phrase_across_sources")
                cap = _single_source_cap(
                    kinds,
                    path_backed=any(
                        word in unit.path_tokens
                        for unit in phrase_units
                        for word in phrase.split()
                    ),
                    anchor_days=days,
                )
                if cap is not None and score > cap:
                    score = cap
                    reasons.append("single_source_anchor_tentative")
                return round(score, 4), reasons
        token = str(
            candidate.pattern_extra.get("anchor_token")
            or (phrase if phrase and " " not in phrase else "")
            or ""
        )
        path_share = (
            sum(1 for u in units if token in u.path_tokens)
            / max(1, len(units))
        )
        app_conc = _concentration(units, "apps")
        place_conc = _concentration(units, "place_key")
        people_conc = 0.0
        if units:
            people_totals: Counter = Counter()
            for unit in units:
                people_totals.update(unit.people)
            if people_totals:
                people_conc = max(people_totals.values()) / len(units)
        distinct_apps = len({a for u in units for a in u.apps})
        distinct_places = len({u.place_key for u in units if u.place_key})
        # Proper-noun evidence: the token appears capitalized mid-title
        # ("Acme rebrand", "Museum committee"), not only lowercase
        # topic texture ("robot arm notes", "physics rubric").
        titles = [t for u in units for t in u.titles]
        token_titles = [
            t for t in titles
            if re.search(rf"\b{re.escape(token)}\b", t, re.I)
        ]
        capital_share = (
            sum(
                1 for t in token_titles
                if re.search(rf"(?<!^)\b{re.escape(token.capitalize())}\b", t)
            ) / len(token_titles)
            if token_titles else 0.0
        )
        # Anchor-bearing source kinds: a project named in email +
        # calendar + files is a facet; a token in one app's window
        # titles only is that app's texture.
        anchor_kinds: set[str] = set()
        token_apps: set[str] = set()
        for unit in units:
            anchor_kinds |= unit.token_source_kinds.get(token, set())
            token_apps |= unit.token_apps.get(token, set())
        # A token that only ever appears in media apps / media,
        # transit, banking, or health sources is consumption texture
        # ("Evening Playlist", payee names), not a project.
        media_apps = {
            "spotify", "youtube", "music", "apple music", "podcasts",
            "netflix", "twitch", "soundcloud", "bandcamp",
        }
        if token_apps and token_apps <= media_apps:
            return 0.1, ["token_only_in_media_apps"]
        if anchor_kinds and all(
            _is_texture_kind(kind) for kind in anchor_kinds
        ):
            return 0.1, ["token_only_from_texture_sources"]
        # A project token lives in files/paths, one app context, one
        # place, with the same people, named like a proper noun across
        # sources. A topic token (robot, rubric) is lowercase,
        # single-source, and spread over contexts. Merged units make
        # concentration alone weak evidence, so it is weighted low.
        score = (
            0.20 + 0.25 * path_share + 0.10 * app_conc
            + 0.10 * place_conc + 0.10 * people_conc
            + 0.15 * capital_share
            + (0.10 if len(anchor_kinds) >= 2 else 0.0)
        )
        if distinct_apps >= 4 or distinct_places >= 3:
            score -= 0.15
            reasons.append("token_spread_across_contexts")
        if path_share >= 0.3:
            reasons.append("token_in_file_paths")
        if capital_share >= 0.5:
            reasons.append("token_named_like_proper_noun")
        if len(anchor_kinds) >= 2:
            reasons.append("token_across_sources")
        # AF single distinctive token (proper noun / path token, >=3
        # days by detector construction): credit its declared quality
        # up to the proper-noun band when the token really appears.
        declared = float(candidate.pattern_extra.get("label_quality") or 0.0)
        if declared and token and (token_titles or path_share):
            if declared > score:
                reasons.append("distinctive_token_anchor")
            score = max(score, min(declared, 0.8))
        cap = _single_source_cap(
            anchor_kinds, path_backed=path_share > 0,
            anchor_days=_distinct_days([
                u for u in units if token in u.token_source_kinds
            ]))
        if cap is not None and score > cap:
            score = cap
            reasons.append("single_source_anchor_tentative")
        return round(max(0.0, min(0.9, score)), 4), reasons
    if candidate.detector == "person":
        forms = candidate.pattern_extra.get("person_forms") or [
            candidate.pattern_extra.get("person") or ""
        ]
        kinds = set()
        for unit in units:
            for form in forms:
                kinds |= unit.people_source_kinds.get(str(form), set())
        if kinds and not any(is_people_bearing_source(k) for k in kinds):
            return 0.0, ["person_only_from_non_people_sources"]
        return base, reasons
    if candidate.detector == "org_role":
        place_key = str(candidate.pattern_extra.get("place_key") or "")
        # AF institution anchor: a named institution place (school /
        # museum / library) corroborated at realistic dwell is a real
        # role anchor, not mechanical dwell — credit it like a domain
        # anchor. A geo cell with no name earns no such credit.
        if place_key.startswith("place:") and (
            candidate.pattern_extra.get("institution_anchor")
            or _institution_in(place_key.removeprefix("place:"))
            or _institution_in(label)
        ):
            return max(base, 0.8), ["institution_anchor"]
        if not candidate.pattern_extra.get("anchor_domain") and (
            place_key.startswith("geo:")
        ):
            return 0.4, ["mechanical_place_anchor"]
        return base, reasons
    return base, reasons


def _apply_relevance(candidate: Candidate) -> None:
    """Zero/scale evidence groups that cannot support this detector.

    Every group was computed over the same merged units, so a Spotify
    token collected schedule+place+people+app+lexical at near-cap and
    saturated at 0.99. Groups now count only where they are evidence
    *for this kind of structure*; place dwell scales by how
    concentrated the candidate actually is at its modal place.
    """
    strengths = dict(candidate.group_strengths)
    place_conc = _concentration(candidate.units, "place_key")
    detector = candidate.detector
    if detector == "project":
        strengths["people"] = 0.0
        strengths["email_domain"] = 0.0
        strengths["place_dwell"] = strengths.get("place_dwell", 0.0) * place_conc
    elif detector in {"person", "person_circle"}:
        strengths["app_domain"] = 0.0
        strengths["lexical"] = 0.0
        strengths["place_dwell"] = strengths.get("place_dwell", 0.0) * place_conc
        strengths["email_domain"] = strengths.get("email_domain", 0.0) * 0.5
    elif detector == "place":
        for group in ("people", "app_domain", "lexical", "email_domain"):
            strengths[group] = 0.0
    elif detector == "routine":
        strengths["people"] = 0.0
        strengths["email_domain"] = 0.0
        strengths["lexical"] = 0.0
        strengths["place_dwell"] = strengths.get("place_dwell", 0.0) * place_conc
    elif detector == "org_role":
        strengths["lexical"] = 0.0
        strengths["place_dwell"] = strengths.get("place_dwell", 0.0) * place_conc
    candidate.group_strengths = strengths


def anchor_source_kinds(candidate: Candidate) -> set[str]:
    """Source kinds that actually carried the anchor signal.

    Not the union over merged units: banking/health/transit events
    sharing a 30-minute window with a Spotify title do not corroborate
    a "Playlist project" (c2: 7 source kinds, ceiling never bit).
    """
    extra = candidate.pattern_extra or {}
    kinds: set[str] = set()
    if candidate.detector == "project":
        anchor_words = str(
            extra.get("anchor_phrase") or extra.get("anchor_token") or ""
        ).split()
        for unit in candidate.units:
            for word in anchor_words:
                kinds |= unit.token_source_kinds.get(word, set())
    elif candidate.detector == "person":
        forms = extra.get("person_forms") or [extra.get("person") or ""]
        for unit in candidate.units:
            for form in forms:
                kinds |= unit.people_source_kinds.get(str(form), set())
    elif candidate.detector == "person_circle":
        for person in extra.get("people") or []:
            for unit in candidate.units:
                kinds |= unit.people_source_kinds.get(str(person), set())
    elif candidate.detector == "place":
        place_key = str(extra.get("place_key") or "")
        for unit in candidate.units:
            kinds |= unit.place_source_kinds.get(place_key, set())
    elif candidate.detector == "org_role":
        domain = extra.get("anchor_domain")
        place_key = extra.get("place_key")
        for unit in candidate.units:
            if domain:
                kinds |= unit.domain_source_kinds.get(str(domain), set())
            if place_key:
                kinds |= unit.place_source_kinds.get(str(place_key), set())
    if not kinds:
        # Routine (a pattern across sources) or legacy units without
        # provenance: kinds present in a real share of units only.
        counts: Counter = Counter()
        for unit in candidate.units:
            counts.update(unit.source_kinds)
        threshold = max(1, int(0.2 * len(candidate.units)))
        kinds = {k for k, n in counts.items() if n >= threshold}
    return kinds


def _unit_ids(candidate: Candidate) -> set[uuid.UUID]:
    return {u.target_id for u in candidate.units}


def _anchor_words(candidate: Candidate) -> set[str]:
    return set(str(
        candidate.pattern_extra.get("anchor_phrase")
        or candidate.pattern_extra.get("anchor_token") or ""
    ).split())


def _is_org_echo(anchor_words: set[str], org_tokens: set[str]) -> bool:
    """Project anchor that is the org's name plus numeric/generic tail.

    "Westbrook 2027" beside Westbrook Secondary, "Willow" inside
    Willow Creek Elementary: cohort/name echoes of an institution
    already proposed, not a second project (c5).
    """
    if not anchor_words or not (anchor_words & org_tokens):
        return False
    tail = anchor_words - org_tokens
    return all(
        word.isdigit() or word in GENERIC_SUFFIX_WORDS for word in tail)


def _project_containment_dup(a: set[str], b: set[str]) -> bool:
    """One project anchor contains the other plus a generic suffix."""
    if not a or not b or a == b:
        return False
    smaller, larger = (a, b) if len(a) < len(b) else (b, a)
    return smaller < larger and (larger - smaller) <= GENERIC_SUFFIX_WORDS


def dedupe_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """Exact-identity dedupe; similarity only marks candidate pairs (BO).

    BJ verdict: every similarity merge (unit Jaccard, containment,
    same-phrase, project containment, org echo) is a wrong-merge
    generator at gate 0 — same-phrase morning/evening routines and
    chain-branch places are the reproduced failures. So the only
    collapse left here is exact identity_key (same anchor). A
    similarity hit keeps BOTH candidates and marks the weaker
    ``pattern_extra["merge_candidate"]``; run_inference caps it
    tentative (never proposed/asked) and the nightly model
    adjudicates the pair (same/different/conflict/abstain), with
    merges still user-decided. Distinct anchored identities (two
    coworkers in the same units, two places) are not even pairs.
    """
    by_identity: dict[str, Candidate] = {}
    for candidate in candidates:
        prior = by_identity.get(candidate.identity_key)
        if prior is None or (
            _distinct_days(candidate.units), len(candidate.units)
        ) > (_distinct_days(prior.units), len(prior.units)):
            by_identity[candidate.identity_key] = candidate
    pool = list(by_identity.values())

    orgs = [c for c in pool if c.detector == "org_role"]
    org_label_tokens = {
        token for org in orgs
        for token in re.split(r"[^a-z0-9]+", org.label.casefold()) if token
    }

    def mark(candidate: Candidate, other: Candidate, reason: str,
             similarity: float) -> None:
        if candidate.pattern_extra.get("merge_candidate"):
            return
        candidate.pattern_extra = {
            **candidate.pattern_extra,
            "merge_candidate": {
                "with_identity_key": other.identity_key,
                "with_label": other.label,
                "with_detector": other.detector,
                "reason": reason,
                "similarity": round(similarity, 3),
            },
        }

    kept: list[Candidate] = []
    # Strongest first so the pair's keeper side is the best-supported.
    pool.sort(
        key=lambda c: (-_distinct_days(c.units), -len(c.units), c.identity_key)
    )
    for candidate in pool:
        ids = _unit_ids(candidate)
        for other in kept:
            if candidate.pattern_extra.get("merge_candidate"):
                break
            other_ids = _unit_ids(other)
            if not ids or not other_ids:
                continue
            jaccard = len(ids & other_ids) / len(ids | other_ids)
            containment = len(ids & other_ids) / len(ids)
            # Anchor-switch twins (org by domain vs org by place,
            # same label, same units): distinct anchored identities
            # are not duplicates on overlap alone, but identical
            # label + majority-shared evidence is a candidate pair.
            # Marking the weaker also keeps it out of membership
            # margin competition with its own keeper.
            if other.detector == candidate.detector and jaccard >= 0.5 \
                    and _normalized_label(candidate.label) == \
                    _normalized_label(other.label):
                mark(candidate, other, "same_label_overlap", jaccard)
                break
            if other.detector == candidate.detector and candidate.detector not in {
                "person", "person_circle", "org_role", "place",
            }:
                threshold = 0.5 if candidate.detector == "routine" else 0.6
                # BZ: units are merged time windows, so unit overlap is
                # schedule co-occurrence, not identity. A small project
                # whose sessions sit inside a big org-project's windows
                # (contractor work during work hours) is not its twin.
                # Overlap marks a pair only with an identity signal --
                # a shared anchor/semantic word -- or when neither side
                # has a semantic identity at all (pure schedule
                # clusters drifting). Distinct anchors both surface;
                # wrong-merge stays 0 because nothing merges here.
                def _identity_words(c: Candidate) -> set[str]:
                    words = _anchor_words(c)
                    phrase = str(
                        c.pattern_extra.get("semantic_phrase") or "")
                    return words | set(phrase.split())

                mine, theirs = _identity_words(candidate), _identity_words(other)
                if jaccard >= threshold and (
                    mine & theirs or not (mine or theirs)
                ):
                    mark(candidate, other, "unit_jaccard", jaccard)
                    break
                # Same semantic phrase, different time bucket: maybe
                # one drifted routine (c5 Choir x4), maybe morning
                # vs evening groups (BJ). Pair, never collapse.
                if candidate.detector == "routine" and (
                    candidate.pattern_extra.get("semantic_phrase")
                    and candidate.pattern_extra.get("semantic_phrase")
                    == other.pattern_extra.get("semantic_phrase")
                ):
                    mark(candidate, other, "same_routine_phrase", jaccard)
                    break
                if candidate.detector == "project" and (
                    _project_containment_dup(
                        _anchor_words(candidate), _anchor_words(other))
                ):
                    mark(candidate, other, "project_containment", jaccard)
                    break
            if candidate.detector == "routine" and other.detector in {
                "org_role", "project",
            } and containment >= 0.8:
                mark(candidate, other, "routine_contained_in_structure",
                     containment)
                break
            if (
                candidate.detector == "routine"
                and other.detector == "project"
                and containment >= 0.6
                and candidate.pattern_extra.get("semantic_phrase")
                and candidate.pattern_extra.get("semantic_phrase")
                == other.pattern_extra.get("anchor_phrase")
            ):
                mark(candidate, other, "routine_phrase_echoes_project",
                     containment)
                break
            if (
                candidate.detector == "project"
                and other.detector == "org_role"
                and containment >= 0.85
                and _is_org_echo(_anchor_words(candidate), org_label_tokens)
            ):
                mark(candidate, other, "org_name_echo", containment)
                break
        kept.append(candidate)
    # Routines/projects sorted after orgs by support may have been
    # checked before their container was kept; second pass for those.
    containers = [c for c in kept if c.detector in {"org_role", "project"}]
    for candidate in kept:
        if candidate.pattern_extra.get("merge_candidate"):
            continue
        ids = _unit_ids(candidate)
        if candidate.detector == "routine" and ids:
            for other in containers:
                if other is candidate:
                    continue
                other_ids = _unit_ids(other)
                if not other_ids:
                    continue
                containment = len(ids & other_ids) / len(ids)
                phrase_echo = (
                    other.detector == "project"
                    and candidate.pattern_extra.get("semantic_phrase")
                    and candidate.pattern_extra.get("semantic_phrase")
                    == other.pattern_extra.get("anchor_phrase")
                )
                if containment >= 0.8 or (phrase_echo and containment >= 0.6):
                    mark(candidate, other,
                         "routine_contained_in_structure", containment)
                    break
        if (
            candidate.detector == "project" and ids
            and not candidate.pattern_extra.get("merge_candidate")
            and _is_org_echo(_anchor_words(candidate), org_label_tokens)
        ):
            for other in containers:
                if other.detector != "org_role":
                    continue
                other_ids = _unit_ids(other)
                if other_ids and len(ids & other_ids) / len(ids) >= 0.85:
                    mark(candidate, other, "org_name_echo",
                         len(ids & other_ids) / len(ids))
                    break
    return kept


# Semantic phrase mining (school / volunteer / retiree lives)
#
# c3 sim: student and retiree matched zero true facets. Their lives are
# not anchored by an org email domain or a 6-hour dwell block; they are
# named in recurring multiword phrases across email subjects, calendar
# titles, bank payees, chat servers and app titles ("coding club",
# "community garden", "archive volunteering"). Single-token projects
# either glued onto activity texture (calculus, committee) or were
# pruned by label-quality gates, leaving descriptive routine/place
# garbage as the only ratifiable surface. Phrases are mined generically
# from titles — no persona vocabulary — and must recur across days and
# (usually) source kinds before they can name a structure.
# --------------------------------------------------------------------------

# Institution-type words: a place/phrase carrying one is an organization
# anchor candidate (school, museum, library...), not mere dwell. Leisure
# venues (gym, hall, cafe, park) are deliberately absent: dwelling there
# is a place/routine, not a role.
INSTITUTION_WORDS = frozenset({
    "school", "secondary", "elementary", "university", "college",
    "academy", "hospital", "clinic", "dental", "museum", "library",
    "institute", "polytechnic", "kindergarten", "preschool",
})
SCHOOL_WORDS = frozenset({
    "school", "secondary", "elementary", "university", "college",
    "academy", "polytechnic", "kindergarten", "preschool",
})
# Words that make a phrase administrative texture, not a structure name.
PHRASE_JUNK_WORDS = frozenset({
    "update", "updates", "weekly", "reminder", "reminders", "due",
    "submit", "submitted", "payroll", "payment", "payments", "invoice",
    "invoices", "newsletter", "deals", "unsubscribe", "tentative",
    "optional", "cancelled", "canceled", "done", "completed", "general",
    "announcements", "announcement", "thread", "schedule", "portal",
    "login", "account", "statement", "renewal", "booking", "appointment",
    "folder", "file", "files", "notes", "note", "rubric", "homework",
    "playlist", "tracks", "mix", "focus", "session", "sessions",
    "meeting", "meetings", "call", "calls", "event", "events",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "today", "tomorrow", "tonight", "morning", "evening",
    "afternoon", "night", "daily", "monthly", "annual", "new", "old",
    "bring", "finish", "return", "book", "pay", "send", "deliver",
    "prepare", "sign", "renew", "check", "get", "make",
    # RSVP/calendar-response texture ("Social Not Attending").
    "attending", "declined", "accepted", "rsvp",
    # Role descriptors, not project names ("grade 12 student",
    # "retired teacher", "teachers pension"): the org-role detector
    # owns roles; a phrase project echoing one is a false proposal.
    "student", "students", "teacher", "teachers", "schoolteacher",
    "retired", "grade", "pension", "pupil", "undergraduate",
    "shift", "shifts", "sales", "handover", "standup",
})
# Single tokens that are activity texture, never a project identity.
ACTIVITY_TOKENS = frozenset({
    "calculus", "physics", "chemistry", "biology", "algebra", "geometry",
    "committee", "homework", "rubric", "notes", "playlist", "shift",
    "payroll", "payment", "pension", "update", "weekly", "rehearsal",
    "practice", "lesson", "lessons", "class", "classes", "lecture",
    "student", "teacher", "school", "garden", "choir", "club", "team",
    "archive", "museum", "library", "community", "centre", "center",
    "association", "society", "group", "crew", "volunteer",
    "volunteering", "tutoring", "photo", "editing", "build", "project",
    "work", "home", "general", "channel", "server", "tracks",
})
_PHRASE_WORD_RE = re.compile(r"[^\W\d_][\w'-]*|\d+", re.UNICODE)
_PHRASE_STOP = frozenset({
    "the", "a", "an", "at", "in", "on", "of", "for", "to", "and", "with",
    "from", "by", "is", "are", "was", "my", "our", "your", "this", "that",
    "before", "after", "not", "no",
})
# A phrase carrying a file extension is a filename ("arm main py"),
# not a structure name; the file's project is named elsewhere.
FILE_EXTENSION_TOKENS = frozenset({
    "py", "js", "ts", "tsx", "jsx", "md", "txt", "csv", "json", "docx",
    "pdf", "xlsx", "pptx", "html", "css", "rs", "go", "java", "cpp",
    "ipynb", "png", "jpg", "mp3", "mp4", "zip",
})


def _phrase_words(title: str) -> list[tuple[str, bool]]:
    """(lowercased word, was_capitalized) sequence for one title."""
    words = []
    for match in _PHRASE_WORD_RE.finditer(title.replace("-", " ").replace("_", " ")):
        raw = match.group(0)
        words.append((raw.casefold(), raw[:1].isupper()))
    return words


def _title_phrases(
    units: list[UnitFeatures],
) -> dict[str, dict]:
    """Recurring 2-3 word title phrases with their supporting units.

    A phrase qualifies as *evidence* here; detectors apply their own
    day/source/quality bars. Junk-headed phrases (administrative
    texture) and all-generic phrases never enter the table.
    """
    table: dict[str, dict] = {}
    for unit in units:
        seen_in_unit: set[str] = set()
        for title in unit.titles:
            words = _phrase_words(title)
            for size in (2, 3):
                for i in range(len(words) - size + 1):
                    window = words[i:i + size]
                    lowered = [w for w, _ in window]
                    if lowered[0] in _PHRASE_STOP or lowered[-1] in _PHRASE_STOP:
                        continue
                    if any(w in PHRASE_JUNK_WORDS for w in lowered):
                        continue
                    if all(w in GENERIC_TOKENS or w in _PHRASE_STOP
                           for w in lowered):
                        continue
                    if sum(len(w) >= 3 for w in lowered) < 2:
                        continue
                    phrase = " ".join(lowered)
                    entry = table.setdefault(phrase, {
                        "units": {}, "proper_words": set(),
                        "capitalized_words": set(),
                        "title_days": set(),
                    })
                    entry["units"][unit.target_id] = unit
                    entry["title_days"].add(unit.day)
                    # Title-initial capitalization is grammar, not a
                    # proper noun ("Bring ...", "Night ..."): only
                    # mid-title capitals count as name evidence.
                    # capitalized_words keeps every capital for the
                    # deliverable-texture rule ("Acme rebrand" is the
                    # token project "Acme", wherever it sits).
                    entry["proper_words"].update(
                        w for pos, (w, cap) in enumerate(window, start=i)
                        if cap and pos > 0 and len(w) >= 3)
                    entry["capitalized_words"].update(
                        w for w, cap in window if cap and len(w) >= 3)
                    seen_in_unit.add(phrase)
    return table


def _phrase_label(phrase: str) -> str:
    return " ".join(
        word if word in _PHRASE_STOP else word.title()
        for word in phrase.split()
    )


def _institution_in(text: str) -> bool:
    return bool({w for w, _ in _phrase_words(text)} & INSTITUTION_WORDS)


# --------------------------------------------------------------------------
# Detectors (pure functions over units; noise belongs nowhere)
# --------------------------------------------------------------------------


def detect_places(units: list[UnitFeatures]) -> list[Candidate]:
    groups: dict[str, list[UnitFeatures]] = defaultdict(list)
    for unit in units:
        if unit.place_key:
            groups[unit.place_key].append(unit)
    # Merge adjacent geo cells whose centroids are <200 m apart.
    geo_keys = [k for k in groups if k.startswith("geo:")]
    merged_into: dict[str, str] = {}
    for i, key_a in enumerate(geo_keys):
        if key_a in merged_into:
            continue
        points_a = [p for u in groups[key_a] for p in u.geo_points]
        if not points_a:
            continue
        lat_a = sum(p[0] for p in points_a) / len(points_a)
        lon_a = sum(p[1] for p in points_a) / len(points_a)
        for key_b in geo_keys[i + 1:]:
            if key_b in merged_into:
                continue
            points_b = [p for u in groups[key_b] for p in u.geo_points]
            if not points_b:
                continue
            lat_b = sum(p[0] for p in points_b) / len(points_b)
            lon_b = sum(p[1] for p in points_b) / len(points_b)
            dist_m = math.hypot((lat_a - lat_b) * 111_000, (lon_a - lon_b) * 85_000)
            if dist_m < 200:
                groups[key_a].extend(groups[key_b])
                merged_into[key_b] = key_a
    for key in merged_into:
        del groups[key]

    # Highest overnight dwell is a household *candidate* only. It is
    # never auto-ratified, never silently used as "home", and appears in
    # the inspectable record with a mechanical label (§3.2) until the
    # user explicitly ratifies/names it.
    overnight: Counter = Counter()
    for key, group in groups.items():
        for unit in group:
            # Overlap with night hours, not start hour: an evening unit
            # merged through midnight is overnight dwell even though it
            # started at 20:00 (else home forms an employment anchor).
            cursor = unit.start
            while cursor < unit.end:
                step_end = min(unit.end, cursor + timedelta(hours=1))
                if cursor.hour >= 22 or cursor.hour < 5:
                    overnight[key] += (step_end - cursor).total_seconds()
                cursor = step_end
    # A night-shift workplace accumulates more 22:00-05:00 dwell than
    # home ever does (c4 nurse: the hospital became the household
    # candidate, was skipped as an org anchor, and the employment
    # role vanished). An institution-named place is a role anchor,
    # never home; a source-labelled home wins over raw overnight
    # dwell whenever it recurs.
    def _place_name(key: str) -> str:
        return key[6:] if key.startswith("place:") else ""

    labelled_home = [
        key for key, group in groups.items()
        if _distinct_days(group) >= 3
        and _place_name(key).split()[:1] in (
            ["home"], ["house"], ["apartment"], ["flat"], ["condo"])
    ]
    if labelled_home:
        home_key = max(
            labelled_home,
            key=lambda key: (overnight.get(key, 0.0),
                             _distinct_days(groups[key])),
        )
    else:
        overnight_candidates = [
            (seconds, key) for key, seconds in overnight.items()
            if not _institution_in(_place_name(key))
        ]
        home_key = (
            max(overnight_candidates)[1] if overnight_candidates else None
        )
    if home_key and _distinct_days(groups[home_key]) < 3:
        home_key = None

    candidates = []
    for key, group in groups.items():
        dwell_h = sum(u.duration_seconds for u in group) / 3600
        if _distinct_days(group) < 3 and not (len(group) >= 3 and dwell_h >= 2):
            continue
        is_home = key == home_key
        candidates.append(Candidate(
            detector="place",
            kind="household" if is_home else "place",
            # Mechanical label only, home included: no auto-ratify at any
            # visit count, no semantic naming pre-ratification (§3.2/§3.4).
            label=mechanical_place_label(key),
            label_confidence=0.4,
            units=group,
            seed_features={f"place:{key}", "detector:place"},
            group_strengths=_group_strengths(group),
            pattern_extra={"is_home": is_home, "place_key": key, "visits": len(group)},
        ))
    return candidates


def _unit_similarity(a: UnitFeatures, b: UnitFeatures) -> float:
    hour_diff = abs(a.start.hour - b.start.hour)
    hour_diff = min(hour_diff, 24 - hour_diff)
    if a.start.weekday() == b.start.weekday() and hour_diff <= 2:
        time_sim = 1.0
    elif a.start.weekday() == b.start.weekday() and hour_diff <= 4:
        time_sim = 0.5
    elif hour_diff <= 1:
        # Rotating shifts: same start hour, different weekday still matches;
        # place+token carry the rest. Dow must not kill a nurse.
        time_sim = 0.6
    elif a.place_key and a.place_key == b.place_key and hour_diff <= 13:
        time_sim = 0.35
    else:
        time_sim = 0.0
    if a.place_key and b.place_key:
        place_sim = 1.0 if a.place_key == b.place_key else 0.0
    else:
        place_sim = 0.5
    feats_a = set(a.tokens) | {x.casefold() for x in a.apps} | set(a.domains) | a.people
    feats_b = set(b.tokens) | {x.casefold() for x in b.apps} | set(b.domains) | b.people
    token_sim = (
        len(feats_a & feats_b) / math.sqrt(len(feats_a) * len(feats_b))
        if feats_a and feats_b else 0.0
    )
    return 0.35 * time_sim + 0.30 * place_sim + 0.35 * token_sim


def detect_routines(units: list[UnitFeatures]) -> list[Candidate]:
    pool = [u for u in units if u.duration_seconds >= 900]
    clusters: list[list[UnitFeatures]] = []
    for unit in pool:
        best, best_sim = None, 0.0
        for cluster in clusters:
            sim = sum(_unit_similarity(unit, member) for member in cluster[:6]) / min(
                len(cluster), 6
            )
            if sim > best_sim:
                best, best_sim = cluster, sim
        if best is not None and best_sim >= 0.55:
            best.append(unit)
        else:
            clusters.append([unit])
    candidates = []
    for cluster in clusters:
        if len(cluster) < 4 or _distinct_days(cluster) < 3:
            continue
        pattern = pattern_for(cluster)
        # Semantic label first: a recurring calendar/title phrase inside
        # the cluster ("community choir rehearsal", "school day at …")
        # is what the routine *is*; the descriptive pattern is evidence,
        # not a name. A cluster with no semantic anchor is descriptive-
        # only garbage for ratification purposes (c3: "Tue/Thu/Fri/Sun
        # 15:39-20:00 · Place 066A · Spotify/Code · arm" ratified while
        # true facets were never asked) — it stays tentative and is
        # never surfaced for a verdict until it earns a name.
        semantic = None
        for phrase, entry in _title_phrases(cluster).items():
            days = len(entry["title_days"])
            if days < 3 and not (days >= 2 and entry["proper_words"]):
                continue
            score = (days, len(phrase.split()), len(entry["proper_words"]))
            if semantic is None or score > semantic[0]:
                semantic = (score, phrase)
        descriptive = _descriptive(pattern)
        if semantic is not None:
            label = f"{_phrase_label(semantic[1])} · {descriptive}"
            label_confidence = 0.72
            extra = {"semantic_phrase": semantic[1], "label_quality": 0.8}
        else:
            top_token = next(
                (t for t in pattern["top_tokens"]
                 if t not in GENERIC_TOKENS and t not in ACTIVITY_TOKENS),
                None,
            )
            label = descriptive
            if top_token:
                label = f"{label} · {top_token}"
            label_confidence = 0.4
            extra = {"descriptive_only": True, "label_quality": 0.2}
        # Stable routine identity: where + which part of the week +
        # which part of the day. Token/app wording drifts nightly and
        # must not mint a new routine each run (c2: 11 student
        # routines, near-identical labels).
        weekday_fraction = pattern["weekday_fraction"]
        dow_bucket = (
            "weekday" if weekday_fraction >= 0.8
            else "weekend" if weekday_fraction <= 0.2 else "mixed"
        )
        hour_bucket = int(pattern["median_start_hour"] // 3 * 3)
        # App-set anchor is order-insensitive: Excel/Mail vs Mail/Excel
        # is the same evening routine, not two.
        anchor = pattern["place_key"] or (
            "+".join(sorted(a.casefold() for a in pattern["top_apps"][:2]))
            if pattern["top_apps"] else "anywhere"
        )
        signature = f"{anchor}|{dow_bucket}|{hour_bucket}"
        candidates.append(Candidate(
            detector="routine",
            kind="routine",
            label=label,
            label_confidence=label_confidence,
            units=cluster,
            seed_features=_seed(cluster, "detector:routine"),
            group_strengths=_group_strengths(cluster),
            pattern_extra={
                **extra, "routine_signature": signature,
                # Modal place is the routine's anchor for the §4
                # screen (clinic routine vs hospital-work routine).
                "place_key": pattern["place_key"],
            },
        ))
    return candidates


def detect_projects(units: list[UnitFeatures]) -> list[Candidate]:
    """Phrase-first project detection.

    School/volunteer/retiree projects are named by recurring phrases
    ("coding club", "community garden", "archive volunteering"), not
    by a distinctive single token with a file path. A phrase must recur
    on >=3 days and either span >=2 source kinds, carry a proper noun,
    or recur on >=5 days. Single tokens survive only when distinctive
    (proper noun in titles or a path token) and never when they are
    activity texture (calculus/committee/playlist/...). School-shaped
    phrases are left to the org-role detector (education), so the same
    institution is not proposed twice under two kinds.
    """
    phrases = _title_phrases(units)
    scored: list[tuple] = []
    for phrase, entry in phrases.items():
        group = list(entry["units"].values())
        days = _distinct_days(group)
        if days < 3 or len(group) < 3:
            continue
        if len(group) > 0.6 * max(1, len(units)) and len(units) >= 12 \
                and not entry["proper_words"]:
            # Glue phrase, not a project. FY (aged A7 p2): in a
            # sparse clip-only life every facet co-occurs in the
            # same few merged units (5 units, 4 facets), so the
            # >60% guard killed every phrase -- the live anchor
            # was never structured in four candidates while people
            # cards formed fine. Glue is only measurable with a
            # real denominator, and a proper-named phrase recurring
            # on >=3 days is identity evidence, not ambient texture;
            # overlap suppression + candidate caps bound the pile.
            continue
        words = set(phrase.split())
        if words & SCHOOL_WORDS:
            continue  # org-role detector owns school institutions
        if words & FILE_EXTENSION_TOKENS:
            continue  # filename phrase, not a project name
        source_kinds = {k for u in group for k in u.source_kinds}
        proper = len(entry["proper_words"])
        if len(source_kinds) < 2 and not proper and days < 5:
            continue
        # A phrase made only of activity words ("photo editing") needs
        # a proper noun or a third word to be an identity, not texture.
        if words <= ACTIVITY_TOKENS and not proper and len(words) < 3:
            continue
        # Proper noun + deliverable texture ("Acme Rebrand Site") is the
        # token project "Acme" with work texture around it, not a phrase
        # identity; the single-token detector owns it (AC precision).
        texture = words & {
            "site", "website", "rebrand", "redesign", "homepage",
            "landing", "deck", "rollout", "migration", "guidelines",
        }
        if len(texture) >= 2 or (
            texture
            and (words - texture)
            and (words - texture) <= set(entry["capitalized_words"])
        ):
            continue
        quality = min(0.9, 0.55 + 0.08 * min(3, len(source_kinds))
                      + 0.05 * min(2, proper) + 0.03 * (len(words) - 2))
        score = days + 2 * len(source_kinds) + proper + len(words)
        scored.append((score, days, phrase, group, quality, entry))

    # Single distinctive tokens (client/product names) as fallback.
    token_units: dict[str, list[UnitFeatures]] = defaultdict(list)
    path_tokens: set[str] = set()
    proper_tokens: set[str] = set()
    for unit in units:
        for token in unit.tokens:
            if (token not in GENERIC_TOKENS and token not in ACTIVITY_TOKENS
                    and len(token) >= 4):
                token_units[token].append(unit)
        path_tokens.update(unit.path_tokens)
        for title in unit.titles:
            # Mid-title capitals only: title-initial "Bring/Submit/
            # Night" is sentence grammar, not a proper noun (c5).
            proper_tokens.update(
                w for pos, (w, cap) in enumerate(_phrase_words(title))
                if cap and pos > 0 and len(w) >= 4)
    # A word of a named place is that place's name, not a project
    # identity (c4 nurse: "Mary"/"Hospital"/"Daycare" ratified as
    # projects while the employment anchor was missing). Institution
    # words likewise never name a project on their own. A file-path
    # token still counts: the user works on it, wherever they sit.
    place_name_words = {
        word
        for unit in units
        if unit.place_key and unit.place_key.startswith("place:")
        for word, _cap in _phrase_words(unit.place_key[6:])
    }
    for token, group in token_units.items():
        if token in INSTITUTION_WORDS:
            continue
        # Administrative/imperative texture words are never a project
        # identity alone, however proper they look title-initially in
        # clip subjects ("Bring", "Submit", "Night", "Monthly").
        if token in PHRASE_JUNK_WORDS:
            continue
        if token in place_name_words and token not in path_tokens:
            continue
        days = _distinct_days(group)
        if len(group) < 4 or days < 3:
            continue
        if len(group) > 0.6 * max(1, len(units)) and len(units) >= 12:
            continue  # glue token, not a project (FY sparse guard)
        if token not in path_tokens and token not in proper_tokens:
            continue  # lowercase texture token: not an identity
        if any(token in phrase.split() for _s, _d, phrase, _g, _q, _e
               in scored):
            continue  # a phrase already names it better
        # When overlapping tokens compete for the same units, the
        # proper-noun / file-path token is the project name ("Acme"
        # over "rebrand"); alphabetical order must not decide.
        titles = [t for u in group for t in u.titles]
        token_titles = [
            t for t in titles if re.search(rf"\b{re.escape(token)}\b", t, re.I)
        ]
        capital_share = (
            sum(
                1 for t in token_titles
                if re.search(rf"(?<!^)\b{re.escape(token.capitalize())}\b", t)
            ) / len(token_titles)
            if token_titles else 0.0
        )
        path_share = (
            sum(1 for u in group if token in u.path_tokens) / len(group)
        )
        quality = 0.8 if token in path_tokens else 0.65
        scored.append((days + 2 * (capital_share + path_share), days,
                       token, group, quality, None))

    scored.sort(key=lambda item: (-item[0], item[2]))
    candidates = []
    used: list[tuple[set[str], set[uuid.UUID]]] = []
    used_title_days: list[tuple[set[str], set[str]]] = []
    for _score, _days, phrase, group, quality, entry in scored[:32]:
        ids = {u.target_id for u in group}
        words = set(phrase.split())
        # BZ: overlap suppression needs an identity signal (a shared
        # word). Units are merged windows: a distinct-anchor project
        # worked on inside another project's sessions co-occurs
        # without being its echo, and dropping it here made it
        # unrecoverable downstream (never even a candidate).
        if any(
            words & prior_words
            and len(ids & prior) / max(1, len(ids | prior)) >= 0.7
            for prior_words, prior in used
        ):
            continue
        # Two phrases naming one project co-occur in the same titles
        # ("coding club robot arm build"): keep the stronger, drop the
        # echo instead of proposing the same facet twice. Same BZ
        # identity-signal rule: shared word required.
        title_days = set(entry["title_days"]) if entry else set()
        if title_days and any(
            words & prior_words
            and len(title_days & prior) / max(1, min(len(title_days), len(prior)))
            >= 0.8 and len(title_days & prior) >= 2
            for prior_words, prior in used_title_days
        ):
            continue
        used.append((words, ids))
        used_title_days.append((words, title_days))
        candidates.append(Candidate(
            detector="project",
            kind="project",
            label=_phrase_label(phrase),
            label_confidence=round(quality, 3),
            units=group,
            seed_features=_seed(group, "detector:project",
                                f"project-phrase:{phrase}"),
            group_strengths=_group_strengths(group),
            pattern_extra={
                "anchor_phrase": phrase,
                **({"anchor_token": phrase} if " " not in phrase else {}),
                "label_quality": round(quality, 3),
            },
        ))
        if len(candidates) >= 8:
            break
    return candidates


def _qualifying_people(units: list[UnitFeatures]) -> set[str]:
    """People identifiers that could name a person, not a place/merchant.

    A transit stop ("alder st stop"), a station, or a name equal to a
    known place is not a person however often it recurs; an identifier
    seen only via non-people sources (transit/banking/health) is not
    a person either. Email-shaped identifiers always qualify on form.
    """
    place_names = {
        unit.place_key[6:] for unit in units
        if unit.place_key and unit.place_key.startswith("place:")
    }
    provenance: dict[str, set[str]] = defaultdict(set)
    for unit in units:
        for person in unit.people:
            provenance[person] |= unit.people_source_kinds.get(person, set())
    qualifying = set()
    for person, kinds in provenance.items():
        # Automated/system senders are not people however often they
        # write (reminder/organizer/admin clips recur daily).
        local = person.split("@")[0].strip(" \"'<").casefold()
        if local in {
            "reminders", "reminder", "organizer", "admin",
            "administrator", "me", "self", "deals", "system",
            "mailer-daemon", "donotreply", "do-not-reply",
        } or any(marker in local for marker in (
            "no-reply", "noreply", "notification", "reminder",
        )):
            continue
        if "@" not in person and (
            _is_place_like_name(person) or person in place_names
        ):
            continue
        if kinds and not any(is_people_bearing_source(k) for k in kinds):
            continue
        qualifying.add(person)
    return qualifying


def _canonical_person(identifier: str) -> str:
    local = str(identifier).split("@")[0]
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", local.casefold())).strip()


def _person_identities(qualifying: set[str]) -> dict[str, str]:
    """Raw identifier -> person identity, exact identity only (DO).

    Panel c24 wrong-merge wall: similarity never joins identities.
    "F. Hassan" beside "Fatima Hassan" (initial-unique) and a bare
    name beside the one email sharing its local part are similarity,
    not identity -- F. may be Farah. Those stay distinct candidates
    and meet only as a merge pair for adjudication / a user merge
    card (merge_adjudication). Only exact identity joins: the same
    email, or case/space variants of the same full name. Namesakes
    (sam@helios vs sam@family, two Mayas) likewise never merge.
    """
    identities: dict[str, str] = {}
    for person in qualifying:
        if "@" in person:
            identities[person] = person.casefold()
        else:
            identities[person] = f"name:{_canonical_person(person)}"
    return identities

def detect_people(units: list[UnitFeatures]) -> list[Candidate]:
    qualifying = _qualifying_people(units)
    identities = _person_identities(qualifying)
    forms_by_canonical: dict[str, set[str]] = defaultdict(set)
    for person in qualifying:
        forms_by_canonical[identities[person]].add(person)
    person_units: dict[str, dict[uuid.UUID, UnitFeatures]] = defaultdict(dict)
    for unit in units:
        for person in unit.people & qualifying:
            person_units[identities[person]][unit.target_id] = unit
    scored = []
    for person, group_by_id in person_units.items():
        group = sorted(group_by_id.values(), key=lambda u: u.start)
        days = _distinct_days(group)
        # Anchor-bearing kinds only: merged-unit source union made
        # every attendee look cross-source (c2 saturation).
        source_kinds: set[str] = set()
        for unit in group:
            for form in forms_by_canonical[person]:
                source_kinds |= unit.people_source_kinds.get(form, set())
        # Attendee-list noise (every classmate, every day) is not a person
        # structure: require cross-source presence or real volume. But
        # school/retiree people live in sparse email/calendar only (c3:
        # zero people facets for both): a full-name identity recurring
        # on >=3 days is a person, not attendee noise.
        display = person.split("<")[0].strip(" \"'")
        full_name = len([w for w in display.replace(".", " ").split()
                         if len(w) >= 2 and "@" not in w]) >= 2
        if full_name and days >= 3 and len(group) >= 3:
            pass
        elif days < 4 or len(group) < 4 or (len(source_kinds) < 2 and len(group) < 10):
            continue
        scored.append((days, len(group), person, group))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    candidates = []
    for _days, _count, person, group in scored[:8]:
        name_forms = [
            f.split("<")[0].strip(" \"'") for f in forms_by_canonical[person]
        ]
        full_forms = [f for f in name_forms if " " in f and "@" not in f]
        if full_forms:
            label = max(full_forms, key=len).title()
        else:
            label = _canonical_person(person.removeprefix("name:")).title()
        candidates.append(Candidate(
            detector="person",
            kind="person",
            label=label,
            label_confidence=label_text_quality("person", label),
            units=group,
            seed_features=_seed(group, "detector:person", f"person:{person}"),
            group_strengths=_group_strengths(group),
            pattern_extra={
                "person": person,
                "person_forms": sorted(forms_by_canonical[person]),
            },
        ))
    # Circles: >=3 qualifying people co-occurring >=4 times on >=3 days.
    # Place-shaped members are filtered before set formation, so a
    # circle can never again read "f. hassan, queen st stop, ...".
    set_units: dict[frozenset, list[UnitFeatures]] = defaultdict(list)
    for unit in units:
        members = {
            identities[p] for p in unit.people & qualifying
        }
        if 3 <= len(members) <= 8:
            set_units[frozenset(members)].append(unit)
    circles = [
        (len(group), people, group)
        for people, group in set_units.items()
        if len(group) >= 4 and _distinct_days(group) >= 3
    ]
    circles.sort(key=lambda item: (-_distinct_days(item[2]), -item[0]))
    # Permutations of one circle (members differing by one ambient
    # handle) may be one circle (c5: 4/persona) or two genuinely
    # overlapping circles. BO: member-set Jaccard >= 0.5 marks a
    # candidate pair (weaker capped tentative) for nightly
    # adjudication; it no longer drops the permutation.
    kept_circles: list[tuple] = []
    circle_pair_marks: dict[frozenset, dict] = {}
    for circle in circles:
        members = circle[1]
        for kept in kept_circles:
            jaccard = len(members & kept[1]) / len(members | kept[1])
            if jaccard >= 0.5:
                circle_pair_marks[members] = {
                    "with_people": sorted(kept[1]),
                    "reason": "circle_member_jaccard",
                    "similarity": round(jaccard, 3),
                }
                break
        kept_circles.append(circle)
        if len(kept_circles) >= 6:
            break
    for _count, people, group in kept_circles:
        names = sorted(
            _canonical_person(p.removeprefix("name:")) for p in people)
        candidates.append(Candidate(
            detector="person_circle",
            kind="person_circle",
            label="Circle: " + ", ".join(names[:4]),
            label_confidence=0.5,
            units=group,
            seed_features=_seed(group, "detector:person_circle",
                                *[f"person:{p}" for p in sorted(people)]),
            group_strengths=_group_strengths(group),
            pattern_extra={
                "people": sorted(people),
                **({"merge_candidate": circle_pair_marks[people]}
                   if people in circle_pair_marks else {}),
            },
        ))
    return candidates


def _kind_distribution(
    units: list[UnitFeatures],
    *,
    anchor_domain: str | None,
    place_key: str | None,
    is_home_place: bool,
    org_anchor_count: int,
) -> tuple[dict[str, float], dict]:
    """Job / school / client / recurring-context prior for one anchor.

    Returns (distribution, components). This is a *prior*, not a label
    verdict: keyword/domain hints per kind are capped at
    KEYWORD_LOGIT_CAP total so English/LMS/Slack vocabulary alone cannot
    cross the label gate; structural evidence (schedule, duration,
    people, place) carries the rest. Runner-up kinds ship as one-tap
    corrections, and the components snapshot into the ask ledger so the
    cap's effect is calibratable. Model labelling for value-gate passers
    (AMENDMENTS §10.4) remains the cycle-4 replacement.
    """
    pattern = pattern_for(units)
    titles = " ".join(t for u in units for t in u.titles)
    domains = set(pattern["top_domains"]) | set(pattern["org_domains"])
    apps = {a.casefold() for a in pattern["top_apps"]}
    tokens = set(pattern["top_tokens"])
    people = {p for u in units for p in u.people}
    logits = {"employment": 0.0, "education": -0.5, "client": -0.8,
              "project": -1.0, "recurring_context": -1.5}
    place_name = (place_key or "").removeprefix("place:")
    title_words = {w for w, _ in _phrase_words(titles + " " + place_name)}
    components: dict[str, dict[str, float]] = {}

    def apply(kind: str, *, keyword: float, structural: float) -> float:
        capped = min(KEYWORD_LOGIT_CAP, keyword)
        components[kind] = {
            "keyword_raw": round(keyword, 4),
            "keyword_capped": round(capped, 4),
            "structural": round(structural, 4),
        }
        total = capped + structural
        logits[kind] += total
        return total

    edu_keyword = 0.0
    if any(hint in domain for domain in domains for hint in LMS_DOMAIN_HINTS):
        edu_keyword += 2.2
    if anchor_domain and any(hint in anchor_domain for hint in EDUCATION_DOMAIN_HINTS):
        edu_keyword += 2.0
    if COURSE_CODE_RE.search(titles):
        edu_keyword += 1.5
    if re.search(r"\b(class|lecture|seminar|tutorial|lab|homeroom)\b", titles, re.I):
        edu_keyword += 1.2
    # A school-shaped institution name is education evidence even with
    # no LMS/.edu domain (the c3 student: generic email domain, GPS
    # dwell at a secondary school, calendar titles naming it).
    if {w for w, _ in _phrase_words(place_name)} & SCHOOL_WORDS:
        edu_keyword += 2.2
    elif title_words & SCHOOL_WORDS:
        edu_keyword += 1.2
    if title_words & {"student", "semester", "homeroom", "pupil"}:
        edu_keyword += 0.8
    edu_structural = 0.0
    if len(people) >= 8:
        edu_structural += 0.8
    if pattern["weekday_fraction"] >= 0.8 and 6 <= pattern["median_start_hour"] <= 10:
        edu_structural += 0.5
    # Shared-role structure: a weekday, long-duration, anchored context
    # is evidence for *a* structured role, not specifically a job — a
    # school day has the same shape as a work day. Counting it only
    # for employment was the bias that let the keyword stack be the
    # only thing standing between a student and an invented job; with
    # keywords capped, the shared terms must count for both and the
    # capped hints tip the balance.
    if pattern["weekday_fraction"] >= 0.7 and pattern["days_per_week"] >= 3:
        edu_structural += 1.2
    if pattern["median_duration_hours"] >= 6:
        edu_structural += 1.2
    elif pattern["median_duration_hours"] >= 4:
        edu_structural += 0.6
    if place_key and not is_home_place and pattern["days_per_week"] >= 3:
        edu_structural += 0.7
    apply("education", keyword=edu_keyword, structural=edu_structural)

    emp_keyword = 0.0
    if any(hint in app for app in apps for hint in WORK_APP_HINTS):
        emp_keyword += 0.6
    if re.search(r"\b(standup|stand-up|sprint|shift|handover|huddle|retro)\b",
                 titles, re.I):
        emp_keyword += 1.0
    emp_structural = 0.0
    if pattern["weekday_fraction"] >= 0.7 and pattern["days_per_week"] >= 3:
        emp_structural += 1.2
    if pattern["median_duration_hours"] >= 6:
        emp_structural += 1.2
    elif pattern["median_duration_hours"] >= 4:
        emp_structural += 0.6
    if anchor_domain:
        emp_structural += 0.8
    if place_key and not is_home_place and pattern["days_per_week"] >= 3:
        emp_structural += 0.7
    apply("employment", keyword=emp_keyword, structural=emp_structural)

    client_keyword = 0.0
    if tokens & {"invoice", "invoices", "billing", "contract", "proposal", "quote"}:
        client_keyword += 1.0
    client_structural = 0.0
    if pattern["days_per_week"] < 3:
        client_structural += 1.2
    if is_home_place or place_key is None:
        client_structural += 1.0
    if org_anchor_count >= 2:
        client_structural += 0.8
    if pattern["median_duration_hours"] < 5:
        client_structural += 0.5
    if anchor_domain and len(people) <= 6:
        client_structural += 0.4
    client = apply("client", keyword=client_keyword, structural=client_structural)

    # Volunteer/community anchors (museum archive, garden committee,
    # choir) are projects, not jobs or clients: part-week, short dwell,
    # no org domain, community vocabulary in the titles that name them.
    project_words = title_words & {
        "volunteer", "volunteering", "club", "committee", "choir",
        "society", "association", "crew", "team", "archive", "garden",
        "community", "league", "ensemble", "troupe",
    }
    project_keyword = 0.8 * len(project_words)
    project_structural = 0.0
    if pattern["days_per_week"] < 3.5:
        project_structural += 0.8
    if pattern["median_duration_hours"] < 4:
        project_structural += 0.6
    if anchor_domain is None and place_key:
        project_structural += 0.5
    project = apply("project", keyword=project_keyword,
                    structural=project_structural)

    # Strong education/client evidence is evidence *against* employment:
    # this is what stops the engine inventing a job for a student/freelancer.
    # The education trigger reads raw hint presence (multiple
    # education-specific signals), not the capped total: shared-role
    # structure alone (any weekday worker) must not penalize employment.
    if edu_keyword >= 2.0:
        logits["employment"] -= 1.8
    if client >= 2.5 and org_anchor_count >= 2:
        logits["employment"] -= 1.2
    # Volunteering / retired / student evidence is evidence against an
    # invented job at that anchor (retiree must not gain employment).
    if project_keyword >= 1.6 or title_words & {"retired", "pension"}:
        logits["employment"] -= 1.5
    if project >= 2.5:
        logits["client"] -= 0.8
    if anchor_domain is None and pattern["days_per_week"] < 2:
        logits["recurring_context"] += 1.5
        logits["employment"] -= 1.0

    peak = max(logits.values())
    weights = {k: math.exp(v - peak) for k, v in logits.items()}
    total = sum(weights.values())
    distribution = {k: round(v / total, 4) for k, v in sorted(
        weights.items(), key=lambda item: -item[1])}
    return distribution, components


def detect_org_roles(
    units: list[UnitFeatures], places: list[Candidate]
) -> list[Candidate]:
    home_key = next(
        (c.pattern_extra.get("place_key") for c in places
         if c.pattern_extra.get("is_home")),
        None,
    )
    domain_units: dict[str, list[UnitFeatures]] = defaultdict(list)
    for unit in units:
        for domain in unit.org_domains:
            domain_units[domain].append(unit)
    def _reserved_domain(domain: str) -> bool:
        # example.org/com/net are placeholders, never an employer/school
        # (generic mailbox domains in sparse lives). The .example TLD
        # stays allowed: the synthetic test convention uses it for
        # fictional-but-real orgs.
        labels = domain.casefold().split(".")
        return labels[0] == "example" and labels[-1] in {"org", "com", "net"}

    domain_anchors = {
        domain: group for domain, group in domain_units.items()
        if _distinct_days(group) >= 3 and not _reserved_domain(domain)
    }
    # Place anchors only with a real schedule: a Tuesday bridge club
    # (1 day/week, 2 h, no org domain) must not become a job. But an
    # institution-named place (school/museum/library/hospital) with a
    # part-week schedule is a role anchor for school/volunteer lives:
    # GPS dwell there is typically a 2 h visit, not a 6 h work block,
    # and requiring >=3 h median dwell zeroed student/retiree roles
    # in c3. Institution anchors need corroboration instead: calendar
    # or people evidence, or titles naming the institution.
    place_anchors: dict[str, list[UnitFeatures]] = {}
    institution_places: set[str] = set()
    for place in places:
        if place.pattern_extra.get("is_home"):
            continue
        place_key = str(place.pattern_extra.get("place_key") or "")
        # A place literally named home/house is a household, never an
        # employer, however regular the evenings there are.
        if place_key.startswith("place:") and place_key[6:] in {
            "home", "house", "apartment", "flat", "condo",
        }:
            continue
        pattern = pattern_for(place.units)
        # Place-only org evidence needs a social/scheduled signal:
        # calendar entries or people on >=3 days. App dwell alone at
        # a gym/home cluster is a place/routine, not a job or school
        # (c2: education "Community Gym").
        calendar_days = _distinct_days(
            [u for u in place.units if u.is_calendar])
        people_days = _distinct_days([u for u in place.units if u.people])
        # A source-labelled home ("Home on ...") is never a role anchor,
        # even when overnight detection missed it.
        name_words = [w for w, _ in _phrase_words(
            str(place_key).removeprefix("place:"))]
        if name_words and name_words[0] in {"home", "house", "apartment"}:
            continue
        if (
            pattern["distinct_days"] >= 6
            and pattern["days_per_week"] >= 2.5
            and pattern["median_duration_hours"] >= 3
            and (calendar_days >= 3 or people_days >= 3)
        ):
            place_anchors[place_key] = place.units
            continue
        place_name = str(place_key).removeprefix("place:")
        if not _institution_in(place_name):
            continue
        if pattern["distinct_days"] < 4 or pattern["days_per_week"] < 1.2:
            continue
        name_words = {w for w, _ in _phrase_words(place_name)
                      if len(w) >= 4 and w not in INSTITUTION_WORDS}
        corroboration_days = {
            u.day for u in units
            if u.is_calendar or u.people
            or (name_words and any(
                name_words & {w for w, _ in _phrase_words(t)}
                for t in u.titles))
        }
        dwell_days = {u.day for u in place.units}
        if len(corroboration_days & dwell_days) >= 2 or len(
            corroboration_days
        ) >= 3:
            place_anchors[place_key] = place.units
            institution_places.add(place_key)

    anchors: list[tuple[str | None, str | None, list[UnitFeatures]]] = []
    claimed_places: set[str] = set()
    for domain, group in sorted(domain_anchors.items()):
        pattern = pattern_for(group)
        place_key = pattern["place_key"]
        if place_key and place_key == home_key:
            place_key = None  # home dwell must not glue every client together
        support = list(group)
        if place_key:
            claimed_places.add(place_key)
            support_ids = {u.target_id for u in support}
            # App-use dwell at the anchored place belongs to the structure
            # even when that unit carries no org domain of its own.
            support += [
                u for u in units
                if u.place_key == place_key and u.target_id not in support_ids
            ]
        else:
            domain_people = {p for u in group for p in u.people if domain in p}
            support_ids = {u.target_id for u in support}
            support += [
                u for u in units
                if u.target_id not in support_ids and u.people & domain_people
            ]
        anchors.append((domain, place_key, support))
    for place_key, group in sorted(place_anchors.items()):
        if place_key in claimed_places:
            continue
        support = list(group)
        # Title-linked units belong to the anchor too: the email subject
        # or calendar title naming the institution is evidence about
        # that role even when the unit carries no GPS place.
        place_name = str(place_key).removeprefix("place:")
        name_words = {w for w, _ in _phrase_words(place_name)
                      if len(w) >= 4 and w not in INSTITUTION_WORDS}
        if name_words and _institution_in(place_name):
            support_ids = {u.target_id for u in support}
            support += [
                u for u in units
                if u.target_id not in support_ids and any(
                    name_words & {w for w, _ in _phrase_words(t)}
                    and _institution_in(t)
                    for t in u.titles)
            ]
        anchors.append((None, place_key, support))

    candidates = []
    for domain, place_key, support in anchors:
        if _distinct_days(support) < 3:
            continue
        distribution, keyword_components = _kind_distribution(
            support,
            anchor_domain=domain,
            place_key=place_key,
            is_home_place=bool(place_key and place_key == home_key),
            org_anchor_count=len(domain_anchors),
        )
        kind = next(iter(distribution))
        if place_key and place_key.startswith("place:"):
            label = _place_label(place_key)
        elif domain:
            label = _org_label(domain)
        else:
            label = _place_label(place_key or "place:unknown")
        runner_up = list(distribution)[1] if len(distribution) > 1 else None
        candidates.append(Candidate(
            detector="org_role",
            kind=kind,
            label=label,
            label_confidence=distribution[kind],
            units=support,
            seed_features=_seed(
                support, "detector:org_role",
                f"anchor:{domain or place_key}",
            ),
            group_strengths=_group_strengths(support, anchor_domain=domain),
            pattern_extra={
                "anchor_domain": domain,
                "place_key": place_key,
                "institution_anchor": bool(
                    place_key in institution_places
                    or (place_key and str(place_key).startswith("place:")
                        and _institution_in(
                            str(place_key).removeprefix("place:")))
                ),
                "kind_distribution": distribution,
                "keyword_logits_capped": keyword_components,
                "runner_up_kind": runner_up,
            },
        ))
    return candidates


def detect_all(units: list[UnitFeatures]) -> list[Candidate]:
    places = detect_places(units)
    org_roles = detect_org_roles(units, places)
    projects = detect_projects(units)
    # One institution, one proposal: a phrase project echoing an
    # org-role label ("Harbourview Museum" as both) is a duplicate
    # claim, not corroboration.
    def _label_norm(label: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", label.casefold()).strip()

    org_labels = {_label_norm(c.label) for c in org_roles}
    projects = [
        c for c in projects if _label_norm(c.label) not in org_labels]
    routines = detect_routines(units)
    people = detect_people(units)
    candidates = places + org_roles + projects + routines + people
    # Label quality + evidence relevance, then dedupe/merge.
    # DK: below-floor labels are NOT deleted -- they persist
    # tentative with named reasons (no silent, unrecoverable loss);
    # run_inference quality-gates asking, ranking decides order.
    gated: list[Candidate] = []
    for candidate in candidates:
        quality, reasons = label_quality(candidate)
        candidate.pattern_extra = {
            **candidate.pattern_extra,
            "label_quality": quality,
            "label_quality_reasons": reasons,
            "label_below_floor": quality < LABEL_QUALITY_FLOOR,
            "identity_key": candidate.identity_key,
        }
        if candidate.detector == "project":
            # Project label confidence is the distinctiveness score,
            # not a flat 0.6/0.8 that cleared the gate for junk.
            candidate.label_confidence = quality
        _apply_relevance(candidate)
        gated.append(candidate)
    return dedupe_candidates(gated)


# --------------------------------------------------------------------------
# Membership scoring
# --------------------------------------------------------------------------

COMPETING_KINDS = {"employment", "education", "client", "routine",
                   "recurring_context", "course"}


def score_membership(
    unit: UnitFeatures,
    pattern: dict,
    kind: str,
    *,
    excluded_features: set[str] | None = None,
) -> tuple[float, dict]:
    """Soft membership p(unit in structure) with per-signal components.

    Signals renormalize over those present, so a WFH freelancer (no place
    signal) and an office worker (no people signal) both score honestly.
    """
    excluded = {f.casefold() for f in (excluded_features or set())}
    if kind in {"place", "household"}:
        match = bool(pattern.get("place_key")) and unit.place_key == pattern["place_key"]
        return (0.95 if match else 0.0), {"place": 1.0 if match else 0.0}
    if kind == "person":
        match = pattern.get("person") in unit.people
        return (0.9 if match else 0.0), {"people": 1.0 if match else 0.0}
    if kind == "person_circle":
        people = set(pattern.get("people") or [])
        match = len(people & unit.people) / max(1, len(people))
        return round(0.9 * match, 4), {"people": round(match, 4)}

    signals: dict[str, tuple[float, float]] = {}  # name -> (weight, match)
    place_key = pattern.get("place_key")
    if place_key and unit.place_key:
        signals["place"] = (0.40, 1.0 if unit.place_key == place_key else 0.0)
    org_domains = set(pattern.get("org_domains") or [])
    if pattern.get("anchor_domain"):
        org_domains.add(pattern["anchor_domain"])
    if org_domains and unit.org_domains:
        signals["anchor"] = (
            0.40, 1.0 if org_domains & unit.org_domains else 0.0)
    # Time pattern: overlap with the hours/days the structure usually occupies.
    dow = pattern.get("dow_histogram") or {}
    hours = pattern.get("hour_histogram") or {}
    session_count = max(1, int(pattern.get("session_count") or 1))
    dow_floor = max(2, 0.2 * session_count)
    hour_floor = max(2, 0.2 * session_count)
    active_dows = {int(k) for k, v in dow.items() if v >= dow_floor} or {
        int(k) for k, v in dow.items() if v}
    active_hours = {int(k) for k, v in hours.items() if v >= hour_floor} or {
        int(k) for k, v in hours.items() if v}
    if active_dows and active_hours:
        unit_hours = {
            h % 24 for h in range(unit.start.hour, unit.start.hour + 16)
            if unit.start + timedelta(hours=h - unit.start.hour) < unit.end
        } or {unit.start.hour}
        hour_match = len(unit_hours & active_hours) / max(1, len(unit_hours))
        dow_match = 1.0 if unit.start.weekday() in active_dows else 0.0
        signals["time"] = (0.25, round(0.5 * dow_match + 0.5 * hour_match, 4))
    pattern_feats = {
        *(t.casefold() for t in pattern.get("top_tokens") or []),
        *(a.casefold() for a in pattern.get("top_apps") or []),
        *(d.casefold() for d in pattern.get("top_domains") or []),
    } - excluded
    if pattern.get("anchor_token"):
        pattern_feats.add(pattern["anchor_token"].casefold())
    if pattern.get("anchor_phrase"):
        pattern_feats.update(str(pattern["anchor_phrase"]).casefold().split())
    unit_feats = (
        set(unit.tokens) | {a.casefold() for a in unit.apps} | set(unit.domains)
    ) - excluded
    if pattern_feats and unit_feats:
        signals["lexical"] = (
            0.25, len(pattern_feats & unit_feats) / max(1, min(len(pattern_feats), 8)))
    top_people = set(pattern.get("top_people") or [])
    if top_people and unit.people:
        signals["people"] = (
            0.10, len(top_people & unit.people) / max(1, min(len(top_people), 4)))
    if not signals:
        return 0.0, {}
    total_weight = sum(w for w, _ in signals.values())
    p = sum(w * m for w, m in signals.values()) / total_weight
    if kind == "project" and pattern.get("anchor_token") in unit.tokens:
        p = max(p, 0.78)
    if kind == "project" and pattern.get("anchor_phrase") and any(
        str(pattern["anchor_phrase"]).casefold()
        in " ".join(w for w, _ in _phrase_words(t))
        for t in unit.titles
    ):
        p = max(p, 0.78)
    components = {name: round(match, 4) for name, (_w, match) in signals.items()}
    return round(max(0.0, min(1.0, p)), 4), components


def band_for(p: float) -> str:
    if p >= 0.80:
        return "certain"
    if p >= 0.35:
        return "ambiguous"
    return "excluded"


# --------------------------------------------------------------------------
# Constraints: corrections stick
# --------------------------------------------------------------------------


def _feature_weight(feature: str) -> float:
    return 3.0 if feature.startswith(("anchor:", "place:", "person:", "project-token:", "domain:")) else 1.0


def seed_similarity(a: set[str], b: set[str]) -> float:
    """Weighted Jaccard over seed features; anchors/places dominate."""
    if not a or not b:
        return 0.0
    union = sum(_feature_weight(f) for f in a | b)
    inter = sum(_feature_weight(f) for f in a & b)
    return inter / union if union else 0.0


async def _active_constraints(
    session: AsyncSession, owner_user_id: uuid.UUID
) -> list[UserConstraint]:
    return list((
        await session.execute(
            select(UserConstraint).where(
                UserConstraint.owner_user_id == owner_user_id,
                col(UserConstraint.active).is_(True),
            )
        )
    ).scalars().all())


def _candidate_sensitive_category(
    candidate: Candidate,
    work_place_keys: frozenset[str] | set[str] = frozenset(),
) -> str | None:
    """§4 screen over the candidate's own identity, not ambient texture.

    The old screen scanned every title/token in the merged units, so
    AF's place-name tokens made "hospital" taint everyone who
    messaged in a hospital channel: person candidates were suppressed
    as health inferences before persistence (c4 nurse people = 0),
    and the daycare place was health-tier via co-occurring units.
    What is screened is what the structure would assert: its label
    and its anchor (place name, project phrase, person forms). A
    place/routine at a place-of-care is health-tier only when that
    place is not already a work anchor — a nurse's hospital routine
    is a worker pattern, a patient's clinic routine is not. Ambient
    titles still count for pattern structures, but only for
    unconditional terms ("therapy session" at a geo cell), never
    for conditional place-of-care words in co-occurring texture,
    and never against a person.
    """
    extra = candidate.pattern_extra or {}
    place_key = str(extra.get("place_key") or "")
    anchor_texts: list[str] = []
    if place_key.startswith("place:"):
        anchor_texts.append(place_key[6:])
    if candidate.detector == "project":
        anchor_texts.append(str(
            extra.get("anchor_phrase") or extra.get("anchor_token") or ""))
    if candidate.detector == "person":
        anchor_texts += [
            str(form) for form in extra.get("person_forms") or []]
    category = sensitive_category_for(
        candidate.kind, candidate.label, anchor_texts)
    if (
        category == "health"
        and candidate.detector in {"place", "routine"}
        and place_key in work_place_keys
        and sensitive_category_for(candidate.kind, candidate.label) is None
    ):
        category = None
    if category:
        return category
    if candidate.detector in {"place", "routine", "project", "org_role"}:
        texts = [
            title for unit in candidate.units for title in unit.titles[:2]]
        # Work-kind screen: unconditional terms only, conditional
        # hospital/clinic words in ambient titles do not taint. A
        # pattern structure whose evidence titles name therapy is a
        # health pattern whatever its label says; a person is not.
        return sensitive_category_for("employment", None, texts[:80])
    return None


def _structure_sensitive_category(
    structure: InferredStructure,
    work_place_keys: frozenset[str] | set[str] = frozenset(),
) -> str | None:
    """Sweep-time twin of _candidate_sensitive_category for stored rows.

    Recomputed from label + anchor, never from ambient top_tokens:
    a stored person whose units mentioned a hospital must not be
    withdrawn on the next nightly run.
    """
    pattern = structure.pattern or {}
    place_key = str(pattern.get("place_key") or "")
    anchor_texts = [place_key[6:]] if place_key.startswith("place:") else []
    if structure.detector == "project":
        anchor_texts.append(str(
            pattern.get("anchor_phrase")
            or pattern.get("anchor_token") or ""))
    category = sensitive_category_for(
        structure.kind, structure.label, anchor_texts)
    if (
        category == "health"
        and structure.detector in {"place", "routine"}
        and place_key in work_place_keys
        and sensitive_category_for(structure.kind, structure.label) is None
    ):
        category = None
    if category:
        return category
    if structure.detector in {"place", "routine", "project", "org_role"}:
        return sensitive_category_for(
            "employment", None,
            [str(t) for t in pattern.get("top_tokens") or []])
    return None


def _work_place_keys(candidates: list[Candidate]) -> set[str]:
    """Places an org-role candidate claims as work/school/client."""
    return {
        str(c.pattern_extra.get("place_key"))
        for c in candidates
        if c.detector == "org_role"
        and c.kind in {"employment", "education", "client", "course"}
        and c.pattern_extra.get("place_key")
    }


def _suppression_for(
    candidate: Candidate, constraints: list[UserConstraint],
    work_place_keys: frozenset[str] | set[str] = frozenset(),
) -> UserConstraint | None:
    """Reject is permanent (§9): overlap matching, no evidence override.

    A candidate whose seed set overlaps a suppressed cluster (weighted
    Jaccard >= 0.5), or shares its anchor/place/person + detector, is
    suppressed. Perturbing hours, splitting place cells, or renaming
    tokens does not evade it. "Don't infer this kind" suppresses the
    whole kind/category. Materially stronger evidence never re-proposes;
    resurrection is user-initiated only (revoke the constraint).
    """
    candidate_category = _candidate_sensitive_category(
        candidate, work_place_keys)
    anchors = {
        f for f in candidate.seed_features
        if f.startswith(("anchor:", "place:", "person:", "project-token:", "domain:"))
    }
    for constraint in constraints:
        if constraint.constraint_type not in {
            "not_a_structure", "never_propose_pattern", "merge", "split",
        }:
            continue
        payload = constraint.payload or {}
        # FG cross-detector rejection tombstone (aged c32): a subject
        # the user rejected under one detector identity ("Basket
        # weaving society", model card) must not re-propose under
        # another ("Basket Weaving", project detector) at any
        # confidence. Re-evidence threshold is labelled in the
        # payload: none -- resurrection is user revocation only (§9).
        if constraint.constraint_type == "not_a_structure" and \
                payload.get("label") and subject_match(
                    candidate.label, payload["label"]):
            return constraint
        if payload.get("dont_infer_kind"):
            if payload.get("kind") and payload["kind"] == candidate.kind:
                return constraint
            if (
                payload.get("sensitive_category")
                and payload["sensitive_category"] == candidate_category
            ):
                return constraint
            continue
        seed = set(payload.get("seed_features") or [])
        if not seed:
            continue
        if seed_similarity(candidate.seed_features, seed) >= 0.5:
            return constraint
        shared_anchor = anchors & seed
        shared_detector = {
            f for f in candidate.seed_features if f.startswith("detector:")
        } & seed
        if shared_anchor and shared_detector:
            return constraint
        # Resurrection in new clothes (RT-14): same kind + same detector
        # + a shared distinctive label token ("Helios Office" rejected,
        # "Helios Office Annex" reclustered at a split place cell) is
        # the same structure, however the seed features perturbed.
        # Generic label words never count; user can revoke the rule.
        if payload.get("kind") == candidate.kind and shared_detector:
            def _label_tokens(text, generic=frozenset({
                    "office", "school", "hospital", "place", "the",
                    "work", "home", "centre", "center", "annex"})):
                return {t for t in re.split(r"[^a-z0-9]+", str(text).casefold())
                        if len(t) >= 4 and t not in generic}
            if _label_tokens(payload.get("label")) & _label_tokens(candidate.label):
                return constraint
        # Sensitive rejects suppress the pattern class (place + cadence)
        # permanently: same place anchor, any detector, same category.
        if (
            payload.get("sensitive_category")
            and payload["sensitive_category"] == candidate_category
            and any(f.startswith("place:") for f in shared_anchor)
        ):
            return constraint
    return None


async def _write_constraint(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    constraint_type: str,
    structure: InferredStructure | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | None = None,
    payload: dict | None = None,
    fingerprint: str = "",
    review_item_id: uuid.UUID | None = None,
) -> UserConstraint:
    constraint = UserConstraint(
        owner_user_id=owner_user_id,
        constraint_type=constraint_type,
        structure_id=structure.id if structure else None,
        target_type=target_type,
        target_id=target_id,
        payload=payload or {},
        fingerprint=fingerprint,
        source_review_item_id=review_item_id,
        active=True,
    )
    session.add(constraint)
    await session.flush()
    return constraint


async def _mark_dirty(
    session: AsyncSession, owner_user_id: uuid.UUID, reason: str,
    structure: InferredStructure,
) -> None:
    from app.services.dirty_scopes import mark_dirty_scope

    await mark_dirty_scope(
        session,
        owner_user_id=owner_user_id,
        reason=reason,
        source_refs=[{"type": "inferred_structure", "id": str(structure.id)}],
        materiality=1.0,
    )
    # Impl J dirty-scope trigger: a correction/ratification also queues a
    # coalesced re-inference (consumed by inference_wiring), so pins and
    # constraints propagate without waiting for the nightly pass. The
    # inference run itself never marks this scope, so there is no loop.
    await mark_dirty_scope(
        session,
        owner_user_id=owner_user_id,
        reason="inference:structure",
        materiality=1.0,
        quiet_period=timedelta(minutes=5),
    )


# --------------------------------------------------------------------------
# Claims integration: one truth layer, brief reads claims not a side profile
# --------------------------------------------------------------------------


async def _ensure_self_entity(
    session: AsyncSession, owner_user_id: uuid.UUID
) -> Entity:
    entity = (
        await session.execute(
            select(Entity).where(
                Entity.owner_user_id == owner_user_id,
                Entity.entity_type == "person",
                Entity.canonical_key == "self",
                col(Entity.is_superseded).is_(False),
            )
        )
    ).scalars().first()
    if entity is None:
        entity = Entity(
            owner_user_id=owner_user_id, entity_type="person", name="self",
            canonical_key="self", data={"source": "inference"},
        )
        session.add(entity)
        await session.flush()
    return entity


async def _upsert_structure_claim(
    session: AsyncSession, structure: InferredStructure,
    support_event_ids: list[uuid.UUID],
) -> MemoryClaim:
    derivation_key = f"inference:structure:{structure.derivation_key}"
    claim = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.owner_user_id == structure.owner_user_id,
                MemoryClaim.derivation_key == derivation_key,
            )
        )
    ).scalars().first()
    self_entity = await _ensure_self_entity(session, structure.owner_user_id)
    if claim is None:
        claim = MemoryClaim(
            owner_user_id=structure.owner_user_id,
            kind="relation",
            subject_entity_id=self_entity.id,
            predicate=KIND_PREDICATES.get(structure.kind, "participates_in"),
            object_entity_id=structure.entity_id,
            value={"label": structure.label, "kind": structure.kind,
                   "structure_id": str(structure.id)},
            polarity="positive",
            modality="inferred",
            valid_from=structure.valid_from,
            valid_until=structure.valid_until,
            interpretation_confidence=structure.label_confidence,
            evidence_authority=structure.existence_confidence,
            authority_class="model_inference",
            conclusion_confidence=structure.existence_confidence,
            reconciliation_status="review",
            extractor="inference",
            extraction_version=DETECTOR_VERSION,
            ontology_version="2",
            derivation_key=derivation_key,
            data={
                "structure_id": str(structure.id),
                "kind": structure.kind,
                "sensitive_category": (
                    (structure.pattern or {}).get("sensitive_category")
                ),
            },
        )
        session.add(claim)
        await session.flush()
    else:
        claim.invalidated_at = None
        claim.predicate = KIND_PREDICATES.get(structure.kind, "participates_in")
        claim.object_entity_id = structure.entity_id or claim.object_entity_id
        claim.value = {"label": structure.label, "kind": structure.kind,
                       "structure_id": str(structure.id)}
        claim.valid_from = structure.valid_from
        claim.valid_until = structure.valid_until
        claim.conclusion_confidence = structure.existence_confidence
        session.add(claim)
        await session.flush()
    existing = {
        row.event_id
        for row in (
            await session.execute(
                select(ClaimEvidence).where(ClaimEvidence.claim_id == claim.id)
            )
        ).scalars().all()
    }
    for event_id in support_event_ids[:20]:
        if event_id not in existing:
            session.add(ClaimEvidence(
                claim_id=claim.id, event_id=event_id, role="direct"))
    await session.flush()
    structure.claim_id = claim.id
    return claim


async def _invalidate_unratified_claim(
    session: AsyncSession, structure: InferredStructure,
) -> None:
    """Unratified structure must not live in the claim layer (§2).

    Pre-amendment runs projected proposed structures into MemoryClaim
    (status "review"); those claims are invalidated so brief, grant,
    recall and export readers cannot surface the label. Ratification
    re-creates the claim as accepted via _upsert_structure_claim.
    """
    if structure.state == "ratified" or not structure.claim_id:
        return
    claim = await session.get(MemoryClaim, structure.claim_id)
    if claim is not None and claim.invalidated_at is None:
        claim.invalidated_at = _now()
        if claim.reconciliation_status != "accepted":
            claim.reconciliation_status = "rejected"
        session.add(claim)
        await session.flush()


# --------------------------------------------------------------------------
# Claims signal group (impl J): extracted works_at/attends/... claims feed
# existence + label confidence. Claims never create a structure on their
# own and the engine's own inferred structure claim is excluded — a
# detector citing itself would manufacture corroboration.
# --------------------------------------------------------------------------

PREDICATE_KINDS: dict[str, set[str]] = {
    "works_at": {"employment"},
    "attends": {"education"},
    "enrolled_in": {"education", "course"},
    "client_of": {"client"},
    "participates_in": {"project", "recurring_context", "routine"},
    "member_of": {"person_circle", "recurring_context", "project"},
    "has_routine": {"routine"},
    "lives_at": {"household", "place"},
    "located_at": {"place", "household"},
    "teaches": {"employment", "education"},
    "cares_for": {"household", "recurring_context"},
    "relates_to": {"person", "person_circle"},
}
_CLAIM_AUTHORITY_WEIGHT = {
    "direct_user": 1.0, "authoritative_record": 1.0,
    "reported_third_party": 0.7, "model_inference": 0.45,
}
_CLAIM_STATUS_WEIGHT = {
    "accepted": 1.0, "corroborating": 0.9, "pending": 0.6, "review": 0.6,
}


def _norm_tokens(text: object) -> set[str]:
    # Unicode tokens (N1), min length 3 as the old ASCII regex required.
    return {
        token for token in _unicode_tokens(str(text or ""))
        if len(token) >= 3 and token not in GENERIC_TOKENS
    }


@dataclass
class _ClaimSignal:
    claim: MemoryClaim
    text_tokens: set[str]
    object_tokens: set[str]
    weight: float


async def _load_claim_signals(
    session: AsyncSession, owner_user_id: uuid.UUID
) -> list[_ClaimSignal]:
    claims = list((
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.owner_user_id == owner_user_id,
                col(MemoryClaim.predicate).in_(tuple(PREDICATE_KINDS)),
                col(MemoryClaim.reconciliation_status).in_(
                    tuple(_CLAIM_STATUS_WEIGHT)),
                col(MemoryClaim.invalidated_at).is_(None),
                col(MemoryClaim.extractor).notin_(
                    ("inference", "inference_correction")),
            )
        )
    ).scalars().all())
    entity_ids = {
        claim.object_entity_id for claim in claims if claim.object_entity_id
    } | {claim.subject_entity_id for claim in claims if claim.subject_entity_id}
    names: dict[uuid.UUID, str] = {}
    if entity_ids:
        names = {
            entity.id: entity.name
            for entity in (
                await session.execute(
                    select(Entity).where(col(Entity.id).in_(entity_ids))
                )
            ).scalars().all()
        }
    signals = []
    for claim in claims:
        value = claim.value or {}
        data = claim.data or {}
        if data.get("structure_id"):
            continue  # a structure claim under another extractor name
        object_text = " ".join(str(part) for part in (
            names.get(claim.object_entity_id or uuid.UUID(int=0), ""),
            value.get("label"), value.get("name"), value.get("organization"),
            value.get("employer"), value.get("school"), value.get("text"),
        ) if part)
        text = " ".join(str(part) for part in (
            object_text, names.get(claim.subject_entity_id or uuid.UUID(int=0), ""),
            data.get("statement"), data.get("quote"),
        ) if part)
        weight = (
            _CLAIM_AUTHORITY_WEIGHT.get(claim.authority_class or "", 0.6)
            * _CLAIM_STATUS_WEIGHT.get(claim.reconciliation_status, 0.6)
            * (claim.conclusion_confidence
               if claim.conclusion_confidence is not None else 0.7)
        )
        signals.append(_ClaimSignal(
            claim=claim, text_tokens=_norm_tokens(text),
            object_tokens=_norm_tokens(object_text), weight=round(weight, 4),
        ))
    return signals


def _candidate_anchor_tokens(candidate: Candidate) -> set[str]:
    pattern = candidate.pattern_extra or {}
    anchors = [candidate.label]
    if pattern.get("anchor_domain"):
        anchors.append(_org_label(str(pattern["anchor_domain"])))
    if pattern.get("anchor_token"):
        anchors.append(str(pattern["anchor_token"]))
    if pattern.get("anchor_phrase"):
        anchors.append(str(pattern["anchor_phrase"]))
    if pattern.get("person"):
        anchors.append(str(pattern["person"]).split("@")[0])
    place_key = pattern.get("place_key")
    if place_key and str(place_key).startswith("place:"):
        anchors.append(str(place_key)[6:])
    tokens: set[str] = set()
    for anchor in anchors:
        tokens |= _norm_tokens(anchor)
    return tokens


def apply_claim_signals(
    candidate: Candidate, signals: list[_ClaimSignal]
) -> bool:
    """Feed matching claims into ``candidate``; True if any positive matched.

    Match = predicate kind compatible with the candidate (or its org-role
    kind distribution) AND the claim object names the anchor (object
    tokens inside the anchor, e.g. claim "Acme" vs label "Acme Office")
    or every anchor token appears in the claim text. Per-day cap: only
    the strongest claim per learned day counts, so one chatty document
    cannot manufacture weight.
    """
    anchor_tokens = _candidate_anchor_tokens(candidate)
    if not anchor_tokens or not signals:
        return False
    distribution = (candidate.pattern_extra or {}).get("kind_distribution") or {}
    compatible_kinds = {candidate.kind} | set(distribution)
    positive: list[_ClaimSignal] = []
    negative: list[_ClaimSignal] = []
    for signal in signals:
        kinds = PREDICATE_KINDS.get(signal.claim.predicate, set())
        if not kinds & compatible_kinds:
            continue
        distinctive = signal.object_tokens - {
            "office", "school", "hospital", "home", "work", "university",
            "college", "center", "centre", "building"}
        object_match = bool(distinctive) and (
            signal.object_tokens <= anchor_tokens)
        if not object_match and not anchor_tokens <= signal.text_tokens:
            continue
        (positive if signal.claim.polarity == "positive" else negative).append(signal)

    def _per_day_total(rows: list[_ClaimSignal]) -> float:
        best_by_day: dict[str, float] = {}
        for row in rows:
            day = row.claim.learned_at.date().isoformat()
            best_by_day[day] = max(best_by_day.get(day, 0.0), row.weight)
        return sum(best_by_day.values())

    evidence: list[dict] = []
    if positive:
        total = _per_day_total(positive)
        strength = 1.0 - math.exp(-total / 1.2)
        candidate.group_strengths["claims"] = round(
            max(candidate.group_strengths.get("claims", 0.0), strength), 4)
        # Label: a grounded works_at/attends claim is the strongest label
        # evidence there is. For org-role anchors it also reweights the
        # kind distribution and may flip the proposed kind.
        kind_weight: Counter = Counter()
        for signal in positive:
            for kind in PREDICATE_KINDS[signal.claim.predicate] & compatible_kinds:
                kind_weight[kind] += signal.weight
        if distribution and kind_weight:
            reweighted = {
                kind: prob * (1.0 + 2.0 * strength * kind_weight.get(kind, 0.0)
                              / max(kind_weight.values()))
                for kind, prob in distribution.items()
            }
            norm = sum(reweighted.values()) or 1.0
            distribution = {
                kind: round(prob / norm, 4)
                for kind, prob in sorted(
                    reweighted.items(), key=lambda item: -item[1])
            }
            candidate.pattern_extra["kind_distribution"] = distribution
            candidate.pattern_extra["runner_up_kind"] = (
                list(distribution)[1] if len(distribution) > 1 else None)
            candidate.kind = next(iter(distribution))
            candidate.label_confidence = distribution[candidate.kind]
        elif kind_weight.get(candidate.kind):
            candidate.label_confidence = max(
                candidate.label_confidence, min(0.95, 0.5 + 0.5 * strength))
        for signal in positive:
            evidence.append({
                "claim_id": signal.claim.id, "role": "support",
                "weight": round(
                    GROUP_CAPS["claims"] * strength
                    * signal.weight / max(total, 1e-9), 4),
                "occurred_at": signal.claim.valid_from or signal.claim.learned_at,
                "detail": {
                    "predicate": signal.claim.predicate,
                    "authority_class": signal.claim.authority_class,
                    "reconciliation_status": signal.claim.reconciliation_status,
                    "statement": str(
                        (signal.claim.data or {}).get("statement") or "")[:200],
                },
            })
        candidate.pattern_extra["claims"] = {
            "count": len(positive),
            "predicates": sorted({s.claim.predicate for s in positive}),
            "claim_ids": [str(s.claim.id) for s in positive],
        }
    if negative:
        penalty = min(1.5, _per_day_total(negative))
        candidate.contradiction = round(candidate.contradiction + penalty, 4)
        for signal in negative:
            evidence.append({
                "claim_id": signal.claim.id, "role": "contradict",
                "weight": -round(signal.weight, 4),
                "occurred_at": signal.claim.valid_from or signal.claim.learned_at,
                "detail": {"predicate": signal.claim.predicate,
                           "polarity": "negative"},
            })
    candidate.claim_evidence = evidence
    return bool(positive)


# --------------------------------------------------------------------------
# Proposal surfacing: ask-ledger budget, complete cards, choice verdicts
# --------------------------------------------------------------------------

_KIND_TEXT = {
    "employment": "a job", "education": "school", "client": "a client",
    "project": "a project", "routine": "a routine", "place": "a place",
    "person": "a person", "person_circle": "a circle of people",
    "course": "a course", "household": "a household",
    "recurring_context": "a recurring context",
}
# Deterministic runner-ups when the detector emitted no kind distribution.
_GENERIC_RUNNER_UP = {
    "place": "just a recurring place, with no name or role attached",
    "household": "a place you stay often, not necessarily home",
    "person": "someone you interact with, with no closer label",
    "person_circle": "people who happen to co-occur, not a circle",
    "routine": "a coincidence of timing, not a routine",
    "project": "a recurring topic, not a project",
    "employment": "volunteering, contracting, or a client site",
    "education": "a program or course you attend, not enrolment",
    "client": "employment or volunteering at that org",
    "course": "a recurring meeting, not a course",
}


def _runner_up(structure: InferredStructure) -> tuple[str, str, float | None]:
    """(runner_up_kind_or_text, label, confidence) for the card (§6.1)."""
    if _is_multi_person(structure):
        # DZ: a multi-person grouping has no single-identity runner-up
        # to offer (an LLM "person" verdict on a circle is exactly
        # the c27 wrong-merge shape).
        return ("recurring_context",
                _GENERIC_RUNNER_UP["person_circle"], None)
    pattern = structure.pattern or {}
    distribution = pattern.get("kind_distribution") or {}
    runner_kind = pattern.get("runner_up_kind")
    if runner_kind and runner_kind != structure.kind:
        return (
            str(runner_kind),
            _KIND_TEXT.get(str(runner_kind), str(runner_kind).replace("_", " ")),
            distribution.get(runner_kind),
        )
    if len(distribution) > 1:
        kind = list(distribution)[1]
        return kind, _KIND_TEXT.get(kind, kind.replace("_", " ")), distribution[kind]
    generic = _GENERIC_RUNNER_UP.get(
        structure.kind, "a recurring thing with no specific kind"
    )
    return "recurring_context", generic, None


def _label_gate_ok(structure: InferredStructure) -> bool:
    distribution = (structure.pattern or {}).get("kind_distribution") or {}
    runner_conf = None
    if len(distribution) > 1:
        runner_conf = list(distribution.values())[1]
    return label_gate_passes(structure.label_confidence, runner_conf)


def _proposal_title(structure: InferredStructure) -> str:
    descriptive = _descriptive(structure.pattern or {})
    if structure.kind == "person_circle" or _is_multi_person(structure):
        # DO/DZ: co-membership is grouping, never an identity merge;
        # the card must say so before the user ratifies anything,
        # whatever label_source stripped the Circle: framing.
        return (f"{descriptive} — a circle of people: "
                f"{_circle_display_label(structure)}. "
                "They stay separate people; this only groups them.")
    if is_consequential_kind(structure.kind) and not _label_gate_ok(structure):
        # Existence confidence must not bleed into label phrasing (§2):
        # propose the cluster, kind left open, alternatives as choices.
        return f"{descriptive} — something recurring; count it as one thing?"
    kind_text = _KIND_TEXT.get(structure.kind, "a recurring part of your life")
    if structure.kind in {"place", "household"}:
        return f"{descriptive} — a recurring place: {structure.label}"
    return f"{descriptive} — looks like {kind_text}: {structure.label}"


def _contradicting(structure: InferredStructure) -> list[dict]:
    """Top contradicting observations, deterministic from the pattern."""
    pattern = structure.pattern or {}
    out: list[dict] = []
    dow = pattern.get("dow_histogram") or {}
    active = {int(k) for k, v in dow.items() if v}
    if pattern.get("weekday_fraction", 0) >= 0.7 and active:
        missing = [DOW_NAMES[d] for d in range(5) if d not in active]
        if missing:
            out.append({
                "summary": f"no sessions on {'/'.join(missing)}",
                "refs": [str(structure.id)],
            })
    provenance = pattern.get("provenance") or {}
    if provenance.get("one_sided"):
        out.append({
            "summary": (
                "based mostly on messages/invites from others; no "
                "user-side signal seen"
            ),
            "refs": [str(structure.id)],
        })
    elif int(provenance.get("inbound_only_days") or 0) > int(
        provenance.get("user_side_days") or 0
    ):
        out.append({
            "summary": "more inbound-only days than user-side days",
            "refs": [str(structure.id)],
        })
    if len(structure.source_kinds or []) <= 1:
        out.append({
            "summary": "only one source kind supports this",
            "refs": [str(structure.id)],
        })
    if structure.label_confidence < LABEL_GATE_MIN:
        out.append({
            "summary": "the label is a weak guess even if the cluster is real",
            "refs": [str(structure.id)],
        })
    distribution = pattern.get("kind_distribution") or {}
    if len(distribution) > 1 and list(distribution.values())[1] >= 0.25:
        runner = list(distribution)[1]
        out.append({
            "summary": f"evidence also fits {_KIND_TEXT.get(runner, runner)}",
            "refs": [str(structure.id)],
        })
    return out[:3]


def proposal_card(structure: InferredStructure) -> dict:
    """Complete §6.1 card payload; incomplete cards must not render."""
    pattern = structure.pattern or {}
    consequential = is_consequential_kind(structure.kind)
    runner_kind, runner_label, runner_conf = _runner_up(structure)
    contradicting = _contradicting(structure)
    provenance = pattern.get("provenance") or {
        "user_side_days": 0, "inbound_only_days": 0,
        "source_kinds": structure.source_kinds or [], "one_sided": False,
    }
    sources = ", ".join(structure.source_kinds or []) or "one source"
    supporting = [{
        "summary": (
            f"{structure.evidence_day_count} days · "
            f"{pattern.get('session_count', 0)} sessions · sources: {sources}"
        ),
        "refs": [str(structure.id)],
    }]
    if int(provenance.get("user_side_days") or 0):
        supporting.append({
            "summary": (
                f"user-side signal on {provenance['user_side_days']} days"
            ),
            "refs": [str(structure.id)],
        })
    kind_text = _KIND_TEXT.get(structure.kind, structure.kind.replace("_", " "))
    multi_person = _is_multi_person(structure)
    if multi_person:
        # DZ: the only ratifying choice is the grouping itself.
        # cluster_only / choose:<non-circle> converted the circle to
        # one concept/household identity carrying every member.
        choices = [
            {"id": "choose:person_circle",
             "label": f"a circle of people: "
                      f"{_circle_display_label(structure)}"},
            {"id": "rename", "label": "Rename"},
            {"id": "not_real", "label": "Not a thing"},
            {"id": "defer", "label": "Not now"},
            {"id": "dont_infer_kind",
             "label": "Don't infer this kind of thing"},
        ]
    elif consequential:
        # Choice among alternatives, never Yes/No (§6.3). The top label is
        # one choice among equals; reject/defer/don't-infer always visible.
        choices = [
            {"id": f"choose:{structure.kind}",
             "label": f"{kind_text}: {structure.label}"},
            {"id": f"choose:{runner_kind}",
             "label": f"It's {runner_label}"},
            {"id": "cluster_only", "label": "Just a recurring thing"},
            {"id": "rename", "label": "Rename"},
            {"id": "not_real", "label": "Not a thing"},
            {"id": "defer", "label": "Not now"},
            {"id": "dont_infer_kind",
             "label": "Don't infer this kind of thing"},
        ]
    else:
        choices = [
            {"id": "ratify", "label": "Right"},
            {"id": "wrong_kind", "label": f"It's {runner_label}"},
            {"id": "rename", "label": "Rename"},
            {"id": "not_real", "label": "Not a thing"},
            {"id": "defer", "label": "Not now"},
            {"id": "dont_infer_kind",
             "label": "Don't infer this kind of thing"},
        ]
    card = {
        "proposal_id": str(structure.id),
        "structure_id": str(structure.id),
        "kind": structure.kind,
        "label": structure.label,
        "consequential": consequential,
        "claim_sentence": _proposal_title(structure),
        "existence_band": confidence_band(structure.existence_confidence),
        "label_band": (
            "likely" if _label_gate_ok(structure) else "unsure"
        ),
        "band": confidence_band(structure.existence_confidence),
        "supporting": supporting,
        "contradicting": contradicting,
        "contradiction_status": "found" if contradicting else "none_found",
        "runner_up": {
            "kind": runner_kind,
            "label": runner_label,
            "label_band": (
                "possible" if (runner_conf or 0) >= 0.15 else "unsure"
            ),
            "distinguishing_evidence_missing": (
                "can't see payroll/HR or enrolment records"
                if structure.kind in {"employment", "education", "client"}
                else "no disambiguating source is connected"
            ),
        },
        "runner_up_kind": runner_kind,
        "provenance": provenance,
        "coverage": {
            "distinct_days": structure.evidence_day_count,
            "sources_seen": structure.source_kinds or [],
            "sources_missing": [],
        },
        "consequence_of_yes": (
            "briefs, reminders and grants may reference it, and hours "
            "are counted this way; you can correct or end it later"
            + ("; members stay separate people, nobody is merged"
               if multi_person else "")
        ),
        # DO/DZ wrong-merge wall: structure ratification is never an
        # identity merge decision.
        "identity_merge": False,
        "members": _circle_members(structure) if multi_person else [],
        "choices": choices,
        "kind_distribution": pattern.get("kind_distribution"),
        "sensitive_category": pattern.get("sensitive_category")
            or sensitive_category_for(structure.kind, structure.label),
    }
    card["evidence_summary"] = _evidence_summary(structure, card)
    return card


def _evidence_summary(
    structure: InferredStructure, card: dict | None = None,
) -> str:
    card = card or proposal_card(structure)
    band = card["existence_band"]
    support = "; ".join(s["summary"] for s in card["supporting"])
    if card["contradicting"]:
        against = "; ".join(c["summary"] for c in card["contradicting"])
        counter = f"Against: {against}"
    else:
        counter = "No contradicting evidence found"
    provenance = card["provenance"]
    provenance_line = (
        f"user-side {provenance.get('user_side_days', 0)} days, "
        f"inbound-only {provenance.get('inbound_only_days', 0)} days"
    )
    return (
        f"{band}: {support} · {counter} · "
        f"could also be {card['runner_up']['label']} · {provenance_line}"
    )


def _unlocks(structure: InferredStructure) -> int:
    unlocks = 3 if structure.kind in LIFE_AREA_KINDS else 2
    if is_consequential_kind(structure.kind):
        unlocks = max(unlocks, 2)
    return unlocks


def _value_score(structure: InferredStructure) -> float:
    """§1.4 ranking value: P_exist x P_label x unlocks (deterministic)."""
    return round(
        structure.existence_confidence * structure.label_confidence
        * _unlocks(structure),
        4,
    )


def _calibrated_value_score(
    structure: InferredStructure, fit: CalibrationFit | None,
) -> float:
    """Value ranking with snapshot-fitted calibration (lane AQ).

    Ranking only: which proposal is asked first. Thresholds, state
    transitions, and ratification never read calibrated numbers.
    Without enough verdicts the fit is identity and this equals
    ``_value_score``.
    """
    if fit is None:
        return _value_score(structure)
    return round(
        apply_calibration(
            structure.existence_confidence, fit,
            kind=structure.kind, target="existence")
        * apply_calibration(
            structure.label_confidence, fit,
            kind=structure.kind, target="label")
        * _unlocks(structure),
        4,
    )


async def _owner_calibration_fit(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> CalibrationFit:
    """Fit calibration from this owner's ask-ledger verdicts only."""
    from app.models.ask_ledger import AskLedgerEntry

    entries = list((
        await session.execute(
            select(AskLedgerEntry).where(
                AskLedgerEntry.owner_user_id == owner_user_id,
                AskLedgerEntry.ask_class == "structure",
                col(AskLedgerEntry.verdict).is_not(None),
            )
        )
    ).scalars().all())
    return fit_calibration(entries)


def calibration_snapshot(
    structure: InferredStructure, *, card: dict | None = None,
    backfilled: bool = False,
) -> dict:
    """Decision-time scores for the ask ledger (REAUDIT-c3 §6 Step 0).

    Everything a later calibration fit needs to join a verdict to the
    numbers that produced the ask: existence/label confidence separately
    (different claims, fit separately), kind, detector + version,
    components, ceilings applied, kind distribution + runner-up, value
    inputs, thresholds, and the band words actually shown. The live
    structure mutates every run; this dict is copied into the ledger row
    and never updated. Content-free: no label text.
    """
    pattern = structure.pattern or {}
    components = dict(structure.confidence_components or {})
    distribution = dict(pattern.get("kind_distribution") or {})
    runner_up_kind = pattern.get("runner_up_kind") or next(
        (k for k in distribution if k != structure.kind), None)
    return {
        "snapshot_version": 1,
        "backfilled": backfilled,
        "existence_confidence": structure.existence_confidence,
        "label_confidence": structure.label_confidence,
        "kind": structure.kind,
        "detector": structure.detector,
        "detector_version": structure.detector_version,
        "label_source": structure.label_source,
        "components": components,
        "ceilings": {
            k: v for k, v in components.items()
            if "ceiling" in k
        },
        "kind_distribution": distribution,
        "runner_up_kind": runner_up_kind,
        "runner_up_confidence": (
            distribution.get(runner_up_kind) if runner_up_kind else None),
        "keyword_logits_capped": pattern.get("keyword_logits_capped"),
        "value_inputs": {
            "unlocks": _unlocks(structure),
            "value_score": _value_score(structure),
        },
        "thresholds": {
            "propose": propose_threshold_for(structure.kind),
            "label_gate_min": LABEL_GATE_MIN,
        },
        "bands_shown": {
            "existence_band": (card or {}).get(
                "existence_band", confidence_band(structure.existence_confidence)),
            "label_band": (card or {}).get("label_band"),
        },
        "evidence_day_count": structure.evidence_day_count,
        "source_kinds": list(structure.source_kinds or []),
        "consequential": is_consequential_kind(structure.kind),
        "sensitive_category": pattern.get("sensitive_category"),
    }


# FU calibrated judge-gate kinds: c35 standing-pile anatomy (live
# candidate/proposed, one-to-one matched) -- project 7/50, routine
# 4/47, place 0/6, household 0/14, recurring_context 2/10 at EVERY
# existence-confidence band (confidence does not calibrate: >=.85
# matched .374 overall). No threshold rescues these kinds; a judge
# verdict does (pack .559->.754). Person 11/20 and org-role
# (education/employment) 5/5 ask deterministically as before.
JUDGE_GATED_KINDS = frozenset({
    "project", "routine", "place", "household", "person_circle",
    "recurring_context",
})
_MECHANICAL_PLACE_LABEL = re.compile(r"^Place [0-9A-F]{4}$")
# GH (aged c36 A7 p2): St Mary Hospital structured by d14,
# evidence maintained to Apr 2, existence 0.740->0.839 -- and
# withdrawn at every checkpoint. Trace: kind=project (FY
# residual, not employment), so the FU standing judge drops it
# as an org-echo project; no employment keeper exists to
# merge_into, the card retires before scripted triage can accept
# it, refresh evidence re-opens re-adjudication and the judge
# re-drops. Label preserved throughout rules out the sensitive
# screen (that relabels mechanical). A judge drop is a model
# verdict on cited evidence; it must not silently withdraw a
# structure whose structured evidence is strong, multi-day and
# fresh -- that disagreement is exactly an owner question.
# Guard: existence >=0.70, >=4 distinct evidence days, evidence
# <=21d old -> proposed + card (silence ratifies nothing; the
# owner decides). Weak/stale/thin drops withdraw as before.
# Sensitive screen is untouched and still wins (privacy never
# weakens): it runs before this state machine.
JUDGE_DROP_OVERRIDE_EXISTENCE = 0.70
JUDGE_DROP_OVERRIDE_EVIDENCE_DAYS = 4
JUDGE_DROP_OVERRIDE_FRESH_DAYS = 21
# GL (c37 trace): the GH override as shipped had no shape/source
# floor, and existence does not calibrate (FU: >=.85 matched
# .374) -- recurring texture is exactly what scores .76-.92 over
# 14 days. Of 78 live judge-dropped-but-overridden rows in c37A,
# 60 were junk (hash places, descriptive schedule routines,
# below-floor merchant/playlist projects, digit handles, single-
# source chat/activity projects); sticky keep was 21/24 matched
# and uncertain 26/31, so the override, not the judge, gave back
# the FU precision gain (.167-.286, denominator restored with
# junk carded and ratified). The override is code overruling the
# model, so its authority gets a deterministic floor; the model
# still decides keep/uncertain/drop and, for strong-evidence
# rows the floor denies, a second opinion (model_layer).
# Texture shapes name nothing the user could ratify (hash label
# whole or as the head segment, descriptive-only schedule,
# below-floor label, digit handle): never override, never
# keep/uncertain-card, and a judge drop of one is sticky until
# the shape clears (rename / holds clear), not a 2-day snooze
# that cumulative day growth resurrects. Facet-shaped rows
# override deterministically only on multi-source evidence, a
# consequential kind, or authored/structured single-source
# evidence (calendar/email/capture/note/message/document: the
# St Mary aged shape); single-source chat/activity/transaction
# project/routine evidence routes to second-opinion review
# instead of a deterministic card (Anime Lounge / Physics Lab
# vs Robot Arm Main are indistinguishable deterministically --
# that is a model call, made twice, not an existence threshold).
_AUTHORED_SOURCE_KINDS = frozenset({
    "calendar", "email", "message", "capture", "note", "voice",
    "document", "claims",
})


def texture_shape(kind: str | None, label: str | None,
                  holds=(), descriptive_only: bool = False) -> bool:
    """GL: label shape naming nothing the user could ratify."""
    text = (label or "").strip()
    if not text:
        return True
    head = text.split("·")[0].strip()
    if _MECHANICAL_PLACE_LABEL.match(text) \
            or _MECHANICAL_PLACE_LABEL.match(head):
        return True
    hold_set = set(holds or ())
    if descriptive_only or "descriptive_only" in hold_set:
        return True
    if "label_below_floor" in hold_set:
        return True
    if (kind or "").casefold() == "person" and " " not in text \
            and any(ch.isdigit() for ch in text):
        return True  # digit handle (Lurker42), not a named person
    return False


def canonical_fold_sticky(structure: InferredStructure) -> bool:
    """PR2: a deterministic twin folded into a canonical model
    proposal stays merged across inference runs.

    Without this, the next deterministic run revives the twin
    (merged-with-no-keeper / existence-over-threshold) and the
    duplicate surface stands beside the canonical card again
    until the next nightly fold. The canonical card is the one
    decidable surface: accept ratifies the facet, reject bars
    it (the twin must not return either), dismissal is silence
    and the model re-derives on merits. A user-labelled row is
    never held by a system fold.
    """
    return bool((structure.pattern or {}).get("canonical_fold")) \
        and structure.label_source != "user" \
        and structure.state not in {"ratified", "rejected", "ended"}


def judge_drop_override_eligible(
        kind: str | None, label: str | None, holds=(),
        source_kinds=(), descriptive_only: bool = False) -> bool:
    """GL floor on deterministic override authority (see above)."""
    if texture_shape(kind, label, holds, descriptive_only):
        return False
    sources = {str(s).casefold() for s in (source_kinds or ()) if s}
    if len(sources) >= 2 and "single_source" not in set(holds or ()):
        return True
    if is_consequential_kind(kind):
        return True
    return bool(sources) and sources <= _AUTHORED_SOURCE_KINDS


def judge_drop_overridden_by_evidence(
        existence: float, evidence_days: int,
        evidence_age_days: float | None, *,
        kind: str | None = None, label: str | None = None,
        holds=(), source_kinds=(),
        descriptive_only: bool = False) -> bool:
    """GH+GL: strong fresh evidence beats a judge drop, floored.

    Shape arguments omitted = thresholds only (legacy callers);
    product callers pass the row shape so texture/single-source
    chat-activity rows cannot deterministically card over a
    judge drop.
    """
    if not (existence >= JUDGE_DROP_OVERRIDE_EXISTENCE
            and evidence_days >= JUDGE_DROP_OVERRIDE_EVIDENCE_DAYS
            and evidence_age_days is not None
            and evidence_age_days <= JUDGE_DROP_OVERRIDE_FRESH_DAYS):
        return False
    if kind is None and label is None:
        return True
    return judge_drop_override_eligible(
        kind, label, holds, source_kinds, descriptive_only)


def proposal_quality_holds(
        structure: InferredStructure, *,
        judge_gate: bool = False) -> tuple[str, ...]:
    """Named quality holds that keep a proposal from being ASKED (DK).

    This is the whole quality gate: a descriptive-only cluster has no
    semantic name to ratify, and a below-floor label is junk-shaped.
    Both persist tentative with the reason on the pattern -- never
    deleted, never existence-clamped -- and a model labeller (where
    wired) or later evidence can lift the hold. Places/households
    keep mechanical labels by design; user/model labels are already
    adjudicated. Existence/label scores otherwise only RANK.
    """
    pattern = structure.pattern or {}
    holds: list[str] = []
    if pattern.get("descriptive_only"):
        holds.append("descriptive_only")
    # DT: weak-only structure is never asked as the owner's, any kind.
    if pattern.get("attribution_weak_only") or \
            "attribution_weak_only" in (pattern.get("evidence_holds") or []):
        holds.append("attribution_weak_only")
    # Consequential identity from inbound/shared/automated evidence
    # alone is a named quality hold: persist tentative, never ask
    # the user to ratify a job/relationship only other people (or
    # bots) asserted. This is the old 0.69 ceiling as an honest
    # boolean with a reason, not arithmetic. Non-consequential
    # kinds rank/ask with the hold as counter-evidence.
    if is_consequential_kind(structure.kind):
        provenance_holds = {
            "no_user_side_evidence", "inbound_only",
            "shared_attribution_only", "automated_sender_only"}
        holds.extend(sorted(
            provenance_holds & set(pattern.get("evidence_holds") or [])))
    if structure.kind not in {"place", "household"} \
            and structure.label_source not in {"user", "llm"}:
        quality = pattern.get("label_quality")
        if quality is None:
            quality = label_text_quality(structure.kind, structure.label)
        if float(quality) < LABEL_QUALITY_FLOOR:
            holds.append("label_below_floor")
    if structure.existence_confidence < TENTATIVE_THRESHOLD:
        holds.append("below_quality_floor")
    # FU tier-0 label-shape prefilter ($0, cold-safe): a mechanical
    # hash label names nothing the user can ratify (c35 place det
    # 0/34 matched, household 0/14); a weak-label circle is a handle
    # list, not a group (3/21). Model labelling / user naming lifts
    # both by changing the label; the cluster persists tentative.
    if structure.kind in {"place", "household"} \
            and structure.label_source == "mechanical" \
            and _MECHANICAL_PLACE_LABEL.match(structure.label or ""):
        holds.append("unnamed_place")
    if structure.kind == "person_circle" \
            and structure.label_source != "user" \
            and "weak_label" in (pattern.get("evidence_holds") or []):
        holds.append("weak_circle_label")
    # FU judge gate: when the nightly model lane is enabled for this
    # owner, low-precision kinds card only after a judge keep stamp
    # (standing-pile judge in run_nightly). Labelling is not judging
    # existence (llm-labelled matched .302 c35), so llm labels do
    # not lift it. Lane off (cold/unratified): no hold -- the judge
    # cannot run, and tier-0 holds above still apply; silence from
    # a disabled lane must not become a permanent ask ban.
    # GC: still-uncertain after escalation asks the user once --
    # the data (as egressable) cannot decide, which is exactly
    # when an ask is legitimate; abstaining forever silently
    # withdrew the facet from every surface (c36 over-drop).
    # drop_review (second opinion pending) stays held.
    if judge_gate and structure.kind in JUDGE_GATED_KINDS \
            and structure.label_source != "user" \
            and (pattern.get("judge") or {}).get("verdict") \
            not in {"keep", "uncertain"} \
            and not pattern.get("judge_drop_overridden"):
        # GC+GH: uncertain asks, drop_review stays held, and an
        # evidence-overridden drop cards for the owner -- the ask
        # IS the adjudication in both cases.
        holds.append("awaiting_judge")
    return tuple(holds)


def _weaker_twin_keeper(
    structure: InferredStructure,
    live_rows: list[InferredStructure],
) -> InferredStructure | None:
    """Live keeper if this row is a marked weaker twin (FL, c33).

    FF abstains from *minting* a weaker twin's det card (keeper +
    merge card own the question), but a card minted before the
    marking landed stayed pending forever -- the ignorer never
    decides it, so the pile kept every pre-marking twin. This
    resolves the keeper for retiring that card accounted. The
    structure itself stays proposed: silence decides nothing,
    and if the keeper is rejected/withdrawn or adjudication says
    different, the twin re-surfaces on the next run.

    Mutual marks (same_routine_phrase pairs mark each other) must
    not retire both asks: only the weaker side (existence, then
    evidence days) retires. A keeper weaker than this row is not
    a keeper -- this row is the ask that stays.

    FR (c34): the keeper resolves by identity, not label alone
    -- a routine marked against a project keeper (identity
    project:project:kumon centre) was held by the ratified
    *place* "Kumon centre", both its cards retired, proposed
    forever, while a true-identity ratified keeper owning its
    facet (AQ/EY doctrine) is convergence working as designed.
    A same-label row of another kind/detector is a different
    subject and must not hold the facet.
    """
    pattern = structure.pattern or {}
    mark = pattern.get("merge_candidate") or {}
    if not mark:
        return None
    keeper_id = str(mark.get("with_structure_id") or "")
    keeper_key = str(mark.get("with_identity_key") or "")
    keeper_label = _normalized_label(str(mark.get("with_label") or ""))
    keeper = None
    for row in live_rows:
        if row.id == structure.id:
            continue
        if keeper_id and str(row.id) == keeper_id:
            keeper = row
            break
        if keeper_key:
            # Identity-named keeper: a same-label row of another
            # kind/detector is a different subject, not the keeper.
            if keeper_key not in _structure_identity_keys(row):
                continue
        elif not (keeper_label
                  and _normalized_label(row.label) == keeper_label):
            continue
        if keeper is None or (
                row.existence_confidence, row.evidence_day_count) > (
                keeper.existence_confidence,
                keeper.evidence_day_count):
            keeper = row
    if keeper is None:
        return None
    adjudication = pattern.get("merge_adjudication") or {}
    if adjudication.get("verdict") == "different" and str(
            keeper.id) in str(adjudication.get("pair_key") or ""):
        return None  # already said different: facet asks itself
    state_rank = {"ratified": 5, "dormant": 3, "proposed": 2}
    mine = (state_rank.get(structure.state, 0),
            structure.existence_confidence,
            structure.evidence_day_count)
    theirs = (state_rank.get(keeper.state, 0),
              keeper.existence_confidence,
              keeper.evidence_day_count)
    if theirs < mine:
        return None
    keeper_mark = (keeper.pattern or {}).get("merge_candidate") or {}
    if str(keeper_mark.get("with_structure_id") or "") == str(
            structure.id) and theirs == mine:
        return None  # exact tie, mutual: keep both, merge decides
    return keeper


async def surface_proposals(
    session: AsyncSession, owner_user_id: uuid.UUID,
    *, labeller: Labeller | bool | None = None,
) -> int:
    """Surface Inbox proposal cards, recorded in the ask ledger (DG).

    Uncapped and value-ranked (DG): every quality-gated proposal
    becomes visible; presentation (top-N + waiting count) handles
    volume. DK: the only gates are a complete card, sensitive
    consent, quiet/snooze, plus named quality holds
    (descriptive-only / below-floor label / below forming floor /
    consequential provenance). No 0.70/0.80 bar, no 0.69 ceiling,
    no 0.55 label eligibility, no ask-budget visibility denial.

    DQ labeller wiring: ``labeller=None`` (every production caller)
    resolves the production labeller for this owner -- ratified
    bundle + configured model, else deterministic. A callable is an
    injected test/harness labeller; ``False`` forces deterministic.
    """
    from app.services.inbox import upsert_review_item

    now = _now()
    # The attribution card surfaces when the pile forms and ranks
    # first; ensure it in this run so it is never the missing ask.
    from app.services.shared_device import (
        demote_held_pile_facets,
        ensure_attribution_review_cards,
    )

    # GK: no named pile-facet card surfaces from any caller.
    await demote_held_pile_facets(session, owner_user_id)
    await ensure_attribution_review_cards(session, owner_user_id, now=now)
    pending = list((
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == owner_user_id,
                ReviewItem.kind == "inferred_structure",
                ReviewItem.status == "pending",
            )
        )
    ).scalars().all())
    proposed = list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_user_id,
                InferredStructure.state == "proposed",
            )
        )
    ).scalars().all())
    proposed_by_id = {s.id: s for s in proposed}
    consent = await sensitive_consent(session, owner_user_id)
    # Dormant "still at X?" cards share this surface (impl J): a pending
    # dormant ask for a still-dormant structure is live, not stale.
    dormant_by_id = {
        s.id: s for s in (
            await session.execute(
                select(InferredStructure).where(
                    InferredStructure.owner_user_id == owner_user_id,
                    InferredStructure.state == "dormant",
                )
            )
        ).scalars().all()
    }
    # FL: live keeper rows for weaker-twin card retirement below.
    live_keeper_rows = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == owner_user_id,
            col(InferredStructure.state).in_(
                ["proposed", "dormant", "ratified"]),
        ))).scalars())
    live_pending = []
    for item in pending:
        # EY (c32 churn): this sweep retires det proposal cards
        # whose structure left proposed. Model-layer cards share
        # the kind but their source_id is not a structure id, so
        # every nightly sweep auto-dismissed them undecided and
        # the model re-minted variants next night (11-15/cell).
        # Their retirement is live-decided suppression + the
        # owner's verdict, never this sweep.
        if item.source_type == "model_layer":
            continue
        is_dormant_ask = (item.payload or {}).get("ask_class") == "dormant_reask"
        structure = (
            dormant_by_id.get(item.source_id) if is_dormant_ask
            else proposed_by_id.get(item.source_id)
        )
        if structure is None:
            item.status = "dismissed"
            item.decided_at = now
            item.updated_at = now
            session.add(item)
            continue
        if not is_dormant_ask:
            # FL (c33 ignorer pile): a det card minted before its
            # structure was marked a weaker twin of a live keeper
            # retires accounted -- FF only abstained from minting,
            # so pre-marking twins piled undecided forever. The
            # keeper/merge cards own the question; the structure
            # stays proposed and re-surfaces if the keeper leaves
            # or adjudication says different.
            keeper = _weaker_twin_keeper(structure, live_keeper_rows)
            if keeper is not None:
                item.status = "dismissed"
                item.decided_at = now
                item.updated_at = now
                item.payload = {
                    **(item.payload or {}),
                    "superseded_reason": "duplicate_of_live_structure",
                    "superseded_by_structure": str(keeper.id),
                    "superseded_by": "system_not_user",
                }
                session.add(item)
                continue
        category = (structure.pattern or {}).get(
            "sensitive_category") or sensitive_category_for(
            structure.kind, structure.label)
        if category and not consent.get(category):
            item.status = "dismissed"
            item.decided_at = now
            item.updated_at = now
            session.add(item)
            continue
        if (item.payload or {}).get("ask_deferred"):
            # A legacy budget-deferred/displaced card is not live yet:
            # excluding it from live_pending puts its structure back
            # in `waiting`, where it re-surfaces below recorded once
            # (DG: deferral no longer hides pull asks).
            continue
        live_pending.append(item)
        # Legacy cards surfaced before the ledger: backfill the row so
        # every visible ask is auditable (no retroactive budget denial).
        await record_existing_ask(
            session, owner_user_id, ask_class="dormant_reask" if is_dormant_ask else "structure",
            subject_type="inferred_structure", subject_id=structure.id,
            surface="inbox", surfaced_at=item.created_at or now,
            value_score=_value_score(structure),
            # Honest backfill: scores as of now, flagged as such, not
            # presented as decision-time.
            snapshot=calibration_snapshot(structure, backfilled=True),
        )
    await session.flush()
    already = {item.source_id for item in live_pending}

    # FU: judge gate active only where the nightly lane can judge.
    from app.services.model_lanes import lane_enabled

    judge_gate = await lane_enabled(
        session, owner_user_id, "nightly_adjudication")
    # FV decay cooldown: a card the nightly sweep withdrew as
    # forgiven/moot must not re-mint/reopen the next night (the
    # upsert below explicitly reopens dismissed cards). It may
    # return after reask_after, or sooner on evidence newer than
    # the decay stamp -- a fresh question, not churn. The decay
    # stamp on the dismissed card is the audit record.
    decay_cooldown: dict = {}
    for item in (await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == owner_user_id,
            ReviewItem.kind == "inferred_structure",
            ReviewItem.source_type == "inferred_structure",
            ReviewItem.status == "dismissed",
        )
    )).scalars():
        decay = (item.payload or {}).get("decay") or {}
        if decay.get("reask_after"):
            decay_cooldown[item.source_id] = decay

    def _in_decay_cooldown(structure) -> bool:
        decay = decay_cooldown.get(structure.id)
        if not decay:
            return False
        try:
            reask_after = datetime.fromisoformat(
                str(decay["reask_after"]))
            decayed_at = datetime.fromisoformat(str(decay.get("at")))
        except (ValueError, TypeError):
            return False
        if now >= reask_after:
            return False
        # Integration-36 FUxFV: a judge-keep stamped after the
        # decay withdrawal is a fresh adjudication, not churn --
        # the carding gate lifted, so cooldown must not re-hold
        # it for 30d. A keep stamped before decay does not lift.
        judge = (structure.pattern or {}).get("judge") or {}
        if judge.get("verdict") == "keep":
            try:
                if datetime.fromisoformat(
                        str(judge.get("at"))) > decayed_at:
                    return False
            except (ValueError, TypeError):
                pass
        last_evidence = structure.last_evidence_at
        return not (last_evidence is not None
                    and last_evidence > decayed_at)

    waiting = [
        s for s in proposed
        if s.id not in already
        and not _in_decay_cooldown(s)
        and not (s.pattern or {}).get("quiet_list_only")
        and not (
            (s.pattern or {}).get("snooze_until")
            and str(s.pattern["snooze_until"]) > now.isoformat()
        )
        and not (
            ((s.pattern or {}).get("sensitive_category")
             or sensitive_category_for(s.kind, s.label))
            and not consent.get(str(
                (s.pattern or {}).get("sensitive_category")
                or sensitive_category_for(s.kind, s.label)))
        )
    ]
    # Value desc, then oldest candidate first (§1.4 ranking), with
    # snapshot-fitted calibration correcting the ranking once the
    # owner has answered enough asks to fit it.
    if labeller is None:
        labeller = await resolve_production_labeller(
            session, owner_user_id)
    elif labeller is False:
        labeller = None
    fit = await _owner_calibration_fit(session, owner_user_id)
    waiting.sort(
        key=lambda s: (-_calibrated_value_score(s, fit), s.created_at))
    surfaced = 0
    # DG x DK: examination/visibility is uncapped (every waiting
    # candidate is quality-gated and passers surface), but labeller
    # *spend* stays bounded per run at DK's old examination ceiling
    # (4 x the former 3 slots). Candidates past the labeller bound
    # are still gated/surfaced on their deterministic label; a
    # weak-label hold there is recoverable on a later run.
    # Model adjudication where wired (DK): the labeller sees ranked
    # candidates BEFORE the quality gate, so it can lift a weak-label
    # hold by naming the cluster. DV: the whole bounded waiting set
    # is labelled in ONE batch call (was up to 12 sequential calls);
    # absent/failing labeller leaves labels untouched.
    if labeller is not None and waiting and await run_labelling_batch(
            waiting, labeller, limit=12):
        for structure in waiting:
            session.add(structure)
        await session.flush()
    # FF: a marked weaker twin of a live keeper abstains from its
    # own structure ask. The keeper's card already asks the facet
    # question and the merge card asks the identity question; the
    # weaker twin carding too was c32's triple-ask (Anime Lounge
    # ratified + proposed twin + merge card). Scoped refinement of
    # DK audit S10: merge_candidate stays counter-evidence when no
    # live keeper exists, and if the keeper is rejected/withdrawn
    # the twin surfaces on the next run -- silence decides nothing.
    live_rows = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == owner_user_id,
            col(InferredStructure.state).in_(
                ["proposed", "dormant", "ratified"]),
        ))).scalars())
    live_identity_keys: set[str] = set()
    for row in live_rows:
        live_identity_keys |= _structure_identity_keys(row)
    for structure in waiting:
        holds = proposal_quality_holds(structure, judge_gate=judge_gate)
        mark = (structure.pattern or {}).get("merge_candidate") or {}
        keeper_key = str(mark.get("with_identity_key") or "")
        # FL: same strength/adjudication guard as card retirement
        # -- a mutual mark's stronger side asks itself, and a pair
        # adjudicated different re-asks. Identity-key-only marks
        # (no resolvable keeper label/id) keep the FF hold.
        if _weaker_twin_keeper(structure, live_rows) is not None or (
                keeper_key and not mark.get("with_label")
                and not mark.get("with_structure_id")
                and keeper_key in live_identity_keys
                and keeper_key not in _structure_identity_keys(structure)):
            holds = (*holds, "duplicate_of_live_structure")
        if holds:
            # Held, not deleted: reason persisted for audit/recovery.
            structure.pattern = {
                **(structure.pattern or {}),
                "proposal_holds": list(holds),
            }
            session.add(structure)
            continue
        if (structure.pattern or {}).get("proposal_holds"):
            # FL: a stale hold stamp must not outlive the card it
            # no longer blocks (ask lane reads it as held).
            structure.pattern = {
                **(structure.pattern or {}),
            }
            structure.pattern.pop("proposal_holds", None)
            session.add(structure)
        card = proposal_card(structure)
        if validate_proposal_card(
            card, consequential=is_consequential_kind(structure.kind)
        ):
            continue  # incomplete card: refused, not rendered degraded
        # Ledger row BEFORE the card becomes visible, same transaction.
        snapshot = calibration_snapshot(structure, card=card)
        snapshot["calibration"] = {
            "fit_n": fit.n,
            "brier": fit.brier,
            "ece": fit.ece,
            "calibrated_existence": apply_calibration(
                structure.existence_confidence, fit,
                kind=structure.kind, target="existence"),
            "calibrated_label": apply_calibration(
                structure.label_confidence, fit,
                kind=structure.kind, target="label"),
            "model_labelled": bool(
                (structure.pattern or {}).get("model_labelling")),
        }
        entry, _reason = await check_and_record_ask(
            session, owner_user_id, ask_class="structure",
            subject_type="inferred_structure", subject_id=structure.id,
            surface="inbox", value_score=_value_score(structure),
            surface_privacy_tier=1, now=now, snapshot=snapshot,
        )
        from app.services.gate_log import log_gate_outcome

        log_gate_outcome(
            "inference_proposal",
            "surfaced" if entry is not None else "budget_denied",
            score=structure.existence_confidence,
            threshold=propose_threshold_for(structure.kind),
            blockers=[_reason] if _reason else [],
            item_kind=structure.kind, via="inbox",
            subject_type="inferred_structure",
            subject_id=str(structure.id),
            ask_entry_id=str(entry.id) if entry is not None else None,
            snapshot=snapshot,
        )
        if entry is None:
            continue  # defensive; pull asks are not denied (DG)
        item = await upsert_review_item(
            session,
            user_id=owner_user_id,
            kind="inferred_structure",
            source_type="inferred_structure",
            source_id=structure.id,
            title=card["claim_sentence"],
            summary=card["evidence_summary"],
            payload=card,
            consequential=is_consequential_kind(structure.kind),
            confidence=structure.existence_confidence,
            priority="normal",
            choices=card["choices"],
            expires_at=now + timedelta(days=14),
        )
        # Re-ask after defer/ignore expiry: the upsert keeps a dismissed
        # status, so explicitly re-open the card the ledger just charged.
        item.status = "pending"
        item.decided_at = None
        item.updated_at = now
        session.add(item)
        await session.flush()
        surfaced += 1
    await session.flush()
    return len(live_pending) + surfaced


# --------------------------------------------------------------------------
# Dormant "still at X?" asks (impl J), ledger-recorded
# --------------------------------------------------------------------------

DORMANT_ASK_KINDS = {
    "employment", "education", "client", "course", "project", "routine",
    "recurring_context",
}
DORMANT_ASK_COOLDOWN_DAYS = 30   # per structure (user-facing snooze)


def _pattern_time(pattern: dict, key: str) -> datetime | None:
    raw = pattern.get(key)
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed


async def surface_dormant_asks(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    reference_time: datetime | None = None,
) -> int:
    """Ask "Still at X?" for ratified structures gone quiet (>45d).

    Recorded in the ask ledger (class dormant_reask) BEFORE the card
    becomes visible. DG: uncapped across structures; per-structure
    30-day cooldown, defer snoozes, and a second defer suppressing
    to list-only are user-facing quality gates, kept. Sensitive-
    category structures are never re-asked without consent. Silence
    never ends a structure. Returns dormant asks newly surfaced.
    """
    from app.services.inbox import upsert_review_item

    now = reference_time or _now()
    pending_items = list((
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == owner_user_id,
                ReviewItem.kind == "inferred_structure",
                ReviewItem.status == "pending",
            )
        )
    ).scalars().all())
    pending_dormant_ids = {
        item.source_id for item in pending_items
        if (item.payload or {}).get("ask_class") == "dormant_reask"
    }
    structures = list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_user_id,
            )
        )
    ).scalars().all())
    candidates = []
    for structure in structures:
        if structure.state != "dormant" or structure.kind not in DORMANT_ASK_KINDS:
            continue
        if structure.id in pending_dormant_ids:
            continue  # already asked and outstanding; never double-surface
        pattern = structure.pattern or {}
        # Only structures the user actually ratified get a re-ask; an
        # unratified ended-likely candidate quietly stays history.
        was_ratified = bool(pattern.get("was_ratified")) or bool(
            structure.entity_id and not pattern.get("auto_ratified"))
        if not was_ratified or pattern.get("ended_likely"):
            continue
        category = pattern.get(
            "sensitive_category") or sensitive_category_for(
            structure.kind, structure.label)
        if category:
            consent = await sensitive_consent(session, owner_user_id)
            if not consent.get(str(category)):
                continue
        if int(pattern.get("defer_count") or 0) >= 2:
            continue
        snooze_until = _pattern_time(pattern, "snooze_until")
        if snooze_until and snooze_until > now:
            continue
        asked_at = _pattern_time(pattern, "dormant_asked_at")
        if asked_at and now - asked_at < timedelta(days=DORMANT_ASK_COOLDOWN_DAYS):
            continue
        confirmed_at = _pattern_time(pattern, "dormant_confirmed_at")
        if confirmed_at and now - confirmed_at < timedelta(
                days=DORMANT_ASK_COOLDOWN_DAYS):
            continue
        candidates.append(structure)
    if not candidates:
        return 0
    candidates.sort(key=lambda s: (
        s.kind not in CONSEQUENTIAL_KINDS,
        s.last_evidence_at or now,
    ))
    surfaced = 0
    for structure in candidates:
        # Ledger row BEFORE the card becomes visible, same transaction.
        snapshot = calibration_snapshot(structure)
        entry, _reason = await check_and_record_ask(
            session, owner_user_id, ask_class="dormant_reask",
            subject_type="inferred_structure", subject_id=structure.id,
            surface="inbox", value_score=_value_score(structure),
            surface_privacy_tier=1, now=now, snapshot=snapshot,
        )
        from app.services.gate_log import log_gate_outcome

        log_gate_outcome(
            "dormant_reask",
            "surfaced" if entry is not None else "budget_denied",
            score=structure.existence_confidence,
            blockers=[_reason] if _reason else [],
            item_kind=structure.kind, via="inbox",
            subject_type="inferred_structure", subject_id=str(structure.id),
            ask_entry_id=str(entry.id) if entry is not None else None,
            snapshot=snapshot,
        )
        if entry is None:
            continue  # defensive; pull asks are not denied (DG)
        last_seen = (
            structure.last_evidence_at.strftime("%b %-d, %Y")
            if structure.last_evidence_at else "a while"
        )
        pattern = dict(structure.pattern or {})
        pattern["dormant_asked_at"] = now.isoformat()
        pattern["dormant_ask_count"] = int(pattern.get("dormant_ask_count") or 0) + 1
        structure.pattern = pattern
        structure.updated_at = _now()
        session.add(structure)
        item = await upsert_review_item(
            session,
            user_id=owner_user_id,
            kind="inferred_structure",
            source_type="inferred_structure",
            source_id=structure.id,
            title=f"Still at {structure.label}? No sign since {last_seen}",
            summary=(
                f"{_descriptive(pattern)} · {_evidence_summary(structure)} · "
                "silence keeps it dormant, it does not end it"
            ),
            payload={
                "ask_class": "dormant_reask",
                "structure_id": str(structure.id),
                "kind": structure.kind,
                "label": structure.label,
                "last_evidence_at": (
                    structure.last_evidence_at.isoformat()
                    if structure.last_evidence_at else None),
                "evidence_summary": _evidence_summary(structure),
            },
            consequential=structure.kind in CONSEQUENTIAL_KINDS,
            confidence=structure.existence_confidence,
            priority="normal",
            choices=[
                {"id": "still_there", "label": "Still there"},
                {"id": "end", "label": "It ended"},
                {"id": "defer", "label": "Not now"},
            ],
        )
        if item.status != "pending":
            item.status = "pending"
            item.decided_at = None
            item.updated_at = _now()
            session.add(item)
        surfaced += 1
    await session.flush()
    return surfaced


# --------------------------------------------------------------------------
# Inference run
# --------------------------------------------------------------------------


def _structure_identity_keys(structure: InferredStructure) -> set[str]:
    """Identity keys for a persisted row, incl. pre-v3 legacy rows."""
    pattern = structure.pattern or {}
    detector = structure.detector
    keys: set[str] = set()
    if pattern.get("identity_key"):
        keys.add(str(pattern["identity_key"]))
    if detector == "place" and pattern.get("place_key"):
        keys.add(f"place:place:{pattern['place_key']}")
    elif detector == "org_role":
        for anchor in (pattern.get("anchor_domain"), pattern.get("place_key")):
            if anchor:
                keys.add(f"org_role:org:{anchor}")
    elif detector == "project" and (
        pattern.get("anchor_phrase") or pattern.get("anchor_token")
    ):
        keys.add(
            "project:project:"
            f"{pattern.get('anchor_phrase') or pattern.get('anchor_token')}"
        )
        if pattern.get("anchor_token"):
            keys.add(f"project:project:{pattern['anchor_token']}")
    elif detector == "person" and pattern.get("person"):
        raw = str(pattern["person"]).casefold()
        identity = raw if "@" in raw or raw.startswith("name:") else (
            f"name:{_canonical_person(raw)}")
        keys.add(f"person:person:{identity}")
        # Every known name form is an identity key, so a row minted
        # as "F. Hassan" reconciles with the "Fatima Hassan" row.
        for form in pattern.get("person_forms") or []:
            keys.add(f"person:form:{_canonical_person(str(form))}")
    elif detector == "person_circle" and pattern.get("people"):
        keys.add(
            "person_circle:circle:"
            + ",".join(sorted(str(p) for p in pattern["people"]))
        )
    elif detector == "routine":
        signature = pattern.get("routine_signature")
        if not signature:
            weekday_fraction = pattern.get("weekday_fraction", 0.5)
            dow_bucket = (
                "weekday" if weekday_fraction >= 0.8
                else "weekend" if weekday_fraction <= 0.2 else "mixed"
            )
            hour_bucket = int((pattern.get("median_start_hour") or 0) // 3 * 3)
            anchor = pattern.get("place_key") or (
                "+".join(sorted(
                    str(a).casefold() for a in pattern["top_apps"][:2]))
                if pattern.get("top_apps") else "anywhere"
            )
            signature = f"{anchor}|{dow_bucket}|{hour_bucket}"
        keys.add(f"routine:routine:{signature}")
    # BO/BJ: no label/phrase identity keys. Same label is not same
    # structure (two "Budget Review" projects, same full name two
    # people, Sunday-09:00 vs Wednesday-19:00 "Choir practice"):
    # label/phrase matches are candidate pairs for nightly LLM
    # adjudication (merge_adjudication), never a reconcile merge.
    # Identity keys above are exact anchors/identifiers only.
    return keys


def _candidate_identity_keys(candidate: Candidate) -> set[str]:
    keys = {candidate.identity_key}
    extra = candidate.pattern_extra or {}
    if candidate.detector == "org_role":
        for anchor in (extra.get("anchor_domain"), extra.get("place_key")):
            if anchor:
                keys.add(f"org_role:org:{anchor}")
    if candidate.detector == "person":
        for form in extra.get("person_forms") or []:
            keys.add(f"person:form:{_canonical_person(str(form))}")
    # No routine-phrase or label keys (BO/BJ, see
    # _structure_identity_keys): similarity generates pairs.
    return keys


async def _reconcile_duplicate_structures(
    session: AsyncSession, structures: list[InferredStructure]
) -> tuple[dict[str, InferredStructure], int]:
    """Merge pre-v3 duplicate rows sharing an identity (c2: 11-34 each).

    Keeper: ratified/ended/rejected first, then most evidence days,
    then earliest. Non-terminal duplicates become ``merged`` with
    ``superseded_by`` pointing at the keeper; terminal rows are never
    rewritten. Returns (identity -> keeper index, merged count).
    """
    parent: dict[uuid.UUID, uuid.UUID] = {s.id: s.id for s in structures}

    def find(node: uuid.UUID) -> uuid.UUID:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    by_key: dict[str, InferredStructure] = {}
    keys_by_id: dict[uuid.UUID, set[str]] = {}
    for structure in structures:
        keys = _structure_identity_keys(structure)
        keys_by_id[structure.id] = keys
        for key in keys:
            prior = by_key.get(key)
            if prior is None:
                by_key[key] = structure
            else:
                root_a, root_b = find(structure.id), find(prior.id)
                if root_a != root_b:
                    parent[root_b] = root_a
    groups: dict[uuid.UUID, list[InferredStructure]] = defaultdict(list)
    for structure in structures:
        groups[find(structure.id)].append(structure)

    state_rank = {
        "ratified": 5, "ended": 4, "rejected": 4, "dormant": 3,
        "proposed": 2, "candidate": 1, "withdrawn": 0,
        "merged": -1, "split": -1,
    }
    index: dict[str, InferredStructure] = {}
    merged = 0
    for group in groups.values():
        keeper = sorted(
            group,
            key=lambda s: (
                -state_rank.get(s.state, 0),
                -s.evidence_day_count,
                s.created_at,
            ),
        )[0]
        for structure in group:
            for key in keys_by_id[structure.id]:
                index[key] = keeper
            if structure is keeper or structure.state in {
                "ratified", "ended", "rejected", "merged", "split",
            }:
                continue
            structure.state = "merged"
            structure.superseded_by = keeper.id
            structure.pattern = {
                **(structure.pattern or {}),
                "merged_into": str(keeper.id),
                "duplicate_merged": True,
            }
            structure.updated_at = _now()
            session.add(structure)
            await _invalidate_unratified_claim(session, structure)
            merged += 1
    # FG twin merge (aged c32): a detector twin of a user-ratified
    # subject ("Pottery Class" beside ratified "Weekly pottery class
    # at Kiln House") is the same subject restated, not a second
    # structure. The twin merges into the ratified keeper and its
    # evidence clock transfers, so decay/dormancy apply to the row
    # the user actually confirmed instead of only its shadow.
    # Narrow bar: same kind, subject_match, keeper ratified (or
    # dormant was-ratified), twin unratified. Similarity below this
    # bar still only marks merge candidates below.
    for keeper in structures:
        keeper_pattern = keeper.pattern or {}
        if keeper.state != "ratified" and not (
                keeper.state == "dormant"
                and keeper_pattern.get("was_ratified")):
            continue
        for twin in structures:
            if twin is keeper or twin.kind != keeper.kind:
                continue
            # EY/AQ x FG: only already-retired twins (dormant/
            # withdrawn, off the ask surface) merge into the
            # ratified keeper for clock transfer. Live proposed/
            # candidate twins are the owner's merge decision
            # (merge_candidate marking below), never silent.
            if twin.state not in {"dormant", "withdrawn"}:
                continue
            if (twin.pattern or {}).get("was_ratified"):
                continue
            if not subject_match(twin.label, keeper.label):
                continue
            # EY x FG: same label, different routine signature /
            # place / schedule is a distinct structure the owner
            # adjudicates (merge_candidate below), never a silent
            # merge. FG convergence applies only with no
            # conflicting identity discriminator on either row.
            _discriminators = ("routine_signature", "place",
                               "location", "schedule")
            _kp, _tp = keeper.pattern or {}, twin.pattern or {}
            if any(_kp.get(k) and _tp.get(k)
                   and str(_kp[k]).casefold()
                   != str(_tp[k]).casefold()
                   for k in _discriminators):
                continue
            if twin.last_evidence_at and (
                    keeper.last_evidence_at is None
                    or twin.last_evidence_at > keeper.last_evidence_at):
                keeper.last_evidence_at = twin.last_evidence_at
            keeper.evidence_day_count = max(
                keeper.evidence_day_count, twin.evidence_day_count)
            keeper.pattern = {
                **(keeper.pattern or {}),
                "twin_merged_from": sorted({
                    *((keeper.pattern or {}).get("twin_merged_from")
                      or []),
                    twin.label,
                }),
            }
            twin.state = "merged"
            twin.superseded_by = keeper.id
            twin.pattern = {
                **(twin.pattern or {}),
                "merged_into": str(keeper.id),
                "duplicate_merged": True,
                "merge_reason": "ratified_subject_twin",
            }
            twin.updated_at = _now()
            session.add(keeper)
            session.add(twin)
            await _invalidate_unratified_claim(session, twin)
            merged += 1
    if merged:
        await session.flush()
    # Near-duplicates minted in different nightly runs share no exact
    # identity key: project anchor containment with a generic suffix
    # ("Community Garden" / "... Association"), circle member
    # permutations, same-label rows, same-phrase routines at
    # different times. BO/BJ: similarity never merges here either.
    # The weaker row is marked a merge candidate (capped tentative
    # by run_inference) and the nightly model adjudicates the pair;
    # ratified/ended/rejected/dormant rows are never marked away.
    def _strength(s: InferredStructure) -> tuple:
        return (state_rank.get(s.state, 0), s.evidence_day_count)

    def _near_duplicate_reason(
        a: InferredStructure, b: InferredStructure,
    ) -> str | None:
        if a.kind != b.kind and (_is_multi_person(a)
                                 or _is_multi_person(b)):
            # I28 (DZ x EB): a multi-person side is a grouping of
            # distinct people; marking it a merge candidate against a
            # different kind would let a merge card identity-merge
            # its members. Same-kind circle pairs still mark.
            return None
        if a.detector != b.detector:
            # EB: cross-detector same-label life-area kinds (org_role
            # employment "Sunshine Daycare" + project "Sunshine
            # Daycare") never paired, so both ratified and each minted
            # its own duplicate LifeArea. Same exact label across
            # life-area kinds is a merge *proposal* signal only --
            # marked here, adjudicated/card-decided by the owner,
            # never silently merged (distinct same-name orgs exist).
            if a.kind in LIFE_AREA_KINDS and b.kind in LIFE_AREA_KINDS \
                    and _normalized_label(a.label) \
                    and _normalized_label(a.label) \
                    == _normalized_label(b.label):
                return "same_label_cross_detector"
            return None
        pa, pb = a.pattern or {}, b.pattern or {}
        if a.detector == "project":
            words_a = set(str(
                pa.get("anchor_phrase") or pa.get("anchor_token")
                or "").split())
            words_b = set(str(
                pb.get("anchor_phrase") or pb.get("anchor_token")
                or "").split())
            if _project_containment_dup(words_a, words_b):
                return "project_containment"
        if a.detector == "person_circle":
            members_a = {str(p) for p in pa.get("people") or []}
            members_b = {str(p) for p in pb.get("people") or []}
            if members_a and members_b and (
                len(members_a & members_b) / len(members_a | members_b)
                >= 0.5
            ):
                return "circle_member_jaccard"
        if a.detector == "routine" and pa.get("semantic_phrase") and (
            pa.get("semantic_phrase") == pb.get("semantic_phrase")
        ):
            return "same_routine_phrase"
        if _normalized_label(a.label) == _normalized_label(b.label):
            return "same_label"
        return None

    # FF: exact duplicate assertions in candidate state collapse
    # deterministically. Candidate = never carded, never user-decided,
    # so this is assertion dedupe, not an identity merge: (1) same
    # detector+kind+normalized label where the label is descriptive
    # (schedule/place string) or mechanical routine/place/household
    # -- c32 minted the identical "Mon/Tue/Wed/Thu 7:00-8:00 - Place
    # F1EF - street" candidate twice per persona; (2) a candidate
    # person_circle whose members are a subset of a live circle --
    # the grouping assertion is already made by the keeper. Named
    # same-label projects/people are untouched (distinct same-name
    # things exist; those stay merge-adjudication pairs).
    def _members(row: InferredStructure) -> set[str]:
        return {
            str(person).casefold()
            for person in (row.pattern or {}).get("people") or []
        }

    for weaker in structures:
        if weaker.state != "candidate" or \
                weaker.label_source == "user":
            continue
        keeper = None
        for other in structures:
            if other is weaker or other.state not in {
                    "candidate", "proposed", "dormant", "ratified"}:
                continue
            if _strength(other) < _strength(weaker):
                continue
            if weaker.detector == "person_circle" and \
                    other.detector == "person_circle" and \
                    other.state in {"proposed", "ratified"} and \
                    _members(weaker) and \
                    _members(weaker) <= _members(other):
                keeper = other
                break
            if other.detector != weaker.detector or \
                    other.kind != weaker.kind:
                continue
            if not _normalized_label(weaker.label) or \
                    _normalized_label(weaker.label) != \
                    _normalized_label(other.label):
                continue
            descriptive = bool(
                (weaker.pattern or {}).get("descriptive_only")
                or (other.pattern or {}).get("descriptive_only"))
            mechanical_place_routine = (
                weaker.kind in {"routine", "place", "household"}
                and weaker.label_source == "mechanical"
                and other.label_source == "mechanical")
            if descriptive or mechanical_place_routine:
                keeper = other
                break
        if keeper is not None:
            weaker.state = "merged"
            weaker.superseded_by = keeper.id
            weaker.pattern = {
                **(weaker.pattern or {}),
                "merged_into": str(keeper.id),
                "duplicate_merged": True,
                "proposal_gate": {
                    "verdict": "abstain",
                    "reason": "duplicate_candidate_assertion",
                    "keeper_id": str(keeper.id),
                },
            }
            weaker.updated_at = _now()
            session.add(weaker)
            await _invalidate_unratified_claim(session, weaker)
            merged += 1
    live = [
        s for s in structures
        if s.state in {"candidate", "proposed", "withdrawn"}
    ]
    # EY (c32): ratified rows are keepers too. Marking only ran
    # live-vs-live, so a re-detected twin of an already-ratified
    # structure (Anime Lounge proposed beside ratified Anime
    # Lounge) was proposed and carded as a fresh subject, then
    # merge-carded against its own ratified twin -- duplicate
    # proposal + duplicate ask for one subject. The weaker live
    # twin is marked against the ratified keeper and demoted to
    # tentative candidate (unasked) until adjudication says
    # different; the merge question itself stays user-decided.
    ratified = [s for s in structures if s.state == "ratified"]
    marked = 0
    pairs = [(a, b) for i, a in enumerate(live) for b in live[i + 1:]]
    # AQ x EY: ratified-keeper marking is for exact-label twins
    # only; containment variants stay unmarked proposed facets
    # (merge adjudication still pairs them for the owner).
    pairs += [(a, b) for a in live for b in ratified
              if _normalized_label(a.label)
              and _normalized_label(a.label)
              == _normalized_label(b.label)]
    for a, b in pairs:
        reason = _near_duplicate_reason(a, b)
        if reason is None:
            continue
        keeper, weaker = (
            (a, b) if _strength(a) >= _strength(b) else (b, a))
        if weaker.state not in {"candidate", "proposed", "withdrawn"}:
            continue
        prior_mark = (weaker.pattern or {}).get("merge_candidate") or {}
        if prior_mark and prior_mark.get("keeper_state") == "ratified":
            continue
        if prior_mark and keeper.state != "ratified":
            continue
        adjudication = (weaker.pattern or {}).get(
            "merge_adjudication") or {}
        if adjudication.get("verdict") == "different" and str(
                adjudication.get("pair_key") or "").endswith(
                str(keeper.id)):
            continue  # owner/model already said different
        weaker.pattern = {
            **(weaker.pattern or {}),
            "merge_candidate": {
                "with_structure_id": str(keeper.id),
                "with_label": keeper.label,
                "with_detector": keeper.detector,
                "reason": reason,
                "keeper_state": keeper.state,
            },
        }
        # AQ x EY: demotion is for the exact-label twin of a
        # ratified row (re-proposed same subject). A containment
        # variant ("Community Garden" beside ratified "Community
        # Garden Committee") may be a distinct facet: it stays
        # proposed+marked, and FF's surface hold keeps it from
        # carding beside the keeper/merge ask.
        if keeper.state == "ratified" and weaker.state == "proposed" \
                and _normalized_label(weaker.label) \
                and _normalized_label(weaker.label) \
                == _normalized_label(keeper.label):
            weaker.state = "candidate"
        weaker.updated_at = _now()
        session.add(weaker)
        marked += 1
    if marked:
        await session.flush()
    if merged:
        await session.flush()
    return index, merged


def _below_floor_state(existence: float, pattern: dict) -> str:
    """EB withdrawn-churn hysteresis; mutates pattern stamps.

    Existence is a ranking score that wobbles run to run as units
    roll; a single dip below the forming floor used to withdraw a
    proposed/candidate structure outright (card killed, next run
    re-proposed, ask-ledger churn -- c27 p2: 6 withdrawn, 4
    ratified). A near-floor first dip demotes to tentative candidate
    with a named hold; withdrawal needs a second consecutive
    below-floor run or a deep drop, and always records why.
    """
    below_runs = int(pattern.get("below_threshold_runs") or 0) + 1
    pattern["below_threshold_runs"] = below_runs
    if existence >= TENTATIVE_THRESHOLD - 0.10 and below_runs < 2:
        pattern["proposal_holds"] = sorted({
            *(pattern.get("proposal_holds") or []),
            "below_forming_floor"})
        pattern.pop("withdrawn_reason", None)
        return "candidate"
    pattern["withdrawn_reason"] = "below_forming_floor"
    pattern["withdrawn_at"] = _now().isoformat()
    return "withdrawn"


def _proposed_or_candidate(
    existence: float, pattern: dict, structure: InferredStructure,
) -> str:
    """State by quality holds only (DK): descriptive-only and
    below-floor-label clusters stay tentative (candidate, persisted,
    recoverable); everything else at/above the forming floor is
    proposed and ranked. Weak-but-real labels (floor..0.55) propose
    with hedged card phrasing instead of dying on a ceiling."""
    if existence < TENTATIVE_THRESHOLD:
        return "candidate"
    if pattern.get("descriptive_only"):
        return "candidate"
    # DT: weak-tagged captures seed no personal structure, any kind.
    # A weak-only candidate (defense-in-depth: seeding excludes weak
    # units, so this is for legacy/direct candidates) stays tentative
    # and unasked until strong evidence or owner correction arrives.
    if pattern.get("attribution_weak_only") or \
            "attribution_weak_only" in (pattern.get("evidence_holds") or []):
        return "candidate"
    if is_consequential_kind(structure.kind) and {
            "no_user_side_evidence", "inbound_only",
            "shared_attribution_only", "automated_sender_only",
    } & set(pattern.get("evidence_holds") or []):
        return "candidate"
    quality = pattern.get("label_quality")
    if quality is not None and float(quality) < LABEL_QUALITY_FLOOR \
            and structure.kind not in {"place", "household"} \
            and structure.label_source not in {"user", "llm"}:
        return "candidate"
    # EY: weaker twin of a ratified keeper stays tentative until
    # the merge question is adjudicated different -- re-proposing
    # it every run is the c32 duplicate-proposal churn. The
    # structure is persisted/recoverable, never withdrawn, and
    # the merge card (not a second ratification card) is the ask.
    mark = pattern.get("merge_candidate") or {}
    if mark.get("keeper_state") == "ratified" and (
            pattern.get("merge_adjudication") or {}).get(
            "verdict") != "different":
        return "candidate"
    return "proposed"


async def run_inference(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    reference_time: datetime | None = None,
    labeller: Labeller | bool | None = None,
) -> dict:
    """One deterministic detector pass over the owner's events.

    ``labeller=None`` = production resolution in surface_proposals
    (DQ); callable = injected; False = deterministic only.

    Idempotent by stable anchor identity (derivation_key + legacy
    reconciliation). Corrections (constraints) are read before
    scoring and obeyed during membership assignment. Reference time defaults
    to the latest evidence time so backfill imports are deterministic and a
    historical import does not instantly stale everything.
    """
    events = list((
        await session.execute(
            select(Event)
            .where(
                Event.owner_user_id == owner_user_id,
                col(Event.is_superseded).is_(False),
            )
            .order_by(col(Event.start_time).asc())
        )
    ).scalars().all())
    # Subject walls (Y) x precision/ask-reserve (AC/AB): structures
    # are owner-self inferences. Events explicitly partitioned to a
    # non-self subject (open or sealed) are someone else's life;
    # learning them into the owner's structures -- which AB now
    # guarantees an ask slot -- would surface a proxy's patterns as
    # the owner's ratification question. Per-subject inference is not
    # built; partitioned events wait for it. NULL-partition events
    # (legacy self + unattributed ingestion, the normal stream) and
    # self-subject events stay in.
    # Clipped email/calendar text is a Capture, not an Event, so
    # people/facets named only there never reached inference (c4:
    # student/retiree people F1 0 — their senders live in clip
    # headers). Processable owner/self note captures join as units:
    # title is the clip intent, text carries the header lines the
    # people extractor reads. Excluded/private, other-actor, and
    # other/unknown-subject captures stay quarantined, exactly as
    # partitioned events do below.
    from app.models.captures import Capture
    from app.services.context import capture_processable

    captures = list((
        await session.execute(
            select(Capture)
            .where(
                Capture.user_id == owner_user_id,
                Capture.kind == "note",
                col(Capture.text_content).is_not(None),
            )
            .order_by(col(Capture.captured_at).asc())
        )
    ).scalars().all())
    captures = [
        capture for capture in captures
        if capture_processable(capture)
        and capture.actor_kind == "owner"
        and capture.subject_kind == "self"
    ]
    partitioned_ids = {e.subject_id for e in events if e.subject_id}
    partitioned_ids |= {c.subject_id for c in captures if c.subject_id}
    if partitioned_ids:
        from app.services.subjects import list_subjects

        self_ids = {
            subj.id for subj in await list_subjects(session, owner_user_id)
            if subj.kind == "self"
        }
        events = [
            e for e in events
            if e.subject_id is None or e.subject_id in self_ids
        ]
        captures = [
            c for c in captures
            if c.subject_id is None or c.subject_id in self_ids
        ]
    real_event_ids = {event.id for event in events}
    # DT: read the DH attribution_weak tag into capture-derived
    # inference. The normalized tag rides the synthetic event data;
    # inference_signals splits weak facets into their own units.
    from app.services.shared_device import attribution_weak_tag

    capture_events = [
        Event(
            id=capture.id,
            owner_user_id=owner_user_id,
            source_log_id=capture.id,
            event_type="note",
            start_time=capture.captured_at,
            end_time=capture.captured_at + timedelta(minutes=10),
            logical_date=capture.captured_at.date().isoformat(),
            data={
                "source": "capture",
                "title": capture.intent or "",
                "text": capture.text_content or "",
                "app": (capture.context_hints or {}).get("source_app"),
                "capture_id": str(capture.id),
                **({"attribution_weak": tag}
                   if (tag := attribution_weak_tag(capture)) else {}),
            },
        )
        for capture in captures
    ]
    units = build_units([*events, *capture_events])
    reference = reference_time or (
        max((u.end for u in units), default=None) or _now()
    )
    constraints = await _active_constraints(session, owner_user_id)
    # DT seeding wall: weak captures seed no personal structure.
    # Detectors run on non-weak units only, so a housemate's cue-less
    # recurring items (owner-surfaced, hedged, per DH) cannot mint a
    # person/project/routine/org structure, and weak evidence cannot
    # inflate a strong candidate's days/score. Weak units remain for
    # membership assignment to already-seeded structures, capped at
    # their ceiling there. Owner naming / grant / model walls are
    # untouched: this only governs structure seeding.
    seeding_units = [u for u in units if not u.attribution_weak]
    weak_units = [u for u in units if u.attribution_weak]
    candidates = detect_all(seeding_units) if seeding_units else []
    work_place_keys = _work_place_keys(candidates)
    claim_signals = await _load_claim_signals(session, owner_user_id)

    existing_rows = list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_user_id
            )
        )
    ).scalars().all())
    existing = {s.derivation_key: s for s in existing_rows}
    existing_by_id = {s.id: s for s in existing_rows}
    # Merge duplicate rows minted by seed drift before matching
    # candidates, so a candidate reuses the keeper, never a sibling.
    identity_index, merged_duplicates = await _reconcile_duplicate_structures(
        session, existing_rows
    )
    kind_overrides = {
        c.structure_id: (c.payload or {}).get("to_kind")
        for c in constraints
        if c.constraint_type == "not_this_kind" and c.structure_id
    }
    rename_overrides = {
        c.structure_id: (c.payload or {}).get("label")
        for c in constraints
        if c.constraint_type == "rename" and c.structure_id
    }
    ended_overrides = {
        c.structure_id: (c.payload or {}).get("ended_on")
        for c in constraints
        if c.constraint_type == "ended_on" and c.structure_id
    }
    started_overrides = {
        c.structure_id: (c.payload or {}).get("started_on")
        for c in constraints
        if c.constraint_type == "started_on" and c.structure_id
    }

    consent = await sensitive_consent(session, owner_user_id)
    from app.services.forget_tombstones import tombstone_hash, tombstoned_hashes

    forgotten = await tombstoned_hashes(
        session, owner_user_id, "structure_derivation")
    suppressed = 0
    suppressed_sensitive = 0
    touched: list[tuple[InferredStructure, Candidate]] = []
    for candidate in candidates:
        if tombstone_hash("structure_derivation", candidate.derivation_key) in forgotten:
            # Forgotten structure: same pattern must never re-derive.
            suppressed += 1
            continue
        source_kinds = anchor_source_kinds(candidate)
        if apply_claim_signals(candidate, claim_signals):
            source_kinds.add("claims")
        structure = existing.get(candidate.derivation_key)
        if structure is None:
            for key in _candidate_identity_keys(candidate):
                structure = identity_index.get(key)
                if structure is not None:
                    break
        if structure is None:
            # FG: a detector candidate restating a ratified subject
            # touches the ratified row (refreshing its evidence
            # clock) instead of minting an unratified twin that
            # decays in its place (aged c32 defect 1).
            for row in existing_rows:
                if row.kind != candidate.kind:
                    continue
                if row.state != "ratified" and not (
                        row.state == "dormant"
                        and (row.pattern or {}).get("was_ratified")):
                    continue
                if subject_match(candidate.label, row.label):
                    structure = row
                    break
        if structure is not None and structure.state == "merged":
            keeper = (
                existing_by_id.get(structure.superseded_by)
                if structure.superseded_by else None
            )
            if keeper is not None and keeper is not structure:
                structure = keeper
            elif canonical_fold_sticky(structure):
                # PR2: keeper is the canonical model proposal
                # (a card, not a structure row). Stay merged;
                # reviving here resurrects the duplicate surface.
                pass
            else:
                # Merged with no keeper on record: revive as tentative
                # rather than minting a colliding derivation key.
                structure.state = "candidate"
                structure.superseded_by = None
        # §9: reject/don't-infer is permanent. No material-new-evidence
        # re-proposal, at any confidence, from any source mix.
        suppression = _suppression_for(
            candidate, constraints, work_place_keys)
        if suppression is not None or (
            structure is not None and structure.state == "rejected"
        ):
            suppressed += 1
            if structure is not None and structure.state == "rejected":
                touched.append((structure, candidate))
            continue
        # §4: sensitive categories off by default. The deterministic
        # screen runs before persistence: no structure, claim, or label
        # in a non-consented category is created or kept unratified.
        sensitive_category = _candidate_sensitive_category(
            candidate, work_place_keys)
        if sensitive_category and not consent.get(sensitive_category):
            suppressed_sensitive += 1
            if structure is not None and structure.state not in {
                "ratified", "ended", "merged", "split",
            } and not (
                # FY: a user-ratified structure gone dormant is
                # never unratified by a screen -- silence keeps it
                # dormant (FG principle, dormant-state gap).
                structure.state == "dormant"
                and (structure.pattern or {}).get("was_ratified")
            ):
                structure.state = "withdrawn"
                if structure.label_source != "user":
                    structure.label = mechanical_place_label(
                        candidate.pattern_extra.get("place_key")
                        or candidate.derivation_key
                    )
                structure.pattern = {
                    **(structure.pattern or {}),
                    "sensitive_category": sensitive_category,
                    "sensitive_suppressed": True,
                    "withdrawn_reason": "sensitive_without_consent",
                    "withdrawn_at": _now().isoformat(),
                }
                structure.updated_at = _now()
                session.add(structure)
                await _invalidate_unratified_claim(session, structure)
            elif structure is not None:
                structure.pattern = {
                    **(structure.pattern or {}),
                    "sensitive_category": sensitive_category,
                }
                session.add(structure)
            continue

        provenance = provenance_from_units(candidate.units)
        pattern = pattern_for(candidate.units, {
            **candidate.pattern_extra,
            "seed_features": sorted(candidate.seed_features),
            "descriptive": _descriptive(pattern_for(candidate.units)),
            "provenance": provenance,
            "sensitive_category": sensitive_category,
            "consequential": is_consequential_kind(candidate.kind),
        })
        last_evidence = max(u.end for u in candidate.units)
        stale_days = (reference - last_evidence).days
        stale_threshold = _stale_threshold_days(pattern)
        staleness = min(
            1.5, max(0, stale_days - stale_threshold) / 60.0)
        # Derived claims are not an independent source kind.
        unit_source_kind_count = len(source_kinds - {"claims"})
        existence, components = score_confidence(
            candidate.kind,
            candidate.group_strengths,
            source_kind_count=unit_source_kind_count,
            contradiction=candidate.contradiction,
            staleness_penalty=staleness,
        )
        # DK: no ceiling arithmetic. Provenance / descriptive /
        # label / merge weaknesses are NAMED holds recorded on the
        # pattern + components; existence stays the honest ranking
        # score. Quality holds (descriptive-only, below-floor label)
        # keep the structure tentative below; provenance and merge
        # holds are counter-evidence on the card, not vetoes -- a
        # possible twin is a reason to ask the merge question, not
        # to suppress the structure question (audit §10).
        quality = float(candidate.pattern_extra.get("label_quality") or 0.0)
        components["label_quality"] = quality
        holds = list(evidence_holds(
            kind=candidate.kind, provenance=provenance,
            source_kind_count=unit_source_kind_count))
        if candidate.pattern_extra.get("descriptive_only"):
            holds.append("descriptive_only")
        if quality < LABEL_QUALITY_FLOOR and candidate.kind not in {
                "place", "household"}:
            holds.append("label_below_floor")
        elif quality < LABEL_GATE_MIN and candidate.kind not in {
                "place", "household"}:
            holds.append("weak_label")
        prior_adjudication = (
            (structure.pattern or {}).get("merge_adjudication")
            if structure is not None else None)
        if prior_adjudication:
            pattern["merge_adjudication"] = prior_adjudication
        if candidate.pattern_extra.get("merge_candidate") and not (
            prior_adjudication
            and prior_adjudication.get("verdict") in {"different", "conflict"}
        ):
            holds.append("merge_candidate")
        pattern["evidence_holds"] = holds
        components["evidence_holds"] = holds
        # DT ceiling, capture-derived only (not DK's general
        # provenance ceilings, which stay named holds): seeding
        # already excludes weak units, so this is defense-in-depth
        # for any candidate that nevertheless carries weak capture
        # evidence -- existence caps at the tag ceiling (<=0.69),
        # weak-only stays tentative/unasked via the hold above.
        # Owner-ratified/user-named structure is an explicit verdict
        # and is never re-capped by a weak tag.
        weak_candidate_units = [
            u for u in candidate.units if u.attribution_weak]
        if weak_candidate_units:
            ceiling = min(
                u.inference_ceiling or 0.69
                for u in weak_candidate_units)
            pattern["attribution_weak_ceiling"] = ceiling
            pattern["attribution_weak_only"] = bool(
                provenance.get("attribution_weak_only"))
            components["attribution_weak_ceiling"] = ceiling
            if structure is None or (
                structure.state not in {"ratified", "ended"}
                and structure.label_source != "user"
            ):
                existence = min(existence, ceiling)
        components["band"] = confidence_band(existence)
        pattern["propose_threshold"] = propose_threshold_for(candidate.kind)
        if structure is None:
            structure = InferredStructure(
                owner_user_id=owner_user_id,
                kind=candidate.kind,
                label=candidate.label,
                derivation_key=candidate.derivation_key,
                detector=candidate.detector,
                detector_version=DETECTOR_VERSION,
            )
            session.add(structure)
            await session.flush()
            existing[candidate.derivation_key] = structure

        # Preserve user-owned fields forever: label, kind, terminal states.
        prior_pattern = structure.pattern or {}
        for key in ("defer_count", "snooze_until", "ignore_count",
                    "quiet_list_only", "was_ratified", "ratified_at",
                    "dormant_asked_at", "dormant_ask_count",
                    "dormant_confirmed_at", "dormant_since", "auto_ratified",
                    # EB: merge_candidate was stamped by reconcile then
                    # wiped by this pattern rebuild every run, so the
                    # adjudication pair lost its mark; below-threshold
                    # dwell must likewise survive across runs.
                    "merge_candidate", "below_threshold_runs",
                    # FG: model-card provenance + twin/ended stamps
                    # survive a detector touch of the ratified row.
                    "ratified_via", "source_refs", "model_snapshot",
                    "confidence_word", "ended_announced_at",
                    "twin_merged_from", "last_evidence_derived_from",
                    "last_evidence_refreshed_from",
                    # FU: judge verdict stamp survives detector touch;
                    # without it a judge-dropped row resurrects as
                    # proposed on the next inference run.
                    "judge", "judge_drop_overridden",
                    "merged_into_label", "merged_reason"):
            if key in prior_pattern:
                pattern[key] = prior_pattern[key]
        # DZ: an LLM-adjudicated label survives re-inference (it was
        # reset to the mechanical label while label_source stayed
        # "llm", defeating the DV labelling cache and flipping the
        # circle framing on/off between runs).
        if structure.label_source == "llm":
            for key in ("model_labelling", "label_quality"):
                if key in prior_pattern:
                    pattern[key] = prior_pattern[key]
        structure.pattern = pattern
        structure.existence_confidence = existence
        structure.confidence_components = components
        structure.evidence_day_count = _distinct_days(candidate.units)
        structure.source_kinds = sorted(source_kinds)
        structure.last_evidence_at = last_evidence
        structure.detector_version = DETECTOR_VERSION
        if structure.label_source != "user" and structure.state not in {
            "ratified", "ended",
        } and not (structure.label_source == "llm"
                   and not rename_overrides.get(structure.id)):
            structure.label = rename_overrides.get(structure.id) or candidate.label
            structure.label_confidence = candidate.label_confidence
            if structure.label_source == "llm":
                structure.label_source = "mechanical"
        if kind_overrides.get(structure.id):
            structure.kind = kind_overrides[structure.id]
        elif structure.state not in {"ratified", "ended", "rejected"}:
            structure.kind = candidate.kind
        started = started_overrides.get(structure.id)
        structure.valid_from = (
            datetime.fromisoformat(started) if started
            else min(u.start for u in candidate.units)
        )
        ended = ended_overrides.get(structure.id)
        if ended:
            structure.valid_until = datetime.fromisoformat(ended)
        elif stale_days > stale_threshold and (
            structure.state in {"candidate", "proposed"}
            or (structure.state == "dormant" and not structure.entity_id)
        ):
            # Unratified stale history closes; a ratified structure gone
            # quiet is dormant, not ended — valid_until waits for the user.
            structure.valid_until = last_evidence
        elif structure.state not in {"ended"}:
            structure.valid_until = None

        # §3.3 state machine. The only transitions into "ratified" are
        # explicit user verdicts in decide_structure/_ratify, plus
        # dormant revival of a structure the user already ratified
        # (ratification survives dormancy; no re-ask). Engagement,
        # dwelling, surviving briefs, and visit counts never ratify.
        threshold = TENTATIVE_THRESHOLD
        if structure.state in {"ratified", "ended", "merged", "split"}:
            confirmed_at = _pattern_time(pattern, "dormant_confirmed_at")
            recently_confirmed = bool(
                confirmed_at
                and reference - confirmed_at < timedelta(
                    days=DORMANT_ASK_COOLDOWN_DAYS))
            if (structure.state == "ratified" and stale_days > stale_threshold
                    and not recently_confirmed):
                structure.state = "dormant"
                pattern["was_ratified"] = True
                pattern["dormant_since"] = last_evidence.isoformat()
                structure.pattern = pattern
        elif structure.state == "rejected":
            pass  # permanent; suppression above already handled re-runs
        elif canonical_fold_sticky(structure):
            # PR2: folded twin stays merged (never dormant/
            # proposed again) while the canonical proposal is
            # the facet's one surface. Evidence clock still
            # refreshes above; history is kept, not deleted.
            structure.state = "merged"
            structure.pattern = pattern
        elif structure.state == "dormant" and stale_days <= stale_threshold:
            # Evidence returned: a ratified structure revives as ratified,
            # never demoted to a fresh proposal the user must re-answer.
            # Only explicit ratification counts (was_ratified); the old
            # auto_ratified path is dead (H consent-laundering kill).
            if pattern.get("was_ratified") or (
                structure.entity_id and not pattern.get("auto_ratified")
            ):
                structure.state = "ratified"
                pattern.pop("dormant_since", None)
                structure.pattern = pattern
            else:
                structure.state = _proposed_or_candidate(
                    existence, pattern, structure)
            structure.valid_until = None
        elif stale_days > stale_threshold and structure.state in {
            "candidate", "proposed", "withdrawn", "dormant",
        }:
            # Ended-likely history: kept, valid_until set, not proposed as
            # present-tense. A new anchor forms its own candidate.
            structure.state = "dormant"
            pattern["ended_likely"] = True
            structure.pattern = pattern
        elif (pattern.get("judge") or {}).get("verdict") == "drop" \
                and structure.label_source != "user" \
                and judge_drop_overridden_by_evidence(
                    existence, _distinct_days(candidate.units),
                    stale_days, kind=structure.kind,
                    label=structure.label,
                    holds=pattern.get("evidence_holds") or (),
                    source_kinds=source_kinds,
                    descriptive_only=bool(
                        pattern.get("descriptive_only"))):
            # GH A7: judge drop vs strong fresh evidence -> ask
            # the owner, never withdraw, never ratify by silence.
            pattern["judge_drop_overridden"] = {
                "reason": "strong_fresh_structured_evidence",
                "existence": round(existence, 3),
                "evidence_days": _distinct_days(candidate.units),
                "evidence_age_days": stale_days,
            }
            pattern.pop("withdrawn_reason", None)
            pattern.pop("below_threshold_runs", None)
            structure.pattern = pattern
            structure.state = _proposed_or_candidate(
                existence, pattern, structure)
        elif (pattern.get("judge") or {}).get("verdict") == "drop" \
                and structure.label_source != "user" \
                and texture_shape(
                    structure.kind, structure.label,
                    pattern.get("evidence_holds") or (),
                    bool(pattern.get("descriptive_only"))):
            # GL sticky drop, symmetric to GC sticky keep: a
            # judge-dropped texture shape stays withdrawn on mere
            # cumulative day growth (daily texture resurrecting
            # every 2 days was c37 candidate junk + nightly
            # re-judge egress). It revives when the shape clears
            # -- model/user rename, holds clearing -- or the user
            # names it; history is kept, never deleted. Any stale
            # pre-GL override stamp is cleared so the gate cannot
            # card it.
            structure.state = "withdrawn"
            pattern["withdrawn_reason"] = "judge_drop"
            pattern.pop("judge_drop_overridden", None)
            structure.pattern = pattern
        elif (pattern.get("judge") or {}).get("verdict") == "drop" \
                and structure.label_source != "user" \
                and _distinct_days(candidate.units) <= int(
                    (pattern.get("judge") or {}).get(
                        "evidence_days") or 0) + 1:
            # FU: judge-dropped stays withdrawn until genuinely new
            # evidence (>1 new evidence day) or user naming; the
            # nightly judge re-adjudicates it then. History kept,
            # never deleted, never silently re-asked.
            structure.state = "withdrawn"
            pattern["withdrawn_reason"] = "judge_drop"
            structure.pattern = pattern
        elif existence >= threshold:
            # Proposed unless a quality hold keeps it tentative;
            # ranking + ask budget decide asking order (DK).
            pattern.pop("below_threshold_runs", None)
            pattern.pop("withdrawn_reason", None)
            structure.pattern = pattern
            structure.state = _proposed_or_candidate(
                existence, pattern, structure)
        elif structure.state == "dormant" and pattern.get("was_ratified"):
            # FY: score decay never unratifies (see sweep guard).
            structure.pattern = pattern
        else:
            structure.state = _below_floor_state(existence, pattern)
            structure.pattern = pattern
        structure.updated_at = _now()
        session.add(structure)
        await session.flush()
        touched.append((structure, candidate))

        if structure.state == "ratified":
            # Only ratified structure projects into the claim layer that
            # briefs/grants/recall read (§2). Proposed/tentative structure
            # creates no MemoryClaim at all.
            # Capture units carry capture ids, not event ids; claim
            # evidence FKs to events only.
            support_event_ids = [
                event_id for u in candidate.units for event_id in u.event_ids
                if event_id in real_event_ids
            ]
            claim = await _upsert_structure_claim(
                session, structure, support_event_ids
            )
            claim.reconciliation_status = "accepted"
            session.add(claim)
            session.add(structure)
            await session.flush()
        else:
            await _invalidate_unratified_claim(session, structure)
        await _write_evidence(session, structure, candidate)

    # Sweep pre-amendment rows the detectors no longer touch: unratified
    # claims are invalidated, non-consented sensitive unratified
    # structures are withdrawn with mechanical labels.
    touched_ids = {structure.id for structure, _candidate in touched}
    # DT retroactive: a structure seeded before this wiring whose
    # recorded evidence is entirely weak captures is weak-only --
    # demote/cap it in the sweep below instead of letting it card as
    # the owner's. Any strong evidence target (incl. a candidate
    # touched this run) keeps it out of this set; ratified/user rows
    # are skipped by the sweep's state/label guards.
    weak_capture_ids = {
        event_id for u in weak_units for event_id in u.event_ids}
    weak_only_structure_ids: set[uuid.UUID] = set()
    if weak_capture_ids and existing_rows:
        evidence_targets: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        for row in (await session.execute(
            select(StructureEvidence).where(
                col(StructureEvidence.structure_id).in_(
                    [s.id for s in existing_rows]))
        )).scalars():
            evidence_targets[row.structure_id].add(row.target_id)
        weak_only_structure_ids = {
            structure_id for structure_id, targets
            in evidence_targets.items()
            if targets and targets <= weak_capture_ids
        }
    sweep_work_place_keys = set(work_place_keys) | {
        str((s.pattern or {}).get("place_key"))
        for s in existing_rows
        if s.detector == "org_role"
        and s.kind in {"employment", "education", "client", "course"}
        and (s.pattern or {}).get("place_key")
    }
    org_label_token_sets = [
        {token for token in re.split(r"[^a-z0-9]+", label.casefold())
         if token}
        for label in (
            [c.label for c in candidates if c.detector == "org_role"]
            + [s.label for s in existing_rows if s.detector == "org_role"]
        )
    ]
    for structure in existing_rows:
        if structure.state in {"ratified", "ended", "merged", "split"}:
            continue
        if structure.state == "dormant" and (
                structure.pattern or {}).get("was_ratified"):
            # FY: dormant was-ratified rows are user verdicts in
            # abeyance, not unratified history -- the legacy/
            # sensitive sweep must not withdraw or relabel them
            # (aged A1: chess dormant d75, withdrawn d90).
            continue
        await _invalidate_unratified_claim(session, structure)
        pattern = structure.pattern or {}
        # Legacy junk sweep (c2) + DK: rows the gated detectors no
        # longer emit stay tentative with named reasons (never
        # withdrawn/deleted for label quality); saturated confidence
        # recalibrated to the honesty cap. User-named and ratified
        # rows are never touched here.
        if (
            structure.id not in touched_ids
            and structure.label_source != "user"
            and structure.state in {"proposed", "candidate"}
        ):
            # DT retroactive weak-only demotion (see above): tentative,
            # capped, stamped -- never withdrawn/deleted, and strong
            # evidence in a later run re-seeds it through detectors.
            if structure.id in weak_only_structure_ids:
                ceiling = min(
                    u.inference_ceiling or 0.69 for u in weak_units)
                structure.state = "candidate"
                structure.existence_confidence = min(
                    structure.existence_confidence, ceiling)
                holds = sorted({
                    *(pattern.get("evidence_holds") or []),
                    "attribution_weak_only"})
                structure.pattern = {
                    **pattern,
                    "attribution_weak_only": True,
                    "attribution_weak_ceiling": ceiling,
                    "evidence_holds": holds,
                    "proposal_holds": ["attribution_weak_only"],
                }
                structure.confidence_components = {
                    **(structure.confidence_components or {}),
                    "attribution_weak_ceiling": ceiling,
                    "evidence_holds": holds,
                }
                structure.updated_at = _now()
                session.add(structure)
                # No continue: sensitive sweep below must still run;
                # refresh the local pattern so later spreads keep
                # the weak stamp.
                pattern = structure.pattern
            # A junk project minted before its org anchor formed
            # ("Mary"/"Hospital" before St. Mary Hospital employment)
            # is superseded once the org exists; left alone it stays
            # proposed and consumes the ask budget. Ratified rows
            # are never touched (sweep skips them above).
            if structure.detector == "project":
                anchor_words = set(str(
                    pattern.get("anchor_phrase")
                    or pattern.get("anchor_token") or ""
                ).split())
                if anchor_words and len(anchor_words) <= 3 and any(
                    _is_org_echo(anchor_words, org_tokens)
                    for org_tokens in org_label_token_sets
                ):
                    # BO + DK: org-echo is similarity, not identity.
                    # Mark a merge candidate (named hold); nightly
                    # adjudication decides. No tentative cap, no
                    # existence clamp, never a silent withdraw.
                    structure.pattern = {
                        **pattern,
                        "merge_candidate": {
                            "reason": "org_name_echo",
                            "with_detector": "org_role",
                        },
                    }
                    structure.updated_at = _now()
                    session.add(structure)
                    continue
                # Clip-title junk minted before lane AQ ("Bring",
                # "Submit", "Night" as projects): a single
                # administrative/imperative token is never a project.
                if len(anchor_words) == 1 and (
                    next(iter(anchor_words)) in PHRASE_JUNK_WORDS
                ):
                    structure.state = "candidate"
                    structure.existence_confidence = min(
                        structure.existence_confidence, EXISTENCE_CAP)
                    structure.pattern = {
                        **pattern, "junk_token_swept": True,
                        "proposal_holds": ["label_below_floor"]}
                    structure.updated_at = _now()
                    session.add(structure)
                    continue
            quality = pattern.get("label_quality")
            if quality is None:
                quality = label_text_quality(structure.kind, structure.label)
            quality = float(quality)
            if quality < LABEL_QUALITY_FLOOR:
                # DK: tentative + reason, never withdrawn/deleted.
                structure.state = "candidate"
                structure.existence_confidence = min(
                    structure.existence_confidence, EXISTENCE_CAP)
                structure.pattern = {
                    **pattern,
                    "label_quality": quality,
                    "label_quality_swept": True,
                    "proposal_holds": ["label_below_floor"],
                }
                structure.updated_at = _now()
                session.add(structure)
                continue
            if structure.existence_confidence > EXISTENCE_CAP:
                structure.existence_confidence = EXISTENCE_CAP
                structure.confidence_components = {
                    **(structure.confidence_components or {}),
                    "existence_cap": EXISTENCE_CAP,
                }
                session.add(structure)
            # DK: weak-but-real labels stay proposed (ranked, hedged
            # phrasing); the 0.55 demotion + 0.69 clamp are gone.
            if quality < LABEL_GATE_MIN:
                structure.pattern = {**pattern, "label_quality": quality}
                structure.updated_at = _now()
                session.add(structure)
        # EB: touched structures already passed the candidate screen
        # this run, with richer context (work anchors, ambient titles
        # capped, person exemption). Re-screening them here from
        # stored top_tokens used different inputs and could withdraw
        # a structure proposed minutes earlier in the same run and
        # destroy its label -- propose/withdraw churn. The sweep is
        # for rows the detectors no longer touch.
        if structure.id in touched_ids:
            continue
        category = _structure_sensitive_category(
            structure, sweep_work_place_keys)
        if category and not consent.get(category):
            structure.state = "withdrawn"
            if structure.label_source != "user":
                structure.label = mechanical_place_label(
                    str(pattern.get("place_key") or structure.derivation_key)
                )
            structure.pattern = {
                **pattern, "sensitive_category": category,
                "sensitive_suppressed": True,
                "withdrawn_reason": "sensitive_without_consent",
                "withdrawn_at": _now().isoformat(),
            }
            structure.updated_at = _now()
            session.add(structure)
    await session.flush()
    # FG backfill (aged c32 defect 1): legacy/model-layer ratified
    # rows with a NULL evidence clock are immortal -- the dormant
    # sweep below keys on last_evidence_at and never fires, and the
    # brief freshness gate passes them forever. Derive the clock
    # honestly, labelled: latest evidence row, else the ratification
    # stamp, else row creation. Never "now": backfilling with today
    # would grant another silent 45 days.
    null_clock = [
        s for s in existing_rows
        if s.state in {"ratified", "dormant"}
        and s.last_evidence_at is None
        and (s.state == "ratified"
             or (s.pattern or {}).get("was_ratified"))
    ]
    if null_clock:
        evidence_max: dict[uuid.UUID, datetime] = {}
        for row in (await session.execute(
            select(StructureEvidence).where(
                col(StructureEvidence.structure_id).in_(
                    [s.id for s in null_clock]))
        )).scalars():
            prior = evidence_max.get(row.structure_id)
            if prior is None or row.occurred_at > prior:
                evidence_max[row.structure_id] = row.occurred_at
        for structure in null_clock:
            derived = evidence_max.get(structure.id)
            source = "evidence_rows"
            if derived is None:
                derived = _pattern_time(
                    structure.pattern or {}, "ratified_at")
                source = "ratified_at"
            if derived is None:
                derived = structure.created_at
                source = "created_at"
            if derived is None:
                continue
            structure.last_evidence_at = derived
            structure.pattern = {
                **(structure.pattern or {}),
                "last_evidence_derived_from": source,
            }
            structure.updated_at = _now()
            session.add(structure)
        await session.flush()
    # FG tombstone sweep (aged c32 defect 2): a proposed twin minted
    # before the rejection (or by a detector the candidate loop no
    # longer emits) is withdrawn with a named reason and its pending
    # card retired -- visible in history, never silently deleted,
    # and never left pending for the user to re-answer.
    tombstone_labels = [
        str((c.payload or {}).get("label"))
        for c in constraints
        if c.constraint_type == "not_a_structure"
        and (c.payload or {}).get("label")
    ]
    tombstone_withdrawn = 0
    if tombstone_labels:
        withdrawn_ids = []
        for structure in existing_rows:
            if structure.state not in {"candidate", "proposed"}:
                continue
            if not any(subject_match(structure.label, label)
                       for label in tombstone_labels):
                continue
            structure.state = "withdrawn"
            structure.pattern = {
                **(structure.pattern or {}),
                "withdrawn_reason": "rejection_tombstone",
                "withdrawn_at": _now().isoformat(),
                "re_evidence_threshold": "none_user_revocation_only",
            }
            structure.updated_at = _now()
            session.add(structure)
            await _invalidate_unratified_claim(session, structure)
            withdrawn_ids.append(structure.id)
            tombstone_withdrawn += 1
        if withdrawn_ids:
            for item in (await session.execute(
                select(ReviewItem).where(
                    ReviewItem.user_id == owner_user_id,
                    ReviewItem.kind == "inferred_structure",
                    ReviewItem.status == "pending",
                    col(ReviewItem.source_id).in_(withdrawn_ids),
                )
            )).scalars():
                item.status = "dismissed"
                item.decided_at = _now()
                item.updated_at = _now()
                item.payload = {
                    **(item.payload or {}),
                    "retired_reason": "rejection_tombstone",
                }
                session.add(item)
            await session.flush()
    # FI evidence-clock maintenance (aged c33 defect 1): FG refreshed
    # a ratified row's clock only when a detector candidate restated
    # its subject or a dormant twin merged. The live anchor's refresh
    # evidence is email clips the detectors never propose from
    # (candidates=0 on the aged shape; the model layer created the
    # row), so its clock froze at ratification evidence and decay
    # took the live structure with the ended one. Maintenance is
    # deterministic enforcement, not judgment: the latest owner/self
    # evidence whose tokens contain the ratified label's subject
    # tokens advances the clock (forward only). Closure-governed
    # mentions ("Robotics Build is cancelled") are not signs of
    # life; weak-attribution captures and automated units never
    # refresh; a dormant was-ratified row with fresh evidence
    # revives as ratified (ratification survives dormancy) and its
    # dormant-reask card retires -- evidence answered the ask.
    evidence_clock_refreshed = 0
    evidence_clock_revived = 0
    _maintained = [
        s for s in existing_rows
        if s.state == "ratified" or (
            s.state == "dormant"
            and (s.pattern or {}).get("was_ratified"))
    ]
    if _maintained:
        from app.services.inbox import closure_candidate
        from app.services.shared_device import attribution_weak_tag

        _evidence: list[tuple[datetime, frozenset[str], list[str]]] = []
        for capture in captures:
            if attribution_weak_tag(capture):
                continue
            text = capture.text_content or ""
            _evidence.append((
                capture.captured_at,
                subject_tokens(f"{capture.intent or ''} {text}"),
                [text, capture.intent or ""],
            ))
        for unit in seeding_units:
            if unit.automated:
                continue
            _evidence.append((
                unit.end,
                subject_tokens(" ".join(
                    [*unit.titles, *sorted(unit.people)])),
                list(unit.titles),
            ))
        _horizon = reference + timedelta(days=1)
        _revived_ids: list[uuid.UUID] = []
        for structure in _maintained:
            label_tokens = subject_tokens(structure.label)
            if len(label_tokens) < 2 and not (
                    len(label_tokens) == 1
                    and len(next(iter(label_tokens))) >= 6):
                continue
            latest: datetime | None = None
            mention_days: set = set()
            for when, tokens, texts in _evidence:
                if when > _horizon or not label_tokens <= tokens:
                    continue
                if any(
                        (closure := closure_candidate(text)) is not None
                        and subject_match(closure[1], structure.label)
                        for text in texts if text):
                    continue
                mention_days.add(when.date())
                if when > (structure.last_evidence_at
                           or datetime.min) and (
                        latest is None or when > latest):
                    latest = when
            # FY cadence derivation (aged A1): a model-minted
            # ratified row carries no cadence pattern, so decay
            # used the flat 45d threshold and a weekly routine
            # stayed present-tense to d60+ (reference = latest
            # evidence in sparse lives). Derive cadence from the
            # same mention days maintenance already scans --
            # distinct days + mean gap, pattern_for's definition --
            # only when no detector pattern exists.
            _pattern = dict(structure.pattern or {})
            if len(mention_days) >= 4 and not _pattern.get(
                    "cadence_days"):
                _days = sorted(mention_days)
                _span = max(1, (_days[-1] - _days[0]).days)
                _pattern["cadence_days"] = round(
                    _span / max(1, len(_days) - 1), 3)
                _pattern["distinct_days"] = len(_days)
                _pattern["cadence_derived_from"] = "evidence_maintenance"
                structure.pattern = _pattern
                session.add(structure)
            if latest is None:
                continue
            structure.last_evidence_at = latest
            pattern = {
                **(structure.pattern or {}),
                "last_evidence_refreshed_from": "evidence_maintenance",
            }
            evidence_clock_refreshed += 1
            if structure.state == "dormant":
                if (reference - latest).days <= \
                        _stale_threshold_days(pattern):
                    structure.state = "ratified"
                    pattern.pop("dormant_since", None)
                    pattern.pop("ended_likely", None)
                    _revived_ids.append(structure.id)
                    evidence_clock_revived += 1
                else:
                    pattern["dormant_since"] = latest.isoformat()
            structure.pattern = pattern
            structure.updated_at = _now()
            session.add(structure)
        if _revived_ids:
            for item in (await session.execute(select(ReviewItem).where(
                ReviewItem.user_id == owner_user_id,
                ReviewItem.kind == "inferred_structure",
                ReviewItem.status == "pending",
                col(ReviewItem.source_id).in_(_revived_ids),
            ))).scalars():
                if (item.payload or {}).get("ask_class") \
                        != "dormant_reask":
                    continue
                item.status = "dismissed"
                item.decided_at = _now()
                item.updated_at = _now()
                item.payload = {
                    **(item.payload or {}),
                    "retired_reason": "evidence_returned",
                }
                session.add(item)
        if evidence_clock_refreshed:
            await session.flush()
    # Sweep: a ratified structure whose candidate no longer forms (or with
    # no units at all in this pass) still goes dormant on schedule; the
    # nightly reference_time is what makes staleness real. The
    # transition is honest/visible: state dormant (not ended, not
    # deleted), was_ratified kept, and surface_dormant_asks below
    # asks "Still at X?" -- silence keeps it dormant, it does not
    # unratify or end it.
    ratified_dormant_transitioned = 0
    for structure in list(existing.values()):
        if structure.state != "ratified" or not structure.last_evidence_at:
            continue
        pattern = dict(structure.pattern or {})
        if (reference - structure.last_evidence_at).days <= \
                _stale_threshold_days(pattern):
            continue
        confirmed_at = _pattern_time(pattern, "dormant_confirmed_at")
        if confirmed_at and reference - confirmed_at < timedelta(
                days=DORMANT_ASK_COOLDOWN_DAYS):
            continue
        structure.state = "dormant"
        pattern["was_ratified"] = True
        pattern["dormant_since"] = structure.last_evidence_at.isoformat()
        structure.pattern = pattern
        structure.updated_at = _now()
        session.add(structure)
        ratified_dormant_transitioned += 1
    await session.flush()
    await _assign_memberships(session, owner_user_id, units, constraints)
    # DZ: heal legacy ratified multi-person rows (any label_source)
    # into distinct-member groupings; idempotent, no re-ratify.
    repaired_circles = await repair_ratified_circles(session, owner_user_id)
    # GK: pile facets minted/ratified before the wall (or via a
    # lane that missed it) demote + un-name before anything
    # surfaces this run; claiming the pile lifts the wall.
    from app.services.shared_device import demote_held_pile_facets

    held_pile_demoted = await demote_held_pile_facets(
        session, owner_user_id)
    pending_cards = await surface_proposals(
        session, owner_user_id, labeller=labeller)
    dormant_asks = await surface_dormant_asks(
        session, owner_user_id, reference_time=reference)
    await session.flush()
    all_structures = list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_user_id
            )
        )
    ).scalars().all())
    by_state = Counter(s.state for s in all_structures)
    by_kind = Counter(s.kind for s in all_structures)
    return {
        "units": len(units),
        "seeding_units": len(seeding_units),
        "attribution_weak_units": len(weak_units),
        "candidates": len(candidates),
        "suppressed_by_correction": suppressed,
        "suppressed_sensitive": suppressed_sensitive,
        "merged_duplicates": merged_duplicates,
        "repaired_circles": repaired_circles,
        "structures": len(all_structures),
        "by_state": dict(by_state),
        "by_kind": dict(by_kind),
        "inbox_pending": pending_cards + dormant_asks,
        "dormant_asks_surfaced": dormant_asks,
        "ratified_dormant_transitioned": ratified_dormant_transitioned,
        "rejection_tombstone_withdrawn": tombstone_withdrawn,
        "evidence_clock_refreshed": evidence_clock_refreshed,
        "evidence_clock_revived": evidence_clock_revived,
        "held_pile_facets_demoted": held_pile_demoted,
        "claim_signals": len(claim_signals),
        "reference_time": reference.isoformat(),
        "detector_version": DETECTOR_VERSION,
    }


async def _write_evidence(
    session: AsyncSession, structure: InferredStructure, candidate: Candidate
) -> None:
    existing = {
        (row.target_type, row.target_id, row.role, row.signal_group): row
        for row in (
            await session.execute(
                select(StructureEvidence).where(
                    StructureEvidence.structure_id == structure.id
                )
            )
        ).scalars().all()
    }
    # Per-source-per-day cap at scoring time: one counted row per day per
    # signal group carries weight; the rest are kept for audit at weight 0.
    counted_days: set[tuple[str, str]] = set()
    group = {
        "place": "place_dwell", "routine": "schedule", "project": "lexical",
        "person": "people", "person_circle": "people", "org_role": "schedule",
    }.get(candidate.detector, "schedule")
    if candidate.pattern_extra.get("anchor_domain"):
        group = "email_domain"
    per_day_weight = round(
        (structure.confidence_components.get(group, 0.0))
        / max(1, structure.evidence_day_count),
        4,
    )
    for unit in candidate.units:
        day_key = (group, unit.day)
        weight = 0.0 if day_key in counted_days else per_day_weight
        counted_days.add(day_key)
        key = (unit.target_type, unit.target_id, "support", group)
        row = existing.get(key)
        detail = {
            "place_key": unit.place_key,
            "apps": unit.top(unit.apps, 3),
            "domains": unit.top(unit.domains, 3),
            "titles": unit.titles[:2],
            "source_kinds": sorted(unit.source_kinds),
        }
        if row is None:
            row = StructureEvidence(
                structure_id=structure.id,
                target_type=unit.target_type,
                target_id=unit.target_id,
                role="support",
                signal_group=group,
                weight=weight,
                detail=detail,
                occurred_at=unit.start,
            )
        else:
            row.weight = weight
            row.detail = detail
            row.occurred_at = unit.start
        session.add(row)
    # Claims signal group rows; stale ones (claim rejected/superseded since
    # the last run) are removed so evidence never cites a dead claim.
    live_claim_keys = set()
    for claim_row in candidate.claim_evidence:
        key = ("claim", claim_row["claim_id"], claim_row["role"], "claims")
        live_claim_keys.add(key)
        row = existing.get(key)
        if row is None:
            row = StructureEvidence(
                structure_id=structure.id,
                target_type="claim",
                target_id=claim_row["claim_id"],
                role=claim_row["role"],
                signal_group="claims",
                weight=claim_row["weight"],
                detail=claim_row["detail"],
                occurred_at=claim_row["occurred_at"],
            )
        else:
            row.weight = claim_row["weight"]
            row.detail = claim_row["detail"]
            row.occurred_at = claim_row["occurred_at"]
        session.add(row)
    for key, row in existing.items():
        if key[3] == "claims" and key not in live_claim_keys:
            await session.delete(row)
    await session.flush()


async def _assign_memberships(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    units: list[UnitFeatures],
    constraints: list[UserConstraint],
) -> None:
    structures = list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_user_id,
                col(InferredStructure.state).in_(
                    ("candidate", "proposed", "ratified", "dormant", "ended")
                ),
            )
        )
    ).scalars().all())
    if not structures or not units:
        return
    pins: dict[tuple[uuid.UUID, uuid.UUID], float] = {}
    feature_overrides: dict[uuid.UUID, set[str]] = defaultdict(set)
    for constraint in constraints:
        if constraint.constraint_type in {"pin_membership", "exclude_membership"} \
                and constraint.structure_id and constraint.target_id:
            pins[(constraint.structure_id, constraint.target_id)] = float(
                (constraint.payload or {}).get(
                    "p", 1.0 if constraint.constraint_type == "pin_membership" else 0.0
                )
            )
        if constraint.constraint_type == "feature_override" and constraint.structure_id:
            feature = str((constraint.payload or {}).get("feature") or "")
            # "app=Slack" / "token=slack" / bare feature name.
            feature_overrides[constraint.structure_id].add(
                feature.split("=", 1)[-1].casefold()
            )

    # Score every unit against every structure pattern, then apply the
    # margin rule among competing kinds: if the top two are within 0.15,
    # both cap at ambiguous — never force a winner. Place/person/project
    # legitimately co-occur with a job, so they do not compete.
    scored: dict[tuple[uuid.UUID, uuid.UUID], tuple[float, dict, UnitFeatures]] = {}
    per_unit: dict[uuid.UUID, list[tuple[float, InferredStructure]]] = defaultdict(list)
    for structure in structures:
        for unit in units:
            p, components = score_membership(
                unit, structure.pattern or {}, structure.kind,
                excluded_features=feature_overrides.get(structure.id),
            )
            if structure.valid_until and unit.start > structure.valid_until \
                    and structure.state == "ended":
                p = 0.0
            # DT: weak capture may support an already-seeded
            # structure only up to its ceiling (<=0.69); it seeds
            # nothing (detectors never saw it) and its membership
            # is never certain. An explicit user pin below outranks
            # the tag, as owner correction clears it.
            if unit.attribution_weak:
                ceiling = unit.inference_ceiling or 0.69
                if p > ceiling:
                    p = ceiling
                components = {
                    **components,
                    "attribution_weak": True,
                    "inference_ceiling": ceiling,
                }
            scored[(structure.id, unit.target_id)] = (p, components, unit)
            # BO: a merge-candidate weaker twin does not compete with
            # its keeper in the margin rule — it is the same evidence
            # pending adjudication, and capping both at ambiguous
            # would zero the keeper's certain time. It re-enters
            # competition only if adjudicated different.
            if structure.kind in COMPETING_KINDS and p >= 0.35 and not (
                (structure.pattern or {}).get("merge_candidate")
                and not ((structure.pattern or {})
                         .get("merge_adjudication") or {})
                .get("verdict") == "different"
            ):
                per_unit[unit.target_id].append((p, structure))
    for target_id, entries in per_unit.items():
        if len(entries) < 2:
            continue
        entries.sort(key=lambda item: -item[0])
        if entries[0][0] - entries[1][0] < 0.15:
            for _p, structure in entries[:2]:
                key = (structure.id, target_id)
                p, components, unit = scored[key]
                scored[key] = (
                    min(p, 0.79), {**components, "margin_capped": True}, unit)

    existing = {
        (row.structure_id, row.target_type, row.target_id): row
        for row in (
            await session.execute(
                select(MembershipAssignment).where(
                    MembershipAssignment.owner_user_id == owner_user_id
                )
            )
        ).scalars().all()
    }
    for structure in structures:
        for unit in units:
            p, components, _unit = scored[(structure.id, unit.target_id)]
            pin = pins.get((structure.id, unit.target_id))
            origin = "inferred"
            if pin is not None:
                p = pin
                origin = "user_pin" if pin >= 0.5 else "user_exclude"
                components = {**components, "pinned": True}
            key = (structure.id, unit.target_type, unit.target_id)
            row = existing.get(key)
            if p < 0.35 and pin is None:
                if row is not None and row.origin == "inferred":
                    await session.delete(row)
                continue
            derivation_key = (
                f"inference:membership:{structure.derivation_key}:{unit.target_id}"
            )
            if row is None:
                row = MembershipAssignment(
                    owner_user_id=owner_user_id,
                    structure_id=structure.id,
                    target_type=unit.target_type,
                    target_id=unit.target_id,
                    start_time=unit.start,
                    end_time=unit.end,
                    p=p,
                    band=band_for(p),
                    origin=origin,
                    method="inference",
                    method_version=DETECTOR_VERSION,
                    components=components,
                    derivation_key=derivation_key,
                )
            else:
                row.start_time = unit.start
                row.end_time = unit.end
                row.p = p
                row.band = band_for(p)
                row.origin = origin
                row.components = {**components, "is_calendar": unit.is_calendar}
                row.updated_at = _now()
            if row.components.get("is_calendar") is None:
                row.components = {**row.components, "is_calendar": unit.is_calendar}
            session.add(row)
    await session.flush()



# --------------------------------------------------------------------------
# Decisions: ratify / correct / reject / defer — corrections are constraints
# --------------------------------------------------------------------------

DECISION_ALIASES = {
    "accept": "ratify", "ratify": "ratify", "confirm": "ratify",
    "reject": "not_real", "not_real": "not_real",
    "defer": "defer", "not_now": "defer", "dismiss": "defer",
    "rename": "rename", "wrong_kind": "wrong_kind",
    "merge": "merge", "split": "split", "end": "end", "ended": "end",
    # DO split/undo: unmerge a merged structure, split a circle
    # back to distinct members (undo its ratification projection).
    "unmerge": "unmerge", "undo_merge": "unmerge",
    "split_members": "split_members", "split_circle": "split_members",
    # §6.3 choice verdicts: choose:<kind> taps the label, cluster_only
    # ratifies the cluster with kind open, dont_infer_kind teaches a
    # category boundary (§4.3).
    "cluster_only": "cluster_only",
    "dont_infer_kind": "dont_infer_kind",
    "don't_infer_kind": "dont_infer_kind",
    "still_there": "still_there", "still_at": "still_there",
}


async def get_structure(
    session: AsyncSession, owner_user_id: uuid.UUID, structure_id: uuid.UUID
) -> InferredStructure | None:
    structure = await session.get(InferredStructure, structure_id)
    if structure is None or structure.owner_user_id != owner_user_id:
        return None
    return structure


def _distinct_member_identities(structure: InferredStructure) -> list[str]:
    pattern = structure.pattern or {}
    members: list[str] = []
    for raw in pattern.get("people") or []:
        member = str(raw).strip()
        if member and member not in members:
            members.append(member)
    return members


# DZ: kinds whose label enumerating several people is a grouping,
# never a single identity. An org/project label naming people
# ("Maya Dev, Priya N" as a client) is not a person identity and is
# out of scope; a circle detector row is in scope whatever kind a
# later conversion left on it.
_MULTI_PERSON_LABEL_KINDS = frozenset({
    "person", "person_circle", "recurring_context", "household",
})


def _circle_members(structure: InferredStructure) -> list[str]:
    """Distinct member identities, from pattern or the label itself.

    DO read only pattern.people, so a label-only enumeration (LLM
    label, pattern lost in a conversion, model-layer card) carried
    no members and ratified as one person. The label is evidence
    too, regardless of label_source.
    """
    members = _distinct_member_identities(structure)
    if len(members) > 1:
        return members
    if structure.kind in _MULTI_PERSON_LABEL_KINDS \
            or structure.detector == "person_circle":
        enumerated = label_enumerated_people(structure.label)
        if len(enumerated) > 1:
            return [f"name:{person}" for person in enumerated]
    return members


def _is_multi_person(structure: InferredStructure) -> bool:
    return len(_circle_members(structure)) > 1


def _circle_display_label(structure: InferredStructure) -> str:
    """Grouping-framed label: a bare name list never stands alone."""
    label = " ".join(str(structure.label or "").split())
    if len(label_enumerated_people(label)) > 1 and not label.casefold(
    ).startswith(("circle:", "group:")):
        return f"Circle: {label}"
    return label


def _assert_ratifiable_kind(
        structure: InferredStructure, target_kind: str) -> None:
    """DZ wall, checked before any mutation in decide paths."""
    if target_kind != "person_circle" and _is_multi_person(structure):
        raise ValueError(
            "multi-person structure can only ratify as a "
            "person_circle grouping with distinct members; "
            "ratifying it as a single identity would silently merge "
            "them -- an explicit merge decision is required")


async def _link_circle_members(
        session: AsyncSession, structure: InferredStructure,
        members: list[str]) -> None:
    """member_of links for exact existing person entities only.

    Exact identity = same canonical name key or same email external
    identity. Similarity/co-membership mints nothing and merges
    nobody (DO); unknown handles stay member strings on the circle.
    """
    if not members:
        return
    name_keys = {_canonical_person(m.removeprefix("name:"))
                 for m in members if "@" not in m}
    emails = {m.casefold() for m in members if "@" in m}
    people = list((await session.execute(select(Entity).where(
        Entity.owner_user_id == structure.owner_user_id,
        Entity.entity_type == "person",
        col(Entity.is_superseded).is_(False),
    ))).scalars())
    for person in people:
        exact = (person.canonical_key in name_keys
                 or (person.external_identity or "").casefold() in emails)
        if not exact or person.id == structure.entity_id:
            continue
        existing = (await session.execute(select(Relation).where(
            Relation.owner_user_id == structure.owner_user_id,
            Relation.subject_id == person.id,
            Relation.predicate == "member_of",
            Relation.object_id == structure.entity_id,
            col(Relation.is_superseded).is_(False),
        ))).scalars().first()
        if existing is None:
            session.add(Relation(
                owner_user_id=structure.owner_user_id,
                subject_id=person.id, subject_type="entity",
                predicate="member_of", object_id=structure.entity_id,
                object_type="entity", confidence=structure.existence_confidence,
                extractor="inference", extraction_version=DETECTOR_VERSION,
                data={"structure_id": str(structure.id),
                      "identity_merge": False},
            ))
    await session.flush()


async def _repair_circle_projection(
        session: AsyncSession, structure: InferredStructure,
        members: list[str]) -> Entity:
    """Ensure the structure projects as a distinct-member grouping.

    DZ legacy repair: pre-DO/DZ ratified circles may project as a
    concept/household/person entity named with the bare member list
    (DO only repaired concept + data.kind == person_circle on
    re-ratify). A projection entity (inferred_ratified, or named
    exactly as the structure) converts in place; a real person/other
    entity is detached untouched and a fresh grouping minted --
    repair never merges or supersedes a member.
    """
    structure.label = _circle_display_label(structure)
    pattern = dict(structure.pattern or {})
    if len(members) > 1:
        pattern["people"] = members
        structure.pattern = pattern
    entity = None
    if structure.entity_id:
        entity = await session.get(Entity, structure.entity_id)
    if entity is not None and entity.entity_type != "person_circle":
        data = entity.data or {}
        is_projection = (
            data.get("source") == "inferred_ratified"
            or str(data.get("structure_id") or "") == str(structure.id)
            or entity.name == structure.label
            or entity.canonical_key in {
                _canonical_key(structure.label),
                _canonical_key(_circle_display_label(structure))})
        if not is_projection:
            entity = None  # detach; the real entity stays untouched
            structure.entity_id = None
    if entity is None:
        entity = Entity(
            owner_user_id=structure.owner_user_id,
            entity_type="person_circle",
            name=structure.label,
            canonical_key=_canonical_key(structure.label) or None,
            data={"source": "inferred_ratified",
                  "structure_id": str(structure.id),
                  "kind": "person_circle"},
            confidence=structure.existence_confidence,
        )
        session.add(entity)
        await session.flush()
        structure.entity_id = entity.id
    entity.entity_type = "person_circle"
    entity.name = structure.label
    entity.canonical_key = _canonical_key(structure.label) or None
    entity.is_superseded = False
    entity.data = {**(entity.data or {}),
                   "source": (entity.data or {}).get(
                       "source", "inferred_ratified"),
                   "structure_id": str(structure.id),
                   "kind": "person_circle",
                   "members": members, "members_distinct": True,
                   "identity_merge": False}
    session.add(entity)
    session.add(structure)
    await session.flush()
    await _link_circle_members(session, structure, members)
    return entity


async def repair_ratified_circles(
        session: AsyncSession, owner_user_id: uuid.UUID) -> int:
    """Repair existing ratified multi-person rows in place (DZ).

    Rows ratified before the wall (any label_source) as a person /
    recurring_context / household / concept identity, or as a circle
    whose entity lost the grouping framing, become person_circle
    groupings with distinct members. Idempotent; returns the number
    of rows changed. Wired into run_inference and account import so
    legacy/imported DBs heal without a re-ratify.
    """
    rows = list((await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == owner_user_id,
        col(InferredStructure.state).in_(
            ["ratified", "dormant", "ended"]),
    ))).scalars())
    repaired = 0
    for structure in rows:
        if not _is_multi_person(structure):
            continue
        members = _circle_members(structure)
        entity = await session.get(Entity, structure.entity_id) \
            if structure.entity_id else None
        already = (
            structure.kind == "person_circle"
            and entity is not None
            and entity.entity_type == "person_circle"
            and entity.name == _circle_display_label(structure)
            and (entity.data or {}).get("members") == members
            and (entity.data or {}).get("members_distinct") is True
            and (entity.data or {}).get("identity_merge") is False)
        if already:
            continue
        structure.kind = "person_circle"
        await _repair_circle_projection(session, structure, members)
        if structure.claim_id:
            claim = await session.get(MemoryClaim, structure.claim_id)
            if claim is not None:
                claim.predicate = "member_of"
                claim.object_entity_id = structure.entity_id
                claim.value = {**(claim.value or {}),
                               "label": structure.label,
                               "kind": "person_circle"}
                session.add(claim)
        structure.updated_at = _now()
        session.add(structure)
        repaired += 1
    if repaired:
        await session.flush()
    return repaired


async def _project_life_area(
        session: AsyncSession, structure: InferredStructure) -> None:
    """Mint/reuse the LifeArea for a ratified life-area-kind structure.

    EB duplicate-area wall (c27 p2: two active "Sunshine Daycare"
    areas): slug was ``<label>-<structure-id8>`` with no same-name
    check, so every ratified same-label structure minted a lookalike
    area. Now:
    - exact identity (the existing area's structure shares an exact
      identity key with this one) reuses that area -- same structure
      identity, dedupe, not a merge of distinct things;
    - same normalized name without exact identity still mints (never
      silently merge distinct same-name orgs), stamps both areas
      ``duplicate_name`` and raises ONE idempotent owner merge
      proposal card (structure_merge, user decides; reject records
      known-different and the pair is never re-asked).
    """
    slug_base = _slugify(structure.label)
    slug = f"{slug_base or 'structure'}-{str(structure.id)[:8]}"
    existing_areas = list((await session.execute(
        select(LifeArea).where(
            LifeArea.user_id == structure.owner_user_id,
            col(LifeArea.is_active).is_(True),
        ))).scalars())
    same_name = [
        area for area in existing_areas
        if _normalized_label(area.name)
        and _normalized_label(area.name) == _normalized_label(structure.label)
        and str((area.definition or {}).get("structure_id") or "")
        != str(structure.id)
    ]
    my_keys = _structure_identity_keys(structure)
    for area in same_name:
        other_id = (area.definition or {}).get("structure_id")
        if not other_id:
            continue
        try:
            other = await session.get(
                InferredStructure, uuid.UUID(str(other_id)))
        except (ValueError, TypeError):
            other = None
        if other is not None and other.owner_user_id \
                == structure.owner_user_id \
                and my_keys & _structure_identity_keys(other):
            structure.life_area_id = area.id
            return
    area = LifeArea(
        user_id=structure.owner_user_id,
        slug=slug,
        name=structure.label,
        description=f"Inferred {structure.kind}, ratified by you.",
        definition={"source": "inferred_ratified",
                    "structure_id": str(structure.id),
                    "kind": structure.kind},
        is_active=True,
    )
    session.add(area)
    await session.flush()
    structure.life_area_id = area.id
    if not same_name:
        return
    twin = same_name[0]
    stamp = {
        "with_area_id": str(twin.id),
        "with_structure_id": (twin.definition or {}).get("structure_id"),
        "reason": "same_name",
        "status": "proposal_open",
    }
    area.definition = {**(area.definition or {}),
                       "duplicate_name": stamp}
    twin.definition = {
        **(twin.definition or {}),
        "duplicate_name": {
            "with_area_id": str(area.id),
            "with_structure_id": str(structure.id),
            "reason": "same_name", "status": "proposal_open"}}
    session.add(area)
    session.add(twin)
    other_id = (twin.definition or {}).get("structure_id")
    if not other_id:
        return  # user-created area: stamped owner-visible, no pair card
    try:
        other = await session.get(
            InferredStructure, uuid.UUID(str(other_id)))
    except (ValueError, TypeError):
        return
    if other is None or other.owner_user_id != structure.owner_user_id:
        return
    if _is_multi_person(structure) or _is_multi_person(other):
        # I28 (DZ x EB): duplicate name stays stamped owner-visible,
        # but no merge card against a multi-person side -- accepting
        # "are these areas the same" must not identity-merge the
        # circle members into the other kind.
        return
    from app.services.merge_adjudication import (
        known_different_keys,
        pair_key,
    )

    key = pair_key("structure", structure.id, other.id)
    if key in await known_different_keys(
            session, structure.owner_user_id):
        return  # owner/model already said different; never re-ask
    source_id = uuid.uuid5(
        uuid.NAMESPACE_URL, f"life-area-duplicate:{key}")
    existing_card = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == structure.owner_user_id,
        ReviewItem.source_type == "life_area_duplicate",
        ReviewItem.source_id == source_id))).scalars().first()
    if existing_card is not None:
        return
    # EC: adjudication may already have carded this unordered pair
    # (c28 p2 double-carded "Sunshine Daycare"); one decision card.
    pair_ids = {str(structure.id), str(other.id)}
    siblings = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == structure.owner_user_id,
        col(ReviewItem.kind).in_(
            ["structure_merge", "identity_conflict"])))).scalars())
    if any({str((c.payload or {}).get("left_id")),
            str((c.payload or {}).get("right_id"))} == pair_ids
           for c in siblings):
        return
    # EY cluster convergence: a pending merge card already asks
    # about one of these structures; account this pair there.
    from app.services.merge_adjudication import (
        _card_side_ids,
        stamp_cluster_pair,
    )

    for sibling in siblings:
        if sibling.status == "pending" \
                and _card_side_ids(sibling) & pair_ids:
            stamp_cluster_pair(
                sibling, key=key,
                payload={"left_id": str(other.id),
                         "right_id": str(structure.id),
                         "left_label": other.label,
                         "right_label": structure.label,
                         "reason": "same_name_life_area",
                         "similarity": 0.8})
            session.add(sibling)
            await session.flush()
            return
    item = ReviewItem(
        user_id=structure.owner_user_id, kind="structure_merge",
        source_type="life_area_duplicate", source_id=source_id,
        title=f'Are the two "{structure.label}" areas the same?',
        summary=(
            f'Two ratified structures are both named '
            f'"{structure.label}" ({other.kind} and {structure.kind}), '
            "so LifeLog made two areas with that name. Nothing was "
            "merged. Merge them into one area, or keep both if they "
            "are genuinely different places with the same name."),
        consequential=True,
        payload={
            "pair_kind": "structure", "pair_key": key,
            "left_id": str(other.id), "right_id": str(structure.id),
            "left_label": other.label, "right_label": structure.label,
            "reason": "same_name_life_area", "similarity": 0.8,
            "auto_apply": False, "decision_authority": "user_only",
        },
        choices=[{"id": "accept", "label": "Merge into one"},
                 {"id": "reject", "label": "Keep both separate"},
                 {"id": "defer", "label": "Not now"}])
    session.add(item)
    await session.flush()
    await check_and_record_ask(
        session, structure.owner_user_id, ask_class="merge_split",
        subject_type="review_item", subject_id=item.id, surface="inbox",
        batch_id=source_id, now=_now(),
        snapshot={"kind": "structure", "reason": "same_name_life_area"})

async def _ratify(session: AsyncSession, structure: InferredStructure) -> None:
    """Project a ratified structure into Entity/Relation/LifeArea/ContextLink.

    DO/DZ wrong-merge wall: ratifying a structure is never an
    identity merge. A multi-person structure (pattern members or a
    label enumerating several people, any label_source) can only
    ratify as a person_circle grouping whose members stay distinct
    people -- linked member_of when an exact person entity already
    exists, never merged, superseded, or minted from a handle.
    """
    members = _circle_members(structure)
    _assert_ratifiable_kind(structure, structure.kind)
    structure.state = "ratified"
    if structure.last_evidence_at is None:
        # FG: ratification is itself dated evidence the subject
        # exists; a NULL clock made the row immortal (aged c32).
        structure.last_evidence_at = _now()
    pattern = dict(structure.pattern or {})
    pattern["was_ratified"] = True
    pattern["ratified_at"] = _now().isoformat()
    pattern.pop("previously_rejected", None)
    # Proposal deferrals must not suppress a future dormant re-ask.
    pattern["defer_count"] = 0
    pattern.pop("snooze_until", None)
    structure.pattern = pattern
    if structure.kind == "person_circle":
        # Grouping projection (incl. legacy repair + member links);
        # members stay distinct whatever label_source named it.
        await _repair_circle_projection(session, structure, members)
    elif structure.entity_id is None:
        # FF: reuse an existing projection entity only on exact
        # identity-key overlap (same rule as _project_life_area) --
        # ratifying the same structure identity twice minted twin
        # entities that then needed an entity_merge ask. Same name
        # without exact identity still mints separately; distinct
        # same-name things are never silently merged.
        entity = None
        my_keys = _structure_identity_keys(structure)
        if my_keys:
            peers = list((await session.execute(select(Entity).where(
                Entity.owner_user_id == structure.owner_user_id,
                col(Entity.is_superseded).is_(False),
            ))).scalars())
            for peer in peers:
                peer_structure_id = str(
                    (peer.data or {}).get("structure_id") or "")
                if not peer_structure_id or \
                        peer_structure_id == str(structure.id):
                    continue
                try:
                    peer_structure = await session.get(
                        InferredStructure, uuid.UUID(peer_structure_id))
                except (ValueError, TypeError):
                    continue
                if peer_structure is not None and \
                        peer_structure.owner_user_id == \
                        structure.owner_user_id and \
                        my_keys & _structure_identity_keys(peer_structure):
                    entity = peer
                    break
        if entity is not None:
            structure.entity_id = entity.id
            session.add(structure)
            await session.flush()
        else:
            entity = Entity(
                owner_user_id=structure.owner_user_id,
                entity_type=KIND_ENTITY_TYPES.get(structure.kind, "concept"),
                name=structure.label,
                canonical_key=_canonical_key(structure.label) or None,
                data={"source": "inferred_ratified",
                      "structure_id": str(structure.id),
                      "kind": structure.kind},
                confidence=structure.existence_confidence,
            )
            session.add(entity)
            await session.flush()
            structure.entity_id = entity.id
    else:
        entity = await session.get(Entity, structure.entity_id)
        if entity is not None:
            if structure.label_source == "user":
                entity.name = structure.label
            session.add(entity)
    if structure.life_area_id is None and structure.kind == "education":
        # Ratifying "this is my school" activates School itself (AU):
        # the slug-school area, not a lookalike area nothing checks.
        from app.core.config import school_module_composed
        if school_module_composed():
            from app.services.school_activation import ratify_school
            await ratify_school(session, structure.owner_user_id,
                                source="education_structure_ratified")
            from app.services.school import ensure_school_area
            structure.life_area_id = (
                await ensure_school_area(session, structure.owner_user_id)).id
    if structure.life_area_id is None and structure.kind in LIFE_AREA_KINDS:
        await _project_life_area(session, structure)
    session.add(structure)
    await session.flush()

    memberships = list((
        await session.execute(
            select(MembershipAssignment).where(
                MembershipAssignment.structure_id == structure.id,
                col(MembershipAssignment.band) != "excluded",
            )
        )
    ).scalars().all())
    if structure.life_area_id:
        for membership in memberships:
            existing_link = (
                await session.execute(
                    select(ContextLink).where(
                        ContextLink.life_area_id == structure.life_area_id,
                        ContextLink.target_type == membership.target_type,
                        ContextLink.target_id == membership.target_id,
                    )
                )
            ).scalars().first()
            if existing_link is None:
                session.add(ContextLink(
                    life_area_id=structure.life_area_id,
                    target_type=membership.target_type,
                    target_id=membership.target_id,
                    role="member",
                    source="inferred_ratified",
                    confidence=membership.p,
                    data={"structure_id": str(structure.id)},
                ))
    claim = await _upsert_structure_claim(
        session, structure,
        [m.target_id for m in memberships if m.target_type == "event"],
    )
    claim.reconciliation_status = "accepted"
    claim.object_entity_id = structure.entity_id
    session.add(claim)
    self_entity = await _ensure_self_entity(session, structure.owner_user_id)
    predicate = KIND_PREDICATES.get(structure.kind, "participates_in")
    relation = (
        await session.execute(
            select(Relation).where(
                Relation.owner_user_id == structure.owner_user_id,
                Relation.subject_id == self_entity.id,
                Relation.predicate == predicate,
                Relation.object_id == structure.entity_id,
                col(Relation.is_superseded).is_(False),
            )
        )
    ).scalars().first()
    if relation is None:
        relation = Relation(
            owner_user_id=structure.owner_user_id,
            subject_id=self_entity.id,
            subject_type="entity",
            predicate=predicate,
            object_id=structure.entity_id,
            object_type="entity",
            occurred_from=structure.valid_from,
            occurred_until=structure.valid_until,
            confidence=structure.existence_confidence,
            extractor="inference",
            extraction_version=DETECTOR_VERSION,
            data={"structure_id": str(structure.id)},
        )
        session.add(relation)
        await session.flush()
    else:
        relation.occurred_from = structure.valid_from
        relation.occurred_until = structure.valid_until
        session.add(relation)
        await session.flush()
    existing_fact = (
        await session.execute(
            select(FactEvidence).where(
                FactEvidence.target_type == "relation",
                FactEvidence.target_id == relation.id,
                FactEvidence.claim_id == claim.id,
            )
        )
    ).scalars().first()
    if existing_fact is None:
        session.add(FactEvidence(
            target_type="relation", target_id=relation.id, claim_id=claim.id,
            role="support",
        ))
    # Explicit user ratification after a prior rejection is the
    # user-initiated resurrection path (§9); it retires this structure's
    # suppression, never a category-level don't-infer boundary.
    for constraint in await _active_constraints(session, structure.owner_user_id):
        if (
            constraint.structure_id == structure.id
            and constraint.constraint_type in {
                "not_a_structure", "never_propose_pattern",
            }
            and not (constraint.payload or {}).get("dont_infer_kind")
        ):
            constraint.active = False
            session.add(constraint)
    structure.updated_at = _now()
    session.add(structure)
    await session.flush()
    await _mark_dirty(session, structure.owner_user_id, "structure_ratified", structure)


async def _apply_wrong_kind(
    session: AsyncSession,
    structure: InferredStructure,
    *,
    value: dict,
    pattern: dict,
    seed_features: list,
    fingerprint: str,
    review_item_id: uuid.UUID | None,
) -> None:
    new_kind = str(
        value.get("kind") or pattern.get("runner_up_kind") or ""
    ).strip()
    if not new_kind:
        raise ValueError("wrong_kind requires value.kind")
    # DZ: guard before the constraint/kind mutation, so a refused
    # conversion leaves the proposed circle exactly as it was.
    _assert_ratifiable_kind(structure, new_kind)
    if new_kind != "person_circle" and len(label_enumerated_people(
            str(value.get("label") or ""))) > 1:
        raise ValueError(
            "multi-person label can only ratify as a person_circle "
            "grouping with distinct members; an explicit merge "
            "decision is required")
    await _write_constraint(
        session, owner_user_id=structure.owner_user_id,
        constraint_type="not_this_kind", structure=structure,
        payload={"from_kind": structure.kind, "to_kind": new_kind,
                 "seed_features": seed_features},
        fingerprint=fingerprint, review_item_id=review_item_id,
    )
    structure.kind = new_kind
    distribution = pattern.get("kind_distribution") or {}
    if distribution:
        pattern["kind_distribution"] = {new_kind: 1.0}
        structure.pattern = pattern
    if value.get("label"):
        structure.label = str(value["label"]).strip()
        structure.label_source = "user"
    structure.label_confidence = 1.0
    await _ratify(session, structure)


async def decide_structure(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    structure_id: uuid.UUID,
    decision: str,
    value: dict | None = None,
    review_item_id: uuid.UUID | None = None,
) -> InferredStructure:
    """Apply one ratification/correction. Writes the durable constraint first.

    Does not resolve the ReviewItem itself: the Inbox wrapper / API
    endpoint owns item status. The verdict closes the ask-ledger
    row for this structure (accounting, DG).
    """
    value = dict(value or {})
    if decision.startswith("choose:"):
        chosen_kind = decision.split(":", 1)[1].strip()
        if not chosen_kind:
            raise ValueError("choose decision requires a kind")
        value.setdefault("kind", chosen_kind)
        normalized = "choose"
    else:
        normalized = DECISION_ALIASES.get(decision)
    if normalized is None:
        raise ValueError(f"Unknown structure decision: {decision!r}")
    structure = await get_structure(session, owner_user_id, structure_id)
    if structure is None:
        raise ValueError("Inferred structure not found")
    # EM/GK: a structure naming a pending-attribution person or
    # a held pile facet (weak-only pattern, held/weak source
    # refs, label evidenced only by the pile -- c37
    # Harborview/Yoga) cannot ratify via generic accept/choose
    # on any door (Inbox, API, ask lane). Reject/defer stay
    # open; the explicit attribution decision releases the pile
    # first, then ratification may ask.
    if normalized in {"choose", "cluster_only", "ratify",
                      "wrong_kind"}:
        from app.services.shared_device import held_pile_facet_wall

        pattern0 = structure.pattern or {}
        wall = await held_pile_facet_wall(
            session, owner_user_id,
            [structure.label,
             *[str(v) for v in (pattern0.get("seed_features")
                                or [])]],
            pattern=pattern0)
        if wall:
            raise ValueError(
                f"Held for attribution ({wall}): decide whose "
                "this is explicitly before this structure can "
                "be ratified")
    pattern = dict(structure.pattern or {})
    seed_features = pattern.get("seed_features") or []
    fingerprint = hashlib.sha256(
        "|".join(sorted(seed_features)).encode()).hexdigest()

    if normalized == "choose":
        chosen = str(value.get("kind") or "").strip()
        _assert_ratifiable_kind(structure, chosen)
        if chosen == "person_circle" and structure.kind != "person_circle":
            # Legacy converted circle chosen as what it is: repair
            # the kind, then ratify as a distinct-member grouping.
            structure.kind = "person_circle"
            await _ratify(session, structure)
        elif chosen == structure.kind:
            await _ratify(session, structure)
        elif chosen == "recurring_context":
            pattern["kind_open"] = True
            structure.pattern = pattern
            structure.kind = "recurring_context"
            await _ratify(session, structure)
        else:
            # Tapping the runner-up label is an explicit correction.
            value["kind"] = chosen
            normalized = "wrong_kind"
            await _apply_wrong_kind(
                session, structure, value=value, pattern=pattern,
                seed_features=seed_features, fingerprint=fingerprint,
                review_item_id=review_item_id,
            )
    elif normalized == "cluster_only":
        # DZ: cluster_only was the circle->concept bypass.
        _assert_ratifiable_kind(structure, "recurring_context")
        pattern["kind_open"] = True
        structure.pattern = pattern
        structure.kind = "recurring_context"
        await _ratify(session, structure)
    elif normalized == "dont_infer_kind":
        category = (
            value.get("sensitive_category")
            or pattern.get("sensitive_category")
            or sensitive_category_for(structure.kind, structure.label)
        )
        await _write_constraint(
            session, owner_user_id=owner_user_id,
            constraint_type="never_propose_pattern", structure=structure,
            payload={
                "dont_infer_kind": True,
                "kind": value.get("kind") or structure.kind,
                "sensitive_category": category,
                "seed_features": seed_features,
            },
            fingerprint=fingerprint, review_item_id=review_item_id,
        )
        structure.state = "rejected"
        await _invalidate_unratified_claim(session, structure)
    elif normalized == "ratify":
        await _ratify(session, structure)
    elif normalized == "not_real":
        await _write_constraint(
            session, owner_user_id=owner_user_id,
            constraint_type="not_a_structure", structure=structure,
            payload={
                "seed_features": seed_features,
                "source_kinds": structure.source_kinds,
                "evidence_day_count": structure.evidence_day_count,
                "kind": structure.kind, "label": structure.label,
                "sensitive_category": (
                    pattern.get("sensitive_category")
                    or sensitive_category_for(structure.kind, structure.label)
                ),
                "permanent": True,
                # FG: labelled cross-detector tombstone; no amount
                # of re-evidence re-proposes, user revocation only.
                "rejection_tombstone": True,
                "subject_tokens": sorted(subject_tokens(structure.label)),
                "re_evidence_threshold": "none_user_revocation_only",
            },
            fingerprint=fingerprint, review_item_id=review_item_id,
        )
        structure.state = "rejected"
        if structure.claim_id:
            claim = await session.get(MemoryClaim, structure.claim_id)
            if claim is not None:
                claim.reconciliation_status = "rejected"
                session.add(claim)
                negative_key = f"{claim.derivation_key}:negative"
                existing_negative = (
                    await session.execute(
                        select(MemoryClaim).where(
                            MemoryClaim.owner_user_id == owner_user_id,
                            MemoryClaim.derivation_key == negative_key,
                        )
                    )
                ).scalars().first()
                if existing_negative is None:
                    session.add(MemoryClaim(
                        owner_user_id=owner_user_id, kind="relation",
                        subject_entity_id=claim.subject_entity_id,
                        predicate=claim.predicate,
                        object_entity_id=claim.object_entity_id,
                        value=claim.value, polarity="negative",
                        modality="asserted",
                        authority_class="direct_user",
                        conclusion_confidence=1.0,
                        reconciliation_status="accepted",
                        extractor="inference_correction",
                        extraction_version=DETECTOR_VERSION,
                        ontology_version="2",
                        derivation_key=negative_key,
                        data={"structure_id": str(structure.id)},
                    ))
        for membership in (
            await session.execute(
                select(MembershipAssignment).where(
                    MembershipAssignment.structure_id == structure.id
                )
            )
        ).scalars().all():
            membership.band = "excluded"
            membership.origin = "rule_from_correction"
            membership.updated_at = _now()
            session.add(membership)
        if structure.life_area_id:
            area = await session.get(LifeArea, structure.life_area_id)
            if area is not None:
                area.is_active = False
                session.add(area)
    elif normalized == "defer":
        # Silence/deferral is not ratification (§1.6): defer snoozes
        # 7 days once; a second defer is an ignore (30d cooldown);
        # further ignores cool down 90d, then quiet-list only.
        defer_count = int(pattern.get("defer_count") or 0) + 1
        pattern["defer_count"] = defer_count
        if defer_count == 1:
            snooze_days = 7
        else:
            ignore_count = int(pattern.get("ignore_count") or 0) + 1
            pattern["ignore_count"] = ignore_count
            snooze_days = 30 if ignore_count == 1 else 90
            if ignore_count >= 3:
                pattern["quiet_list_only"] = True
        pattern["snooze_until"] = (
            _now() + timedelta(days=snooze_days)
        ).isoformat()
        structure.pattern = pattern
        await _write_constraint(
            session, owner_user_id=owner_user_id, constraint_type="defer",
            structure=structure,
            payload={"defer_count": defer_count,
                     "ignore_count": int(pattern.get("ignore_count") or 0),
                     "snooze_until": pattern["snooze_until"]},
            fingerprint=fingerprint, review_item_id=review_item_id,
        )
    elif normalized == "rename":
        label = str(value.get("label") or "").strip()
        if not label:
            raise ValueError("rename requires value.label")
        # DZ: renaming one person to a multi-person list is a merge
        # by label, whatever label_source it then carries.
        if structure.kind != "person_circle" and len(
                label_enumerated_people(label)) > 1:
            raise ValueError(
                "multi-person label can only ratify as a "
                "person_circle grouping with distinct members; an "
                "explicit merge decision is required")
        old_label = structure.label
        await _write_constraint(
            session, owner_user_id=owner_user_id, constraint_type="rename",
            structure=structure,
            payload={"label": label, "previous_label": old_label},
            fingerprint=fingerprint, review_item_id=review_item_id,
        )
        structure.label = label
        structure.label_source = "user"  # never overwritten by re-inference
        structure.label_confidence = 1.0
        if structure.entity_id:
            alias_key = _canonical_key(old_label)
            existing_alias = (
                await session.execute(
                    select(EntityAlias).where(
                        EntityAlias.entity_id == structure.entity_id,
                        EntityAlias.canonical_key == alias_key,
                    )
                )
            ).scalars().first()
            if existing_alias is None and alias_key:
                session.add(EntityAlias(
                    entity_id=structure.entity_id, alias=old_label,
                    canonical_key=alias_key,
                ))
        if value.get("ratify", True):
            await _ratify(session, structure)
    elif normalized == "wrong_kind":
        await _apply_wrong_kind(
            session, structure, value=value, pattern=pattern,
            seed_features=seed_features, fingerprint=fingerprint,
            review_item_id=review_item_id,
        )
    elif normalized == "merge":
        into_id = value.get("into_structure_id") or value.get("structure_id")
        if not into_id:
            raise ValueError("merge requires value.into_structure_id")
        survivor = await get_structure(session, owner_user_id, uuid.UUID(str(into_id)))
        if survivor is None or survivor.id == structure.id:
            raise ValueError("Merge target not found")
        # DO: merging a person into a circle (or any non-person), or
        # a circle into a person, collapses distinct identities.
        # That needs an explicit identity-merge decision -- a merge
        # card the user accepted (review_item_id) or the explicit
        # flag -- never structure ratification/similarity alone.
        identity_kinds = {"person", "person_circle"}
        # DZ: for a multi-person side, any review_item_id is not
        # enough -- the explicit identity-merge flag (merge-card
        # accept sets it) is the decision on record.
        multi_side = _is_multi_person(structure) \
            or _is_multi_person(survivor)
        if (structure.kind in identity_kinds
                or survivor.kind in identity_kinds or multi_side) \
                and structure.kind != survivor.kind \
                and not value.get("explicit_identity_merge") \
                and (review_item_id is None or multi_side):
            raise ValueError(
                "merging a person/circle into a different kind needs "
                "an explicit identity merge decision")
        await _write_constraint(
            session, owner_user_id=owner_user_id, constraint_type="merge",
            structure=structure,
            payload={"into_structure_id": str(survivor.id),
                     "seed_features": seed_features},
            fingerprint=fingerprint, review_item_id=review_item_id,
        )
        survivor_memberships = {
            (m.target_type, m.target_id): m
            for m in (
                await session.execute(
                    select(MembershipAssignment).where(
                        MembershipAssignment.structure_id == survivor.id
                    )
                )
            ).scalars().all()
        }
        for membership in (
            await session.execute(
                select(MembershipAssignment).where(
                    MembershipAssignment.structure_id == structure.id
                )
            )
        ).scalars().all():
            key = (membership.target_type, membership.target_id)
            existing_membership = survivor_memberships.get(key)
            if existing_membership is None:
                session.add(MembershipAssignment(
                    owner_user_id=owner_user_id, structure_id=survivor.id,
                    target_type=membership.target_type,
                    target_id=membership.target_id,
                    start_time=membership.start_time, end_time=membership.end_time,
                    p=membership.p, band=membership.band, origin=membership.origin,
                    method="merge", method_version=DETECTOR_VERSION,
                    components=membership.components,
                    derivation_key=f"inference:merge:{survivor.id}:{membership.target_id}",
                ))
            elif membership.p > existing_membership.p:
                existing_membership.p = membership.p
                existing_membership.band = band_for(membership.p)
                session.add(existing_membership)
            membership.band = "excluded"
            session.add(membership)
        if structure.entity_id and survivor.entity_id \
                and structure.entity_id != survivor.entity_id:
            survivor_entity = await session.get(
                Entity, survivor.entity_id)
            weaker_entity = await session.get(
                Entity, structure.entity_id)
            if survivor_entity is not None and weaker_entity is not None \
                    and survivor_entity.entity_type \
                    != weaker_entity.entity_type:
                # EB: cross-kind duplicate (employment org + project,
                # same name) -- kernel merge_entities refuses mixed
                # types, so an accepted merge card crashed. The
                # owner's merge decision still stands: weaker entity
                # superseded into the survivor, history preserved.
                weaker_entity.is_superseded = True
                weaker_entity.superseded_by = survivor_entity.id
                weaker_entity.data = {
                    **(weaker_entity.data or {}),
                    "merged_into_entity_id": str(survivor_entity.id),
                    "merged_via_structure_merge": True}
                session.add(weaker_entity)
                await session.flush()
            else:
                from app.services.kernel import merge_entities

                await merge_entities(
                    session, survivor_id=survivor.entity_id,
                    merged_id=structure.entity_id,
                    decided_by_user_id=owner_user_id,
                    review_item_id=review_item_id,
                )
        # EB: merging structures must consolidate their LifeAreas --
        # previously the weaker structure's area stayed active, so an
        # accepted merge still left duplicate same-name areas standing.
        if structure.life_area_id and survivor.life_area_id \
                and structure.life_area_id != survivor.life_area_id:
            weaker_area = await session.get(
                LifeArea, structure.life_area_id)
            survivor_area = await session.get(
                LifeArea, survivor.life_area_id)
            if weaker_area is not None and survivor_area is not None:
                survivor_links = {
                    (link.target_type, link.target_id)
                    for link in (await session.execute(
                        select(ContextLink).where(
                            ContextLink.life_area_id == survivor_area.id)
                    )).scalars()}
                for link in list((await session.execute(
                        select(ContextLink).where(
                            ContextLink.life_area_id == weaker_area.id)
                )).scalars()):
                    if (link.target_type, link.target_id) \
                            in survivor_links:
                        await session.delete(link)
                    else:
                        link.life_area_id = survivor_area.id
                        session.add(link)
                weaker_area.is_active = False
                weaker_area.definition = {
                    **(weaker_area.definition or {}),
                    "merged_into_area_id": str(survivor_area.id),
                    "duplicate_name": {
                        **((weaker_area.definition or {})
                           .get("duplicate_name") or {}),
                        "status": "merged"}}
                survivor_area.definition = {
                    **(survivor_area.definition or {}),
                    "duplicate_name": {
                        **((survivor_area.definition or {})
                           .get("duplicate_name") or {}),
                        "status": "merged"}}
                session.add(weaker_area)
                session.add(survivor_area)
            structure.life_area_id = survivor.life_area_id
        elif structure.life_area_id and not survivor.life_area_id:
            survivor.life_area_id = structure.life_area_id
            session.add(survivor)
        structure.state = "merged"
        structure.superseded_by = survivor.id
    elif normalized == "split":
        split_at_raw = value.get("split_at") or value.get("date")
        if not split_at_raw:
            raise ValueError("split requires value.split_at")
        split_at = datetime.fromisoformat(str(split_at_raw).replace("Z", "+00:00"))
        if split_at.tzinfo is not None:
            split_at = split_at.astimezone(UTC).replace(tzinfo=None)
        await _write_constraint(
            session, owner_user_id=owner_user_id, constraint_type="split",
            structure=structure,
            payload={"split_at": split_at.isoformat(),
                     "seed_features": seed_features},
            fingerprint=fingerprint, review_item_id=review_item_id,
        )
        memberships = list((
            await session.execute(
                select(MembershipAssignment).where(
                    MembershipAssignment.structure_id == structure.id,
                    col(MembershipAssignment.band) != "excluded",
                )
            )
        ).scalars().all())
        halves = []
        for suffix, label_key, group in (
            ("a", "label_a", [m for m in memberships if m.start_time < split_at]),
            ("b", "label_b", [m for m in memberships if m.start_time >= split_at]),
        ):
            half = InferredStructure(
                owner_user_id=owner_user_id, kind=structure.kind,
                label=str(value.get(label_key) or f"{structure.label} ({suffix.upper()})"),
                label_source="user" if value.get(label_key) else structure.label_source,
                state="proposed",
                existence_confidence=structure.existence_confidence,
                label_confidence=structure.label_confidence,
                confidence_components=structure.confidence_components,
                pattern={**pattern, "split_from": str(structure.id)},
                valid_from=min((m.start_time for m in group), default=None),
                valid_until=max((m.end_time for m in group), default=None),
                last_evidence_at=max((m.end_time for m in group), default=None),
                evidence_day_count=len({m.start_time.date() for m in group}),
                source_kinds=structure.source_kinds,
                derivation_key=f"{structure.derivation_key}:split:{suffix}",
                detector=structure.detector,
                detector_version=DETECTOR_VERSION,
            )
            session.add(half)
            await session.flush()
            halves.append(half)
            for membership in group:
                session.add(MembershipAssignment(
                    owner_user_id=owner_user_id, structure_id=half.id,
                    target_type=membership.target_type,
                    target_id=membership.target_id,
                    start_time=membership.start_time, end_time=membership.end_time,
                    p=membership.p, band=membership.band, origin=membership.origin,
                    method="split", method_version=DETECTOR_VERSION,
                    components=membership.components,
                    derivation_key=f"inference:split:{half.id}:{membership.target_id}",
                ))
                membership.band = "excluded"
                session.add(membership)
        structure.state = "split"
        structure.superseded_by = halves[0].id if halves else None
    elif normalized == "split_members":
        # DO/DZ undo for a circle: retire the grouping projection,
        # members stay exactly as distinct as they were. The
        # structure returns to proposed so it can be re-ratified,
        # renamed, or rejected on its own card. Legacy rows ratified
        # under a converted kind split too, and come back as the
        # person_circle they always were.
        if structure.kind != "person_circle" \
                and not _is_multi_person(structure):
            raise ValueError("split_members requires a person_circle")
        await _write_constraint(
            session, owner_user_id=owner_user_id,
            constraint_type="split", structure=structure,
            payload={"split_members": True,
                     "members": _circle_members(structure),
                     "seed_features": seed_features},
            fingerprint=fingerprint, review_item_id=review_item_id,
        )
        structure.kind = "person_circle"
        if structure.entity_id:
            for relation in (await session.execute(select(Relation).where(
                    Relation.object_id == structure.entity_id,
                    Relation.predicate == "member_of",
                    col(Relation.is_superseded).is_(False)))).scalars():
                relation.is_superseded = True
                session.add(relation)
            circle_entity = await session.get(Entity, structure.entity_id)
            if circle_entity is not None:
                circle_entity.is_superseded = True
                session.add(circle_entity)
            structure.entity_id = None
        pattern["members_split_at"] = _now().isoformat()
        pattern.pop("was_ratified", None)
        structure.pattern = pattern
        structure.state = "proposed"
    elif normalized == "unmerge":
        # DO undo for a structure merge: restore this structure and
        # its memberships, drop the merge-method copies on the
        # survivor, reverse the entity merge if one was applied,
        # and record known-different so the pair is not re-proposed.
        if structure.state != "merged" or not structure.superseded_by:
            raise ValueError("unmerge requires a merged structure")
        survivor = await get_structure(
            session, owner_user_id, structure.superseded_by)
        if survivor is None:
            raise ValueError("Merge survivor not found")
        from app.services.merge_adjudication import pair_key, record_known_different
        kind = {"person": "person", "person_circle": "circle"}.get(
            structure.detector, "structure")
        await record_known_different(
            session, owner_user_id,
            pair_key(kind, structure.id, survivor.id),
            decided_by="user", note="unmerge")
        own = list((await session.execute(
            select(MembershipAssignment).where(
                MembershipAssignment.structure_id == structure.id)
        )).scalars())
        own_targets = {(m.target_type, m.target_id) for m in own}
        for membership in (await session.execute(
                select(MembershipAssignment).where(
                    MembershipAssignment.structure_id == survivor.id,
                    MembershipAssignment.method == "merge"))).scalars():
            if (membership.target_type, membership.target_id) in own_targets:
                await session.delete(membership)
        for membership in own:
            membership.band = band_for(membership.p)
            session.add(membership)
        if structure.entity_id and survivor.entity_id:
            from app.models.kernel import EntityMerge
            from app.services.kernel import reverse_entity_merge
            applied = (await session.execute(select(EntityMerge).where(
                EntityMerge.survivor_id == survivor.entity_id,
                EntityMerge.merged_id == structure.entity_id,
                EntityMerge.status == "applied"))).scalars().first()
            if applied is not None:
                await reverse_entity_merge(
                    session, applied.id, decided_by_user_id=owner_user_id)
        structure.state = "proposed"
        structure.superseded_by = None
    elif normalized == "still_there":
        # Answer to the dormant re-ask: back to ratified, and the
        # confirmation itself is evidence — no re-ask / re-dormant for
        # the cooldown window even if streams stay quiet.
        confirmed_at = _now()
        await _write_constraint(
            session, owner_user_id=owner_user_id,
            constraint_type="still_there", structure=structure,
            payload={"confirmed_at": confirmed_at.isoformat(),
                     "seed_features": seed_features},
            fingerprint=fingerprint, review_item_id=review_item_id,
        )
        pattern["dormant_confirmed_at"] = confirmed_at.isoformat()
        pattern.pop("dormant_since", None)
        pattern["defer_count"] = 0
        pattern.pop("snooze_until", None)
        structure.pattern = pattern
        if _is_multi_person(structure):
            # DZ: still_there ratified without any projection
            # repair; a legacy converted circle heals first.
            structure.kind = "person_circle"
            await _repair_circle_projection(
                session, structure, _circle_members(structure))
            pattern = dict(structure.pattern or {})
            pattern["dormant_confirmed_at"] = confirmed_at.isoformat()
            structure.pattern = pattern
        structure.state = "ratified"
        structure.valid_until = None
        if structure.claim_id:
            claim = await session.get(MemoryClaim, structure.claim_id)
            if claim is not None:
                claim.valid_until = None
                session.add(claim)
    elif normalized == "end":
        ended_raw = value.get("ended_on") or value.get("date")
        ended_on = (
            datetime.fromisoformat(str(ended_raw).replace("Z", "+00:00"))
            if ended_raw else (structure.last_evidence_at or _now())
        )
        if ended_on.tzinfo is not None:
            ended_on = ended_on.astimezone(UTC).replace(tzinfo=None)
        await _write_constraint(
            session, owner_user_id=owner_user_id, constraint_type="ended_on",
            structure=structure,
            payload={"ended_on": ended_on.isoformat(),
                     "seed_features": seed_features},
            fingerprint=fingerprint, review_item_id=review_item_id,
        )
        structure.valid_until = ended_on
        structure.state = "ended"
        for membership in (
            await session.execute(
                select(MembershipAssignment).where(
                    MembershipAssignment.structure_id == structure.id
                )
            )
        ).scalars().all():
            if membership.start_time > ended_on and membership.origin == "inferred":
                membership.band = "excluded"
                membership.origin = "rule_from_correction"
                session.add(membership)
        if structure.claim_id:
            claim = await session.get(MemoryClaim, structure.claim_id)
            if claim is not None:
                claim.valid_until = ended_on
                session.add(claim)
    structure.updated_at = _now()
    session.add(structure)
    await session.flush()
    verdict = {
        "ratify": "ratified", "choose": "ratified",
        "cluster_only": "ratified", "rename": "corrected",
        "wrong_kind": "corrected", "not_real": "rejected",
        "dont_infer_kind": "suppressed", "defer": "deferred",
        "merge": "corrected", "split": "corrected", "end": "corrected",
        "unmerge": "corrected", "split_members": "corrected",
        "still_there": "ratified",
    }.get(normalized)
    if verdict is not None:
        await record_ask_verdict(
            session, owner_user_id,
            subject_type="inferred_structure", subject_id=structure.id,
            verdict=verdict, surface="inbox", ask_class="structure",
        )
    await _mark_dirty(session, owner_user_id, "structure_corrected", structure)
    return structure


async def resolve_structure_review_item(
    session: AsyncSession, structure: InferredStructure, decision: str,
    value: dict | None = None,
) -> None:
    """Resolve the pending Inbox card; surfacing stays ledger-budgeted."""
    normalized = (
        "choose" if decision.startswith("choose:")
        else DECISION_ALIASES.get(decision, decision)
    )
    item = (
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == structure.owner_user_id,
                ReviewItem.kind == "inferred_structure",
                ReviewItem.source_type == "inferred_structure",
                ReviewItem.source_id == structure.id,
                ReviewItem.status == "pending",
            )
        )
    ).scalars().first()
    if item is not None:
        item.status = (
            "rejected" if normalized in {"not_real", "dont_infer_kind"}
            else "dismissed" if normalized == "defer"
            else "accepted"
        )
        item.decided_at = _now()
        item.updated_at = _now()
        session.add(item)
        session.add(ReviewDecision(
            review_item_id=item.id, decision=decision, value=value or {}))
        await session.flush()
    await surface_proposals(session, structure.owner_user_id)
    await surface_dormant_asks(session, structure.owner_user_id)


async def pin_membership(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    structure_id: uuid.UUID,
    target_id: uuid.UUID,
    p: float,
    target_type: str | None = None,
) -> MembershipAssignment:
    """'That session was / wasn't work' — pinned forever, totals move exactly."""
    if p not in (0.0, 1.0):
        raise ValueError("pin p must be 0 or 1")
    structure = await get_structure(session, owner_user_id, structure_id)
    if structure is None:
        raise ValueError("Inferred structure not found")
    membership = (
        await session.execute(
            select(MembershipAssignment).where(
                MembershipAssignment.owner_user_id == owner_user_id,
                MembershipAssignment.structure_id == structure_id,
                MembershipAssignment.target_id == target_id,
            )
        )
    ).scalars().first()
    if membership is None:
        resolved_type = target_type
        start = end = None
        life_session = await session.get(LifeSession, target_id)
        if life_session is not None and life_session.owner_user_id == owner_user_id:
            resolved_type = resolved_type or "session"
            start, end = life_session.start_time, life_session.end_time
        else:
            event = await session.get(Event, target_id)
            if event is not None and event.owner_user_id == owner_user_id:
                resolved_type = resolved_type or "event"
                start, end = event.start_time, event.end_time or event.start_time
        if start is None or end is None or resolved_type is None:
            raise ValueError("Membership target not found")
        membership = MembershipAssignment(
            owner_user_id=owner_user_id, structure_id=structure_id,
            target_type=resolved_type, target_id=target_id,
            start_time=start, end_time=end, p=p, band=band_for(p),
            origin="user_pin" if p == 1.0 else "user_exclude",
            method="pin", method_version=DETECTOR_VERSION,
            components={"pinned": True},
            derivation_key=f"inference:pin:{structure_id}:{target_id}",
        )
    membership.p = p
    membership.band = band_for(p)
    membership.origin = "user_pin" if p == 1.0 else "user_exclude"
    membership.components = {**(membership.components or {}), "pinned": True}
    membership.updated_at = _now()
    session.add(membership)
    await _write_constraint(
        session, owner_user_id=owner_user_id,
        constraint_type="pin_membership" if p == 1.0 else "exclude_membership",
        structure=structure, target_type=membership.target_type,
        target_id=target_id, payload={"p": p},
    )
    await session.flush()
    await _mark_dirty(session, owner_user_id, "structure_corrected", structure)
    return membership


async def revoke_constraint(
    session: AsyncSession, owner_user_id: uuid.UUID, constraint_id: uuid.UUID
) -> UserConstraint | None:
    constraint = await session.get(UserConstraint, constraint_id)
    if constraint is None or constraint.owner_user_id != owner_user_id:
        return None
    constraint.active = False
    session.add(constraint)
    if constraint.constraint_type in {"not_a_structure", "never_propose_pattern"} \
            and constraint.structure_id:
        structure = await session.get(InferredStructure, constraint.structure_id)
        if structure is not None and structure.state == "rejected":
            structure.state = "candidate"
            structure.updated_at = _now()
            session.add(structure)
    await session.flush()
    return constraint


def serialize_structure(structure: InferredStructure) -> dict:
    pattern = structure.pattern or {}
    return {
        "id": str(structure.id),
        "kind": structure.kind,
        "label": structure.label,
        "label_source": structure.label_source,
        "state": structure.state,
        # §2 state names: DB "candidate" is tentative (recall-hedged
        # only); owner list labels it forming/inferred, never as fact.
        "state_alias": (
            "tentative" if structure.state == "candidate" else structure.state
        ),
        "display_state": (
            "forming/inferred" if structure.state in {"candidate", "proposed"}
            else structure.state
        ),
        "consequential": is_consequential_kind(structure.kind),
        "propose_threshold": propose_threshold_for(structure.kind),
        "sensitive_category": pattern.get("sensitive_category")
            or sensitive_category_for(structure.kind, structure.label),
        "provenance": pattern.get("provenance"),
        "proposal_card": (
            proposal_card(structure) if structure.state == "proposed" else None
        ),
        "existence_confidence": structure.existence_confidence,
        "existence_band": confidence_band(structure.existence_confidence),
        "label_confidence": structure.label_confidence,
        "confidence_components": structure.confidence_components,
        "pattern": pattern,
        "descriptive": pattern.get("descriptive") or _descriptive(pattern),
        "evidence_summary": _evidence_summary(structure),
        "kind_distribution": pattern.get("kind_distribution"),
        "runner_up_kind": pattern.get("runner_up_kind"),
        "entity_id": str(structure.entity_id) if structure.entity_id else None,
        "life_area_id": str(structure.life_area_id) if structure.life_area_id else None,
        "claim_id": str(structure.claim_id) if structure.claim_id else None,
        "valid_from": structure.valid_from.isoformat() if structure.valid_from else None,
        "valid_until": structure.valid_until.isoformat() if structure.valid_until else None,
        "last_evidence_at": (
            structure.last_evidence_at.isoformat() if structure.last_evidence_at else None
        ),
        "evidence_day_count": structure.evidence_day_count,
        "source_kinds": structure.source_kinds,
        "detector": structure.detector,
        "detector_version": structure.detector_version,
        "created_at": structure.created_at.isoformat(),
        "updated_at": structure.updated_at.isoformat(),
    }
