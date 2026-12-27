"""Generic signal facets over existing Events — no semantic categories.

``app="Slack"`` is a facet value, not "work". Dictionaries of known apps /
domains exist only as weak, capped priors in the org-role scorer, never as
rules here. Sessions (or 30-minute-gap groups of events when the sessionizer
has not run yet) are the unit of inference: a 6-hour workday is ~1-3 units,
not 4,000 ActivityWatch events. That is also the volume-domination fix.
"""

import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import urlparse

from app.models.ingest import Event
from app.services.textnorm import tokens as _unicode_tokens

PERSONAL_EMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com",
    "yahoo.com", "icloud.com", "me.com", "proton.me", "protonmail.com",
    "aol.com", "gmx.com", "mail.com",
})

STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "this", "that", "your", "you",
    "are", "was", "were", "will", "have", "has", "had", "not", "but",
    "all", "can", "our", "out", "new", "get", "one", "two", "day",
    "http", "https", "www", "com", "org", "net", "html", "index",
    "home", "page", "login", "sign", "inbox", "mail", "calendar",
    "meeting", "meet", "call", "event", "reminder", "untitled",
})

# Tokens so generic they glue unrelated clusters together if used as seeds.
# Includes single-token *label* junk (megaloop c2 finding 3): a recurring
# "Playlist" / "Notes" / "Shift" / "Update" window-title token is texture
# of an app the user lives in, not a project. A generic token may still
# appear in a multi-word label; it just cannot be a structure's identity.
GENERIC_TOKENS = frozenset({
    "chrome", "google", "firefox", "safari", "edge", "windows", "macos",
    "explorer", "finder", "settings", "search", "docs", "drive", "gmail",
    "youtube", "github", "gitlab", "stackoverflow", "wikipedia", "reddit",
    "file", "files", "document", "documents", "desktop", "downloads",
    "users", "home", "src", "main", "index", "readme", "code", "visual",
    "studio", "microsoft", "apple", "zoom", "teams", "slack", "outlook",
    "playlist", "playlists", "notes", "note", "update", "updates", "shift",
    "shifts", "schedule", "schedules", "site", "sites", "guidelines",
    "guideline", "payroll", "invoice", "invoices", "dashboard", "portal",
    "meeting", "meetings", "reminder", "reminders", "task", "tasks",
    "homework", "assignment", "assignments", "lecture", "lectures",
    "tutorial", "tutorials", "exam", "exams", "quiz", "rubric", "focus",
    "session", "sessions", "review", "reviews", "report", "reports",
    "presentation", "slides", "chapter", "lesson", "lessons", "class",
    "classes", "course", "courses", "project", "projects", "work",
    "working", "team", "channel", "message", "messages", "email",
    "emails", "notification", "notifications", "account", "profile",
    "library", "music", "song", "songs", "album", "video", "videos",
    "watch", "listening", "reading", "article", "news", "weather", "map",
    "directions", "trip", "travel", "order", "receipt", "payment", "bill",
    "billing", "subscription", "renewal", "quote", "quotes", "calendar",
    "inbox", "folder", "untitled", "draft", "final", "copy", "version",
    "student", "students", "teacher", "teachers", "admin", "user",
    "username", "personal", "private", "shared", "general", "misc",
})

_EMAIL_RE = re.compile(r"[\w.+-]+@([\w-]+\.[\w.-]+)")
# A real hostname: dot-separated labels, alphabetic TLD. This is what
# stops a display name like "c. delaney" (initial + surname, no @)
# being parsed as the org domain "c. delaney" and minting a client
# labelled "C" (megaloop c2, parent persona).
_HOST_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")

# Sources whose from/to/counterparty fields name *places or merchants*,
# not people: a transit trip's from="Alder St stop" is not a person
# (megaloop c2 finding 3), a bank counterparty is not a person, a
# health provider is not a person. From these sources only an actual
# email address counts as a person identifier.
_NON_PEOPLE_SOURCE_MARKERS = (
    "transit", "gps", "location", "banking", "bank", "health",
    "spotify", "activitywatch", "fitness", "device", "weather",
)


