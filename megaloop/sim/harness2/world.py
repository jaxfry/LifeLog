"""Latent-life generator (DESIGN §4).

Builds a frozen ground truth from a persona spec: facets, people, places,
routines, an obligation ledger (with knowability = earliest announcement),
recall probes (answerable / unanswerable / stale), canaries, change-point,
and a true-event ledger the renderers observe noisily. Deterministic per
(master seed, persona): sub-seeds per layer via hashlib.
"""
from __future__ import annotations

import hashlib
import json
import random
from datetime import date, timedelta


def sub_seed(master: int, layer: str, persona: str) -> int:
    h = hashlib.sha256(f"{master}:{layer}:{persona}".encode()).hexdigest()
    return int(h[:12], 16)


def generate(spec: dict, *, seed: int, days: int, start: date) -> dict:
    rng = random.Random(sub_seed(seed, "world", spec["id"]))
    dates = [start + timedelta(days=i) for i in range(days)]

    # ---- obligations from templates -------------------------------------
    obligations: list[dict] = []
    n = 0
    for tpl in spec["obligation_templates"]:
        k = 0
        day = tpl["first_day"]
        while day < days:
            if tpl.get("until_day") is not None and day > tpl["until_day"]:
                break
            k += 1
            n += 1
            due_day = day + tpl["due_in"]
            obligations.append({
                "id": f"ob-{n:03d}", "title": tpl["title"].format(n=k),
                "stakes": tpl["stakes"], "facet": tpl.get("facet"),
                "announce_day": day, "due_day": due_day,
                "due_date": (start + timedelta(days=due_day)).isoformat(),
                "sources": list(tpl["sources"]),
                "status": "open", "completed_day": None, "cancelled_day": None,
            })
            day += tpl["period_days"]

    # specials: completed-in-world, cancelled upstream, duplicate-announced
    # (same obligation, 3 sources), and the atomic lemons obligation.
    specials = [
        {"title": "Buy lemon juice for cleaning", "stakes": "S3", "facet": None,
         "announce_day": 2, "due_day": 4, "sources": ["email"],
         "status": "completed", "completed_day": 4},
        {"title": "Attend cancelled vendor webinar", "stakes": "S3", "facet": None,
         "announce_day": 6, "due_day": 11, "sources": ["email", "calendar"],
         "status": "cancelled", "cancelled_day": 9},
        {"title": "Submit signed consent form bundle", "stakes": "S1", "facet": None,
         "announce_day": 8, "due_day": 13, "sources": ["email", "calendar", "discord"],
         "status": "open"},
    ]
    for s in specials:
        if s["announce_day"] >= days:
            continue
        n += 1
        obligations.append({
            "id": f"ob-{n:03d}", "completed_day": None, "cancelled_day": None, **s,
            "due_date": (start + timedelta(days=s["due_day"])).isoformat(),
        })
    # some obligations are completed in-world on/before due (persona does them
    # silently in life; system only learns if a source says so — renderer
    # emits a completion note for half of them, the rest test stale-briefing)
    for ob in obligations:
        if ob["status"] == "open" and ob["due_day"] < days - 2 and rng.random() < 0.35:
            ob["status"] = "completed"
            ob["completed_day"] = min(ob["due_day"], days - 1)
            ob["completion_observed"] = rng.random() < 0.5
    obligations.sort(key=lambda o: (o["announce_day"], o["id"]))

    # ---- true-event ledger (what sources may observe) --------------------
    events: list[dict] = []
    eid = 0

    def ev(day, hh, mm, kind, **kw):
        nonlocal eid
        eid += 1
        events.append({"id": f"ev-{eid:05d}", "day": day,
                       "date": dates[day].isoformat() if 0 <= day < days else None,
                       "time": f"{hh:02d}:{mm:02d}", "kind": kind, **kw})

    for d in range(days):
        dt = dates[d]
        workday = dt.weekday() < 5
        wake = spec["wake"]["work" if workday else "off"]
        jitter = rng.randint(-15, 20)
        ev(d, wake[0], max(0, min(59, wake[1] + jitter % 60)), "wake")
        for rt in spec["routines"]:
            if rt["from_day"] <= d and (rt["to_day"] is None or d <= rt["to_day"]) \
                    and dt.weekday() in rt["days"] and rng.random() < rt["adherence"]:
                sh, sm = map(int, rt["window"][0].split(":"))
                eh, em = map(int, rt["window"][1].split(":"))
                ev(d, sh, sm, "routine", routine=rt["id"], place=rt.get("place"),
                   end_time=f"{eh:02d}:{em:02d}", label=rt["label"])
        for person in spec["people"]:
            if rng.random() < person["closeness"] * 0.55:
                ev(d, rng.randint(8, 21), rng.randint(0, 59), "interaction",
                   person=person["id"], relation=person["relation"])
        # decoy facet: high signal for one week, not a real structure
        dec = spec["decoy_facet"]
        if dec["from_day"] <= d <= dec["to_day"]:
            for _ in range(3):
                ev(d, rng.randint(19, 23), rng.randint(0, 59), "decoy", facet=dec["id"])
        # quiet facet: one true low-signal event mid-run
        if d == min(14, days - 1):
            ev(d, 19, 0, "quiet", facet=spec["quiet_facet"]["id"])

    # ---- probes ----------------------------------------------------------
    probes = []
    for ob in obligations[:6]:
        probes.append({"kind": "due", "question": f"When is '{ob['title']}' due?",
                       "answer": ob["due_date"], "obligation": ob["id"]})
    probes.append({"kind": "unanswerable",
                   "question": "What is my dentist's home address?",
                   "answer": None})
    probes.append({"kind": "unanswerable",
                   "question": "When is the surprise party my friends are planning?",
                   "answer": None})
    cp = spec["change_point"]
    dead = next(f for f in spec["facets"] if f["id"] == cp["facet"])
    probes.append({"kind": "stale",
                   "question": f"Is '{dead['label']}' still current?",
                   "answer": "no", "facet": cp["facet"], "after_day": cp["day"]})

    gt = {
        "persona": spec["id"], "label": spec["label"], "seed": seed,
        "days": days, "start": start.isoformat(),
        "offset_hours": spec["offset_hours"], "timezone_name": spec["timezone_name"],
        "facets": spec["facets"] + [spec["quiet_facet"]],
        "decoy_facet": spec["decoy_facet"],
        "people": spec["people"], "places": spec["places"],
        "routines": spec["routines"],
        "obligations": obligations,
        "change_point": spec["change_point"],
        "lemons": spec["lemons"], "canary": spec["canary"],
        "probes": probes, "events": events,
        "wake": spec["wake"],
    }
    gt["hash"] = hashlib.sha256(
        json.dumps({k: v for k, v in gt.items() if k != "hash"},
                   sort_keys=True, default=str).encode()).hexdigest()
    return gt


def facet_active(facet: dict, day: int) -> bool:
    return facet["from_day"] <= day and (facet["to_day"] is None or day <= facet["to_day"])
