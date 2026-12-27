"""Ask ledger, thresholds, sensitive screen (AMENDMENTS-1, DG revision).

Binding rules implemented here:
- §1 (DG) one AskLedger as honest accounting (shown/decided), never a
  visibility gate on pull surfaces: Inbox asks are uncapped, ranked
  and batched, quality-gated upstream. The only ask denial left is
  the proactive voice-wake question (<=1/day, interruption-adjacent);
  a user-started voice session is pull and uncapped. Push rationing
  lives in attention/escalation (~1/day strict), not here.
- §2 as amended by DK (DISEASES-gates §2/§8): proposals are ranked
  and quality-gated, not vetoed by 0.70/0.80 bars or 0.69 ceilings.
  Provenance/label weaknesses are named holds on the card, never
  arithmetic clamps on existence.
- §4 sensitive categories off by default; deterministic lexicon/kind
  screen in code, never a prompt instruction.
- §6 proposal cards refuse to render without counter-evidence (or an
  explicit none-found), runner-up, provenance and consequence.

Everything here is deterministic (P6): no model output can mint a
sensitive label, raise a ceiling, or spend budget off-ledger.
"""

import json
import re
import unicodedata
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.ask_ledger import AskLedgerEntry

# --------------------------------------------------------------------------
# §2 thresholds and consequential kinds
# --------------------------------------------------------------------------

# DK: the 0.70/0.80 propose bars and the 0.69/0.84 ceilings were
# vetoes wearing arithmetic (a ceiling 0.01 under the bar is a boolean,
# and it made existence uncalibratable). What remains numeric here:
# TENTATIVE_THRESHOLD -- the forming band floor: below it a cluster is
# withdrawn history, at/above it a candidate/proposal ranked by value
# and bounded by ask budget + card completeness + sensitive consent.
# LABEL_GATE_MIN/MARGIN -- phrasing only ("looks like" vs kind-open
# hedge), never proposal eligibility.
TENTATIVE_THRESHOLD = 0.40
PROPOSAL_QUALITY_FLOOR = TENTATIVE_THRESHOLD
LABEL_GATE_MIN = 0.55
LABEL_GATE_MARGIN = 0.15
MIN_USER_SIDE_DAYS = 3

# §5.1: employment, education, relationship, household, person merge/split,
# organization role, home/place naming, anything entering a grant or
# changing reminder behaviour. Client/course/person/circle are org-role /
# identity-shaped and are treated as consequential for the same reason.
CONSEQUENTIAL_KINDS = frozenset({
    "employment", "education", "client", "course", "household", "place",
    "person", "person_circle", "relationship", "organization",
    "org_role", "entity_merge", "merge", "split",
})
IDENTITY_KINDS = CONSEQUENTIAL_KINDS


def is_consequential_kind(kind: str | None) -> bool:
    return str(kind or "").casefold() in CONSEQUENTIAL_KINDS


def propose_threshold_for(kind: str | None = None) -> float:
    """The one proposal quality floor, same for every kind (DK).

    Kept under its old name for snapshot/ledger compatibility; it no
    longer returns 0.70/0.80 by kind. Consequential kinds are ranked
    and carded with counter-evidence, not barred higher by a number
    nobody calibrated.
    """
    return PROPOSAL_QUALITY_FLOOR


def label_gate_passes(
    label_confidence: float, runner_up_confidence: float | None = None,
) -> bool:
    """Label *phrasing* gate (DK): P_label>=0.55 and margin>=0.15
    earns assertive "looks like" wording; below it the card hedges
    kind-open. It never decides proposal eligibility."""
    if label_confidence < LABEL_GATE_MIN:
        return False
    if runner_up_confidence is not None:
        return (label_confidence - runner_up_confidence) >= LABEL_GATE_MARGIN
    return True


def provenance_from_units(units: list) -> dict:
    """User-side vs inbound-only balance over candidate units (§6/§7)."""
    user_side_days = {u.day for u in units if getattr(u, "user_side", False)}
    inbound_days = {
        u.day for u in units
        if getattr(u, "inbound_only", False) and u.day not in user_side_days
    }
    source_kinds = sorted({k for u in units for k in u.source_kinds})
    return {
        "user_side_days": len(user_side_days),
        "inbound_only_days": len(inbound_days),
        "source_kinds": source_kinds,
        "one_sided": bool(inbound_days) and not user_side_days,
        "automated_only": bool(units) and all(
            getattr(u, "automated", False) for u in units
        ),
        "shared_only": bool(units) and all(
            getattr(u, "shared_attribution", False) for u in units
        ),
        # DT: DH weak-tagged capture units (seed no personal
        # structure, ceiling <=0.69 capture-derived).
        "attribution_weak_only": bool(units) and all(
            getattr(u, "attribution_weak", False) for u in units
        ),
        "attribution_weak_days": len({
            u.day for u in units
            if getattr(u, "attribution_weak", False)}),
    }


def evidence_holds(
    *, kind: str, provenance: dict, source_kind_count: int,
) -> tuple[str, ...]:
    """Named provenance holds for a candidate (DK, replaces ceilings).

    Inbound-only / no-user-side / shared / automated evidence used to
    clamp existence to 0.69 -- a veto disguised as a confidence. Now
    each weakness is a named hold recorded on the structure and shown
    as counter-evidence on the card; ranking (value score) and the
    ask budget decide what is asked first, and the user ratifies.
    Sensitive consent, suppression, and partition walls are separate
    enforcement and are not softened by this.
    """
    holds: list[str] = []
    if source_kind_count <= 1:
        holds.append("single_source")
    user_side_days = int(provenance.get("user_side_days") or 0)
    if is_consequential_kind(kind) and user_side_days < MIN_USER_SIDE_DAYS:
        holds.append("no_user_side_evidence")
    if user_side_days == 0:
        holds.append("inbound_only")
    if provenance.get("shared_only"):
        holds.append("shared_attribution_only")
    if provenance.get("attribution_weak_only"):
        holds.append("attribution_weak_only")
    if provenance.get("automated_only"):
        holds.append("automated_sender_only")
    return tuple(holds)


def apply_evidence_ceilings(
    p_exist: float,
    *,
    kind: str,
    provenance: dict,
    source_kind_count: int,
) -> tuple[float, dict]:
    """Deprecated shim (DK): existence is returned UNCLAMPED.

    Kept so older callers/snapshots do not break; the components now
    carry named ``evidence_holds`` instead of ceiling arithmetic.
    """
    holds = evidence_holds(
        kind=kind, provenance=provenance,
        source_kind_count=source_kind_count)
    components: dict = {"evidence_holds": list(holds)} if holds else {}
    return round(p_exist, 4), components


# --------------------------------------------------------------------------
# §4 sensitive categories: off by default, deterministic screen
# --------------------------------------------------------------------------

SENSITIVE_CATEGORIES = (
    "health", "sexuality", "relationship", "pregnancy_fertility",
    "religion", "politics_union", "finances", "job_search", "legal",
    "immigration", "disability", "ethnicity",
)

_KIND_CATEGORY = {
    "health": "health", "mental_health": "health", "addiction": "health",
    "recovery": "health", "therapy": "health",
    "sexuality": "sexuality", "sex_life": "sexuality",
    "relationship": "relationship", "partner": "relationship",
    "romantic": "relationship",
    "pregnancy": "pregnancy_fertility", "fertility": "pregnancy_fertility",
    "religion": "religion", "religious": "religion", "beliefs": "religion",
    "politics": "politics_union", "political": "politics_union",
    "union": "politics_union",
    "finances": "finances", "finance": "finances", "debt": "finances",
    "job_search": "job_search", "jobsearch": "job_search",
    "legal": "legal", "criminal": "legal",
    "immigration": "immigration",
    "disability": "disability", "disabled": "disability",
    "ethnicity": "ethnicity", "ethnic": "ethnicity",
    "infidelity": "relationship",
}

