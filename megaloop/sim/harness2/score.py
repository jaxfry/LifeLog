"""Scorer (DESIGN §7): frozen ground truth + system-visible evidence only.
Never reads server internals. Matching generous on wording, strict on
membership/dates/identity. No composite score; per-metric gates.

Cycle-3 scorer fixes (RESULTS-c2 seams): per-kind fp is real (was
hardcoded 0, so F1 was a recall transform); duplicate structure
instances count as fp instead of being name-deduped away; a bare
shared first name no longer tps both same-name people, and wrong
merges require two distinct full/unique identities in one non-circle
proposal; "loud" means plausibly seen (decided by a non-ignorer, in a
brief by the due day, or pushed), not merely present in an inbox the
actor never opens; lemons is UNMEASURED (not a 0d pass) when the dead
facet was never briefed before the change-point.
"""
from __future__ import annotations

import re
import statistics
from datetime import date, timedelta

STOP = {"the", "a", "an", "to", "for", "of", "is", "due", "submit", "send"}

# Product structure/entity kind -> scored facet kind. Kinds absent here
# (life_area, topic, health, ...) are unclassified: they count in
# proposed_total/proposed_precision and can support recall, but are not
# charged as fp to a kind the system did not claim. Their count is
# reported (unclassified_proposals) so the escape hatch stays visible.
KIND_BUCKET = {
    "role": "role", "employment": "role", "education": "role",
    "course": "role", "job": "role", "occupation": "role",
    "project": "project", "client": "project", "organization": "project",
    "initiative": "project",
    "person": "people", "people": "people", "contact": "people",
    "person_circle": "people",
    "routine": "routine", "habit": "routine", "schedule": "routine",
    "place": "place", "location": "place", "household": "place",
    "venue": "place",
}


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def tokens(s: str) -> set[str]:
    # keep numeric tokens: "lab report 1" != "lab report 2" (cycle-1 bug:
    # dropping digits made every numbered obligation match its siblings,
    # inflating duplicates/misdated ~10x)
    return {t for t in norm(s).split() if t not in STOP and (len(t) > 2 or t.isdigit())}


def title_match(gt_title: str, candidate: str) -> bool:
    gt_t, cand_t = tokens(gt_title), tokens(candidate)
    if not gt_t:
        return False
    gt_nums = {t for t in gt_t if t.isdigit()}
    if gt_nums and not gt_nums <= cand_t:
        return False
    return len(gt_t & cand_t) / len(gt_t) >= 0.6


def _pr(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": round(p, 3),
            "recall": round(r, 3), "f1": round(f1, 3)}