def is_people_bearing_source(source_kind: str) -> bool:
    kind = str(source_kind or "").casefold()
    return not any(marker in kind for marker in _NON_PEOPLE_SOURCE_MARKERS)


def tokenize(text: object) -> frozenset[str]:
    if not text:
        return frozenset()
    # Unicode tokens (anti-hardcode N1): accented/CJK/Cyrillic words are
    # whole tokens, not fragments. textnorm splits on -/_ like the old
    # ASCII regex did, so ASCII behaviour is unchanged.
    return frozenset(
        token for token in _unicode_tokens(str(text))
        if len(token) >= 3 and token not in STOPWORDS and not token.isdigit()
    )


def domain_of(value: object) -> str | None:
    if not value:
        return None
    text = str(value).strip().casefold()
    if "@" in text:
        match = _EMAIL_RE.search(text)
        host = match.group(1).strip(".") if match else None
        return host if host and _HOST_RE.match(host) else None
    if " " in text:
        return None  # a display name ("c. delaney"), never a hostname
    if "://" in text or "/" in text or "." in text:
        host = urlparse(text if "://" in text else f"https://{text}").hostname
        if host:
            host = host.removeprefix("www.")
            return host if _HOST_RE.match(host) else None
    return None


# Clipped email/calendar text carries its people in header lines, not
# structured fields ("From: Ruth Calder <ruth@example.org>"). Only
# header-shaped lines at the top of the text count; a name mentioned
# in a body is a mention, not a counterparty.
_HEADER_PEOPLE_RE = re.compile(
    r"^(from|sender|organizer|attendees?|participants?|to|cc):\s*(.+)$",
    re.IGNORECASE,
)


def _header_person(value: str) -> str:
    """Display name when present, else the address/handle itself."""
    value = value.strip().strip(",;")
    if "<" in value:
        display = value.split("<", 1)[0].strip(" \"'")
        if display:
            return display.casefold()
        value = value.split("<", 1)[1].split(">", 1)[0].strip()
    return value.strip(" \"'").casefold()


def _people_from(data: dict, source_kind: str = "") -> frozenset[str]:
    people: set[str] = set()
    for key in ("attendees", "participants", "people", "recipients", "to", "cc"):
        value = data.get(key)
        if isinstance(value, (list, tuple)):
            for entry in value:
                if isinstance(entry, dict):
                    entry = entry.get("email") or entry.get("name") or ""
                if entry:
                    people.add(str(entry).strip().casefold())
        elif value:
            people.add(str(value).strip().casefold())
    for key in ("sender", "from", "organizer", "author", "counterparty"):
        value = data.get(key)
        if isinstance(value, dict):
            value = value.get("email") or value.get("name")
        if value:
            people.add(str(value).strip().casefold())
    # Chat digests nest their authors in sample/message rows; the
    # digest event itself has no top-level author (c4: student people
    # lived only there and never formed).
    for key in ("samples", "messages"):
        value = data.get(key)
        if isinstance(value, (list, tuple)):
            for entry in value:
                if isinstance(entry, dict):
                    entry = (
                        entry.get("author") or entry.get("name")
                        or entry.get("email") or entry.get("sender") or ""
                    )
                    if entry:
                        people.add(str(entry).strip().casefold())
    for key in ("text", "body", "content", "excerpt"):
        value = data.get(key)
        if not isinstance(value, str) or not value:
            continue
        for line in value.splitlines()[:12]:
            match = _HEADER_PEOPLE_RE.match(line.strip())
            if not match:
                continue
            for part in match.group(2).split(","):
                person = _header_person(part)
                if person:
                    people.add(person)
    if not is_people_bearing_source(source_kind):
        # Transit from/to are stops, bank counterparties are merchants:
        # only an email-shaped identifier is a person from these sources.
        people = {p for p in people if "@" in p}
    return frozenset(p for p in people if p)


def _org_domains(people: frozenset[str], data: dict) -> frozenset[str]:
    domains = set()
    for person in people:
        domain = domain_of(person)
        if domain and domain not in PERSONAL_EMAIL_DOMAINS:
            domains.add(domain)
    for key in ("org_domain", "organization_domain", "domain"):
        domain = domain_of(data.get(key))
        if domain and domain not in PERSONAL_EMAIL_DOMAINS:
            domains.add(domain)
    return frozenset(domains)