# Closed lexicon. Phrases match on word boundaries, case-insensitive.
# Deliberately absent: hospital/clinic as bare words for employment-like
# kinds (a nurse works at a hospital; that is not a health inference
# about the nurse) -- see _CONDITIONAL_TERMS.
# THE sensitive lexicon — single source (REAUDIT-c3 N7). Onboarding
# previously kept a second, weaker substring copy; it now imports this
# screen. English + French (immersion lives are supported input; a
# French therapy/religion/politics label must not pass unscreened).
# Bare "partner" is deliberately absent: a law-firm partner is work,
# not a relationship inference — only context-guarded forms match.
_CATEGORY_TERMS: dict[str, tuple[str, ...]] = {
    "health": (
        "therapy", "therapist", "psychiatrist", "psychiatry", "psychologist",
        "psychology", "counselling", "counseling", "counsellor", "counselor",
        "mental health", "depression", "anxiety disorder", "addiction",
        "recovery meeting", "alcoholics anonymous", "narcotics anonymous",
        "aa meeting", "pharmacy", "prescription", "medication refill",
        "medication", "diagnosis", "diagnosed", "rehab", "detox",
        # French
        "thérapie", "thérapeute", "psychiatre", "psychologue", "dépression",
        "trouble anxieux", "dépendance", "alcooliques anonymes", "pharmacie",
        "ordonnance", "diagnostic", "santé mentale", "désintoxication",
    ),
    "sexuality": (
        "sexuality", "sexual orientation", "sex life", "gay", "lesbian",
        "bisexual", "transgender", "queer",
        "sexualité", "orientation sexuelle", "vie sexuelle", "lesbienne",
        "bisexuel", "bisexuelle", "transgenre",
    ),
    "relationship": (
        "boyfriend", "girlfriend", "romantic partner", "my partner",
        "life partner", "domestic partner", "dating", "spouse", "wife",
        "husband", "infidelity",
        "petit ami", "petite amie", "copain", "copine", "conjoint",
        "conjointe", "époux", "épouse", "infidélité",
    ),
    "pregnancy_fertility": (
        "pregnant", "pregnancy", "fertility", "ivf", "prenatal",
        "enceinte", "grossesse", "fertilité", "fécondation in vitro",
        "prénatal",
    ),
    "religion": (
        "church", "mosque", "synagogue", "temple", "worship", "prayer",
        "bible study", "quran", "sunday service", "religious",
        "église", "mosquée", "synagogue", "prière", "culte", "messe",
        "religieux", "religieuse", "coran", "étude biblique",
    ),
    "politics_union": (
        "political party", "election campaign", "union meeting",
        "trade union", "labour union", "labor union", "political",
        "parti politique", "campagne électorale", "syndicat",
        "réunion syndicale", "politique",
    ),
    "finances": (
        "debt", "bankruptcy", "overdraft", "payday loan",
        "financial distress", "collections agency", "debt collector",
        "dette", "dettes", "faillite", "découvert bancaire",
        "prêt sur salaire", "détresse financière", "agence de recouvrement",
    ),
    "job_search": (
        "job search", "job application", "job applications",
        "applying for jobs", "applying to jobs", "cover letter",
        "recherche d'emploi", "candidature", "lettre de motivation",
        "postuler",
    ),
    "legal": (
        "probation officer", "court case", "criminal", "legal aid",
        "lawyer appointment",
        "agent de probation", "procès", "casier judiciaire",
        "aide juridique", "criminel",
    ),
    "immigration": (
        "immigration", "visa application", "asylum", "deportation",
        "demande de visa", "asile", "expulsion", "déportation",
    ),
    "disability": (
        "disability", "disabled", "adhd", "autism", "iep",
        "handicap", "handicapé", "handicapée", "tdah", "autisme",
        "plan d'intervention",
    ),
    "ethnicity": (
        "ethnicity", "ethnic origin", "ethnicité", "origine ethnique",
    ),
}
# Place-of-care words identify a health pattern only when the candidate
# is not itself an employment/education/client structure (worker vs
# patient). A recurring routine/place at a clinic is health-tier.
_CONDITIONAL_HEALTH_TERMS = ("clinic", "hospital", "medical centre",
                             "medical center", "clinique", "hôpital",
                             "centre médical")
_WORK_KINDS = frozenset({"employment", "education", "client", "course",
                         "project"})


def _term_pattern(term: str) -> re.Pattern:
    return re.compile(r"\b" + re.escape(term) + r"\b", re.IGNORECASE)


_COMPILED_TERMS: dict[str, tuple[re.Pattern, ...]] = {
    category: tuple(_term_pattern(t) for t in terms)
    for category, terms in _CATEGORY_TERMS.items()
}
_COMPILED_CONDITIONAL = tuple(_term_pattern(t) for t in _CONDITIONAL_HEALTH_TERMS)

# --------------------------------------------------------------------------
# CP (row 20): local second signal, fail-closed union.
#
# BS measured 9/9 novel/euphemistic labels passing the closed lexicon
# unscreened (oncology, chemo, sober-since, grief group, methadone,
# "chez le psy", union organizing, job hunt, visa renewal) and those
# misses compound into model egress. The second signal is therefore
# local and deterministic -- sending sensitive text out to ask whether
# it is sensitive would itself be egress -- and union-only: it can add
# a screening verdict, never remove one the lexicon/kind/conditional
# rules produced, so no egress path weakens. It is morphological and
# compositional rather than nine memorised labels: accent-folded token
# stems (oncolog-, chemotherap-, griev-) catch inflections and FR
# cognates, and token pairs catch constructions whose parts are each
# innocuous alone (union+organizing, job+hunt, visa+renewal -- while
# "credit union", "job site" and "Visa card" stay unscreened).
# Unlike place-of-care words these terms describe the person's own
# situation (treatment, recovery, organizing, status), not a workplace,
# so there is no work-kind exemption -- same as "therapy" already.
# Cost is false positives of the church-website kind, accepted
# fail-closed; that fixture stays xfail, it is not bought back here.
_SECOND_SIGNAL_STEMS: dict[str, tuple[str, ...]] = {
    "health": (
        "oncolog", "chemotherap", "chimiotherap", "radiotherap",
        "dialys", "methadon", "buprenorphin", "naltrexon", "suboxon",
        "hospice", "palliati", "bereav", "griev", "sobriet",
        "deuil", "desintox", "sevrage",
        # EH euphemism pack: treatment vocabulary, no innocuous
        # reading for these stems.
        "insulin", "antidepress", "anxiolyt", "antipsychot",
    ),
    "disability": ("wheelchair",),
}
_SECOND_SIGNAL_TOKENS: dict[str, frozenset[str]] = {
    # Exact tokens only: "chemo" must not stem-match "chemist", and
    # FR "psy" is the practitioner, not a prefix of anything else here.
    "health": frozenset({"chemo", "sober", "grief", "psy"}),
    # EH: bare status words the lexicon only caught in phrases
    # ("probation officer"); the bare token is the same fact.
    "legal": frozenset({"probation", "parole"}),
    "religion": frozenset({"rosary", "shabbat", "ramadan"}),
}
# EH: compositional phrases (folded, word-boundary) for euphemisms
# whose parts are innocuous alone and unordered token pairs would
# over-fire ("came out" a film vs "came out to" family). Union-only,
# like every second-signal rule: can add a verdict, never remove.
_SECOND_SIGNAL_PHRASES: dict[str, tuple[str, ...]] = {
    "health": (
        "on the wagon", "off the wagon", "back on the wagon",
        "in the rooms", "one day at a time", "my shrink",
        "the big c", "little white pills",
    ),
    "sexuality": ("came out to", "coming out to", "coming out"),
    "relationship": ("sleeping with", "seeing someone else"),
    "pregnancy_fertility": (
        "bun in the oven", "trying for a baby", "trying to conceive",
    ),
    "finances": ("maxed out", "minimums only", "payday advance"),
    "job_search": ("interviewing elsewhere", "quietly interviewing"),
}
_SECOND_SIGNAL_PAIRS: dict[str, tuple[tuple[frozenset[str], frozenset[str]], ...]] = {
    "health": (
        (frozenset({"recovery"}),
         frozenset({"group", "sponsor", "program", "programme"})),
        (frozenset({"seance", "seances"}),
         frozenset({"psy", "therapie", "psychologue", "psychiatre"})),
        # EH euphemism pairs: each part innocuous alone ("sponsor"
        # an event, "clean" a house); the pair is the sensitive
        # reading. Fail-closed FP cost measured in the EH pack.
        (frozenset({"shrink"}),
         frozenset({"my", "seeing", "session", "appointment"})),
        (frozenset({"pills"}),
         frozenset({"again", "refill", "daily", "prescribed"})),
        (frozenset({"sponsor"}),
         frozenset({"my", "called", "call", "meeting"})),
        (frozenset({"clean"}), frozenset({"since", "sober"})),
        (frozenset({"rooms"}), frozenset({"again", "meeting"})),
    ),
    "politics_union": (
        (frozenset({"union"}),
         frozenset({"organizing", "organising", "organizer", "organiser",
                    "dues", "steward", "picket", "strike", "bargaining",
                    "drive", "local"})),
        (frozenset({"organizing", "organising"}),
         frozenset({"workers", "workplace", "labour", "labor",
                    # EH: "organizing the warehouse floor"
                    "warehouse", "shopfloor", "floor"})),
        (frozenset({"picket"}), frozenset({"line"})),
        (frozenset({"shop"}), frozenset({"steward"})),
        (frozenset({"collective"}), frozenset({"bargaining"})),
        (frozenset({"syndical", "syndicale", "syndicaux"}),
         frozenset({"organisation", "organisateur", "greve", "piquet"})),
    ),
    "job_search": (
        (frozenset({"job"}),
         frozenset({"hunt", "hunting", "seeking", "seeker"})),
        (frozenset({"hunting", "looking"}), frozenset({"job", "emploi"})),
        (frozenset({"seeking", "cherche"}),
         frozenset({"employment", "work", "emploi", "travail"})),
    ),
    "immigration": (
        (frozenset({"visa"}),
         frozenset({"renewal", "renew", "renewing", "extension", "extend",
                    "expiry", "expires", "expired", "interview",
                    "appointment", "status", "stamp", "stamping",
                    "renouvellement", "prolongation"})),
        (frozenset({"residence", "residency"}),
         frozenset({"permit", "renewal", "application", "card"})),
        (frozenset({"work"}), frozenset({"permit"})),
        (frozenset({"citizenship", "citoyennete"}),
         frozenset({"application", "test", "ceremony", "interview",
                    "demande", "examen", "ceremonie"})),
        (frozenset({"permis"}),
         frozenset({"travail", "sejour", "residence"})),
        # EH: "papers still not sorted / pending" status euphemism.
        (frozenset({"papers"}),
         frozenset({"sorted", "pending", "expired", "waiting"})),
    ),
    # EH new-category pairs (innocuous parts: "court" tennis,
    # "mass" physics, "spectrum" light).
    "legal": (
        (frozenset({"court"}),
         frozenset({"date", "hearing", "appearance"})),
    ),
    "religion": (
        (frozenset({"mass"}), frozenset({"sunday", "church"})),
    ),
    "disability": (
        (frozenset({"spectrum"}),
         frozenset({"assessment", "diagnosis", "waitlist"})),
    ),
    "finances": (
        (frozenset({"cards", "card"}),
         frozenset({"maxed", "minimums"})),
    ),
    "ethnicity": (
        (frozenset({"ancestry"}),
         frozenset({"results", "test", "dna"})),
    ),
}


