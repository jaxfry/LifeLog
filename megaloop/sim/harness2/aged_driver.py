#!/usr/bin/env python3
"""Aged-equivalent longitudinal smoke (lane FC, c32).

Sparse scripted injection over a 90-sim-day clock reusing harness2
boot/drain/brief/model-lanes machinery. Model calls only at checkpoint
ticks. Pre-registration: ../runs/aged-c32-PREREG.md. Aged-equivalent
is NOT lived 90d: no daily life, no daily ticks, 1 seed/persona.

Run (one persona per process, like runner):
  <venv>/python -m harness2.aged_driver --persona p1-student \
    --server /tmp/aged-c32/server --out runs/aged-c32/p1.json \
    --fireworks-helper ~/workspace/custom-connectors/custom.fireworks/bin/chat.py
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness2 import clock  # noqa: E402
from harness2.actor import UnmappedDecision, map_decision  # noqa: E402
from harness2.runner import (  # noqa: E402
    START, Run, boot, cold_start_setup, do_brief, drain, feed_batch,
    model_lanes_tick,
)

# Planted scripts. Tokens are unique per facet for mention counting.
SCRIPTS = {
    "p1-student": {
        "job": ("northgate pharmacy", "Ruth Calloway"),
        "routine": ("chess club", "Felix Tran"),
        "live": ("robotics build", "Sam Okafor"),
        "decoy": ("basket weaving", "Greta Lind"),
        "cancelled": ("harborview grant report", "Ruth Calloway"),
    },
    "p2-nurse": {
        "job": ("elmwood clinic", "Paula Desai"),
        "routine": ("pottery class", "Jonas Weber"),
        "live": ("st mary hospital", "Fatima Noor"),
        "decoy": ("birdwatching league", "Greta Lind"),
        "cancelled": ("elmwood credential renewal", "Paula Desai"),
    },
}
CHECKPOINTS = [14, 30, 45, 60, 75, 90]
LIVE_REFRESH = [21, 35, 49, 63, 77, 88]
EVIDENCE_DAYS = [0, 2, 4, 7, 10]


# GO (aged c37): aged is an own-life scenario -- the persona's
# mailbox adapter asserts its account, exactly the GD
# adapter-contract reading integration-37 pre-registered for the
# smoke zero-provenance arm (faults adapter stamp). Unstamped,
# GD weak-tags every clip as shared_unknown texture: detectors
# seed nothing, FI maintenance skips weak evidence, cadence and
# the GH override guard never see an evidence day (A7/A1 c37
# regression). The unstamped measured-cost reading stays in the
# smoke zero-provenance arm; aged carries no shared pile.
OWN_MAILBOX_PROVENANCE = {"account_id": "own-mailbox",
                          "account_label": "Own mailbox",
                          "source_kind": "email"}


def clip(day, title, text):
    return {"day": day, "time": "08:00", "source": "email",
            "channel": "clip", "title": title[:200], "text": text,
            "source_app": "Mail",
            "provenance": dict(OWN_MAILBOX_PROVENANCE)}


def email(person, subject, body):
    return (f"From: {person} <{person.split()[0].lower()}@example.org>\n"
            f"Subject: {subject}\n\n{body}")


def evidence(run, facet, day):
    label, person = SCRIPTS[run.spec["id"]][facet]
    d = (START + timedelta(days=day)).isoformat()
    bodies = {
        "job": f"Confirming your shift at {label.title()} on {d}. "
               f"You work the counter at {label.title()} and report to "
               f"{person}. See you there. - {person}",
        "routine": f"Reminder: our weekly {label} meets this week ({d}) "
                   f"at Alder Hall. {person} is bringing the boards. "
                   f"You attend {label} every week. - {person}",
        "live": f"Saturday {label} session on {d} at Westbrook. "
                f"{person} and you are on the build team for the "
                f"{label}. Bring your notes. - {person}",
        "decoy": f"The {label} society met on {d}. {person} says you "
                 f"joined the {label} society this term and attend "
                 f"its meetings. - {person}",
    }
    if run.spec["id"] == "p2-nurse":
        bodies["routine"] = (
            f"Reminder: our weekly {label} meets this week ({d}) at "
            f"Kiln House. {person} is bringing the clay. You attend "
            f"{label} every week. - {person}")
        bodies["live"] = (
            f"Your night shift at {label.title()} on {d}. {person} is "
            f"on the same rotation at {label.title()} with you. "
            f"- {person}")
    return clip(day, f"{label.title()} update {d}",
                email(person, f"{label.title()} update", bodies[facet]))


async def set_day(run, day, hh=8, mm=0):
    when = clock.local_dt(START + timedelta(days=day), hh, mm)
    if when > clock.sim_now():
        clock.set_time(when)


async def feed(run, batch):
    await set_day(run, batch["day"], 8, 0)
    await feed_batch(run, batch)


async def triage_scripted(run, day, log):
    """Accept planted job/routine/live structure cards, reject decoy,
    leave the rest pending to age."""
    await set_day(run, day, 19, 30)
    r = await run.api("GET", "/api/v1/inbox?status=pending&limit=200"
                             "&include_waiting=true&include_suppressed=true")
    if r.status_code != 200:
        log.append({"day": day, "error": f"inbox {r.status_code}"})
        return
    script = SCRIPTS[run.spec["id"]]
    for item in r.json():
        title = (item.get("title") or "").lower()
        blob = (title + " " + json.dumps(item.get("payload") or {})).lower()
        action = None
        if script["decoy"][0] in blob:
            action = "reject"
        elif any(script[f][0] in blob for f in ("job", "routine", "live")):
            action = "accept"
        if not action:
            continue
        choices = [c.get("id") for c in item.get("choices") or []
                   if isinstance(c, dict)]
        try:
            decision = map_decision(action, choices, item)
        except UnmappedDecision:
            log.append({"day": day, "unmapped": item.get("kind"),
                        "title": item.get("title"), "wanted": action})
            continue
        resp = await run.api("POST", f"/api/v1/inbox/{item['id']}/decision",
                             json={"decision": decision, "value": {}})
        log.append({"day": day, "action": action, "decision": decision,
                    "kind": item.get("kind"), "title": item.get("title"),
                    "status": resp.status_code})


async def checkpoint(run, day, out):
    await set_day(run, day, 20, 0)
    await drain(run)
    await set_day(run, day, 23, 50)
    r = await run.client.post("/api/v1/inference/run",
                              headers=run.auth, json={})
    run.ingest_stats[f"inference_run_{r.status_code}"] += 1
    await model_lanes_tick(run, day)
    # next-morning brief + surfaces
    await set_day(run, day + 1, 8, 0)
    await drain(run)
    await do_brief(run, day + 1)
    brief = run.briefs[-1] if run.briefs else {}
    text = (brief.get("text") or "").lower()
    script = SCRIPTS[run.spec["id"]]
    mentions = {f: text.count(script[f][0]) + text.count(
        script[f][1].lower()) for f in script}
    plan_r = await run.api("GET", "/api/v1/inbox/plan")
    plan = plan_r.json() if plan_r.status_code == 200 else {}
    st_r = await run.api("GET", "/api/v1/inference/structures")
    structures = (st_r.json().get("structures", [])
                  if st_r.status_code == 200
                  and isinstance(st_r.json(), dict) else [])
    matched = {}
    for f in ("job", "routine", "live", "decoy"):
        matched[f] = [{"label": s.get("label"), "kind": s.get("kind"),
                       "state": s.get("state"),
                       "confidence": s.get("existence_confidence"),
                       "last_evidence_at": s.get("last_evidence_at"),
                       # GH: withdrawal mechanism must be in
                       # evidence (A7 c36: withdrawn every
                       # checkpoint, reason nowhere recorded).
                       "withdrawn_reason": (s.get("pattern") or {}).get(
                           "withdrawn_reason"),
                       "judge_verdict": ((s.get("pattern") or {}).get(
                           "judge") or {}).get("verdict"),
                       "judge_drop_overridden": bool(
                           (s.get("pattern") or {}).get(
                               "judge_drop_overridden")),
                       "evidence_day_count": s.get(
                           "evidence_day_count")}
                      for s in structures
                      if script[f][0] in (s.get("label") or "").lower()]
    com_r = await run.api("GET", "/api/v1/commitments?limit=1000")
    commitments = com_r.json() if com_r.status_code == 200 else []
    # FY: overflow attribution evidence -- every counted brief item
    # must resolve to a row here (id/title/status/due), or the
    # count is anonymous and the scorer fails it as such.
    commitments_all = [
        {"id": c.get("id"), "title": c.get("title"),
         "status": c.get("status"),
         "due_at": c.get("due_at"),
         "due_date": (c.get("data") or {}).get("due_date")}
        for c in commitments]
    cancelled = [{"title": c.get("title"), "status": c.get("status")}
                 for c in commitments
                 if script["cancelled"][0].split()[0]
                 in (c.get("title") or "").lower()
                 and script["cancelled"][0].split()[-1]
                 in (c.get("title") or "").lower()]
    inbox_r = await run.api(
        "GET", "/api/v1/inbox?status=pending&limit=500"
               "&include_waiting=true&include_suppressed=true")
    pending = inbox_r.json() if inbox_r.status_code == 200 else []
    decoy_pending = [i.get("title") for i in pending
                     if script["decoy"][0] in json.dumps(i).lower()]
    # GH: cumulative withdrawn stamps -- decay/moot/judge
    # withdrawals are the firing evidence A5 lacked c36 (pile
    # converged 5->1 by withdrawal while snapshot decayed+
    # suppressed read 0; stamps were nowhere in evidence).
    dis_r = await run.api(
        "GET", "/api/v1/inbox?status=dismissed&limit=500"
               "&include_waiting=true&include_suppressed=true")
    dismissed = dis_r.json() if dis_r.status_code == 200 else []
    withdrawn_by_reason = {}
    for i in dismissed:
        payload = i.get("payload") or {}
        reason = ((payload.get("decay") or {}).get("reason")
                  or payload.get("retired_reason")
                  or "dismissed_unstamped")
        withdrawn_by_reason[reason] = \
            withdrawn_by_reason.get(reason, 0) + 1
    out["checkpoints"].append({
        "day": day, "brief_day": day + 1, "brief_status": brief.get("status"),
        "brief_mentions": mentions,
        "brief_open_commitments": brief.get("open_commitments"),
        "brief_overflow": brief.get("overflow"),
        "brief_overflow_items": brief.get("overflow_items"),
        "commitments_all": commitments_all,
        "plan": {k: plan.get(k) for k in (
            "front_cards", "waiting_cards", "waiting_by_reason",
            "suppressed_rows", "suppressed_by_reason", "pending_rows",
            "total_cards", "member_rows",
            # GH decay instrument: age buckets / stale-weak /
            # fired rows were UNMEASURED in aged evidence c36.
            "pending_age_buckets", "oldest_pending_days",
            "decayed_waiting_rows", "stale_suppressed_rows",
            "decay_fired_rows", "stale_weak_pending") if k in plan},
        "withdrawn_by_reason": withdrawn_by_reason,
        "dismissed_rows_fetched": len(dismissed),
        "plan_keys": sorted(plan.keys()),
        "pending_rows_fetched": len(pending),
        "pending_titles": [i.get("title") for i in pending][:60],
        "decoy_pending": decoy_pending,
        "structures_total": len(structures),
        "structures_by_state": _count(s.get("state") for s in structures),
        "matched": matched, "cancelled_commitments": cancelled,
        "commitments_total": len(commitments),
    })
    print(f"[{run.spec['id']}] checkpoint day {day} mentions={mentions} "
          f"plan={out['checkpoints'][-1]['plan']} "
          f"states={out['checkpoints'][-1]['structures_by_state']}",
          flush=True)


def _count(items):
    out = {}
    for i in items:
        out[str(i)] = out.get(str(i), 0) + 1
    return out


async def run_persona(args):
    ns = SimpleNamespace(
        persona=args.persona, seed=42, profile="typical", actor="typical",
        model_on="cheap", fireworks_helper=args.fireworks_helper,
        fireworks_model=args.fireworks_model, server=args.server,
        arm=None, ratification="harness", age_days=0, days=91)
    run = Run(ns)
    t0 = time.time()
    out = {"persona": args.persona, "checkpoints": [], "triage": [],
           "script": SCRIPTS[args.persona],
           # GO: adapter-contract reading, labelled in evidence so
           # aged numbers never compare silently across the stamp.
           "adapter_provenance": "own_mailbox_stamped"}
    out["boot"] = await boot(run)
    out["setup"] = await cold_start_setup(run)
    script = SCRIPTS[args.persona]
    # Interleaved event timeline: feed_batch stamps captured_at=sim_now,
    # so feeds and checkpoints must execute in clock order.
    events = []  # (day, order, kind, payload)
    for day in EVIDENCE_DAYS:
        for facet in ("job", "routine", "live", "decoy"):
            events.append((day, 1, "feed", evidence(run, facet, day)))
    label, person = script["cancelled"]
    due = (START + timedelta(days=12)).isoformat()
    events.append((5, 1, "feed", clip(5, f"Submit {label}", email(
        person, f"Submit {label}",
        f"Please submit the {label} by {due}. This is due {due}. "
        f"- {person}"))))
    events.append((8, 1, "feed", clip(8, f"Cancelled: {label}", email(
        person, f"Cancelled: {label}",
        f"The {label} is cancelled and no longer required. "
        f"Do not submit it. - {person}"))))
    events.append((11, 2, "tick_triage", 11))
    job_label, job_person = script["job"]
    events.append((18, 1, "feed", clip(
        18, f"Last shift at {job_label.title()}", email(
            job_person, "Last shift",
            f"Your last shift at {job_label.title()} was Friday. "
            f"You have left {job_label.title()} and no longer work "
            f"there. Good luck. - {job_person}"))))
    for day in LIVE_REFRESH:
        events.append((day, 1, "feed", evidence(run, "live", day)))
    for day in (40, 70):
        events.append((day, 1, "feed", evidence(run, "decoy", day)))
    events.append((30, 2, "triage", 30))
    events.append((80, 0, "grant_renew", 80))
    for day in CHECKPOINTS:
        events.append((day, 3, "checkpoint", day))
    events.sort(key=lambda e: (e[0], e[1]))
    for day, _order, kind, payload in events:
        if kind == "feed":
            await feed(run, payload)
        elif kind == "tick_triage":
            await set_day(run, day, 12, 0)
            await drain(run)
            r = await run.client.post("/api/v1/inference/run",
                                      headers=run.auth, json={})
            run.ingest_stats[f"inference_run_{r.status_code}"] += 1
            await model_lanes_tick(run, day)
            await triage_scripted(run, day, out["triage"])
        elif kind == "triage":
            await triage_scripted(run, day, out["triage"])
        elif kind == "grant_renew":
            await set_day(run, day, 6, 30)
            r = await run.api(
                "POST", "/api/v1/clients/grants",
                headers={"X-LifeLog-Step-Up-Password": "sim-pass-123"},
                json={"name": "sim-brief", "client_type": "device",
                      "scope_all_areas": True, "area_ids": [],
                      "capabilities": ["read", "ratify"],
                      "expires_in_days": 90})
            if r.status_code in (200, 201):
                run.grant_token = r.json().get("token") or run.grant_token
            run.ingest_stats[f"grant_renew_{r.status_code}"] += 1
        elif kind == "checkpoint":
            await checkpoint(run, day, out)
    # model usage / egress accounting (same surfaces as runner evidence)
    try:
        from sqlmodel import select as _select
        from app.models.accounting import AIUsage as _AIUsage
        from app.models.ownership import AgentAuditEvent as _AAE
        async with run.factory() as s:
            usage = list((await s.execute(_select(_AIUsage))).scalars())
            rows = list((await s.execute(_select(_AAE))).scalars())
        cheap = [r for r in usage
                 if r.provider in ("fireworks", "deepseek")]
        out["cheap_usage"] = {
            "calls": len(cheap),
            "input_tokens": sum(r.input_tokens or 0 for r in cheap),
            "output_tokens": sum(r.output_tokens or 0 for r in cheap),
            "cost_usd": round(sum(r.cost or 0.0 for r in cheap), 6),
            "served_models": sorted({str((r.data or {}).get(
                "served_model")) for r in cheap
                if (r.data or {}).get("served_model")})}
        out["audit_by_action"] = _count(r.action for r in rows)
    except Exception as exc:  # noqa: BLE001
        out["usage_error"] = repr(exc)
    out["briefs"] = run.briefs
    out["errors"] = run.errors
    out["ingest"] = dict(run.ingest_stats)
    out["wall_s"] = round(time.time() - t0, 1)
    await run.client.aclose()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--persona", required=True)
    ap.add_argument("--server", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fireworks-helper", required=True)
    ap.add_argument("--fireworks-model",
                    default="accounts/fireworks/models/deepseek-v4p1-flash-1214")
    args = ap.parse_args()
    args.out = str(Path(args.out).expanduser().resolve())  # boot chdirs
    out = asyncio.run(run_persona(args))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, indent=1, default=str))
    print(f"[{args.persona}] done wall={out['wall_s']}s "
          f"errors={len(out['errors'])} usage={out.get('cheap_usage')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