def _place_key(data: dict) -> tuple[str | None, tuple[float, float] | None]:
    geo = None
    lat = data.get("lat", data.get("latitude"))
    lon = data.get("lon", data.get("lng", data.get("longitude")))
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        geo = (float(lat), float(lon))
    for key in ("location", "place", "place_name", "venue", "address"):
        value = data.get(key)
        if value and str(value).strip():
            return "place:" + re.sub(r"\s+", " ", str(value).strip().casefold()), geo
    if geo is not None:
        # ~110 m grid cell; adjacent-cell merging happens in the detector.
        return f"geo:{round(geo[0], 3)},{round(geo[1], 3)}", geo
    return None, geo


def source_kind_for(event: Event) -> str:
    data = event.data or {}
    source = str(data.get("source") or "").casefold()
    if source:
        return source
    event_type = (event.event_type or "").casefold()
    if event_type in {"app_usage", "browsing", "device_status", "document_edit"}:
        return "activitywatch"
    if event_type in {"calendar", "calendar_event"}:
        return "calendar"
    if event_type in {"email", "message", "sms", "chat"}:
        return "email" if event_type == "email" else "message"
    if event_type in {"gps", "location", "place_visit", "staypoint"}:
        return "gps"
    if event_type in {"photo", "image"}:
        return "photo"
    return event_type or "unknown"


@dataclass(frozen=True)
class Facets:
    event_id: uuid.UUID
    start: datetime
    end: datetime
    source_kind: str
    app: str | None = None
    domain: str | None = None
    path_tokens: frozenset[str] = frozenset()
    title_tokens: frozenset[str] = frozenset()
    title: str | None = None
    people: frozenset[str] = frozenset()
    org_domains: frozenset[str] = frozenset()
    place_key: str | None = None
    geo: tuple[float, float] | None = None
    is_afk: bool = False
    is_all_day: bool = False
    cancelled: bool = False
    is_calendar: bool = False
    # AMENDMENTS-1 §7 provenance: inbound content is evidence about what
    # senders want the user to believe until the user acts on it.
    user_side: bool = False
    inbound_only: bool = False
    automated: bool = False
    shared_attribution: bool = False
    # DT: DH attribution_weak capture tag, carried into inference.
    # Weak facets seed no personal structure and cap capture-derived
    # inference at inference_ceiling (<=0.69); see build_units split
    # and run_inference seeding exclusion / membership cap.
    attribution_weak: bool = False
    inference_ceiling: float | None = None


_USER_SIDE_SOURCES = frozenset({
    "activitywatch", "gps", "location", "photo", "capture", "note",
    "voice", "document", "device_status",
})
_AUTOMATED_MARKERS = ("no-reply", "noreply", "no_reply", "donotreply",
                      "do-not-reply", "notifications@", "mailer-daemon")