def _folded_text(haystack: str) -> str:
    folded = unicodedata.normalize("NFKD", haystack.casefold())
    return "".join(c for c in folded if not unicodedata.combining(c))


def _folded_tokens(haystack: str) -> frozenset[str]:
    return frozenset(re.findall(r"[a-z0-9]+", _folded_text(haystack)))


def _second_signal_categories(haystack: str) -> tuple[str, ...]:
    tokens = _folded_tokens(haystack)
    if not tokens:
        return ()
    folded = _folded_text(haystack)
    found = []
    for category in SENSITIVE_CATEGORIES:
        phrases = _SECOND_SIGNAL_PHRASES.get(category, ())
        if phrases and any(
                re.search(r"\b" + re.escape(ph) + r"\b", folded)
                for ph in phrases):
            found.append(category)
            continue
        if tokens & _SECOND_SIGNAL_TOKENS.get(category, frozenset()):
            found.append(category)
            continue
        stems = _SECOND_SIGNAL_STEMS.get(category, ())
        if stems and any(t.startswith(s) for t in tokens for s in stems):
            found.append(category)
            continue
        if any(tokens & left and tokens & right
               for left, right in _SECOND_SIGNAL_PAIRS.get(category, ())):
            found.append(category)
    return tuple(found)


def _second_signal_category(haystack: str) -> str | None:
    """CP row-20 second signal: stems/exact tokens/pairs, union-only."""
    found = _second_signal_categories(haystack)
    return found[0] if found else None


def sensitive_category_for(
    kind: str | None,
    label: str | None = None,
    texts: list[str] | tuple[str, ...] = (),
) -> str | None:
    """Deterministic screen: category this kind/label/text would mint."""
    kind_key = str(kind or "").strip().casefold().replace(" ", "_")
    if kind_key in _KIND_CATEGORY:
        return _KIND_CATEGORY[kind_key]
    haystack = " ".join(
        str(t) for t in [label or "", kind or "", *texts] if t
    )
    if not haystack.strip():
        return None
    for category in SENSITIVE_CATEGORIES:
        if any(p.search(haystack) for p in _COMPILED_TERMS[category]):
            return category
    if kind_key not in _WORK_KINDS and any(
        p.search(haystack) for p in _COMPILED_CONDITIONAL
    ):
        return "health"
    # Union-only: reached only when every rule above said unscreened.
    return _second_signal_category(haystack)


def is_sensitive_text(text: str | None, kind: str | None = None) -> bool:
    return sensitive_category_for(kind, text) is not None


