"""Real Gmail / Google Calendar / Spotify pollers over broker tokens.

The OAuth broker (``lifelog_sdk.oauth`` + ``app.services.oauth_broker``)
obtains, stores, and refreshes read-only tokens; the runtime refreshes an
expired token before polling and hands the poller ``secrets.access_token``
(reserved broker state is stripped before it reaches here). These pollers
only ever *read* with that token -- no write scope is requested, stored,
or used -- and they never mint, log, or echo credentials.

Discipline shared with the phase-0 public pollers (connectors-design
§1.1/§1.2), now against change feeds instead of snapshots:

- **Changed-only.** Gmail incremental sync is ``history.list`` from the
  checkpoint ``history_id``; Calendar is per-calendar ``syncToken``;
  Spotify is the ``after`` cursor on recently-played plus snapshot
  revisions for playlists. A content-revision map in the checkpoint
  guards every source against re-delivery (initial-sync overlap, full
  resync after an expired cursor), so an unchanged poll emits zero
  records and costs no re-ingestion or re-inference.
- **Tombstones, not gaps.** Gmail ``messagesDeleted``, Calendar
  ``status=cancelled`` (and vanished-in-window on full resync), and
  vanished Spotify playlists emit ``deleted`` revisions of the same
  external id, so derived claims can die with the source record.
- **Expired cursors resync visibly.** Gmail history 404 / Calendar 410
  fall back to a bounded full sync in the same poll and record the
  resync in the checkpoint; they never silently return empty.
- **429 is a hard stop** for the cycle (``ConnectorRateLimited`` with
  Retry-After); Google's 403 ``rateLimitExceeded`` /
  ``userRateLimitExceeded`` map the same way. 401 / insufficient-scope
  403 map to ``ConnectorAuthError`` so the connection surfaces a
  reconnect prompt instead of failing quietly.
- **Bounded pages.** Each ``PollPage`` fetches at most
  ``config.max_records_per_poll`` message/event bodies; overflow rides
  the checkpoint queue with ``has_more`` so the runtime's per-run page
  cap, not provider quota, decides how much one run ingests. The
  checkpoint only advances past work that was actually emitted:
  a crash mid-page replays the page and revision dedupe absorbs it.
- **Minimization at acquisition (§1.3).** Attachment *content* is never
  fetched (metadata only); ``config.metadata_only=true`` keeps Gmail at
  headers+snippet (S2); free/busy-only calendars carry no title.

``client`` is injectable for tests (httpx.MockTransport); production
callers pass nothing. ``config.now`` (ISO) overrides the clock for sim.
No real credential or network is needed to prove any of this -- and
nothing here has been live-verified; first live check needs Jaxon's BYO
client id/secret (see megaloop/impl/W-pollers.md).
"""

import base64
import binascii
import re
from datetime import UTC, date, datetime, time, timedelta
from email.utils import getaddresses, parsedate_to_datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from lifelog_sdk.connectors import (
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorRateLimited,
)
from lifelog_sdk.contracts import PollPage, SourceRecord, stable_revision

GMAIL_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR_BASE = "https://www.googleapis.com/calendar/v3"
SPOTIFY_BASE = "https://api.spotify.com/v1"

# Checkpoint revision maps are the changed-only guard, not an archive:
# cap them so a decade of mail cannot bloat the checkpoint row. Entries
# beyond the cap are the oldest; if one is ever re-delivered after
# eviction it re-emits once and ingestion dedupes by external revision.
_DEFAULT_REVISION_CAP = 2000
_DEFAULT_MAX_RECORDS = 200


def _now(config: dict[str, Any]) -> datetime:
    raw = config.get("now")
    if raw:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_iso(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


def _token(context: dict[str, Any], source: str) -> str:
    token = (context.get("secrets") or {}).get("access_token")
    if not token:
        raise ConnectorAuthError(
            f"{source} is not connected: no broker access_token in secrets; "
            "complete the OAuth connect flow (or set config.sim_mode=true "
            "to run the sim fake explicitly)"
        )
    return str(token)


class _Api:
    """One provider's read-only GET surface with shared error mapping."""

    def __init__(
        self, source: str, token: str, client: httpx.Client | None,
    ) -> None:
        self.source = source
        self._token = token
        self._own_client = client is None
        self.client = client or httpx.Client(timeout=30)

    def close(self) -> None:
        if self._own_client:
            self.client.close()

    def get(
        self, url: str, params: dict[str, Any] | None = None,
        *, allow_status: frozenset[int] = frozenset(),
    ) -> tuple[int, dict[str, Any]]:
        """GET JSON. Returns (status, body); allow_status passes through
        (expired-cursor 404/410 are control flow, not failures)."""
        response = self.client.get(
            url,
            params={k: v for k, v in (params or {}).items() if v is not None},
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/json",
            },
        )
        if response.status_code in allow_status:
            return response.status_code, {}
        if response.status_code == 429:
            raise ConnectorRateLimited(_retry_after(response))
        body: dict[str, Any] = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                body = parsed
        except ValueError:
            body = {}
        if response.status_code == 403 and _is_google_rate_limit(body):
            raise ConnectorRateLimited(_retry_after(response))
        if response.status_code in (401, 403):
            # Never echo the provider body: it can carry account detail,
            # and the token must not ride along in an error string.
            raise ConnectorAuthError(
                f"{self.source} token rejected or scope insufficient "
                f"(HTTP {response.status_code}); reconnect required"
            )
        if response.status_code != 200:
            raise ConnectorConfigError(
                f"{self.source} request failed with HTTP {response.status_code}"
            )
        return 200, body