def _provenance_for_event(event: Event, data: dict) -> tuple[bool, bool, bool, bool]:
    """(user_side, inbound_only, automated, shared_attribution), §7.1/§7.2.

    User-side: device presence/dwell, authored content, reply/acceptance
    with provenance, user capture. Mere receipt, CC, invite-without-
    response, hold/tentative status, or attendee-list membership is not.
    A calendar entry with no organizer/sender is the user's own calendar
    (authored); an invite organized by someone else is inbound until an
    acceptance/device signal attaches.
    """
    source_kind = source_kind_for(event)
    direction = str(data.get("direction") or "").casefold()
    sender = str(
        data.get("sender") or data.get("from") or data.get("organizer")
        or data.get("author") or ""
    ).casefold()
    automated = bool(
        data.get("automated") or data.get("bulk") or data.get("list_unsubscribe")
        or data.get("list_id")
        or any(marker in sender for marker in _AUTOMATED_MARKERS)
    )
    shared = bool(
        data.get("shared_account") or data.get("family_calendar")
        or data.get("shared_calendar")
        # FO: media/playlist adapters flag a suspect shared
        # account (c34 cue-less pile's only signal, previously
        # unread); suspect shared context caps inference like
        # confirmed shared, it never seeds personal structure.
        or data.get("shared_account_suspect")
        or data.get("shared_context") or data.get("shared_device")
        or str(data.get("attribution") or "").casefold() == "shared"
        or data.get("is_attendee") is False
        or data.get("user_is_attendee") is False
    )
    authored = (
        direction in {"outbound", "sent", "outgoing"}
        or str(data.get("authored_by") or "").casefold() in {"self", "me", "user", "owner"}
        or data.get("is_organizer") is True
        or str(data.get("organizer") or "").casefold() in {"self", "me", "user", "owner"}
    )
    accepted = str(
        data.get("response_status") or data.get("rsvp") or ""
    ).casefold() in {"accepted", "accept", "yes"}
    acted = bool(
        data.get("replied") or data.get("reply") or data.get("device_present")
        or data.get("attended") or data.get("checked_in")
    )
    user_side = bool(
        source_kind in _USER_SIDE_SOURCES or authored or acted
        or (accepted and not automated)
        or (source_kind == "calendar" and not sender)
    )
    inbound_only = bool(
        not user_side
        and (sender or source_kind in {"email", "message", "calendar"})
    )
    if automated:
        # Automated/bulk senders contribute zero identity evidence (§7.2);
        # they are never a user-side signal even if "accepted" by a filter.
        user_side = source_kind in _USER_SIDE_SOURCES
        inbound_only = not user_side
    return user_side, inbound_only, automated, shared


def facets_for_event(event: Event) -> Facets:
    data = dict(event.data or {})
    start = event.start_time
    end = event.end_time or start
    if end < start:
        end = start
    app = data.get("app") or data.get("application") or data.get("app_name")
    url = data.get("url") or data.get("domain")
    domain = domain_of(url) if url else None
    title = data.get("title") or data.get("subject") or data.get("name")
    path_tokens = tokenize(data.get("path")) | tokenize(data.get("document"))
    if url:
        path_tokens |= tokenize(urlparse(str(url)).path)
    people = _people_from(data, source_kind_for(event))
    place_key, geo = _place_key(data)
    # Structured label fields are source semantics, not free text: a bank
    # payee, chat server/channel, or playlist name is how non-email lives
    # (school clubs, volunteer orgs, committees) name their structures.
    # Without them inference only ever sees email/calendar titles and
    # descriptive app/place texture. They join title tokens (and stand
    # in as the title when there is none) but never people/org domains.
    label_texts = [
        str(data[key]).strip()
        for key in ("payee", "merchant", "channel", "server", "playlist",
                    "team", "group_name")
        if data.get(key) and str(data[key]).strip()
    ]
    # A named place's own words are evidence tokens (the GPS visit and
    # the calendar entry naming the same institution must be able to
    # cluster); the place *structure* still keeps its mechanical label.
    place_text = next(
        (str(data[key]).strip()
         for key in ("location", "place", "place_name", "venue")
         if data.get(key) and str(data[key]).strip()),
        None,
    )
    user_side, inbound_only, automated, shared = _provenance_for_event(event, data)
    # DT: capture-derived synthetic events carry the DH tag in data;
    # the shared_device parser is the single normalization/clamp.
    from app.services.shared_device import attribution_weak_tag

    weak_tag = attribution_weak_tag(data)
    if weak_tag:
        shared = True
    status = str(data.get("status") or data.get("state") or "").casefold()
    is_afk = bool(data.get("afk") or data.get("is_afk") or status in {"afk", "idle", "away"})
    return Facets(
        event_id=event.id,
        start=start,
        end=end,
        source_kind=source_kind_for(event),
        app=str(app).strip() if app else None,
        domain=domain,
        path_tokens=path_tokens,
        title_tokens=(
            tokenize(title)
            | frozenset().union(*(tokenize(t) for t in label_texts))
            if label_texts else tokenize(title)
        ) | tokenize(place_text),
        title=(
            str(title).strip() if title
            else (label_texts[0] if label_texts else None)
        ),
        people=people,
        org_domains=_org_domains(people, data),
        place_key=place_key,
        geo=geo,
        is_afk=is_afk,
        is_all_day=bool(data.get("all_day") or data.get("is_all_day")),
        cancelled=bool(data.get("cancelled") or data.get("canceled")),
        is_calendar=source_kind_for(event) == "calendar",
        user_side=user_side,
        inbound_only=inbound_only,
        automated=automated,
        shared_attribution=shared,
        attribution_weak=bool(weak_tag),
        inference_ceiling=(
            weak_tag["inference_ceiling"] if weak_tag else None),
    )