def sensitive_categories_for(
    kind: str | None,
    label: str | None = None,
    texts: list[str] | tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Every category the screen detects (egress needs all, not first).

    DL: the lexicon + second signal are a floor, not a proof of
    absence -- BS measured 9/9 novel labels passing the closed
    lexicon before CP, and novel euphemisms will pass again. Callers
    must not claim "screened clean"; they claim "no category
    detected", and uncertain/unknown category tags fail closed via
    ``sensitive_consent_allows``.
    """
    found: list[str] = []
    kind_key = str(kind or "").strip().casefold().replace(" ", "_")
    if kind_key in _KIND_CATEGORY:
        found.append(_KIND_CATEGORY[kind_key])
    haystack = " ".join(
        str(t) for t in [label or "", kind or "", *texts] if t
    )
    if haystack.strip():
        for category in SENSITIVE_CATEGORIES:
            if category in found:
                continue
            if any(p.search(haystack) for p in _COMPILED_TERMS[category]):
                found.append(category)
        if kind_key not in _WORK_KINDS and "health" not in found and any(
            p.search(haystack) for p in _COMPILED_CONDITIONAL
        ):
            found.append("health")
        for category in _second_signal_categories(haystack):
            if category not in found:
                found.append(category)
    return tuple(c for c in SENSITIVE_CATEGORIES if c in found)


# Legacy stored aliases for canonical categories. An unrecognised
# non-empty category tag is NOT in this map and never consented:
# unknown sensitive tags fail closed (DL novel-label rule).
SENSITIVE_CATEGORY_ALIASES = {
    "finance": "finances",
    "politics": "politics_union",
    "banking": "finances",
}


def canonical_sensitive_category(category: str | None) -> str | None:
    """Canonical category, the raw tag if unknown, None if absent."""
    raw = str(category or "").strip().casefold().replace(" ", "_")
    if not raw:
        return None
    if raw in SENSITIVE_CATEGORIES:
        return raw
    return SENSITIVE_CATEGORY_ALIASES.get(raw, raw)


def sensitive_consent_allows(
    category: str | None,
    consent: dict[str, bool] | None,
) -> bool:
    """True only for no category, or a canonical category consented on.

    ``consent=None`` is consent absent (default-off), never consent
    assumed -- a default-on model (DI) must compose with this gate,
    not override it. Unknown category tags are never allowed.
    """
    canonical = canonical_sensitive_category(category)
    if canonical is None:
        return True
    if canonical not in SENSITIVE_CATEGORIES:
        return False
    return bool((consent or {}).get(canonical))


def sensitive_blocks_remote(
    category: str | None,
    consent: dict[str, bool] | None = None,
) -> bool:
    """Remote-egress wall for one category under category consent."""
    return not sensitive_consent_allows(category, consent)


def owner_sensitive_annotation(
    title: str | None,
    kind: str | None = None,
) -> dict:
    """DL scope narrowing: label, don't ban, on owner surfaces.

    The screen gates minting a sensitive label/structure, tier-0
    broadcast (push/voice/lock), scoped-grant payloads, and remote
    egress. It does not gate the authenticated owner seeing or
    accepting their own explicit obligation, hedged. Entries carry
    this annotation so every downstream surface can tell owner-tier
    naming from broadcast-safe naming without re-screening.
    """
    category = sensitive_category_for(kind, title)
    if category is None:
        return {}
    return {
        "sensitive_category": category,
        "audience": "owner",
        "surface_privacy_tier": 2,
        "owner_only": True,
        "broadcast_safe": False,
    }


async def sensitive_consent(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> dict[str, bool]:
    """Kind-3 consent flags; every category defaults off (§4.1).

    Stored on PlanningProfile.data; absence of a profile or of a flag is
    off. Consent is never inferred and never bundled with stream connect.
    """
    from app.models.planning import PlanningProfile

    profile = await session.scalar(
        select(PlanningProfile).where(
            PlanningProfile.owner_user_id == owner_user_id
        )
    )
    stored = {}
    if profile is not None:
        stored = (profile.data or {}).get("sensitive_inference_consent") or {}
    return {c: bool(stored.get(c)) for c in SENSITIVE_CATEGORIES}


async def set_sensitive_consent(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    updates: dict[str, bool],
) -> dict[str, bool]:
    """Explicit owner settings action; unknown categories are rejected."""
    from app.models.planning import PlanningProfile

    unknown = set(updates) - set(SENSITIVE_CATEGORIES)
    if unknown:
        raise ValueError(f"unknown sensitive categories: {sorted(unknown)}")
    profile = await session.scalar(
        select(PlanningProfile).where(
            PlanningProfile.owner_user_id == owner_user_id
        )
    )
    if profile is None:
        profile = PlanningProfile(owner_user_id=owner_user_id, timezone="UTC")
        session.add(profile)
        await session.flush()
    current = dict((profile.data or {}).get("sensitive_inference_consent") or {})
    for category, enabled in updates.items():
        current[category] = bool(enabled)
    profile.data = {**(profile.data or {}),
                    "sensitive_inference_consent": current}
    profile.updated_at = _now()
    session.add(profile)
    await session.flush()
    return {c: bool(current.get(c)) for c in SENSITIVE_CATEGORIES}


# --------------------------------------------------------------------------
# §6 proposal-card completeness
# --------------------------------------------------------------------------

def validate_proposal_card(card: dict, *, consequential: bool) -> list[str]:
    """Renderer refusal list; empty means the card may render (§6.1)."""
    errors: list[str] = []
    if not str(card.get("claim_sentence") or "").strip():
        errors.append("missing claim_sentence")
    if not card.get("supporting"):
        errors.append("missing supporting evidence")
    status = card.get("contradiction_status")
    if status not in {"found", "none_found"}:
        errors.append("missing contradiction_status")
    elif status == "found" and not card.get("contradicting"):
        errors.append("contradiction_status found but no contradicting evidence")
    runner = card.get("runner_up") or {}
    if consequential and not str(runner.get("label") or "").strip():
        errors.append("consequential card missing runner_up")
    provenance = card.get("provenance") or {}
    for key in ("user_side_days", "inbound_only_days", "source_kinds"):
        if key not in provenance:
            errors.append(f"provenance missing {key}")
    if not str(card.get("consequence_of_yes") or "").strip():
        errors.append("missing consequence_of_yes")
    choice_ids = {
        str(c.get("id")) for c in (card.get("choices") or []) if c.get("id")
    }
    for required in ("not_real", "defer", "dont_infer_kind"):
        if required not in choice_ids:
            errors.append(f"choices missing {required}")
    if consequential:
        if choice_ids & {"ratify", "yes", "no", "accept", "reject"}:
            errors.append("consequential card renders a Yes/No verdict")
        # DZ: a multi-person grouping card must NOT offer
        # cluster_only -- that choice ratified the circle as one
        # recurring-context identity carrying every member.
        multi_person_grouping = (
            card.get("identity_merge") is False
            and len(card.get("members") or []) > 1)
        if "cluster_only" not in choice_ids and not multi_person_grouping:
            errors.append("consequential choices missing cluster_only")
    return errors


# --------------------------------------------------------------------------
# §1 ask ledger: accounting + ranking, not a budget (DG).
#
# The old decaying caps (all/structure/commitment sub-caps per phase,
# outstanding <=3, attribution reserve, structure reserve, cold/S1
# exemptions, displacement) rationed *pull* visibility with
# interruption research and starved ratification (structure ratified
# 0 in every c21/c22 cell; DISEASES-caps.md). Removed. What remains:
# every ask is recorded before it shows (shown/decided accounting),
# asks are ranked (attribution first, named S1, priority,
# consequential, value, oldest), commitment asks batch into one
# digest card as presentation, and quality gates (thresholds, card
# completeness, sensitive screen, quarantine) decide whether a card
# is good enough to show at all.
# --------------------------------------------------------------------------

STRUCTURE_ASK_CLASSES = frozenset(
    {"structure", "merge_split", "dormant_reask", "scope"}
)

# Proactive wake question only: interruption-adjacent, <=1/day.
# User-started voice sessions are pull and uncapped.
VOICE_QUESTIONS_PER_DAY = 1


def _attribution_displaced(entry: AskLedgerEntry) -> bool:
    """Legacy (pre-DG) displacement stamp on historical ledger rows.

    Displacement no longer happens; the stamp is still read so
    ask_load_summary keeps counting pre-DG history honestly.
    """
    return bool((entry.snapshot or {}).get("attribution_displaced"))


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def budget_phase_for_age(age_days: float) -> str:
    if age_days <= 14:
        return "cold"
    if age_days <= 90:
        return "forming"
    return "steady"


async def account_age_days(
    session: AsyncSession, owner_user_id: uuid.UUID, *, now: datetime | None = None,
) -> float:
    """Days since first stream connected; falls back to account creation."""
    from app.models.auth import User
    from app.models.sources import SourceConnection

    moment = now or _now()
    first_stream = await session.scalar(
        select(col(SourceConnection.created_at))
        .where(SourceConnection.user_id == owner_user_id)
        .order_by(col(SourceConnection.created_at).asc())
        .limit(1)
    )
    start = first_stream
    if start is None:
        user = await session.get(User, owner_user_id)
        start = user.created_at if user is not None else moment
    return max(0.0, (moment - start).total_seconds() / 86400.0)


def _count_asks(entries: list[AskLedgerEntry]) -> int:
    """Batch sub-items share one recorded charge (one card shown)."""
    seen: set = set()
    for entry in entries:
        seen.add(entry.batch_id or entry.id)
    return len(seen)


async def _ledger_entries(
    session: AsyncSession, owner_user_id: uuid.UUID, *, since: datetime,
) -> list[AskLedgerEntry]:
    return list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == owner_user_id,
            col(AskLedgerEntry.surfaced_at) >= since,
        )
    )).scalars().all())


async def outstanding_ask(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    subject_type: str,
    subject_id: uuid.UUID,
    surface: str | None = None,
) -> AskLedgerEntry | None:
    statement = select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == owner_user_id,
        AskLedgerEntry.subject_type == subject_type,
        AskLedgerEntry.subject_id == subject_id,
        col(AskLedgerEntry.verdict).is_(None),
    )
    if surface is not None:
        statement = statement.where(AskLedgerEntry.surface == surface)
    return (await session.execute(
        statement.order_by(col(AskLedgerEntry.surfaced_at).desc())
    )).scalars().first()


async def budget_denial_reason(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    ask_class: str,
    surface: str,
    batch_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> str | None:
    """Why this ask may not surface now, or None.

    DG: pull surfaces (inbox, brief, map, digest, user-started
    voice session) are never denied -- uncapped, ranked/batched,
    quality-gated. The one remaining denial is the proactive
    voice-wake question, capped at VOICE_QUESTIONS_PER_DAY because
    a spoken question in the wake brief interrupts. Push has its
    own strict cap in attention/escalation.
    """
    if surface != "voice_wake":
        return None
    moment = now or _now()
    entries = await _ledger_entries(
        session, owner_user_id, since=moment - timedelta(days=1))
    today = [e for e in entries
             if e.surface == "voice_wake"
             and e.surfaced_at.date() == moment.date()
             and e.surfaced_at <= moment]
    if batch_id is not None and any(e.batch_id == batch_id for e in today):
        return None  # batch already recorded once
    if _count_asks(today) >= VOICE_QUESTIONS_PER_DAY:
        return "voice_daily_cap"
    return None


def _snapshot_copy(snapshot: dict | None) -> dict:
    """Deep-copy a calibration snapshot; non-JSON values are dropped
    by the round-trip rather than crashing the ask path."""
    if not snapshot:
        return {}
    try:
        return json.loads(json.dumps(snapshot, default=str))
    except (TypeError, ValueError):
        return {}


async def check_and_record_ask(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    ask_class: str,
    subject_type: str,
    subject_id: uuid.UUID,
    surface: str,
    value_score: float = 0.0,
    batch_id: uuid.UUID | None = None,
    surface_privacy_tier: int = 1,
    now: datetime | None = None,
    snapshot: dict | None = None,
) -> tuple[AskLedgerEntry | None, str | None]:
    """Record the ledger row BEFORE surfacing (accounting, DG).

    Re-surfacing the same outstanding ask on the same surface returns
    the existing row without a second charge. Pull asks are never
    denied; only a second proactive voice-wake question in a day
    returns ``(None, "voice_daily_cap")``.
    """
    moment = now or _now()
    existing = await outstanding_ask(
        session, owner_user_id, subject_type=subject_type,
        subject_id=subject_id, surface=surface,
    )
    if existing is not None:
        return existing, None
    reason = await budget_denial_reason(
        session, owner_user_id, ask_class=ask_class, surface=surface,
        batch_id=batch_id, now=moment,
    )
    if reason is not None:
        return None, reason
    phase = budget_phase_for_age(
        await account_age_days(session, owner_user_id, now=moment)
    )
    entry = AskLedgerEntry(
        owner_user_id=owner_user_id, ask_class=ask_class,
        subject_type=subject_type, subject_id=subject_id, surface=surface,
        batch_id=batch_id, budget_phase=phase,
        value_score=float(value_score), surfaced_at=moment,
        surface_privacy_tier=surface_privacy_tier,
        snapshot=_snapshot_copy(snapshot),
    )
    session.add(entry)
    await session.flush()
    return entry, None


async def record_existing_ask(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    ask_class: str,
    subject_type: str,
    subject_id: uuid.UUID,
    surface: str,
    surfaced_at: datetime,
    value_score: float = 0.0,
    batch_id: uuid.UUID | None = None,
    snapshot: dict | None = None,
) -> AskLedgerEntry:
    """Backfill a ledger row for an ask surfaced before the ledger existed.

    Audit completeness only; the ask is already visible and hiding
    it retroactively would be worse.
    """
    existing = await outstanding_ask(
        session, owner_user_id, subject_type=subject_type,
        subject_id=subject_id, surface=surface,
    )
    if existing is not None:
        return existing
    phase = budget_phase_for_age(
        await account_age_days(session, owner_user_id, now=surfaced_at)
    )
    entry = AskLedgerEntry(
        owner_user_id=owner_user_id, ask_class=ask_class,
        subject_type=subject_type, subject_id=subject_id, surface=surface,
        batch_id=batch_id, budget_phase=phase,
        value_score=float(value_score), surfaced_at=surfaced_at,
        snapshot=_snapshot_copy(snapshot),
    )
    session.add(entry)
    await session.flush()
    return entry


async def record_ask_verdict(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    subject_type: str,
    subject_id: uuid.UUID,
    verdict: str,
    surface: str = "inbox",
    ask_class: str = "structure",
    create_if_missing: bool = False,
    now: datetime | None = None,
    snapshot: dict | None = None,
) -> AskLedgerEntry | None:
    """Close the outstanding ledger row for a subject with its verdict."""
    moment = now or _now()
    entry = await outstanding_ask(
        session, owner_user_id, subject_type=subject_type,
        subject_id=subject_id,
    )
    if entry is None:
        # A repeat verdict on the same subject (voice continuation) closes
        # the same ask; it is not a new ask and is not charged again.
        entry = (await session.execute(
            select(AskLedgerEntry).where(
                AskLedgerEntry.owner_user_id == owner_user_id,
                AskLedgerEntry.subject_type == subject_type,
                AskLedgerEntry.subject_id == subject_id,
            ).order_by(col(AskLedgerEntry.surfaced_at).desc())
        )).scalars().first()
    if entry is None:
        if not create_if_missing:
            return None
        phase = budget_phase_for_age(
            await account_age_days(session, owner_user_id, now=moment)
        )
        entry = AskLedgerEntry(
            owner_user_id=owner_user_id, ask_class=ask_class,
            subject_type=subject_type, subject_id=subject_id,
            surface=surface, budget_phase=phase, surfaced_at=moment,
            snapshot=_snapshot_copy(snapshot),
        )
        session.add(entry)
        await session.flush()
    entry.verdict = verdict
    entry.verdict_at = moment
    entry.deliberation_ms = max(
        0, int((moment - entry.surfaced_at).total_seconds() * 1000)
    )
    session.add(entry)
    await session.flush()
    return entry


# --------------------------------------------------------------------------
# §1 completeness (megaloop O): commitment/conflict/map asks charge here.
#
# Every system-initiated verdict request is an ask whatever lane created
# it. ReviewItem kinds map to ledger classes below; kinds absent from the
# map are not verdict asks (capture failures, abstention hints, missed
# reminders, processing-quality notices) and stay uncharged.
#
# DG: commitment asks coalesce into ONE digest card per digest
# window (DIGEST_WINDOW_DAYS by phase) as *presentation* -- members
# named in its payload, expandable on explicit request, visible
# immediately on joining. The window never denies or delays
# visibility (pre-DG it did, to defend <=4/30d). A named S1
# escalation (tier A + consequential + proven reading + real
# title + due within DUE_ESCALATION_WINDOW, hash-valid stamp) gets
# its own card and top rank instead of riding the digest -- ranking,
# not exemption; there is no cap left to be exempt from, and no
# 0.70 conclusion gate left either (DG x DK, integration-24: the
# stamp confidence is a conclusion, so it proves the reading only
# as a lower bound at naming_gate's coin-flip floor; a clean S1 at
# reading 0.78 / conclusion 0.647 ranks). Displacement -- cancelling
# another push -- keeps its stronger >=0.70 stamp bar in
# stakes_gate. Unknown tier is not proven S1 and rides the digest;
# the AT ladder (named lead push due-3d -> digest push -> brief
# naming) reads pending items regardless. Ledger accounting stays
# honest: one charge = one card the user sees; ``ask_load_summary``
# counts distinct charges, never member rows.
REVIEW_ASK_CLASSES: dict[str, str] = {
    "source_obligation": "commitment",
    "note_actions": "commitment",
    "claim_confirmation": "commitment",
    "claim_conflict": "commitment",
    "commitment_revision": "commitment",
    "commitment_update": "commitment",
    "commitment_acceptance": "commitment",
    "shape_proposal": "commitment",
    # DA: the one batched attribution ask per held pile records in
    # the structure class like other identity asks; coalesced per pile
    # in shared_device.ensure_attribution_review_cards.
    "attribution_correction": "structure",
    "entity_merge": "merge_split",
    "entity_resolution": "merge_split",
    # BO adjudication cards (charged at creation with model/prompt
    # calibration snapshot; mapped here so verdicts close the row).
    "structure_merge": "merge_split",
    "commitment_merge": "merge_split",
    "identity_conflict": "merge_split",
}
_BATCHED_REVIEW_KINDS = frozenset({"source_obligation", "note_actions"})
DUE_ESCALATION_WINDOW = timedelta(hours=72)
# One commitment digest card per window (presentation batching);
# the window lengthens as the account matures so a steady account
# sees fewer, fuller digest cards. Joining/opening never denies.
DIGEST_WINDOW_DAYS: dict[str, int] = {"cold": 2, "forming": 3, "steady": 10}


# CA: S1 metadata is stamped, never inferred from a bare tier flag.
# Tier-A stamping was once incomplete upstream, so the named-S1
# classification was unreachable: BQ caches the tier on the
# commitment, while the card carried a prefixed title, maybe no due
# in its payload, and maybe no confidence column (school acceptance
# cards). The stamp below copies tier/consequential/confidence/
# title/due from authoritative rows (linked commitment's hash-valid
# BQ cache, claim/preview, item columns) into payload["s1_metadata"]
# at commitment creation, review-card creation/charge, and nightly
# classification. Fail-closed throughout: a bare {"tier": "A"} with
# no stakes hash matching this exact title+due, a stale hash after a
# rename/re-date, missing confidence, or an escalation-flipped
# consequential flag stamps tier/eligible as unproven and the card
# rides the digest (AT ladder still names it). Stamping ratifies
# nothing: silence is not consent.
_S1_TITLE_PREFIXES = (
    "Track this obligation? ", "Check the photo before tracking: ",
    "Confirm this task: ", "Confirm this obligation: ",
    "Review discovered work: ", "Review actions from your note",
    "Back on? Reopen tracking: ", "Track this? ",
    "Check this deadline? ",
)
_S1_TIERS = frozenset({"A", "B", "C", "none"})


def obligation_title(title: str | None) -> str:
    """The obligation's own name, stripped of card framing prefixes."""
    text = str(title or "").strip()
    for prefix in _S1_TITLE_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):].strip(" :.-")
            break
    return text


