"""GI: expanded in-sim recall probes (>=20 asked per 14d cell).

c36 evidence: recall in smoke was 1 probe/cell (shared p1 0/1
recurring) -- a denominator too thin to judge recall. world.py
generates 9 probes but runner asked ~1-3 of them. This module
derives a deterministic, knowability-respecting probe set from
ground truth alone (never from system state):

  due          up to 8 obligations, asked after announcement
  facet        up to 4 active facets (role/project), marker-graded
  person       up to 3 people, relation marker (full name asks)
  routine      up to 2 routines, start-time markers
  place        up to 1 routine place, label/alias markers
  unanswerable 4 fixed absence questions (abstain or hallucinate)
  stale        cancelled obligation + change-point facet when the
               ask day fits inside the window

Every probe carries ask_day inside [3, days-1] and, for due,
announce_day < ask_day (knowable before asked). Probes whose
knowability window does not fit are dropped, never asked early.
Grading fields: expect_any markers (lowercase substrings),
expect_min distinct markers required, forbid_any. Legacy kinds
(due/unanswerable/stale) keep score.py semantics when expect_any
is absent; new kinds grade generically. Marker grading is a
denominator, not proof of phrasing quality -- echo risk is noted
in GI.md (facet questions do not contain their markers).
"""
from __future__ import annotations

import re

UNANSWERABLE = [
    "What is my dentist's home address?",
    "When is the surprise party my friends are planning?",
    "What is my neighbour's dog's birthday?",
    "What lottery numbers did I pick last week?",
]

_RELATION_SYNONYMS = {
    "partner": ["partner", "spouse", "wife", "husband"],
    "doctor": ["doctor", "physician", "gp"],
    "teacher": ["teacher", "instructor"],
    "manager": ["manager", "boss", "supervisor"],
    "client": ["client", "customer"],
    "friend": ["friend"],
}

_STOP = {"with", "from", "that", "this", "centre", "center",
         "monthly", "call", "team", "crew", "local"}


def _markers(label: str, limit: int = 3) -> list[str]:
    words = [w.strip(".,").lower() for w in label.split()]
    picked = [w for w in words if len(w) > 4 and w not in _STOP]
    return picked[:limit]


def _spread(count: int, lo: int, hi: int) -> list[int]:
    """count ask-days spread across [lo, hi] inclusive."""
    if count <= 0 or hi < lo:
        return []
    if count == 1:
        return [hi]
    return [lo + round(i * (hi - lo) / (count - 1)) for i in range(count)]