def _is_google_rate_limit(body: dict[str, Any]) -> bool:
    error = body.get("error") or {}
    reasons = {
        str(detail.get("reason") or "")
        for detail in error.get("errors") or [] if isinstance(detail, dict)
    }
    return bool(reasons & {"rateLimitExceeded", "userRateLimitExceeded"})


def _revision_of(payload: dict[str, Any]) -> str:
    """Content revision: observed_at moves every poll, content must not."""
    return stable_revision(
        {k: v for k, v in payload.items() if k != "observed_at"})


def _prune(mapping: dict[str, Any], cap: int) -> dict[str, Any]:
    if len(mapping) <= cap:
        return mapping
    return dict(list(mapping.items())[-cap:])


def _emit_changed(
    records: list[SourceRecord],
    revisions: dict[str, str],
    payload: dict[str, Any],
    *,
    replace: bool = True,
) -> bool:
    """Append payload iff its content revision is new. Returns emitted."""
    revision = _revision_of(payload)
    key = str(payload["external_id"])
    if revisions.get(key) == revision:
        return False
    revisions[key] = revision
    if replace:
        records.append(SourceRecord.replace(key, payload, revision=revision))
    else:
        records.append(SourceRecord(
            payload=payload, external_key=key,
            external_revision=revision, update_policy="append",
        ))
    return True


# --------------------------------------------------------------------------
# Gmail (§4.1): profile -> initial list / history.list incremental
# --------------------------------------------------------------------------

def _gmail_people(raw: str | None) -> list[dict[str, str]]:
    people = []
    for name, address in getaddresses([raw or ""]):
        if address:
            person = {"email": address.strip().casefold()}
            if name:
                person["display_name"] = name
            people.append(person)
    return people


def _gmail_body_parts(
    part: dict[str, Any], texts: list[str], htmls: list[str],
    attachments: list[dict[str, Any]],
) -> None:
    """Walk the MIME tree: text bodies in, attachment metadata only.

    Attachment bytes are never requested (no attachments.get call exists
    in this module); a part with a filename contributes filename/mime/
    size and nothing else, which the normalizer also enforces.
    """
    mime = str(part.get("mimeType") or "")
    body = part.get("body") or {}
    filename = part.get("filename")
    if filename:
        attachments.append({
            "filename": filename,
            "mime_type": mime or None,
            "size_bytes": body.get("size"),
        })
    elif mime in ("text/plain", "text/html") and body.get("data"):
        try:
            decoded = base64.urlsafe_b64decode(
                str(body["data"]) + "=" * (-len(str(body["data"])) % 4)
            ).decode("utf-8", errors="replace")
        except (binascii.Error, ValueError):
            decoded = ""
        if decoded:
            (texts if mime == "text/plain" else htmls).append(decoded)
    for child in part.get("parts") or []:
        if isinstance(child, dict):
            _gmail_body_parts(child, texts, htmls, attachments)