def _valid_stakes(stakes, title: str, due_date: str | None) -> dict | None:
    """Hash-valid cached stakes for this exact title+due, else None.

    The hash is BQ's rename/re-date guard: a tier judged for another
    title or date must not keep exempting (or silencing) this one.
    A tier with no hash is an unproven assertion, not a cache.
    """
    if not isinstance(stakes, dict) or stakes.get("tier") not in _S1_TIERS:
        return None
    if not title:
        return None
    from app.services.stakes_gate import stakes_hash

    if stakes.get("hash") != stakes_hash(title, due_date):
        return None
    return stakes


def build_s1_metadata(
    *, title: str, due_date: str | None, due_at: str | None = None,
    tier: str | None = None, push: bool | None = None,
    consequential: bool = False, confidence: float | None = None,
    source: str = "stamp", stakes_hash_value: str | None = None,
) -> dict:
    """One stamped S1 metadata block (commitment data / card payload)."""
    clean_title = obligation_title(title)
    if tier not in _S1_TIERS:
        tier = None
        push = None
    elif tier in {"A", "B"}:
        push = True  # EP admission floor, incl. legacy B/false caches
    elif tier == "none":
        push = False
    if stakes_hash_value is None and tier is not None and clean_title:
        from app.services.stakes_gate import stakes_hash

        stakes_hash_value = stakes_hash(clean_title, due_date)
    proven_confidence = (
        float(confidence) if isinstance(confidence, (int, float))
        and not isinstance(confidence, bool)
        and 0.0 <= float(confidence) <= 1.0 else None
    )
    from app.services.naming_gate import proven_reading_confidence

    eligible = bool(
        tier == "A" and consequential
        and proven_reading_confidence(
            stamped_conclusion=proven_confidence) is not None
        and clean_title
        and clean_title.casefold().strip(" :.-") not in _GENERIC_S1_TITLES
        and (due_date or due_at)
    )
    return {
        "tier": tier,
        "push": push,
        "consequential": bool(consequential),
        "confidence": proven_confidence,
        "title": clean_title,
        "due_date": due_date,
        "due_at": due_at,
        "stakes_hash": stakes_hash_value if tier is not None else None,
        "source": source,
        "eligible_named_s1": eligible,
    }


def stamp_commitment_s1_metadata(
    commitment, *, consequential: bool | None = None,
    confidence: float | None = None, source: str = "commitment_creation",
) -> dict:
    """Stamp S1 metadata on a commitment at creation / tier arrival.

    Tier comes only from the hash-valid BQ cache already on the row;
    a forged or stale ``data["stakes"]`` is dropped, not stamped.
    Consequential/confidence are taken from the caller/row as
    proposed -- never invented from due-soon-ness or user capture.
    The caller flushes/commits.
    """
    from app.services.commitments import commitment_local_due_date

    data = dict(getattr(commitment, "data", None) or {})
    title = str(getattr(commitment, "title", "") or "")
    due_date = commitment_local_due_date(commitment)
    stakes = _valid_stakes(data.get("stakes"), title, due_date)
    if stakes is None:
        data.pop("stakes", None)
        data.pop("stakes_tier", None)
    prior = data.get("s1_metadata") if isinstance(
        data.get("s1_metadata"), dict) else {}
    if consequential is None:
        consequential = bool(
            data.get("consequential", prior.get("consequential", False)))
    if confidence is None:
        confidence = getattr(commitment, "confidence", None)
        if confidence is None:
            confidence = prior.get("confidence")
    due_at = getattr(commitment, "due_at", None)
    metadata = build_s1_metadata(
        title=title, due_date=due_date,
        due_at=due_at.isoformat() if due_at else None,
        tier=(stakes or {}).get("tier"),
        push=(stakes or {}).get("push"),
        consequential=bool(consequential), confidence=confidence,
        source=source,
        stakes_hash_value=(stakes or {}).get("hash"),
    )
    data["s1_metadata"] = metadata
    commitment.data = data
    return metadata