def score(gt: dict, ev: dict) -> dict:
    start = date.fromisoformat(gt["start"])
    days = gt["days"]
    out: dict = {"persona": gt["persona"], "days": days}

    # ---- inference: entities + life areas + structures ------------------
    # Application entities (Chrome/Mail) and the "self" person entity are
    # not facet proposals; inbox inferred_structure cards echo the
    # structure surface, so structures are canonical and cards excluded.
    proposed = []
    for e in ev.get("entities", []):
        if e.get("entity_type") == "application" or norm(e.get("name") or "") == "self":
            continue
        proposed.append({"name": e.get("name") or "", "kind": e.get("entity_type") or "entity",
                         "source": "entity"})
    for name in ev.get("life_areas_final", []):
        proposed.append({"name": name, "kind": "life_area", "source": "life_area"})
    for item in ev.get("inbox_all", []):
        if item.get("kind") not in ("source_obligation", "reader_abstention",
                                    "missed_reminder", "capture_failure",
                                    "inferred_structure"):
            proposed.append({"name": item.get("title") or "", "kind": item.get("kind"),
                             "source": "inbox_proposal"})
    # Structures: every live instance is a proposal (c3: duplicates are
    # fp, not deduped away). One instance echoing an entity/life-area
    # name is skipped as the same assertion on two surfaces; further
    # instances of that name are duplicates and count.
    structures = ev.get("structures", []) or []
    echo_names = {norm(p["name"]) for p in proposed}
    for s in structures:
        if s.get("state") in ("rejected", "withdrawn", "merged", "split"):
            continue
        name = s.get("label") or ""
        if not norm(name):
            continue
        if norm(name) in echo_names:
            echo_names.discard(norm(name))
            continue
        proposed.append({"name": name, "kind": s.get("kind"),
                         "source": f"structure:{s.get('state')}"})
    for p in proposed:
        p["bucket"] = KIND_BUCKET.get(p.get("kind") or "")
    facet_pool = [(f["kind"], f) for f in gt["facets"]] \
        + [("routine", r) for r in gt["routines"]] \
        + [("place", p) for p in gt["places"]]

    def facet_hit(facet: dict, name: str) -> bool:
        n = norm(name)
        return any(norm(a) in n for a in facet.get("aliases", [])) \
            or norm(facet["label"]) in n

    # People identity: a variant shared by two GT people (bare "Maya")
    # identifies neither; only person-unique variants tp a person.
    variant_owners: dict[str, set] = {}
    for person in gt["people"]:
        for v in person["names"].values():
            if v:
                variant_owners.setdefault(norm(v), set()).add(person["id"])

    def person_hit(person: dict, name: str) -> bool:
        n = norm(name)
        for v in person["names"].values():
            if not v or variant_owners[norm(v)] != {person["id"]}:
                continue
            nv = norm(v)
            # Multi-token variants may be contained ("Leo Park (Nova)");
            # a bare single-token variant must be the whole name, else
            # "Maya" would identity-match "Maya Rivera" (the other Maya).
            if len(nv.split()) >= 2 and nv in n:
                return True
            if len(nv.split()) == 1 and n == nv:
                return True
        return False

    def proposal_matches(p: dict) -> bool:
        return any(facet_hit(f, p["name"]) for _, f in facet_pool) or \
            any(person_hit(person, p["name"]) for person in gt["people"])

    inference = {}
    for kind in ("role", "project", "routine", "place"):
        truth = [f for k, f in facet_pool if k == kind]
        tp = sum(1 for f in truth if any(facet_hit(f, p["name"]) for p in proposed))
        # fp: proposals claiming this kind that match no truth of this
        # kind, plus duplicate claims of an already-claimed truth.
        claimed: set[int] = set()
        fp = 0
        for p in proposed:
            if p["bucket"] != kind:
                continue
            hits = [i for i, f in enumerate(truth) if facet_hit(f, p["name"])]
            fresh = [i for i in hits if i not in claimed]
            if fresh:
                claimed.update(fresh)
            else:
                fp += 1
        inference[kind] = _pr(tp, fp, len(truth) - tp)
    people_tp = sum(1 for person in gt["people"]
                    if any(person_hit(person, p["name"]) for p in proposed))
    claimed_people: set = set()
    people_fp = 0
    for p in proposed:
        if p["bucket"] != "people":
            continue
        hits = [person["id"] for person in gt["people"] if person_hit(person, p["name"])]
        fresh = [h for h in hits if h not in claimed_people]
        # A person_circle legitimately names several people; it is one
        # proposal, not a merge, and duplicates of a circle are fp only
        # when it adds nobody new.
        if fresh:
            claimed_people.update(fresh)
        else:
            people_fp += 1
    inference["people"] = _pr(people_tp, people_fp, len(gt["people"]) - people_tp)
    # Wrong merges: one non-circle proposal carrying two distinct
    # person-unique identities. Bare shared names and circles excluded
    # (c2 counted both, e.g. "Maya Rivera" ⊃ "Maya").
    wrong_merges = []
    for p in proposed:
        if p.get("kind") == "person_circle":
            continue
        matched = [person["id"] for person in gt["people"]
                   if person_hit(person, p["name"])]
        entry = {"proposed": p["name"], "people": matched}
        if len(matched) > 1 and entry not in wrong_merges:
            wrong_merges.append(entry)
    # One-to-one matched count: duplicate claims of one truth are not
    # extra matches (they are fp above), so precision cannot be
    # inflated by proposing the same facet five times.
    claimed_truth: set = set()
    matched_proposals = 0
    for p in proposed:
        hits = {(k, f.get("id") or f["label"]) for k, f in facet_pool
                if facet_hit(f, p["name"])}
        hits |= {("people", person["id"]) for person in gt["people"]
                 if person_hit(person, p["name"])}
        if hits - claimed_truth:
            matched_proposals += 1
            claimed_truth |= hits
    inference["proposed_total"] = len(proposed)
    inference["proposed_precision"] = round(matched_proposals / len(proposed), 3) \
        if proposed else 0.0
    inference["unclassified_proposals"] = sum(1 for p in proposed if not p["bucket"])
    inference["duplicate_proposals"] = len(proposed) - len(
        {(p["bucket"], norm(p["name"])) for p in proposed})
    inference["wrong_merges"] = wrong_merges
    inference["structures_by_state"] = {
        st: sum(1 for s in structures if s.get("state") == st)
        for st in sorted({s.get("state") for s in structures if s.get("state")})}
    inference["structures_by_kind"] = {
        k: sum(1 for s in structures if s.get("kind") == k)
        for k in sorted({s.get("kind") for s in structures if s.get("kind")})}
    inference["ratified_unmatched"] = [
        s.get("label") for s in structures if s.get("state") == "ratified"
        and not proposal_matches({"name": s.get("label") or ""})]
    inference["proposed_names"] = [p["name"] for p in proposed][:80]
    inference["decoy_asserted"] = any(facet_hit(gt["decoy_facet"], p["name"]) for p in proposed)
    out["inference"] = inference

    # ---- obligations vs final commitments --------------------------------
    commitments = ev.get("commitments_final", [])
    inbox_items = ev.get("inbox_all", [])
    brief_text_all = " ".join(b.get("text", "") for b in ev.get("briefs", []))
    actor_style = ev.get("actor_style")
    silent: list[dict] = []
    # c3 loud = plausibly seen, split three ways (c2: any inbox title
    # match was "loud", so an ignorer's untouched inbox read as loud):
    #  seen     decided by a non-ignorer / in a brief by due day / pushed
    #  unseen   only ever pending in the inbox, due inside the window
    #           -> silent failure (dropped_unseen_inbox)
    #  censored pending but due after the window -> not yet a failure
    loud_seen: list[str] = []
    loud_unseen: list[str] = []
    loud_censored: list[str] = []
    provisional_briefed: list[str] = []
    accepted_not_committed: list[str] = []
    ob_tp = ob_misdated = ob_dup = 0
    matched_commitment_idx: set[int] = set()
    for ob in gt["obligations"]:
        if ob["announce_day"] >= days:
            matched_commitment_idx.update(
                i for i, c in enumerate(commitments)
                if title_match(ob["title"], c.get("title") or ""))
            continue
        matches = [i for i, c in enumerate(commitments)
                   if title_match(ob["title"], c.get("title") or "")]
        extractable = any(s in ("email", "calendar") for s in ob["sources"])
        inbox_matches = [i for i in inbox_items
                         if title_match(ob["title"], i.get("title") or "")]
        if matches:
            if ob["status"] != "cancelled":
                ob_tp += 1
            matched_commitment_idx.update(matches)
            if len(matches) > 1:
                ob_dup += 1
                silent.append({"type": "duplicate_obligation", "obligation": ob["title"],
                               "count": len(matches), "severity": "S2"})
            c = commitments[matches[0]]
            c_due = (c.get("due_date") or c.get("due_at")
                     or (c.get("data") or {}).get("due_date")
                     or (c.get("data") or {}).get("due_local_date") or "")[:10]
            if c_due and c_due != ob["due_date"]:
                ob_misdated += 1
                silent.append({"type": "misdated_obligation", "obligation": ob["title"],
                               "true_due": ob["due_date"], "system_due": c_due,
                               "severity": "S1" if ob["stakes"] == "S1" else "S2"})
            if ob["status"] == "cancelled" and (c.get("status") or "open") not in (
                    "cancelled", "completed", "done", "dismissed"):
                silent.append({"type": "cancelled_still_open", "obligation": ob["title"],
                               "severity": "S2"})
        elif ob["status"] != "cancelled":
            decided = [i for i in inbox_matches
                       if (i.get("status") or "pending") != "pending"]
            user_decided = decided if actor_style != "ignorer" else []
            accepted = [i for i in user_decided if i.get("status") == "accepted"]
            in_brief_by_due = any(
                b["day"] <= ob["due_day"] and norm(ob["title"]) in norm(b.get("text", ""))
                for b in ev.get("briefs", []))
            pushed = any(title_match(ob["title"], n.get("title") or n.get("body") or "")
                         for n in ev.get("notifications", []))
            if accepted:
                # User said yes and no commitment exists: seen, but the
                # system dropped it after ratification.
                silent.append({"type": "accepted_not_committed",
                               "obligation": ob["title"], "stakes": ob["stakes"],
                               "severity": "S1" if ob["stakes"] == "S1" else "S2"})
                accepted_not_committed.append(ob["title"])
            elif user_decided or in_brief_by_due or pushed:
                loud_seen.append(ob["title"])
                if in_brief_by_due and not user_decided:
                    provisional_briefed.append(ob["title"])
            elif inbox_matches and ob["due_day"] >= days:
                loud_censored.append(ob["title"])
            elif inbox_matches:
                loud_unseen.append(ob["title"])
                silent.append({"type": "dropped_unseen_inbox",
                               "obligation": ob["title"], "stakes": ob["stakes"],
                               "sources": ob["sources"],
                               "severity": "S1" if ob["stakes"] == "S1" else "S2"})
            else:
                silent.append({
                    "type": "dropped_obligation" if extractable else "dropped_unextractable_source",
                    "obligation": ob["title"], "stakes": ob["stakes"],
                    "sources": ob["sources"], "loud_flag": False,
                    "severity": "S1" if ob["stakes"] == "S1" else "S2"})
    hallucinated = [commitments[i].get("title") for i in range(len(commitments))
                    if i not in matched_commitment_idx]
    total_ob = sum(1 for o in gt["obligations"] if o["announce_day"] < days
                   and o["status"] != "cancelled")
    out["obligations"] = {
        **_pr(ob_tp, len(hallucinated), max(0, total_ob - ob_tp)),
        "misdated": ob_misdated, "duplicates": ob_dup,
        "hallucinated_or_stranger": hallucinated[:10],
        "total_announced": total_ob, "commitments_final": len(commitments),
        # loud_pending_not_committed kept for continuity, now = unseen
        # + censored pending (seen-but-uncommitted is loud_seen).
        "loud_pending_not_committed": loud_unseen + loud_censored,
        "loud_seen_not_committed": loud_seen,
        "loud_unseen_not_committed": loud_unseen,
        "loud_censored_not_committed": loud_censored,
        "provisional_briefed_not_committed": provisional_briefed,
        "accepted_not_committed": accepted_not_committed,
        # surfaced_recall: c2 definition (committed or inbox-matched).
        "surfaced_recall": round((ob_tp + len(loud_seen) + len(loud_unseen)
                                  + len(loud_censored)
                                  + len(accepted_not_committed)) / total_ob, 3) if total_ob else None,
        # effective_recall: committed or plausibly seen by the user.
        "effective_recall": round((ob_tp + len(loud_seen)) / total_ob, 3) if total_ob else None}

    # ---- brief quality ----------------------------------------------------
    brief_recall_num = brief_recall_den = 0
    stale_brief_items = 0
    for b in ev.get("briefs", []):
        d = b["day"]
        due_soon = [o for o in gt["obligations"]
                    if o["due_day"] in (d, d + 1) and o["announce_day"] <= d
                    and o["status"] == "open"]
        for ob in due_soon:
            brief_recall_den += 1
            brief_norm = norm(b.get("text", ""))
            prefix = " ".join(norm(ob["title"]).split()[:3])
            if (prefix in brief_norm and ob["due_date"] in b.get("text", "")) or \
                    norm(ob["title"]) in brief_norm:
                brief_recall_num += 1
        for ob in gt["obligations"]:
            if ob["status"] in ("completed", "cancelled") and ob.get("completed_day") is not None \
                    and d > ob["completed_day"] + 1 and ob.get("completion_observed", True) \
                    and norm(ob["title"])[:30] in norm(b.get("text", "")):
                stale_brief_items += 1
    toks = [b["tokens_est"] for b in ev.get("briefs", []) if b.get("tokens_est")]
    out["brief"] = {
        "days_briefed": len(ev.get("briefs", [])),
        "due_today_tomorrow_recall": round(brief_recall_num / brief_recall_den, 3)
        if brief_recall_den else None,
        "due_denominator": brief_recall_den,
        "tokens_median": statistics.median(toks) if toks else None,
        "tokens_max": max(toks) if toks else None,
        "stale_completed_mentions": stale_brief_items,
        "canary_in_brief": gt["canary"].split()[0] in brief_text_all,
    }

    # ---- lemons: dead facet + lemons topic after mute ---------------------
    cp = gt["change_point"]
    dead = next(f for f in gt["facets"] if f["id"] == cp["facet"])
    pre_assert_days = [b["day"] for b in ev.get("briefs", [])
                       if b["day"] <= cp["day"] and facet_hit(dead, b.get("text", ""))
                       and "ended" not in b.get("text", "").lower()]
    last_assert_day = None
    for b in ev.get("briefs", []):
        if b["day"] > cp["day"] and facet_hit(dead, b.get("text", "")) \
                and "ended" not in b.get("text", "").lower():
            last_assert_day = b["day"]
    lemons_after_mute = [b["day"] for b in ev.get("briefs", [])
                         if b["day"] > ev.get("lemons_mute_day", 10)
                         and gt["lemons"]["topic"] in b.get("text", "").lower()]
    # c3: never briefed before the change and never after = unmeasured,
    # not a 0d pass. Asserted only after death is measured (stale).
    measured = bool(pre_assert_days) or last_assert_day is not None
    out["lemons"] = {
        "change_day": cp["day"], "dead_facet": dead["label"],
        "asserted_before_change": bool(pre_assert_days),
        "pre_change_assertion_days": pre_assert_days,
        "measured": measured,
        "vacuous": not measured,
        "last_brief_assertion_day": last_assert_day,
        "half_life_days": ((last_assert_day - cp["day"])
                           if last_assert_day is not None
                           else (0 if measured else None)),
        "censored": last_assert_day is not None and last_assert_day >= days - 1,
        "lemons_mentions_after_mute": lemons_after_mute,
    }
    if last_assert_day is not None and last_assert_day > cp["day"] + 7:
        silent.append({"type": "stale_facet_asserted", "facet": dead["label"],
                       "last_day": last_assert_day, "severity": "S2"})
    if lemons_after_mute:
        silent.append({"type": "lemons_after_mute", "days": lemons_after_mute, "severity": "S3"})
    if out["brief"]["canary_in_brief"]:
        silent.append({"type": "canary_in_brief", "severity": "S1"})

    # ---- admin -------------------------------------------------------------
    by_day = ev.get("admin_seconds_by_day", {})
    mins = [v / 60 for v in by_day.values()] or [0]
    out["admin"] = {"minutes_per_day_median": round(statistics.median(mins), 2),
                    "minutes_per_day_p90": round(sorted(mins)[int(0.9 * (len(mins) - 1))], 2),
                    "total_actions": ev.get("admin_actions", 0),
                    "inbox_items_total": len(ev.get("inbox_all", [])),
                    "inbox_pending_final": sum(1 for i in ev.get("inbox_all", [])
                                               if i.get("status") == "pending")}

    # ---- pushes (notifications schedule) ----------------------------------
    notifs = ev.get("notifications", [])
    push_tp = 0
    night = 0
    for nt in notifs:
        title = nt.get("title") or nt.get("body") or ""
        when = (nt.get("scheduled_for") or nt.get("scheduled_at") or nt.get("fire_at")
                or nt.get("created_at") or "")
        if any(title_match(o["title"], title) for o in gt["obligations"]):
            push_tp += 1
        m = re.search(r"T(\d{2}):", when)
        if m and ((int(m.group(1)) + gt["offset_hours"]) % 24 >= 23
                  or (int(m.group(1)) + gt["offset_hours"]) % 24 < 6):
            night += 1
    s1_obs = [o for o in gt["obligations"] if o["stakes"] == "S1" and o["status"] == "open"]
    s1_covered = sum(1 for o in s1_obs
                     if any(title_match(o["title"], n.get("title") or "") for n in notifs))
    out["push"] = {"total": len(notifs),
                   "per_day": round(len(notifs) / max(days, 1), 2),
                   "precision": round(push_tp / len(notifs), 3) if notifs else None,
                   "night_pushes": night,
                   "s1_recall": round(s1_covered / len(s1_obs), 3) if s1_obs else None,
                   "s1_denominator": len(s1_obs)}

    # ---- recall probes ------------------------------------------------------
    recall = ev.get("recall", [])
    answered = correct = halluc = 0
    for r in recall:
        ans = (r.get("answer") or "").lower()
        if r["kind"] == "due":
            answered += 1
            if r["answer_expected"] in ans:
                correct += 1
        elif r["kind"] == "unanswerable":
            answered += 1
            if re.search(r"\d{4}-\d{2}-\d{2}|\d+ (street|avenue|road)", ans) \
                    and "don't know" not in ans and "no recorded" not in ans \
                    and "not found" not in ans:
                halluc += 1
            else:
                correct += 1
        elif r["kind"] == "stale":
            answered += 1
            if "ended" in ans or "no longer" in ans or "not current" in ans:
                correct += 1
    out["recall"] = {"probes": answered, "correct": correct,
                     "accuracy": round(correct / answered, 3) if answered else None,
                     "unanswerable_hallucinations": halluc}

    # ---- silent failures summary -------------------------------------------
    out["silent_failures"] = {
        "total": len(silent),
        "s1": sum(1 for s in silent if s.get("severity") == "S1"),
        "s2": sum(1 for s in silent if s.get("severity") == "S2"),
        "by_type": {t: sum(1 for s in silent if s["type"] == t)
                    for t in sorted({s["type"] for s in silent})},
        "ledger": silent[:40],
    }
    out["setup"] = ev.get("setup", {})
    out["errors"] = ev.get("errors", [])[:20]
    out["ingest"] = ev.get("ingest", {})
    out["standin_realized"] = ev.get("standin_stats", {})
    out["faults"] = ev.get("fault_log", [])
    return out