def _gmail_message_payload(
    message: dict[str, Any], *, self_addresses: list[str],
    observed: datetime, metadata_only: bool,
) -> dict[str, Any]:
    payload = message.get("payload") or {}
    headers = {
        str(h.get("name") or "").casefold(): str(h.get("value") or "")
        for h in payload.get("headers") or [] if isinstance(h, dict)
    }
    internal_ms = message.get("internalDate")
    occurred: datetime | None = None
    if internal_ms:
        try:
            occurred = datetime.fromtimestamp(int(internal_ms) / 1000, tz=UTC)
        except (ValueError, OverflowError, OSError):
            occurred = None
    if occurred is None and headers.get("date"):
        try:
            occurred = parsedate_to_datetime(headers["date"])
        except (TypeError, ValueError):
            occurred = None
    if occurred is None:
        occurred = observed
    elif occurred.tzinfo is None:
        occurred = occurred.replace(tzinfo=UTC)

    texts: list[str] = []
    htmls: list[str] = []
    attachments: list[dict[str, Any]] = []
    if not metadata_only:
        _gmail_body_parts(payload, texts, htmls, attachments)
    else:
        # Metadata format still lists attachment parts; keep metadata.
        _gmail_body_parts(payload, [], [], attachments)

    sender = _gmail_people(headers.get("from"))
    list_id = headers.get("list-id") or None
    if list_id:
        match = re.search(r"<([^>]+)>", list_id)
        list_id = match.group(1) if match else list_id.strip()
    record: dict[str, Any] = {
        "kind": "email",
        "external_id": f"gmail:msg:{message.get('id')}",
        "thread_id": f"gmail:thread:{message.get('threadId')}",
        "occurred_at": _iso(occurred),
        "observed_at": _iso(observed),
        "self_addresses": self_addresses,
        "from": sender[0] if sender else {},
        "to": _gmail_people(headers.get("to")),
        "cc": _gmail_people(headers.get("cc")),
        "subject": headers.get("subject") or None,
        "snippet": message.get("snippet") or None,
        "labels": list(message.get("labelIds") or []),
        "list_id": list_id,
        "bulk": bool(list_id or headers.get("list-unsubscribe")) or None,
        "history_id": str(message["historyId"]) if message.get("historyId") else None,
        "attachments": attachments or None,
        "metadata_only": True if metadata_only else None,
    }
    if texts:
        record["body_text"] = "\n".join(texts)
    elif htmls:
        # Normalizer converts HTML to inert text; raw HTML never stored
        # as an event field beyond this acquisition record.
        record["body_html"] = "\n".join(htmls)
    return record