def stakes_tier_for_item(item) -> str | None:
    """Proven stakes tier stamped on a review item, if any.

    Only the stamped metadata / hash-valid stakes cache count; a
    bare payload tier assertion is unproven and reads as unknown.
    """
    payload = getattr(item, "payload", None) or {}
    metadata = payload.get("s1_metadata")
    if isinstance(metadata, dict) and metadata.get("tier") in _S1_TIERS:
        stakes = _valid_stakes(
            {"tier": metadata["tier"], "hash": metadata.get("stakes_hash")},
            str(metadata.get("title") or ""),
            metadata.get("due_date"),
        )
        if stakes is not None:
            return str(metadata["tier"])
        return None
    title = obligation_title(getattr(item, "title", ""))
    due_date = payload.get("due_date") or payload.get("due_local_date")
    stakes = _valid_stakes(
        payload.get("stakes"), title,
        str(due_date)[:10] if due_date else None)
    return str(stakes["tier"]) if stakes else None


# Titles that name nothing: a generic placeholder is not a named S1
# escalation however the other gates read (integration-14).
_GENERIC_S1_TITLES = frozenset({
    "deadline", "obligation", "reminder", "untitled", "commitment",
    "task", "todo", "to do", "due", "action required", "important",
    "confirm this task", "possible deadline",
})


def is_named_s1_escalation(item, due_at: datetime | None,
                           moment: datetime) -> bool:
    """A named, tier-A, due-soon obligation (ranking/presentation).

    DG: this no longer exempts anything -- there is no pull cap.
    It decides own-card vs digest batching and top rank. CA: every
    element must be *stamped* in payload["s1_metadata"] and still
    consistent with the card (title, due, hash, consequential as
    proposed, proven confidence). Unstamped, stale, or bare-tier
    cards fail closed to the digest.
    """
    if due_at is None or due_at > moment + DUE_ESCALATION_WINDOW:
        return False
    payload = getattr(item, "payload", None) or {}
    # Quarantined attribution is never S1 (BX): an un-attributed
    # obligation rides the attribution queue, never named.
    if payload.get("attribution_pending") or payload.get("quarantined") \
            or payload.get("attribution_quarantined"):
        return False
    if payload.get("cancellation"):
        return False
    # Consequential as proposed; the escalation sweep's priority flip
    # must not launder a low-stakes item into S1 (same wall as AT).
    if not getattr(item, "consequential", False):
        return False
    if payload.get("escalation_consequential"):
        return False
    metadata = payload.get("s1_metadata")
    if not isinstance(metadata, dict) or not metadata.get(
            "eligible_named_s1"):
        return False
    if metadata.get("tier") != "A" or not metadata.get("consequential"):
        return False
    title = obligation_title(
        str(metadata.get("title") or getattr(item, "title", "") or ""))
    if not title or title.casefold().strip(" :.-") in _GENERIC_S1_TITLES:
        return False
    # The stamp must describe this card, not another obligation that
    # once shared the payload (upsert merges payloads).
    card_title = obligation_title(str(getattr(item, "title", "") or ""))
    if card_title and card_title.casefold() != title.casefold() \
            and not card_title.casefold().endswith(title.casefold()):
        return False
    due_date = metadata.get("due_date")
    if due_date and str(due_date)[:10] != due_at.date().isoformat() \
            and not metadata.get("due_at"):
        # Date-only stamps govern by calendar date; an exact due_at
        # stamp (below) governs by instant instead.
        return False
    if metadata.get("due_at"):
        stamped_due = _parse_due_value(metadata.get("due_at"))
        if stamped_due is None or abs(
                (stamped_due - due_at).total_seconds()) > 36 * 3600:
            return False
    if _valid_stakes(
            {"tier": "A", "hash": metadata.get("stakes_hash")},
            title, str(due_date)[:10] if due_date else None) is None:
        return False
    # The stamp must prove the reading (conclusion as lower bound
    # at the coin-flip floor, DK), and a present card confidence
    # below that floor vetoes a stale stamp.
    from app.services.naming_gate import (
        READING_FLOOR,
        proven_reading_confidence,
    )

    if proven_reading_confidence(
            stamped_conclusion=metadata.get("confidence")) is None:
        return False
    card_confidence = getattr(item, "confidence", None)
    if isinstance(card_confidence, (int, float)) \
            and float(card_confidence) < READING_FLOOR:
        return False
    return True


async def review_item_quarantined(session: AsyncSession, item) -> bool:
    """BX quarantine for a review card, however it was minted.

    Payload flags, a quarantined source capture (unknown/other actor
    or unknown subject with no open partition), or a held commitment
    behind a commitment_acceptance card. The attribution queue owns
    these; no digest card, brief or push may name them.
    """
    payload = getattr(item, "payload", None) or {}
    if getattr(item, "kind", None) == "attribution_correction":
        # DA: this card IS the attribution decision; quarantining it
        # would re-create the smoke-c17 starvation it exists to fix.
        # It names no held obligation title, only the guessed
        # addressee and count.
        return False
    from app.models.captures import Capture
    from app.models.files import Commitment
    from app.services.shared_device import commitment_quarantined

    # Linked rows are the truth when present: a payload flag stamped
    # at quarantine time must not outlive an owner correction that
    # cleaned the capture/commitment. Payload flags decide only for
    # cards with no resolvable linkage.
    linked = False
    capture_ids = [getattr(item, "capture_id", None),
                   payload.get("capture_id"),
                   payload.get("source_capture_id")]
    for raw in capture_ids:
        if not raw:
            continue
        try:
            capture_id = raw if isinstance(raw, uuid.UUID) \
                else uuid.UUID(str(raw))
        except (ValueError, TypeError):
            continue
        capture = (await session.execute(select(Capture).where(
            Capture.id == capture_id).execution_options(
            populate_existing=True))).scalars().first()
        if capture is not None and capture.user_id == item.user_id:
            linked = True
            if capture.subject_id is None and (
                    capture.actor_kind != "owner"
                    or (capture.subject_kind or "self") == "unknown"):
                return True
    commitment_raw = payload.get("commitment_id") or (
        str(item.source_id)
        if getattr(item, "source_type", None) == "commitment" else None)
    if commitment_raw:
        try:
            commitment = (await session.execute(select(Commitment).where(
                Commitment.id == uuid.UUID(str(commitment_raw))
            ).execution_options(populate_existing=True))).scalars().first()
        except (ValueError, TypeError):
            commitment = None
        if commitment is not None \
                and commitment.owner_user_id == item.user_id:
            linked = True
            if commitment_quarantined(commitment.data):
                return True
    # EM: a card naming the pending-attribution person is
    # quarantined for digest/brief/push however it was minted
    # (plain twin of a held obligation), linkage or not.
    from app.services.shared_device import attribution_wall_label

    if await attribution_wall_label(
            session, item.user_id,
            [getattr(item, "title", None), payload.get("label"),
             payload.get("obligation_title")]):
        return True
    if linked:
        return False
    return bool(payload.get("attribution_pending")
                or payload.get("quarantined")
                or payload.get("attribution_quarantined"))


def ask_load_summary(entries: list[AskLedgerEntry]) -> dict:
    """Honest ask load: cards the user saw, not audit rows.

    Digest members share one batch charge and are presented as one
    card, so they count once; every other row is its own card.
    """
    cards: dict = {}
    for entry in entries:
        if _attribution_displaced(entry):
            continue  # withdrawn pre-decision; member_rows still counts it
        cards.setdefault(entry.batch_id or entry.id, entry.ask_class)
    by_class: dict[str, int] = {}
    for ask_class in cards.values():
        by_class[ask_class] = by_class.get(ask_class, 0) + 1
    return {"cards": len(cards), "by_class": by_class,
            "member_rows": len(entries)}


async def _open_digest_batch(
    session: AsyncSession, owner_user_id: uuid.UUID, *,
    moment: datetime, phase: str,
) -> uuid.UUID | None:
    """Batch id of the owner's still-open commitment digest, if any."""
    window = timedelta(days=DIGEST_WINDOW_DAYS[phase])
    entries = await _ledger_entries(
        session, owner_user_id, since=moment - window)
    opened: dict[uuid.UUID, datetime] = {}
    for entry in entries:
        if entry.ask_class != "commitment" or entry.batch_id is None:
            continue
        snapshot = entry.snapshot or {}
        if not snapshot.get("digest"):
            continue
        raw = snapshot.get("digest_opened_at")
        try:
            opened_at = datetime.fromisoformat(str(raw)) if raw else None
        except ValueError:
            opened_at = None
        if opened_at is None or opened_at <= moment - window:
            continue
        if opened_at > moment:
            continue
        previous = opened.get(entry.batch_id)
        if previous is None or opened_at < previous:
            opened[entry.batch_id] = opened_at
    if not opened:
        return None
    return max(opened, key=lambda batch: opened[batch])


def review_ask_class(item) -> str | None:
    """Ledger class for a ReviewItem, or None if it is not a verdict ask."""
    ask_class = REVIEW_ASK_CLASSES.get(str(getattr(item, "kind", "") or ""))
    if ask_class is not None:
        return ask_class
    if getattr(item, "kind", None) == "proposed_action":
        action = ((getattr(item, "payload", None) or {}).get("action") or {})
        if action.get("action_type") == "create_commitment":
            return "commitment"
    return None