@dataclass
class UnitFeatures:
    """One clustering unit: a Session, or a 30-min-gap group of events."""

    target_type: str  # session|event
    target_id: uuid.UUID
    start: datetime
    end: datetime
    event_ids: list[uuid.UUID] = field(default_factory=list)
    source_kinds: set[str] = field(default_factory=set)
    apps: Counter = field(default_factory=Counter)
    domains: Counter = field(default_factory=Counter)
    tokens: Counter = field(default_factory=Counter)
    path_tokens: Counter = field(default_factory=Counter)
    titles: list[str] = field(default_factory=list)
    people: set[str] = field(default_factory=set)
    org_domains: set[str] = field(default_factory=set)
    # Anchor provenance: which source kinds actually carried each
    # person/token/place/domain. Units merge every source in a 30-min
    # window, so the unit-level source union (banking+health+transit
    # riding along in a Spotify window) must never be read as
    # corroboration for the anchor (megaloop c2: existence 0.99).
    people_source_kinds: dict[str, set[str]] = field(default_factory=dict)
    token_source_kinds: dict[str, set[str]] = field(default_factory=dict)
    token_apps: dict[str, set[str]] = field(default_factory=dict)
    place_source_kinds: dict[str, set[str]] = field(default_factory=dict)
    domain_source_kinds: dict[str, set[str]] = field(default_factory=dict)
    place_keys: Counter = field(default_factory=Counter)
    geo_points: list[tuple[float, float]] = field(default_factory=list)
    afk_seconds: float = 0.0
    active_seconds: float = 0.0
    is_calendar: bool = False
    user_side: bool = False
    inbound_only: bool = False
    automated: bool = False
    shared_attribution: bool = False
    # DT: every facet weak (build_units splits weak facets out, so a
    # weak unit is never mixed with strong evidence).
    attribution_weak: bool = False
    inference_ceiling: float | None = None

    @property
    def day(self) -> str:
        return self.start.date().isoformat()

    @property
    def place_key(self) -> str | None:
        return self.place_keys.most_common(1)[0][0] if self.place_keys else None

    @property
    def duration_seconds(self) -> float:
        return max(0.0, (self.end - self.start).total_seconds())

    def top(self, counter: Counter, n: int = 5) -> list[str]:
        return [key for key, _ in counter.most_common(n)]


