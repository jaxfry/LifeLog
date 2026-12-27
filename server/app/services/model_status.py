"""CC+DI: one coherent, honest answer to "what model stuff is on?",
and the ratification surface that turns it on.

DI: lanes default ON once the owner ratifies the bundle here (egress
packet + caps shown before the decision) and a key is configured;
per-lane switches turn individual lanes off; env flags are operator
overrides. Ratified with no key abstains visibly, never fake success.

This module is that surface's backend. It is read-only and makes no
model call: status must never egress, cost, or fake a success. Key
material never appears -- only ``key_configured`` and the env var name.
Egress history comes from the content-free ``model_egress`` audit rows
every lane already writes before calling out.

Lane states (never collapsed into a vague "enabled"):
- ``off``: not ratified, switched off, or env hard-off; deterministic
  path only, zero egress.
- ``on_no_key``: enabled, no key; lane abstains, zero egress.
  This is NOT working and must not read as success.
- ``on_paused``: enabled+key, but queued work is waiting on the model.
- ``on_stale``: enabled+key, queued, no success in the stale window.
- ``on_ready``: enabled+key, nothing queued. "Ready" means configured to
  run on schedule, not that a live call has ever succeeded -- that is
  ``last_success_at``/``ever_succeeded``, stated separately.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.config import settings
from app.models.ownership import AgentAuditEvent

EGRESS_WINDOW_DAYS = 7

# lane id -> (flag env, audit purpose, label, schedule, egress, fallback)
_LANES: dict[str, dict[str, str]] = {
    "nightly_adjudication": {
        "flag": "MODEL_NIGHTLY_ENABLED",
        "purpose": "nightly_inference",
        "label": "Nightly structure & merge adjudication",
        "egress": "Scoped evidence packet: non-sensitive, self-partition "
                  "snippets with emails/phones/account numbers redacted. "
                  "Sealed, revoked, other-subject and sensitive items "
                  "never enter the packet. Includes structure-label "
                  "adjudication: proposed cluster label/kind/evidence "
                  "shape only (never sensitive or user-named).",
        "fallback": "Deterministic inference only; similarity lookalikes "
                    "stay unmerged candidates, never silently merged.",
    },
    "capture_extraction": {
        "flag": "MODEL_EXTRACTION_ENABLED",
        "purpose": "obligation_extraction",
        "label": "Capture obligation extraction",
        "egress": "Text of recent self note/photo/scan captures, one "
                  "capture per call, redacted packet. Unknown/other-"
                  "subject and private captures never egress.",
        "fallback": "Deterministic obligation reading only; nothing is "
                    "invented from captures it cannot read.",
    },
    "nightly_stakes": {
        "flag": "MODEL_STAKES_ENABLED",
        "purpose": "stakes_tier",
        "label": "Nightly stakes tier (push/brief priority)",
        "egress": "One compact batch of open-obligation id|due|title "
                  "lines. Closed, suppressed, already-cached and "
                  "sensitive-title items never enter the prompt.",
        "fallback": "Unknown tier = legacy naming/push floor; silence "
                    "is never inferred from a missing tier.",
    },
    "brief_phrasing": {
        "flag": "MODEL_BRIEF_PHRASING_ENABLED",
        "purpose": "brief_phrasing",
        "label": "Nightly brief phrasing (pre-generated lines)",
        "egress": "Only the gate-admitted brief entries (id/title/due/"
                  "framing). Suppressed, closed, other-subject and "
                  "sensitive-title entries are never phrased remotely.",
        "fallback": "Deterministic template lines; a cached model line "
                    "is re-validated at serve time or not shown.",
    },
    "memory_synthesis": {
        "flag": "AUTOMATIC_MEMORY_SYNTHESIS_ENABLED",
        "purpose": "longitudinal_synthesis",
        "label": "Longitudinal memory synthesis",
        "egress": "Attributed claim observations (statement + exact "
                  "quote) for one dirty scope, to the pinned "
                  "Fireworks helper model when configured, else "
                  "the configured general provider. Sensitive text "
                  "is screened at "
                  "the egress choke point and withheld without "
                  "per-category consent; private/withdrawn claims "
                  "never enter the scope.",
        "fallback": "Deterministic claim-list summary; synthesis is "
                    "revisable interpretation, never a profile or a "
                    "preference change.",
    },
    "ask_pipeline": {
        "flag": "MODEL_ASK_PIPELINE_ENABLED",
        "purpose": "ask_pipeline",
        "label": "Nightly ask generation (answered-by-data check)",
        "egress": "Candidate claims plus a suppression-filtered evidence "
                  "summary, one scoped batch, to the pinned Fireworks "
                  "helper model when configured, else the configured "
                  "general provider. Suppressed candidates never "
                  "reach the checker.",
        "fallback": "No model asks are generated; existing review cards "
                    "and deterministic asks are unaffected.",
    },
}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _schedule(lane_id: str) -> str:
    if lane_id == "memory_synthesis":
        return "Consolidation sweep every 15 minutes"
    if lane_id == "capture_extraction":
        minutes = getattr(settings, "MODEL_EXTRACTION_INTERVAL_MINUTES", 15)
        return f"Scheduler sweep every {minutes} minutes"
    hour = getattr(settings, "MODEL_NIGHTLY_CRON_HOUR", 3)
    minute = getattr(settings, "MODEL_NIGHTLY_CRON_MINUTE", 45)
    return f"Nightly at {hour:02d}:{minute:02d} server time"


async def model_status(
        session: AsyncSession, owner_id: uuid.UUID,
        *, now: datetime | None = None) -> dict[str, Any]:
    """Operator/owner-facing model enablement + egress status.

    Read-only, owner-scoped, content-free. ``interpretation_status``
    supplies per-purpose queue/stale/last-success; egress rows supply
    what actually left, by purpose, inside the window.
    """
    moment = now or _now()
    from app.services.model_lanes import lane_model_configured, resolve_lanes
    from app.services.model_layer import interpretation_status

    resolved = await resolve_lanes(session, owner_id)
    key_configured = bool(resolved["key_configured"])
    interp = await interpretation_status(session, owner_id, now=moment)
    by_purpose = interp.get("by_purpose") or {}

    since = moment - timedelta(days=EGRESS_WINDOW_DAYS)
    egress_rows = list((await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == owner_id,
            AgentAuditEvent.action == "model_egress",
            col(AgentAuditEvent.created_at) >= since,
        ).order_by(col(AgentAuditEvent.created_at).desc()))).scalars())
    egress_by_purpose: dict[str, dict[str, Any]] = {}
    for row in egress_rows:
        purpose = str((row.detail or {}).get("purpose") or "unknown")
        slot = egress_by_purpose.setdefault(
            purpose, {"calls": 0, "last_egress_at": None})
        slot["calls"] += 1
        stamp = row.created_at.isoformat()
        if slot["last_egress_at"] is None or stamp > slot["last_egress_at"]:
            slot["last_egress_at"] = stamp

    lanes: list[dict[str, Any]] = []
    for lane_id, spec in _LANES.items():
        lane_info = resolved["lanes"][lane_id]
        enabled = bool(lane_info["enabled"])
        lane_state = by_purpose.get(spec["purpose"]) or {}
        pending = int(lane_state.get("pending") or 0)
        stale = bool(lane_state.get("stale"))
        last_success = lane_state.get("last_success_at")
        configured = lane_model_configured(lane_id)
        if not enabled:
            state = "off"
        elif not configured:
            state = "on_no_key"
        elif pending and stale:
            state = "on_stale"
        elif pending:
            state = "on_paused"
        else:
            state = "on_ready"
        egress = egress_by_purpose.get(spec["purpose"]) or {}
        lanes.append({
            "id": lane_id,
            "label": spec["label"],
            "flag": spec["flag"],
            "enabled": enabled,
            "model_configured": configured,
            "source": lane_info["source"],
            "env_override": lane_info["env_override"],
            "switch": lane_info["switch"],
            "switchable": lane_info["switchable"],
            "state": state,
            "schedule": _schedule(lane_id),
            "egress": spec["egress"],
            "fallback": spec["fallback"],
            "pending": pending,
            "stale": stale,
            "last_success_at": last_success,
            "ever_succeeded": last_success is not None,
            "egress_calls_7d": int(egress.get("calls") or 0),
            "last_egress_at": egress.get("last_egress_at"),
        })

    enabled_lanes = [lane for lane in lanes if lane["enabled"]]
    if not enabled_lanes:
        overall = "all_off"
        # CN: scope the claim to these lanes. Legacy interpretation
        # (note reading, embeddings, assistant) is a separate path
        # with its own providers; the egress panel beside this one
        # is where "did anything leave?" is answered for all paths.
        headline = ("All model lanes are off, so nothing leaves this "
                    "machine for these lanes. Other model paths (note "
                    "reading, search embeddings, the assistant) are "
                    "separate -- the egress record below covers them.")
        if not resolved["ratified"]:
            next_step = ("Turn model lanes on here: ratifying enables "
                         "all model lanes on schedule (each can be "
                         "switched off individually below). What would "
                         "leave, and the cost caps that bind, are shown "
                         "on this page before you decide."
                         + ("" if key_configured else
                            " A cheap-model transport in the server "
                            "environment is also needed "
                            "(FIREWORKS_HELPER_PATH or DEEPSEEK_API_KEY); "
                            "until then ratified lanes abstain and "
                            "send nothing."))
        else:
            next_step = ("Every lane is switched off or held off by a "
                         "server-environment override (shown per lane "
                         "below). Switch a lane back on here unless an "
                         "override holds it.")
    elif all(not lane["model_configured"] for lane in enabled_lanes):
        names = ", ".join(lane["label"] for lane in enabled_lanes)
        overall = "enabled_no_key"
        headline = (f"Enabled but not working: {names}. No model is "
                    "configured for these lanes, so they abstain and "
                    "send nothing. Deterministic fallbacks are "
                    "carrying the product.")
        next_step = ("Configure a model transport in the server "
                     "environment (FIREWORKS_HELPER_PATH serves every lane, "
                     "ask/synthesis included; DEEPSEEK_API_KEY plus a "
                     "general provider is the legacy split) and restart. "
                     "Until then this is configured intent, not a "
                     "running model.")
    elif any(lane["state"] == "on_stale" for lane in enabled_lanes):
        overall = "stale"
        headline = ("A model lane is stale: work is queued and no run "
                    "has succeeded recently. Records and reminders "
                    "still work; interpretation may be out of date.")
        next_step = ("Check the provider/key and server logs for the "
                     "paused lane below. Queued work retries on the "
                     "lane's schedule; nothing was silently dropped.")
    elif any(lane["state"] == "on_paused" for lane in enabled_lanes):
        overall = "paused"
        headline = ("A model lane is paused with work queued (model "
                    "unavailable or unusable reply). Deterministic "
                    "fallbacks are in use meanwhile.")
        next_step = ("It retries on schedule. If it stays paused, "
                     "check the provider/key in server logs.")
    elif any(not lane["model_configured"] for lane in enabled_lanes):
        # DQ/DW honest partial: DeepSeek-direct alone does not make
        # ask/synthesis ready; a Fireworks helper serves them too,
        # so partial_no_key now means a transport is truly missing.
        names = ", ".join(lane["label"] for lane in enabled_lanes
                          if not lane["model_configured"])
        overall = "partial_no_key"
        headline = (f"Some model lanes are configured; these are "
                    f"enabled but have no model configured and abstain: "
                    f"{names}.")
        next_step = ("Configure the missing provider in the server "
                     "environment and restart, or switch those lanes "
                     "off below.")
    else:
        overall = "ready"
        never = [lane["label"] for lane in enabled_lanes
                 if not lane["ever_succeeded"]]
        headline = ("Model lanes are configured and nothing is "
                    "queued."
                    + (f" Not yet proven by a completed run: "
                       f"{', '.join(never)}." if never else ""))
        next_step = ("Watch last-success and egress counts below "
                     "after the next scheduled run; ready is not the "
                     "same as proven.")

    # FA: evidence-first one-tap consent ask. The cold user is not
    # asked to ratify a bundle in the abstract: the ask leads with
    # what the local tier already found on-machine (counts only),
    # states exactly what changes if they tap yes (which lanes,
    # what leaves, caps, revocation), and what happens if they do
    # nothing (local protection keeps working; silence ratifies
    # nothing, ever). One tap = the existing ratification POST.
    consent_ask: dict[str, Any] | None = None
    if not resolved["ratified"]:
        from app.services.local_protection import (
            local_protection_evidence,
        )

        evidence = await local_protection_evidence(
            session, owner_id, now=moment)
        found = evidence["local_obligations_tracked"]
        due_soon = evidence["local_due_within_7d"]
        consent_ask = {
            "evidence_first": True,
            "evidence": evidence,
            "headline": (
                f"On this machine only, LifeLog already found "
                f"{found} dated obligation(s)"
                + (f", {due_soon} due within 7 days" if due_soon
                   else "")
                + ". Nothing left this machine to find them, and "
                  "they are already in your brief and reminders as "
                  "unconfirmed items."),
            "what_changes_if_yes": [
                "The six model lanes turn on (each can be switched "
                "off individually afterwards): " + ", ".join(
                    lane["label"] for lane in lanes) + ".",
                "Scoped, redacted packets leave this machine to "
                "the configured provider -- per-lane egress text "
                "below says exactly what. Sealed/revoked, "
                "other-subject and sensitive-category content "
                "never leaves.",
                "Nested daily cost caps bind every lane before "
                "egress (caps shown on this page); every call is "
                "ledgered content-free before it happens.",
                "Model output still only proposes: obligations "
                "land unconfirmed, structure waits for your "
                "ratification, nothing auto-applies or auto-sends.",
                "Revoking ratification here turns the bundle back "
                "off; local protection keeps working either way.",
            ],
            "what_happens_if_nothing": (
                "Nothing is ratified by silence, and this ask does "
                "not expire into consent. Deterministic local "
                "protection keeps finding verbatim dated "
                "obligations on-machine for brief/push; what you "
                "give up is model reading of everything else "
                "(undated, implied, or messy obligations and "
                "structure inference)."),
            "one_tap": {
                "action": "ratify_model_lanes",
                "method": "POST",
                "endpoint": "/api/v1/model/ratification",
                "body": {"ratified": True},
                "label": "Turn on model lanes",
            },
            "decline": {
                "action": "keep_local_only",
                "label": "Keep local only",
                "note": "No decision is recorded by ignoring "
                        "this; declining is also not required "
                        "for local protection to continue.",
            },
        }

    from app.services.cost_controls import caps_snapshot

    from app.services.fireworks_client import fireworks_configured

    fireworks = fireworks_configured()
    base_url = str(getattr(settings, "DEEPSEEK_BASE_URL", "") or "")
    host = urlparse(base_url).hostname
    return {
        "overall": overall,
        "headline": headline,
        "next_step": next_step,
        "ratification": {
            "ratified": resolved["ratified"],
            "ratified_at": resolved["ratified_at"],
            "ratified_lanes": resolved.get("ratified_lanes", []),
        },
        # FA: None once ratified; evidence-first ask while cold.
        "consent_ask": consent_ask,
        "local_protection": {
            "active": not any(
                lane["id"] == "capture_extraction" and lane["enabled"]
                and lane["model_configured"] for lane in lanes),
            "egress": "none",
            "note": "Deterministic on-machine extraction of "
                    "verbatim dated obligations for brief/push "
                    "while the remote extraction lane is not "
                    "serving you. No model call, nothing leaves, "
                    "items stay unconfirmed until you ratify "
                    "them; silence ratifies nothing.",
        },
        # Caps shown at ratification time and binding every lane run
        # (checked before egress; see model_lanes.lane_budget_gate).
        "cost_caps": caps_snapshot(),
        "provider": ({
            # DU: helper transport; raw key stays in Secure Vault,
            # only the helper-path env name is shown.
            "name": "fireworks",
            "model": getattr(settings, "FIREWORKS_MODEL", None),
            "egress_host": "api.fireworks.ai",
            "remote": True,
            "key_env": "FIREWORKS_HELPER_PATH",
            "key_configured": key_configured,
        } if fireworks else {
            "name": "deepseek",
            "model": getattr(settings, "DEEPSEEK_MODEL", None),
            # Host only: a base URL may carry credentials in some
            # deployments; never echo it whole.
            "egress_host": host,
            "remote": True,
            "key_env": "DEEPSEEK_API_KEY",
            "key_configured": key_configured,
        }),
        "lanes": lanes,
        "egress": {
            "window_days": EGRESS_WINDOW_DAYS,
            "calls": len(egress_rows),
            "by_purpose": egress_by_purpose,
            "last_egress_at": (egress_rows[0].created_at.isoformat()
                               if egress_rows else None),
            "ledger": "Every call writes a content-free audit row "
                      "(purpose/provider/model/hashes/counts) before "
                      "egress; no content, no key.",
        },
        "guarantees": [
            "Lanes turn on only when you ratify here (or an operator "
            "forces one on in the server environment); each lane can "
            "be switched off individually, and revoking ratification "
            "turns the bundle off.",
            "Sealed/revoked partitions, other subjects, suppressed "
            "topics and sensitive categories never egress to the "
            "remote model.",
            "Model output is validated in code and ratified by you; "
            "nothing auto-applies, auto-merges, or auto-sends.",
            "Model down or key missing = deterministic fallback plus "
            "a visible paused/stale state, never invented output.",
        ],
        "banner": interp.get("banner"),
        "pending": interp.get("pending", 0),
        "stale": interp.get("stale", False),
        "last_success_at": interp.get("last_success_at"),
    }