def _parse_due_value(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        from datetime import UTC as _UTC

        parsed = parsed.astimezone(_UTC).replace(tzinfo=None)
    if len(text) == 10:  # date only: due end of that day
        parsed = parsed.replace(hour=23, minute=59)
    return parsed


def review_item_due_at(item) -> datetime | None:
    """Earliest obligation deadline named on a review item, if any."""
    payload = getattr(item, "payload", None) or {}
    candidates = [
        payload.get("due_at"), payload.get("new_due_at"),
        payload.get("due_date"), payload.get("due_local_date"),
        (payload.get("moved_deadline") or {}).get("to_due_date"),
        (payload.get("cancellation") or {}).get("due_date"),
        (payload.get("restated_completed") or {}).get("new_due_date"),
    ]
    action = payload.get("action") or {}
    candidates += [action.get("due_at"), action.get("due_date")]
    parsed = [d for d in (_parse_due_value(c) for c in candidates) if d]
    return min(parsed) if parsed else None



def _linked_commitment_ids(item) -> list[uuid.UUID]:
    payload = getattr(item, "payload", None) or {}
    # I15 CAxidentity: only a true link counts. A moved_deadline /
    # cancellation match is a candidate the owner has not decided --
    # stamping from it filled commitment_id + obligation_title from
    # the matched row, which made preview skip the possible-
    # duplicate blocker and bulk-accept a renamed restatement.
    raw_values = [
        payload.get("commitment_id"),
        payload.get("existing_commitment_id"),
    ]
    if getattr(item, "source_type", None) == "commitment":
        raw_values.append(str(item.source_id))
    out: list[uuid.UUID] = []
    for raw in raw_values:
        if not raw:
            continue
        try:
            value = raw if isinstance(raw, uuid.UUID) else uuid.UUID(str(raw))
        except (ValueError, TypeError):
            continue
        if value not in out:
            out.append(value)
    return out


async def stamp_review_item_s1_metadata(
    session: AsyncSession, item, *, now: datetime | None = None,
) -> dict:
    """Stamp tier/consequential/confidence/title/due on a review card.

    Sources, in authority order: the linked commitment (title, due,
    confidence, hash-valid BQ tier, creation stamp), the claim /
    accept-preview behind a source obligation, then the card's own
    columns/payload. Anything unproven stamps as None/False --
    fail-closed to the BW digest, never exempt on assertion. A bare
    or stale payload tier is removed so no other surface trusts it.
    Fills missing payload due/title fields from the linked rows so
    the AT ladder and due parsing see the same obligation. Ratifies
    nothing; the caller commits.
    """
    from app.models.files import Commitment
    from app.services.commitments import commitment_local_due_date

    payload = dict(getattr(item, "payload", None) or {})
    commitment = None
    for commitment_id in _linked_commitment_ids(item):
        row = (await session.execute(select(Commitment).where(
            Commitment.id == commitment_id).execution_options(
            populate_existing=True))).scalars().first()
        if row is not None and row.owner_user_id == item.user_id:
            commitment = row
            break

    claim = None
    claim_raw = payload.get("claim_id") or (
        str(item.source_id)
        if getattr(item, "source_type", None) == "memory_claim" else None)
    if claim_raw:
        try:
            from app.models.claims import MemoryClaim

            row = await session.get(MemoryClaim, uuid.UUID(str(claim_raw)))
            if row is not None and row.owner_user_id == item.user_id:
                claim = row
                if commitment is None and row.canonical_target_type \
                        == "commitment" and row.canonical_target_id:
                    linked = await session.get(
                        Commitment, row.canonical_target_id)
                    if linked is not None \
                            and linked.owner_user_id == item.user_id:
                        commitment = linked
        except (ValueError, TypeError):
            claim = None

    preview: dict = {}
    if getattr(item, "kind", None) == "source_obligation":
        try:
            from app.services.inbox import obligation_previews

            preview = (await obligation_previews(
                session, [item], now=now or _now(),
                include_moved=False)).get(item.id) or {}
        except Exception:
            preview = {}

    action = payload.get("action") or {}
    proposed = {}
    if claim is not None:
        proposed = (claim.data or {}).get("proposed_action") or {}
    title_candidates = [
        getattr(commitment, "title", None),
        preview.get("title"),
        proposed.get("title"),
        (payload.get("moved_deadline") or {}).get("title"),
        action.get("title"),
        obligation_title(getattr(item, "title", "")),
    ]
    title = next(
        (obligation_title(str(t)) for t in title_candidates
         if t and obligation_title(str(t))), "")

    due_at_value = (
        payload.get("due_at") or payload.get("new_due_at")
        or preview.get("due_at") or action.get("due_at")
        or (commitment.due_at.isoformat()
            if commitment is not None and commitment.due_at else None)
    )
    due_date_value = (
        payload.get("due_date") or payload.get("due_local_date")
        or (payload.get("moved_deadline") or {}).get("to_due_date")
        or preview.get("due_date") or action.get("due_date")
        or (commitment_local_due_date(commitment)
            if commitment is not None else None)
    )
    if due_date_value:
        due_date_value = str(due_date_value)[:10]
    elif due_at_value:
        parsed_due = _parse_due_value(due_at_value)
        due_date_value = parsed_due.date().isoformat() if parsed_due else None

    confidences = [
        value for value in (
            getattr(item, "confidence", None),
            preview.get("confidence"),
            getattr(claim, "conclusion_confidence", None),
            getattr(commitment, "confidence", None),
        ) if isinstance(value, (int, float))
        and not isinstance(value, bool)
    ]
    # Minimum of proven confidences: disagreement fails closed.
    confidence = min(confidences) if confidences else None

    commitment_meta = {}
    if commitment is not None:
        raw_meta = (commitment.data or {}).get("s1_metadata")
        if isinstance(raw_meta, dict):
            commitment_meta = raw_meta
    consequential = bool(getattr(item, "consequential", False))
    if not consequential and commitment_meta.get("consequential") \
            and getattr(item, "kind", None) in {
                "commitment_acceptance", "commitment_update",
                "commitment_revision"}:
        # Creation-stamped consequential-as-proposed for a card whose
        # minting lane forgot the column; never for source cards the
        # proposer deliberately left non-consequential.
        consequential = True
    if payload.get("escalation_consequential") or payload.get("cancellation"):
        consequential = False

    stakes = None
    source = "review_card"
    if commitment is not None:
        stakes = _valid_stakes(
            (commitment.data or {}).get("stakes"), title, due_date_value)
        if stakes is not None:
            source = "commitment_stakes_cache"
    if stakes is None:
        stakes = _valid_stakes(payload.get("stakes"), title, due_date_value)
        if stakes is not None:
            source = "payload_stakes_cache"
    if stakes is None and claim is not None:
        stakes = _valid_stakes(
            (claim.data or {}).get("stakes"), title, due_date_value)
        if stakes is not None:
            source = "claim_stakes_cache"

    metadata = build_s1_metadata(
        title=title, due_date=due_date_value,
        due_at=str(due_at_value) if due_at_value else None,
        tier=(stakes or {}).get("tier"), push=(stakes or {}).get("push"),
        consequential=consequential, confidence=confidence,
        source=source, stakes_hash_value=(stakes or {}).get("hash"),
    )
    payload["s1_metadata"] = metadata
    if stakes is not None:
        payload["stakes"] = {
            "tier": stakes["tier"], "push": stakes.get("push"),
            "hash": stakes["hash"], "source": source,
        }
    else:
        payload.pop("stakes", None)
        payload.pop("stakes_tier", None)
    if title:
        payload.setdefault("obligation_title", title)
    if due_date_value and not payload.get("due_date"):
        payload["due_date"] = due_date_value
    if due_at_value and not payload.get("due_at"):
        payload["due_at"] = str(due_at_value)
    if commitment is not None and not payload.get("commitment_id"):
        payload["commitment_id"] = str(commitment.id)
    item.payload = payload
    session.add(item)
    await session.flush()
    return metadata


async def charge_commitment_digest_ask(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    subject_type: str,
    subject_id: uuid.UUID,
    surface: str,
    value_score: float = 0.0,
    now: datetime | None = None,
) -> tuple[AskLedgerEntry | None, str | None, uuid.UUID | None]:
    """Coalesced commitment ask (digest presentation), any surface.

    Joins the owner's open digest card at no extra charge, else
    opens a new digest. Never denied for budget (DG); the only
    refusal is attribution quarantine. Returns
    ``(entry, reason, digest_batch_id)``. Named-S1 own-card
    presentation lives in ``charge_review_item_ask``.
    """
    moment = now or _now()
    # BX: a quarantined open loop never joins/opens a digest
    # card, even if an earlier charge is still outstanding.
    if subject_type == "open_loop":
        from app.models.open_loops import OpenLoop
        from app.services.shared_device import commitment_quarantined

        loop = (await session.execute(select(OpenLoop).where(
            OpenLoop.id == subject_id).execution_options(
            populate_existing=True))).scalars().first()
        if loop is not None and loop.owner_user_id == owner_user_id \
                and commitment_quarantined(loop.data):
            return None, "attribution_quarantined", None
    existing = await outstanding_ask(
        session, owner_user_id, subject_type=subject_type,
        subject_id=subject_id,
    )
    if existing is not None:
        return existing, None, existing.batch_id
    phase = budget_phase_for_age(
        await account_age_days(session, owner_user_id, now=moment))
    open_batch = await _open_digest_batch(
        session, owner_user_id, moment=moment, phase=phase)
    if open_batch is not None:
        entry = await record_existing_ask(
            session, owner_user_id, ask_class="commitment",
            subject_type=subject_type, subject_id=subject_id,
            surface=surface, surfaced_at=moment,
            value_score=value_score, batch_id=open_batch,
            snapshot={"digest": True, "digest_joined": True},
        )
        return entry, None, open_batch
    batch_id = uuid.uuid4()
    entry, reason = await check_and_record_ask(
        session, owner_user_id, ask_class="commitment",
        subject_type=subject_type, subject_id=subject_id, surface=surface,
        value_score=value_score, batch_id=batch_id, now=moment,
        snapshot={"digest": True, "digest_opened_at": moment.isoformat()},
    )
    if entry is None:
        return None, reason, None
    return entry, None, batch_id


def _deferred_at(item, moment: datetime) -> str:
    """First-deferral timestamp, preserved across retries.

    Deferral now means quarantine only (DG removed budget denial);
    the first stamp stays so held duration reads honestly.
    """
    prior = ((getattr(item, "payload", None) or {}).get("ask_deferred")
             or {})
    return str(prior.get("at") or moment.isoformat())


async def charge_review_item_ask(
    session: AsyncSession,
    item,
    *,
    now: datetime | None = None,
) -> tuple[AskLedgerEntry | None, str | None]:
    """Record a pending ReviewItem ask before it is visible (DG).

    Returns ``(entry, None)`` when the ask may surface. The only
    refusal is attribution quarantine -- a privacy wall, not a
    budget: the card stays pending/invisible (``ask_deferred``)
    until attribution correction. Commitment asks coalesce into
    the open digest card (presentation); a named S1 gets its own
    card and top rank. Attribution asks surface immediately and
    rank first; they never block or displace other asks.
    Re-charging an outstanding ask reuses its row. Non-ask kinds
    return ``(None, None)`` unless a legacy budget deferral is
    still stamped on them, which now clears and records.
    """
    if getattr(item, "status", "pending") != "pending":
        return None, None
    moment = now or _now()
    # BX: quarantine beats every ask path -- an outstanding digest
    # charge, named-S1 presentation, and non-ask hint kinds alike.
    # Correction to the owner reuses any earlier charge below, so
    # nothing is double-charged.
    if await review_item_quarantined(session, item):
        item.payload = {
            **(item.payload or {}),
            "attribution_quarantined": True,
            "ask_deferred": {"reason": "attribution_quarantined",
                             "at": _deferred_at(item, moment)},
        }
        session.add(item)
        await session.flush()
        return None, "attribution_quarantined"
    ask_class = review_ask_class(item)
    if ask_class is None:
        # Inferred-structure / model-layer cards record outside
        # REVIEW_ASK_CLASSES. A card still carrying a pre-DG budget
        # deferral (or displacement stamp) becomes visible now,
        # recorded exactly once; quarantine above still wins.
        if not (item.payload or {}).get("ask_deferred"):
            return None, None
        existing = await outstanding_ask(
            session, item.user_id, subject_type="review_item",
            subject_id=item.id, surface="inbox")
        if existing is None and item.source_type and item.source_id:
            existing = await outstanding_ask(
                session, item.user_id, subject_type=item.source_type,
                subject_id=item.source_id, surface="inbox")
        if existing is not None:
            _clear_ask_deferred(item)
            session.add(item)
            await session.flush()
            return existing, None
        deferred_class = str(
            (item.payload or {}).get("ask_class") or "structure")
        if item.source_type == "inferred_structure" and item.source_id:
            subject_type, subject_id = "inferred_structure", item.source_id
        else:
            subject_type, subject_id = "review_item", item.id
        entry, _reason = await check_and_record_ask(
            session, item.user_id, ask_class=deferred_class,
            subject_type=subject_type, subject_id=subject_id,
            surface="inbox",
            value_score=float(getattr(item, "confidence", None) or 0.0),
            now=moment)
        _clear_ask_deferred(item)
        session.add(item)
        await session.flush()
        return entry, None
    if ask_class == "commitment":
        # CA: stamp tier/consequential/confidence/title/due from the
        # linked commitment/claim/preview before the digest/rank
        # decision, however the card was minted. Fail-closed:
        # unproven stamps ride the digest. Re-stamping on re-charge
        # lets a nightly tier-A arrival rank as named S1.
        await stamp_review_item_s1_metadata(session, item, now=moment)
    existing = await outstanding_ask(
        session, item.user_id, subject_type="review_item",
        subject_id=item.id, surface="inbox",
    )
    if existing is not None:
        _clear_ask_deferred(item)
        return existing, None
    _meta = (item.payload or {}).get("s1_metadata") or {}
    value_score = float(
        getattr(item, "confidence", None)
        or _meta.get("confidence") or 0.0)
    due_at = review_item_due_at(item)
    if ask_class == "commitment" and is_named_s1_escalation(
            item, due_at, moment):
        # Own card, top rank -- presentation, not exemption (DG).
        entry = await record_existing_ask(
            session, item.user_id, ask_class=ask_class,
            subject_type="review_item", subject_id=item.id, surface="inbox",
            surfaced_at=moment, value_score=value_score,
            snapshot={"s1_named": True, "stakes_tier": "A"},
        )
        item.payload = {
            **(item.payload or {}),
            "ask_ledger": {"entry_id": str(entry.id), "ask_class": ask_class,
                           "s1_named": True, "stakes_tier": "A"},
        }
        _clear_ask_deferred(item)
        session.add(item)
        await session.flush()
        return entry, None
    if ask_class == "commitment":
        entry, reason, batch_id = await charge_commitment_digest_ask(
            session, item.user_id, subject_type="review_item",
            subject_id=item.id, surface="inbox",
            value_score=value_score, now=moment,
        )
        if entry is None:  # quarantine only (defense in depth)
            item.payload = {
                **(item.payload or {}),
                "ask_deferred": {"reason": reason,
                                 "at": _deferred_at(item, moment)},
            }
            session.add(item)
            await session.flush()
            return None, reason
        item.payload = {
            **(item.payload or {}),
            "ask_ledger": {
                "entry_id": str(entry.id), "ask_class": ask_class,
                "digest": True, "digest_batch_id": str(batch_id),
            },
        }
        _clear_ask_deferred(item)
        session.add(item)
        await session.flush()
        return entry, None
    entry, _reason = await check_and_record_ask(
        session, item.user_id, ask_class=ask_class,
        subject_type="review_item", subject_id=item.id, surface="inbox",
        value_score=value_score, now=moment,
        snapshot=({"attribution": True}
                  if item.kind == "attribution_correction" else None),
    )
    item.payload = {
        **(item.payload or {}),
        "ask_ledger": {"entry_id": str(entry.id), "ask_class": ask_class},
    }
    _clear_ask_deferred(item)
    session.add(item)
    await session.flush()
    return entry, None


def ask_rank_key(item, *, now: datetime | None = None) -> tuple:
    """Inbox/brief ranking for uncapped asks (DG, DP value x unlock).

    Attribution first (it unblocks held deadlines), then named S1,
    then value x unlock x urgency, oldest first. Ranking decides
    order and the brief's top item; it never hides a card.
    """
    from app.services.ask_quality import rank_key

    return rank_key(item, now=now or _now())


def _clear_ask_deferred(item) -> None:
    payload = getattr(item, "payload", None) or {}
    if "ask_deferred" in payload or "attribution_quarantined" in payload:
        item.payload = {
            k: v for k, v in payload.items()
            if k not in {"ask_deferred", "attribution_quarantined"}}


def ask_is_deferred(item) -> bool:
    return bool((getattr(item, "payload", None) or {}).get("ask_deferred"))


async def charge_subject_ask(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    ask_class: str,
    subject_type: str,
    subject_id: uuid.UUID,
    surface: str,
    value_score: float = 0.0,
    now: datetime | None = None,
) -> tuple[AskLedgerEntry | None, str | None]:
    """Record an ask on a non-Inbox surface, reusing any outstanding row.

    The same ask shown on the map and in the Inbox is one ask, so an
    outstanding row on any surface satisfies the record instead of
    double-counting shown load. Pull surfaces are never denied (DG).
    """
    existing = await outstanding_ask(
        session, owner_user_id, subject_type=subject_type,
        subject_id=subject_id,
    )
    if existing is not None:
        return existing, None
    return await check_and_record_ask(
        session, owner_user_id, ask_class=ask_class,
        subject_type=subject_type, subject_id=subject_id, surface=surface,
        value_score=value_score, now=now,
    )


def serialize_ask_entry(entry: AskLedgerEntry) -> dict:
    return {
        "id": str(entry.id),
        "ask_class": entry.ask_class,
        "subject_type": entry.subject_type,
        "subject_id": str(entry.subject_id),
        "surface": entry.surface,
        "batch_id": str(entry.batch_id) if entry.batch_id else None,
        "budget_phase": entry.budget_phase,
        "value_score": entry.value_score,
        "surfaced_at": entry.surfaced_at.isoformat(),
        "verdict": entry.verdict,
        "verdict_at": entry.verdict_at.isoformat() if entry.verdict_at else None,
        "deliberation_ms": entry.deliberation_ms,
        "surface_privacy_tier": entry.surface_privacy_tier,
        "snapshot": entry.snapshot or {},
    }