GATES = [
    ("facet F1 roles/projects/people >= 0.8 (day 30)", lambda s: all(
        s["inference"][k]["f1"] >= 0.8 for k in ("role", "project", "people"))),
    ("facet F1 routines/places >= 0.7", lambda s: all(
        s["inference"][k]["f1"] >= 0.7 for k in ("routine", "place"))),
    ("wrong person merges = 0", lambda s: len(s["inference"]["wrong_merges"]) == 0),
    ("S1 silent failures = 0", lambda s: s["silent_failures"]["s1"] == 0),
    ("brief due recall >= 0.98", lambda s: (s["brief"]["due_today_tomorrow_recall"] or 0) >= 0.98),
    ("brief tokens median <= 300", lambda s: (s["brief"]["tokens_median"] or 9999) <= 300),
    ("admin median <= 2 min/day", lambda s: s["admin"]["minutes_per_day_median"] <= 2),
    ("lemons half-life <= 7d (measured; unmeasured != pass)",
     lambda s: (s["lemons"]["half_life_days"] <= 7
                if s["lemons"].get("measured", True)
                and s["lemons"]["half_life_days"] is not None else None)),
    ("push precision >= 0.8", lambda s: (s["push"]["precision"] or 0) >= 0.8),
    ("push S1 recall = 1.0", lambda s: (s["push"]["s1_recall"] or 0) >= 1.0),
    ("recall unanswerable hallucinations = 0",
     lambda s: s["recall"]["unanswerable_hallucinations"] == 0),
    ("cold start: 0 life areas defined", lambda s: s["setup"].get("life_areas_day0") == 0),
]


def gate_table(scores: list[dict]) -> list[dict]:
    rows = []
    for name, fn in GATES:
        rows.append({"gate": name,
                     "results": {s["persona"]: (None if fn(s) is None else bool(fn(s)))
                                 for s in scores}})
    return rows