def _unit_from_facets(
    target_type: str, target_id: uuid.UUID, facets: list[Facets]
) -> UnitFeatures:
    unit = UnitFeatures(
        target_type=target_type,
        target_id=target_id,
        start=min(f.start for f in facets),
        end=max(f.end for f in facets),
    )
    for facet in facets:
        if facet.cancelled:
            continue
        seconds = max(60.0, (facet.end - facet.start).total_seconds())
        unit.event_ids.append(facet.event_id)
        unit.source_kinds.add(facet.source_kind)
        if facet.is_afk:
            unit.afk_seconds += (facet.end - facet.start).total_seconds()
            continue
        unit.active_seconds += (facet.end - facet.start).total_seconds()
        if facet.app:
            unit.apps[facet.app] += seconds
        if facet.domain:
            unit.domains[facet.domain] += seconds
        for token in facet.title_tokens:
            unit.tokens[token] += seconds
        for token in facet.path_tokens:
            unit.tokens[token] += seconds
            unit.path_tokens[token] += seconds
        if facet.title:
            unit.titles.append(facet.title)
        unit.people |= set(facet.people)
        unit.org_domains |= set(facet.org_domains)
        for person in facet.people:
            unit.people_source_kinds.setdefault(person, set()).add(
                facet.source_kind)
        for token in facet.title_tokens | facet.path_tokens:
            unit.token_source_kinds.setdefault(token, set()).add(
                facet.source_kind)
            if facet.app:
                unit.token_apps.setdefault(token, set()).add(
                    facet.app.casefold())
        for domain in facet.org_domains:
            unit.domain_source_kinds.setdefault(domain, set()).add(
                facet.source_kind)
        if facet.place_key:
            unit.place_keys[facet.place_key] += seconds
            unit.place_source_kinds.setdefault(facet.place_key, set()).add(
                facet.source_kind)
        if facet.geo:
            unit.geo_points.append(facet.geo)
        unit.is_calendar = unit.is_calendar or facet.is_calendar
        unit.user_side = unit.user_side or facet.user_side
        unit.automated = unit.automated or facet.automated
        unit.shared_attribution = (
            unit.shared_attribution or facet.shared_attribution
        )
    # A unit with any user-side facet is not inbound-only; a unit whose
    # facets are all shared-attribution stays shared for ceiling purposes.
    unit.inbound_only = bool(facets) and not unit.user_side and any(
        f.inbound_only for f in facets if not f.cancelled
    )
    if unit.user_side and any(
        f.user_side and not f.shared_attribution for f in facets
    ):
        unit.shared_attribution = False
    if any(f.user_side and not f.automated for f in facets):
        unit.automated = False
    # DT: weak only when every live facet is weak. build_units splits
    # weak facets into their own units, so in practice a weak unit is
    # one weak capture; a hand-built mixed unit is not weak-only and
    # its strong facet governs (seeding exclusion keys on this flag).
    live = [f for f in facets if not f.cancelled]
    unit.attribution_weak = bool(live) and all(
        f.attribution_weak for f in live)
    if unit.attribution_weak:
        ceilings = [f.inference_ceiling for f in live
                    if f.inference_ceiling is not None]
        unit.inference_ceiling = min(ceilings) if ceilings else 0.69
        unit.shared_attribution = True
    if unit.end <= unit.start:
        unit.end = unit.start + timedelta(minutes=1)
    return unit


def build_units(events: list[Event], *, gap_minutes: int = 30) -> list[UnitFeatures]:
    """Group events into inference units.

    Sessionized events keep their Session as the unit. Un-sessionized events
    are grouped by the same 30-minute gap rule the sessionizer uses, split
    across logical-date boundaries, so inference works before/without the
    sessionizer and never counts raw event volume.
    """
    usable = [e for e in events if not e.is_superseded]
    usable.sort(key=lambda e: (e.start_time, str(e.id)))
    by_session: dict[uuid.UUID, list[Facets]] = {}
    loose: list[Event] = []
    weak_units: list[UnitFeatures] = []
    for event in usable:
        facet = facets_for_event(event)
        # DT: a weak capture never merges into a strong unit (its
        # tokens/people would seed personal structure through the
        # neighbour) and a strong neighbour never launders it. Each
        # weak facet is its own unit: excluded from detector seeding
        # in run_inference, membership-capped at its ceiling.
        if facet.attribution_weak:
            weak_units.append(_unit_from_facets("event", event.id, [facet]))
        elif event.session_id is not None:
            by_session.setdefault(event.session_id, []).append(facet)
        else:
            loose.append(event)
    units = [
        _unit_from_facets("session", session_id, facets)
        for session_id, facets in by_session.items()
    ]
    gap = timedelta(minutes=gap_minutes)
    group: list[Facets] = []
    group_first: Event | None = None
    group_end: datetime | None = None

    def flush() -> None:
        nonlocal group, group_first, group_end
        if group and group_first is not None:
            units.append(_unit_from_facets("event", group_first.id, group))
        group, group_first, group_end = [], None, None

    for event in loose:
        facet = facets_for_event(event)
        same_day = (
            group_first is not None
            and (event.logical_date or event.start_time.date().isoformat())
            == (group_first.logical_date or group_first.start_time.date().isoformat())
        )
        if group and (not same_day or (group_end and facet.start - group_end > gap)):
            flush()
        if not group:
            group_first = event
        group.append(facet)
        group_end = max(group_end or facet.end, facet.end)
    flush()
    units = [u for u in [*units, *weak_units] if u.event_ids]
    units.sort(key=lambda u: (u.start, str(u.target_id)))
    return units