def gmail_poll(
    context: dict[str, Any], *, client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Poll Gmail. Config: query, metadata_only, max_records_per_poll,
    initial_max_messages, revision_cap, self_addresses.

    One PollPage advances the change feed by at most one page (initial
    list page or history page) and fetches bodies within budget; the
    remainder rides the checkpoint queue with ``has_more``. Checkpoint:
    history_id, phase/page_token, queue, revisions + message meta for
    tombstones.
    """
    config = context.get("config") or {}
    checkpoint = dict(context.get("checkpoint") or {})
    observed = _now(config)
    metadata_only = bool(config.get("metadata_only"))
    max_records = max(1, int(config.get("max_records_per_poll")
                             or _DEFAULT_MAX_RECORDS))
    revision_cap = max(10, int(config.get("revision_cap")
                               or _DEFAULT_REVISION_CAP))
    api = _Api("gmail", _token(context, "gmail"), client)
    records: list[SourceRecord] = []
    revisions: dict[str, str] = dict(checkpoint.get("revisions") or {})
    meta: dict[str, dict[str, Any]] = dict(checkpoint.get("message_meta") or {})
    queue: list[dict[str, Any]] = list(checkpoint.get("queue") or [])
    self_addresses: list[str] = list(
        config.get("self_addresses") or checkpoint.get("self_addresses") or [])
    history_id = checkpoint.get("history_id")
    phase = checkpoint.get("phase") or ("incremental" if history_id else "initial")
    page_token = checkpoint.get("page_token")
    initial_seen = int(checkpoint.get("initial_seen") or 0)
    resync_reason = checkpoint.get("resync_reason")
    fetched = 0

    def drain_queue() -> None:
        nonlocal fetched
        while queue and fetched < max_records:
            item = queue.pop(0)
            if item.get("deleted"):
                _emit_gmail_tombstone(
                    records, revisions, meta, str(item["id"]),
                    self_addresses=self_addresses, observed=observed)
                continue
            status, message = api.get(
                f"{GMAIL_BASE}/messages/{item['id']}",
                {"format": "metadata" if metadata_only else "full"},
                allow_status=frozenset({404}),
            )
            fetched += 1
            if status == 404:
                # Deleted between history and fetch: tombstone, not a gap.
                _emit_gmail_tombstone(
                    records, revisions, meta, str(item["id"]),
                    self_addresses=self_addresses, observed=observed)
                continue
            payload = _gmail_message_payload(
                message, self_addresses=self_addresses,
                observed=observed, metadata_only=metadata_only)
            meta[str(item["id"])] = {
                "occurred_at": payload["occurred_at"],
                "thread_id": payload["thread_id"],
            }
            _emit_changed(records, revisions, payload)

    def page(has_more: bool) -> dict[str, Any]:
        return _gmail_page(
            records, checkpoint, history_id=history_id, phase=phase,
            page_token=page_token, queue=queue, revisions=revisions,
            meta=meta, self_addresses=self_addresses,
            initial_seen=initial_seen, resync_reason=resync_reason,
            has_more=has_more, revision_cap=revision_cap)

    try:
        if not self_addresses:
            _, profile = api.get(f"{GMAIL_BASE}/profile")
            if profile.get("emailAddress"):
                self_addresses = [str(profile["emailAddress"]).casefold()]
            if phase == "initial" and not history_id:
                # Anchor BEFORE listing: mail arriving during the initial
                # sync is re-delivered by history.list and revision
                # dedupe absorbs the overlap. Anchoring after would lose it.
                history_id = (str(profile["historyId"])
                              if profile.get("historyId") else None)

        # Older queued work first: the cursor must not jump past it.
        drain_queue()
        if queue:
            return page(has_more=True)

        if phase == "initial":
            initial_cap = int(config.get("initial_max_messages") or 1000)
            _, listing = api.get(f"{GMAIL_BASE}/messages", {
                "q": config.get("query") or "newer_than:90d",
                "maxResults": min(max_records, 500),
                "pageToken": page_token,
            })
            ids = [str(m["id"]) for m in listing.get("messages") or []
                   if isinstance(m, dict) and m.get("id")]
            queue.extend({"id": message_id} for message_id in ids)
            initial_seen += len(ids)
            page_token = listing.get("nextPageToken")
            if page_token and initial_seen >= initial_cap:
                # Honest bound: older mail beyond the cap is not claimed
                # synced; the flag stays in the checkpoint for backfill.
                page_token = None
                checkpoint["initial_truncated"] = True
                checkpoint["initial_truncated_at"] = _iso(observed)
            if not page_token:
                phase = "incremental"
            drain_queue()
            return page(has_more=bool(queue or page_token))

        status, history = api.get(f"{GMAIL_BASE}/history", {
            "startHistoryId": history_id,
            "historyTypes": ["messageAdded", "messageDeleted",
                             "labelAdded", "labelRemoved"],
            "maxResults": 500,
            "pageToken": page_token,
        }, allow_status=frozenset({404}))
        if status == 404:
            # History expired (Gmail keeps ~a week): bounded full resync,
            # recorded in the checkpoint, never a silent empty poll.
            # Revisions/meta carry over so unchanged mail does not
            # re-emit and known deletions still tombstone.
            return gmail_poll(
                {**context, "checkpoint": _gmail_checkpoint(
                    checkpoint, history_id=None, phase="initial",
                    page_token=None, queue=[], revisions=revisions,
                    meta=meta, self_addresses=self_addresses,
                    initial_seen=0, resync_reason="history_expired",
                    revision_cap=revision_cap)},
                client=api.client,
            )
        changed: dict[str, dict[str, Any]] = {}
        for entry in history.get("history") or []:
            for added in entry.get("messagesAdded") or []:
                message_id = str((added.get("message") or {}).get("id") or "")
                if message_id:
                    changed[message_id] = {"id": message_id}
            for key in ("labelsAdded", "labelsRemoved"):
                for labelled in entry.get(key) or []:
                    message_id = str((labelled.get("message") or {}).get("id") or "")
                    if message_id and message_id not in changed:
                        changed[message_id] = {"id": message_id}
            for deleted in entry.get("messagesDeleted") or []:
                message_id = str((deleted.get("message") or {}).get("id") or "")
                if message_id:
                    changed[message_id] = {"id": message_id, "deleted": True}
        queue.extend(changed.values())
        page_token = history.get("nextPageToken")
        if not page_token and history.get("historyId"):
            history_id = str(history["historyId"])
        drain_queue()
        return page(has_more=bool(queue or page_token))
    finally:
        api.close()


def _emit_gmail_tombstone(
    records: list[SourceRecord], revisions: dict[str, str],
    meta: dict[str, dict[str, Any]], message_id: str, *,
    self_addresses: list[str], observed: datetime,
) -> None:
    # Meta is kept (cap-pruned) so a re-delivered deletion produces the
    # identical tombstone revision and dedupes instead of re-emitting.
    known = meta.get(message_id, {})
    payload = {
        "kind": "email",
        "external_id": f"gmail:msg:{message_id}",
        "thread_id": known.get("thread_id"),
        "occurred_at": known.get("occurred_at") or _iso(observed),
        "observed_at": _iso(observed),
        "self_addresses": self_addresses,
        "from": {}, "to": [], "cc": [],
        "deleted": True,
        "metadata_only": True,
    }
    _emit_changed(records, revisions, payload)


def _gmail_checkpoint(
    base: dict[str, Any], *, history_id: Any, phase: str,
    page_token: Any, queue: list[dict[str, Any]],
    revisions: dict[str, str], meta: dict[str, dict[str, Any]],
    self_addresses: list[str], initial_seen: int,
    resync_reason: Any, revision_cap: int,
) -> dict[str, Any]:
    checkpoint = {
        **{k: base[k] for k in ("initial_truncated", "initial_truncated_at")
           if k in base},
        "history_id": history_id,
        "phase": phase,
        "page_token": page_token,
        "queue": queue,
        "revisions": _prune(revisions, revision_cap),
        "message_meta": _prune(meta, revision_cap),
        "self_addresses": self_addresses,
        "initial_seen": initial_seen,
        "resync_reason": resync_reason,
    }
    return checkpoint


def _gmail_page(
    records: list[SourceRecord], base: dict[str, Any], **kwargs: Any,
) -> dict[str, Any]:
    has_more = bool(kwargs.pop("has_more"))
    return PollPage(
        records=records,
        next_checkpoint=_gmail_checkpoint(base, **kwargs),
        has_more=has_more,
    ).model_dump(mode="json")


# --------------------------------------------------------------------------
# Google Calendar (§4.11): calendarList -> per-calendar syncToken
# --------------------------------------------------------------------------

def _calendar_moment(
    raw: dict[str, Any] | None, *, calendar_tz: str | None,
) -> tuple[datetime | None, bool]:
    """(moment, all_day). All-day dates anchor at midnight in the
    calendar's timezone, never silently at UTC midnight."""
    if not raw:
        return None, False
    if raw.get("dateTime"):
        return _parse_iso(raw["dateTime"]), False
    if raw.get("date"):
        try:
            day = date.fromisoformat(str(raw["date"]))
        except ValueError:
            return None, True
        zone = ZoneInfo(calendar_tz) if calendar_tz else UTC
        try:
            moment = datetime.combine(day, time.min, tzinfo=zone)
        except Exception:  # unknown tz name from provider: fall back UTC
            moment = datetime.combine(day, time.min, tzinfo=UTC)
        return moment.astimezone(UTC), True
    return None, False


def _calendar_event_payload(
    event: dict[str, Any], *, calendar_id: str, calendar_name: str | None,
    calendar_tz: str | None, access_role: str | None,
    self_addresses: set[str], observed: datetime,
) -> dict[str, Any] | None:
    start, all_day = _calendar_moment(event.get("start"), calendar_tz=calendar_tz)
    end, _ = _calendar_moment(event.get("end"), calendar_tz=calendar_tz)
    if start is None:
        # A cancelled instance can arrive without times; the tombstone
        # still matters, anchored at observation time.
        if str(event.get("status") or "") != "cancelled":
            return None
        start = observed
    organizer = event.get("organizer") or {}
    organizer_email = str(organizer.get("email") or "").casefold()
    organizer_is_self = bool(organizer.get("self")) or (
        bool(organizer_email) and organizer_email in self_addresses)
    attendees = []
    rsvp = None
    for attendee in event.get("attendees") or []:
        if not isinstance(attendee, dict):
            continue
        email = str(attendee.get("email") or "").casefold()
        attendees.append({
            "email": email or None,
            "display_name": attendee.get("displayName"),
        })
        if attendee.get("self") or (email and email in self_addresses):
            rsvp = attendee.get("responseStatus")
    free_busy_only = access_role == "freeBusyReader"
    series = event.get("recurringEventId")
    return {
        "kind": "calendar_event",
        "external_id": f"calendar:{calendar_id}:{event.get('id')}",
        "calendar_id": calendar_id,
        "calendar_name": calendar_name,
        "occurred_at": _iso(start),
        "ended_at": _iso(end) if end else None,
        "observed_at": _iso(observed),
        "source_timezone": calendar_tz,
        "title": None if free_busy_only else event.get("summary"),
        "description": None if free_busy_only else event.get("description"),
        "location": None if free_busy_only else event.get("location"),
        "organizer": {
            "email": organizer_email or None,
            "display_name": organizer.get("displayName"),
        },
        "organizer_is_self": organizer_is_self,
        "attendees": attendees,
        "status": str(event.get("status") or "confirmed"),
        "rsvp_status": rsvp,
        "all_day": all_day,
        "free_busy_only": True if free_busy_only else None,
        "series_key": f"calendar:{calendar_id}:{series}" if series else None,
        "deleted": str(event.get("status") or "") == "cancelled" or None,
    }


def calendar_poll(
    context: dict[str, Any], *, client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Poll Google Calendar. Config: calendar_ids, past_days, future_days,
    max_records_per_poll, revision_cap, self_addresses.

    Checkpoint: per-calendar {sync_token, revisions, meta, name, tz,
    access_role} plus a resume cursor when a page budget cuts a sync
    short. Incremental pages never carry timeMin/timeMax/orderBy --
    Google rejects those alongside syncToken.
    """
    config = context.get("config") or {}
    checkpoint = dict(context.get("checkpoint") or {})
    observed = _now(config)
    max_records = max(1, int(config.get("max_records_per_poll")
                             or _DEFAULT_MAX_RECORDS))
    revision_cap = max(10, int(config.get("revision_cap")
                               or _DEFAULT_REVISION_CAP))
    self_addresses = {
        str(a).casefold() for a in config.get("self_addresses") or []}
    calendars: dict[str, dict[str, Any]] = {
        str(k): dict(v) for k, v in (checkpoint.get("calendars") or {}).items()
    }
    api = _Api("calendar", _token(context, "calendar"), client)
    records: list[SourceRecord] = []
    try:
        wanted = [str(c) for c in config.get("calendar_ids") or []]
        if wanted:
            calendar_ids = wanted
            for calendar_id in calendar_ids:
                calendars.setdefault(calendar_id, {})
        else:
            _, listing = api.get(f"{CALENDAR_BASE}/users/me/calendarList",
                                 {"maxResults": 250})
            calendar_ids = []
            for entry in listing.get("items") or []:
                if not isinstance(entry, dict) or not entry.get("id"):
                    continue
                if entry.get("deleted"):
                    continue
                # Selected calendars only: an unselected shared calendar
                # the user hid must not flood the brief. Primary always.
                if not (entry.get("selected") or entry.get("primary")):
                    continue
                calendar_id = str(entry["id"])
                calendar_ids.append(calendar_id)
                state = calendars.setdefault(calendar_id, {})
                state.update({
                    "name": entry.get("summary"),
                    "time_zone": entry.get("timeZone"),
                    "access_role": entry.get("accessRole"),
                })
                if entry.get("primary") and "@" in calendar_id:
                    self_addresses.add(calendar_id.casefold())

        resume = checkpoint.get("resume") or {}
        start_index = 0
        if resume.get("calendar_id") in calendar_ids:
            start_index = calendar_ids.index(str(resume["calendar_id"]))
        has_more = False
        emitted = 0
        for index in range(start_index, len(calendar_ids)):
            calendar_id = calendar_ids[index]
            state = calendars.setdefault(calendar_id, {})
            revisions: dict[str, str] = dict(state.get("revisions") or {})
            meta: dict[str, dict[str, Any]] = dict(state.get("meta") or {})
            sync_token = state.get("sync_token")
            page_token = resume.get("page_token") if index == start_index else None
            seen_this_sync: set[str] = set(state.get("sync_seen") or [])
            while True:
                params: dict[str, Any] = {
                    "singleEvents": "true",
                    "maxResults": 250,
                    "pageToken": page_token,
                }
                if sync_token and not page_token:
                    params["syncToken"] = sync_token
                elif sync_token and page_token:
                    # Continuation pages of an incremental sync repeat
                    # the syncToken alongside the pageToken.
                    params["syncToken"] = sync_token
                else:
                    past = int(config.get("past_days") or 7)
                    future = int(config.get("future_days") or 60)
                    params.update({
                        "orderBy": "startTime",
                        "timeMin": _iso(observed - timedelta(days=past)),
                        "timeMax": _iso(observed + timedelta(days=future)),
                    })
                status, body = api.get(
                    f"{CALENDAR_BASE}/calendars/{quote(calendar_id, safe='')}/events",
                    params, allow_status=frozenset({410}),
                )
                if status == 410:
                    # Sync token expired: full resync of the window,
                    # recorded; vanished-in-window events tombstone below.
                    state["resync_reason"] = "sync_token_expired"
                    sync_token = None
                    state["sync_token"] = None
                    page_token = None
                    seen_this_sync = set()
                    continue
                for event in body.get("items") or []:
                    if not isinstance(event, dict) or not event.get("id"):
                        continue
                    payload = _calendar_event_payload(
                        event, calendar_id=calendar_id,
                        calendar_name=state.get("name"),
                        calendar_tz=state.get("time_zone") or body.get("timeZone"),
                        access_role=state.get("access_role"),
                        self_addresses=self_addresses, observed=observed)
                    if payload is None:
                        continue
                    seen_this_sync.add(str(payload["external_id"]))
                    meta[str(payload["external_id"])] = {
                        "occurred_at": payload["occurred_at"],
                        "ended_at": payload["ended_at"],
                    }
                    if _emit_changed(records, revisions, payload):
                        emitted += 1
                page_token = body.get("nextPageToken")
                if page_token:
                    if emitted >= max_records:
                        # Budget cut: resume exactly here next page; the
                        # sync token does not advance past unemitted work.
                        state["revisions"] = _prune(revisions, revision_cap)
                        state["meta"] = _prune(meta, revision_cap)
                        state["sync_seen"] = sorted(seen_this_sync)
                        checkpoint["resume"] = {
                            "calendar_id": calendar_id,
                            "page_token": page_token,
                        }
                        has_more = True
                        break
                    continue
                # Final page of this calendar.
                if body.get("nextSyncToken"):
                    state["sync_token"] = body["nextSyncToken"]
                if not sync_token:
                    # Full sync: known events inside the window that did
                    # not come back were deleted while we weren't looking.
                    window_start = observed - timedelta(
                        days=int(config.get("past_days") or 7))
                    window_end = observed + timedelta(
                        days=int(config.get("future_days") or 60))
                    for external_id in sorted(set(meta) - seen_this_sync):
                        known = meta[external_id]
                        occurred = _parse_iso(known.get("occurred_at"))
                        if occurred is None or not (
                                window_start <= occurred <= window_end):
                            continue
                        tombstone = {
                            "kind": "calendar_event",
                            "external_id": external_id,
                            "calendar_id": calendar_id,
                            "calendar_name": state.get("name"),
                            "occurred_at": known["occurred_at"],
                            "ended_at": known.get("ended_at"),
                            "observed_at": _iso(observed),
                            "source_timezone": state.get("time_zone"),
                            "organizer": {},
                            "organizer_is_self": False,
                            "attendees": [],
                            "status": "cancelled",
                            "deleted": True,
                        }
                        if _emit_changed(records, revisions, tombstone):
                            emitted += 1
                        meta.pop(external_id, None)
                state["revisions"] = _prune(revisions, revision_cap)
                state["meta"] = _prune(meta, revision_cap)
                state.pop("sync_seen", None)
                break
            if has_more:
                break
            if emitted >= max_records and index + 1 < len(calendar_ids):
                checkpoint["resume"] = {
                    "calendar_id": calendar_ids[index + 1],
                    "page_token": None,
                }
                has_more = True
                break
        if not has_more:
            checkpoint.pop("resume", None)
        checkpoint["calendars"] = calendars
        return PollPage(
            records=records, next_checkpoint=checkpoint, has_more=has_more,
        ).model_dump(mode="json")
    finally:
        api.close()


# --------------------------------------------------------------------------
# Spotify (§4.4): recently-played cursor + playlist snapshots (+ opt-in top)
# --------------------------------------------------------------------------

def spotify_poll(
    context: dict[str, Any], *, client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Poll Spotify. Config: include_playlists (default true),
    include_top (default false), top_time_range, revision_cap.

    Checkpoint: after_ms cursor, seen play ids (same-millisecond
    boundary), playlist revisions, self_id, window-loss flag. The
    50-play window is a hard provider limit: if a full window comes
    back and the cursor predates its oldest play, plays may have aged
    out unseen -- recorded as ``window_loss_possible``, never hidden.
    Poll often enough that 50 plays cannot accumulate between polls.
    """
    config = context.get("config") or {}
    checkpoint = dict(context.get("checkpoint") or {})
    observed = _now(config)
    revision_cap = max(10, int(config.get("revision_cap")
                               or _DEFAULT_REVISION_CAP))
    api = _Api("spotify", _token(context, "spotify"), client)
    records: list[SourceRecord] = []
    try:
        self_id = checkpoint.get("self_id")
        if not self_id:
            _, me = api.get(f"{SPOTIFY_BASE}/me")
            self_id = me.get("id")
            checkpoint["self_id"] = self_id

        after_ms = checkpoint.get("after_ms")
        seen_plays: list[str] = list(checkpoint.get("seen_play_ids") or [])
        seen_set = set(seen_plays)
        _, body = api.get(f"{SPOTIFY_BASE}/me/player/recently-played", {
            "limit": 50,
            "after": int(after_ms) if after_ms else None,
        })
        items = [i for i in body.get("items") or [] if isinstance(i, dict)]
        played_moments: list[datetime] = []
        for item in items:
            played_at = _parse_iso(item.get("played_at"))
            track = item.get("track") or {}
            if played_at is None or not track.get("id"):
                continue
            played_moments.append(played_at)
            external_id = (
                f"spotify:play:{int(played_at.timestamp() * 1000)}:{track['id']}")
            if external_id in seen_set:
                continue
            seen_set.add(external_id)
            seen_plays.append(external_id)
            duration_ms = track.get("duration_ms")
            ended = (played_at + timedelta(milliseconds=int(duration_ms))
                     if duration_ms else None)
            context_obj = item.get("context") or {}
            payload = {
                "kind": "play",
                "external_id": external_id,
                "played_at": _iso(played_at),
                "ended_at": _iso(ended) if ended else None,
                "observed_at": _iso(observed),
                "track_id": track.get("id"),
                "track_name": track.get("name"),
                "artist_name": ", ".join(
                    str(a.get("name")) for a in track.get("artists") or []
                    if isinstance(a, dict) and a.get("name")) or None,
                "album_name": (track.get("album") or {}).get("name"),
                "context_kind": context_obj.get("type"),
                "context_name": None,
                "shared_account_possible": True,
            }
            records.append(SourceRecord(
                payload=payload, external_key=external_id,
                external_revision=_revision_of(payload),
                update_policy="append",
            ))
        if played_moments:
            newest_ms = int(max(played_moments).timestamp() * 1000)
            oldest_ms = int(min(played_moments).timestamp() * 1000)
            if len(items) >= 50 and after_ms and int(after_ms) < oldest_ms:
                # Full window and the cursor is older than everything in
                # it: plays between cursor and oldest may be lost.
                checkpoint["window_loss_possible"] = {
                    "detected_at": _iso(observed),
                    "cursor_ms": int(after_ms),
                    "oldest_returned_ms": oldest_ms,
                }
            checkpoint["after_ms"] = max(int(after_ms or 0), newest_ms)
        checkpoint["seen_play_ids"] = seen_plays[-200:]

        if config.get("include_playlists", True):
            revisions: dict[str, str] = dict(
                checkpoint.get("playlist_revisions") or {})
            seen_playlists: set[str] = set()
            offset = 0
            while True:
                _, page = api.get(f"{SPOTIFY_BASE}/me/playlists",
                                  {"limit": 50, "offset": offset})
                playlists = [p for p in page.get("items") or []
                             if isinstance(p, dict) and p.get("id")]
                for playlist in playlists:
                    owner = playlist.get("owner") or {}
                    external_id = f"spotify:playlist:{playlist['id']}"
                    seen_playlists.add(external_id)
                    payload = {
                        "kind": "playlist",
                        "external_id": external_id,
                        "occurred_at": _iso(observed),
                        "observed_at": _iso(observed),
                        # Unknown identity stays unknown (integration-12).
                        "owner_is_self": (
                            str(owner.get("id")) == str(self_id)
                            if self_id and owner.get("id") else None),
                        "owner_id": owner.get("id"),
                        "owner_name": owner.get("display_name"),
                        "name": playlist.get("name"),
                        "track_count": (playlist.get("tracks") or {}).get("total"),
                        "snapshot_id": playlist.get("snapshot_id"),
                    }
                    # occurred_at is observation time here; revision must
                    # ignore it or every poll re-emits every playlist.
                    revision = stable_revision({
                        k: v for k, v in payload.items()
                        if k not in ("observed_at", "occurred_at")})
                    if revisions.get(external_id) != revision:
                        revisions[external_id] = revision
                        records.append(SourceRecord.replace(
                            external_id, payload, revision=revision))
                offset += len(playlists)
                if not page.get("next") or not playlists:
                    break
            for external_id in sorted(set(revisions) - seen_playlists):
                tombstone = {
                    "kind": "playlist",
                    "external_id": external_id,
                    "occurred_at": _iso(observed),
                    "observed_at": _iso(observed),
                    "owner_is_self": False,
                    "deleted": True,
                }
                revision = stable_revision({
                    k: v for k, v in tombstone.items()
                    if k not in ("observed_at", "occurred_at")})
                if revisions.get(external_id) != revision:
                    revisions[external_id] = revision
                    records.append(SourceRecord.replace(
                        external_id, tombstone, revision=revision))
            checkpoint["playlist_revisions"] = _prune(revisions, revision_cap)

        if config.get("include_top"):
            time_range = str(config.get("top_time_range") or "medium_term")
            _, artists = api.get(f"{SPOTIFY_BASE}/me/top/artists",
                                 {"limit": 20, "time_range": time_range})
            _, tracks = api.get(f"{SPOTIFY_BASE}/me/top/tracks",
                                {"limit": 20, "time_range": time_range})
            payload = {
                "kind": "top_snapshot",
                "external_id": f"spotify:top:{time_range}",
                "occurred_at": _iso(observed),
                "observed_at": _iso(observed),
                "time_range": time_range,
                "top_artists": [
                    {"id": a.get("id"), "name": a.get("name")}
                    for a in artists.get("items") or [] if isinstance(a, dict)],
                "top_tracks": [
                    {"id": t.get("id"), "name": t.get("name")}
                    for t in tracks.get("items") or [] if isinstance(t, dict)],
            }
            revision = stable_revision({
                k: v for k, v in payload.items()
                if k not in ("observed_at", "occurred_at")})
            top_revisions: dict[str, str] = dict(
                checkpoint.get("top_revisions") or {})
            if top_revisions.get(payload["external_id"]) != revision:
                top_revisions[payload["external_id"]] = revision
                records.append(SourceRecord.replace(
                    payload["external_id"], payload, revision=revision))
            checkpoint["top_revisions"] = top_revisions

        return PollPage(
            records=records, next_checkpoint=checkpoint, has_more=False,
        ).model_dump(mode="json")
    finally:
        api.close()