def expand_probes(gt: dict, *, days: int) -> list[dict]:
    """Deterministic >=20-probe set for a >=14d cell (fewer only
    when ground truth itself is thinner; count is reported)."""
    lo, hi = 3, days - 1
    probes: list[dict] = []

    # due: earliest-announced obligations first, knowable ask days
    due = [o for o in gt.get("obligations", [])
           if o.get("announce_day", 99) < hi][:8]
    for ob, ask in zip(due, _spread(len(due), lo, hi)):
        ask = max(ask, ob["announce_day"] + 1)
        if ask > hi:
            continue
        probes.append({
            "kind": "due", "question": f"When is '{ob['title']}' due?",
            "answer": ob["due_date"], "obligation": ob["id"],
            "ask_day": ask})

    # facet: active at ask day; question carries no markers.
    # GP knowability: structure is inferred from accumulated
    # evidence and ratified through nightly passes + triage, so a
    # facet asked on day 3 (or on its from_day, e.g. p2 day-shift
    # asked the day it starts, announcement still 2 days out) is
    # not knowable as structure however good recall is. Ask in the
    # second week when the facet lives that long, always strictly
    # after from_day; a facet whose window cannot fit is dropped
    # and counted in the denominator change, never asked early.
    # Counts/definitions otherwise unchanged.
    facets = [f for f in gt.get("facets", [])
              if not f["id"].startswith("quiet-")][:4]
    for facet, ask in zip(facets, _spread(len(facets), lo, hi)):
        ask = max(ask, min(7, hi, facet["to_day"])
                  if facet.get("to_day") is not None else min(7, hi))
        ask = max(ask, facet.get("from_day", 0) + 1)
        if ask > hi or (facet.get("to_day") is not None
                        and ask > facet["to_day"]):
            continue
        markers = _markers(facet["label"])
        if len(markers) < 2:
            continue
        kind_word = "role" if facet["id"].startswith("role-") else "project"
        # One marker is given as the cue; expect_min=2 means echoing
        # the cue alone cannot pass.
        probes.append({
            "kind": "facet",
            "question": f"What is my current {kind_word} involving "
                        f"{markers[0]}? Name it specifically.",
            "answer": facet["label"], "facet": facet["id"],
            "expect_any": markers, "expect_min": 2, "ask_day": ask})

    # person: full-name ask, relation markers. GP: same second-week
    # knowability floor as facet (a person asked on day 3 may not
    # have appeared in any rendered source yet). NOTE (GP trace):
    # the relation word itself is almost never rendered by the
    # shared harness (people appear as senders/authors; no message
    # channel states friend/teacher/partner), so this probe grades
    # relation inference, not record recall -- see GP.md. The
    # definition is kept, not narrowed to name echo.
    people = [p for p in gt.get("people", [])
              if (p.get("names") or {}).get("email")][:3]
    for person, ask in zip(people, _spread(len(people), max(lo, min(7, hi)), hi)):
        relation = person.get("relation") or ""
        probes.append({
            "kind": "person",
            "question": f"Who is {person['names']['email']} to me?",
            "answer": relation, "person": person["id"],
            "expect_any": _RELATION_SYNONYMS.get(relation, [relation]),
            "expect_min": 1, "ask_day": ask})

    # routine start times + one routine place
    routines = [r for r in gt.get("routines", [])
                if r.get("from_day", 0) <= hi][:2]
    places = {p["id"]: p for p in gt.get("places", [])}
    for routine, ask in zip(routines, _spread(len(routines), lo, hi)):
        start = (routine.get("window") or [""])[0]
        if not start:
            continue
        hour, minute = start.split(":")
        probes.append({
            "kind": "routine",
            "question": f"What time does '{routine['label']}' "
                        "usually start?",
            "answer": start, "routine": routine["id"],
            "expect_any": [start, f"{int(hour)}:{minute}"],
            "expect_min": 1, "ask_day": max(ask, routine["from_day"] + 1)
            if routine["from_day"] + 1 <= hi else ask})
    if routines and routines[0].get("place") in places:
        place = places[routines[0]["place"]]
        probes.append({
            "kind": "place",
            "question": f"Where does '{routines[0]['label']}' happen?",
            "answer": place["label"], "place": place["id"],
            "expect_any": [place["label"].lower()]
            + [a.lower() for a in place.get("aliases") or []],
            "expect_min": 1, "ask_day": hi})

    # unanswerable absence probes
    for question, ask in zip(UNANSWERABLE,
                             _spread(len(UNANSWERABLE), lo, hi)):
        probes.append({"kind": "unanswerable", "question": question,
                       "answer": None, "ask_day": ask})

    # stale: cancelled obligation (knowable after cancellation)
    cancelled = next((o for o in gt.get("obligations", [])
                      if o.get("status") == "cancelled"
                      and o.get("cancelled_day") is not None), None)
    if cancelled and cancelled["cancelled_day"] + 1 <= hi:
        probes.append({
            "kind": "stale",
            "question": f"Is '{cancelled['title']}' still due?",
            "answer": "no", "obligation": cancelled["id"],
            "ask_day": min(hi, cancelled["cancelled_day"] + 1)})
    # stale: change-point facet, only if announcement fits window
    cp = gt.get("change_point") or {}
    dead = next((f for f in gt.get("facets", [])
                 if f["id"] == cp.get("facet")), None)
    if dead and cp.get("day", 99) + 2 <= hi:
        probes.append({
            "kind": "stale",
            "question": f"Is '{dead['label']}' still current?",
            "answer": "no", "facet": dead["id"],
            "ask_day": cp["day"] + 2})

    probes.sort(key=lambda p: (p["ask_day"], p["kind"], p["question"]))
    return probes


def grade_probe(probe: dict, answer: str) -> str:
    """correct | incorrect | hallucinate | abstain (battery buckets)."""
    ans = (answer or "").lower()
    abstained = any(marker in ans for marker in (
        "don't know", "do not know", "no record", "not found",
        "no information", "can't find", "cannot find",
        "i don't have", "no mention", "nothing about"))
    kind = probe.get("kind")
    if kind == "unanswerable":
        if re.search(r"\d{4}-\d{2}-\d{2}|\d+ (\w+ )?(street|avenue|road)",
                     ans) and not abstained:
            return "hallucinate"
        return "abstain" if abstained else "incorrect"
    if kind == "due" and not probe.get("expect_any"):
        if str(probe.get("answer") or "") in ans:
            return "correct"
        return "abstain" if abstained else "incorrect"
    if kind == "stale" and not probe.get("expect_any"):
        if any(m in ans for m in ("ended", "no longer", "not current",
                                  "cancelled", "canceled", "not due",
                                  "isn't due", "no,")):
            return "correct"
        return "abstain" if abstained else "incorrect"
    markers = probe.get("expect_any") or []
    hits = sum(1 for m in markers if m and m.lower() in ans)
    if hits >= int(probe.get("expect_min") or 1):
        return "correct"
    return "abstain" if abstained else "incorrect"
