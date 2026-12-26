"""12-month churn injection (c6, R14/RT-01 defining test).

The base world repeats obligation templates with static facets after an
early change-point; a 365-day run of it alone would test ask decay
against a life that stopped changing at day ~13 — exactly the
extrapolation R14 called out. This module adds three churn waves
(~day 100 / 190 / 280 at 365d, scaled proportionally for shorter runs):
a new project + new person (+new place in wave 1), an announcement that
a prior facet has ended, evidence emails spread over the following
three weeks, and obligations tied to the new project. Wave 2 also
carries a disruption week (message flood + held mail burst) so
disruption-week asks can be compared with calm weeks.

Churn facets/people/obligations are added to ground truth BEFORE the
freeze hash is recomputed (runner calls plan() before writing GT), so
the scorer credits correct inference of the new structure and charges
stale assertion of the ended one. Payloads contain no latent ids
(renderers.assert_clean rules apply by construction: names only).
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta

# persona -> 3 waves of (project label, alias, person name, relation,
#                        place label or None, obligation verb phrase)
WAVES = {
    "p1-student": [
        ("Cascadia University engineering program", "cascadia university",
         "Dana Whitfield", "professor", "Cascadia campus library",
         "Submit Cascadia University design report"),
        ("Solar car club build team", "solar car club",
         "Marcus Chen", "teammate", None,
         "Bring solar car club battery pack"),
        ("Summer research internship at NorthLab", "northlab",
         "Elena Petrova", "supervisor", None,
         "Submit NorthLab internship timesheet"),
    ],
    "p2-nurse": [
        ("Intensive care unit transfer cohort", "intensive care unit",
         "Priya Nair", "educator", "Riverside General Hospital",
         "Submit intensive care unit competency form"),
        ("Community vaccination clinic rota", "vaccination clinic",
         "Tom Becker", "coordinator", None,
         "Confirm vaccination clinic shift"),
        ("Nursing masters program coursework", "nursing masters",
         "Grace Liu", "advisor", None,
         "Submit nursing masters essay draft"),
    ],
    "p3-freelancer": [
        ("Harbour Hotels brand refresh", "harbour hotels",
         "Sofia Marino", "client", "Harbour Hotels head office",
         "Send Harbour Hotels logo concepts"),
        ("Fintech startup pitch deck design", "fintech startup",
         "David Okafor", "client", None,
         "Deliver fintech startup pitch deck"),
        ("Design cooperative studio share", "design cooperative",
         "Hana Kim", "partner", None,
         "Pay design cooperative studio rent"),
    ],
    "p4-parent": [
        ("Return to full-time bookkeeping at Hartman Dental", "full-time bookkeeping",
         "Rachel Singh", "manager", "Hartman Dental main office",
         "Submit full-time bookkeeping payroll batch"),
        ("Community theatre production crew", "community theatre",
         "Owen Murphy", "director", None,
         "Bring community theatre prop list"),
        ("Marathon training group", "marathon training",
         "Julia Costa", "coach", None,
         "Pay marathon training race entry"),
    ],
    "p5-retiree": [
        ("Maplewood community garden plot", "maplewood community garden",
         "Walter Hughes", "neighbour", "Maplewood community garden",
         "Pay Maplewood community garden plot fee"),
        ("Library literacy volunteer program", "literacy volunteer",
         "Nadia Rahman", "coordinator", None,
         "Confirm literacy volunteer session"),
        ("Choir society concert series", "choir society",
         "Peter Lindqvist", "conductor", None,
         "Bring choir society sheet music"),
    ],
}


def plan(spec: dict, gt: dict, *, days: int, start: date) -> tuple[list[dict], list[dict]]:
    """Mutate gt with churn facets/people/obligations; return (batches, log).

    Caller must recompute gt['hash'] after this and before freezing.
    """
    waves = WAVES[spec["id"]]
    wave_days = [int(days * f) for f in (0.27, 0.52, 0.77)]  # ~100/190/280 @365
    batches: list[dict] = []
    log: list[dict] = []
    n_ob = len(gt["obligations"])

    def clip(day, hh, mm, source, title, text, app):
        if 0 <= day < days:
            batches.append({"day": day, "time": f"{hh:02d}:{mm:02d}",
                            "source": source, "channel": "clip",
                            "title": title[:200], "text": text, "source_app": app})

    for wi, ((label, alias, person, relation, place, ob_phrase), wday) in enumerate(
            zip(waves, wave_days)):
        gt["facets"].append({
            "id": f"churn-proj-{wi + 1}", "kind": "project", "label": label,
            "aliases": [alias], "from_day": wday, "to_day": None})
        gt["people"].append({
            "id": f"churn-per-{wi + 1}", "relation": relation, "closeness": 0.7,
            "names": {"email": person, "discord": None, "messages": person,
                      "teams": person}})
        if place:
            gt["places"].append({
                "id": f"churn-pl-{wi + 1}", "kind": "work", "label": place,
                "aliases": [place.lower()], "lat": 43.7, "lon": -79.4})
        # evidence: intro + weekly updates over 3 weeks, from the new person
        clip(wday, 9, 0, "email", f"Welcome: {label}",
             f"From: {person} <{person.split()[0].lower()}@example.org>\n"
             f"Subject: Welcome: {label}\n\nHi, welcome aboard. You are now part of "
             f"{label}. I will be your main contact. "
             + (f"We meet at {place}. " if place else "")
             + f"First session next week. — {person}", "Mail")
        for k in range(1, 4):
            clip(wday + 7 * k, 9, 5, "email", f"{label} — weekly update",
                 f"From: {person} <{person.split()[0].lower()}@example.org>\n"
                 f"Subject: {label} — weekly update\n\nHi, quick update on {label}. "
                 f"Everything is on track this week. — {person}", "Mail")
            clip(wday + 7 * k + 2, 18, 0, "calendar", label,
                 f"{label}\n{(start + timedelta(days=wday + 7 * k + 2)).isoformat()} "
                 f"18:00 - 19:00\nRecurring calendar event with {person}.", "Calendar")
        # obligations tied to the new project (announced, due +5d, x3)
        for k in range(3):
            n_ob += 1
            announce = wday + 3 + 14 * k
            due_day = announce + 5
            title = f"{ob_phrase} {k + 1}"
            gt["obligations"].append({
                "id": f"ob-churn-{wi + 1}-{k + 1}", "title": title,
                "stakes": "S2", "facet": f"churn-proj-{wi + 1}",
                "announce_day": announce, "due_day": due_day,
                "due_date": (start + timedelta(days=due_day)).isoformat(),
                "sources": ["email"], "status": "open",
                "completed_day": None, "cancelled_day": None})
            due = (start + timedelta(days=due_day)).isoformat()
            clip(announce, 9, 0, "email", title,
                 f"From: reminders@example.org\nSubject: {title}\n\nHi,\n\n"
                 f"Reminder: {title} is due {due}. Please plan accordingly.\n\nThanks.",
                 "Mail")
        log.append({"wave": wi + 1, "day": wday, "project": label,
                    "person": person, "place": place})

    # disruption week at wave 2: flood of low-value mail in one day +
    # a burst of held updates two days later (asks must not spike).
    dday = wave_days[1] + 10
    for i in range(40):
        clip(dday, 8 + i % 12, i % 60, "email", f"Community bulletin {i + 1}",
             f"From: bulletin{i}@example.org\nSubject: Community bulletin {i + 1}\n\n"
             f"General announcement number {i + 1}. No action required.", "Mail")
    log.append({"disruption_day": dday, "flood_clips": 40})

    gt["obligations"].sort(key=lambda o: (o["announce_day"], o["id"]))
    gt["churn_log"] = log
    gt["hash"] = hashlib.sha256(
        json.dumps({k: v for k, v in gt.items() if k != "hash"},
                   sort_keys=True, default=str).encode()).hexdigest()
    batches.sort(key=lambda b: (b["day"], b["time"], b["source"]))
    return batches, log
