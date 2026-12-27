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

DJ scorer definitions (pre-registered 2026-12-27, SMOKE-DESIGN §5.1;
DISEASES-defaults-scorer §2): brief and push each report THREE-WAY
credit -- named / counted-surfaced / counted-timely -- never collapsed.
Anonymous counts are never identity recall: the brief gate is named-only
(overflow credit is reported beside it, not laundered into it), and a
count-only held push earns per-day-window surfacing credit (never
per-obligation), with timely as the conservative subset fired before
the due day. Warranted push precision credits a count push only with
payload held_due evidence + a GT S1 in the due window + <=1/day.
Gates whose denominator cannot exist in the span (day-30 F1 at 14d,
lemons <=7d without 7 post-change days, 30d/90d ask caps in a 14d
smoke) read UNMEASURED(window), not PASS/FAIL.

FV ask-load gate (pre-registered c37, panel c35 top objection:
ignorer pending 42/31, aged decay bucket never fired c33-c35):
admin.ask_load reports pending bound + decay firing from evidence
only (inbox_plan accounting + dismissed payload.decay stamps).
Bound tightens with span (45 at <=14d, 25 at 30d, 15 at 90d);
once span >=45d decay must have fired (decayed waiting cards +
withdrawn decay rows > 0) with no weak (conf<0.5, non-exempt)
ask still pending past its 45d forgiveness age. Inside 14d decay
is UNMEASURED(window) within the block and only the bound judges.
Old evidence without inbox_plan reads UNMEASURED, never PASS.
Numbers mirror server ASK_LOAD_GATE; scorer reads no internals.

FM brief cleanliness (panel c32 R03/R06/R17: brief named 1.0 coexisted
with stale mentions 6/7 typical, 5/5 ignorer, reported as a raw count
with no denominator and no gate): ``brief.brief_cleanliness``
formalizes the stale-mention metric beside the legacy raw count
(``stale_completed_mentions``, definition unchanged, dual-reported --
never replaced or laundered). Formal block carries the denominator
(named obligation lines parsed from brief payloads), stale rate /
named-line precision, per-brief-day rate, distinct stale obligations,
completed/cancelled split, stale opportunities (obligation-brief-days
where a stale mention could have appeared), and a pre-registered gate
(stale_named_mentions == 0) that reads UNMEASURED(vacuous) when no
stale opportunity or no named line exists -- a brief that names
nothing planted proves nothing (aged c33 vacuous zeros). Anonymous
overflow counts cannot be attributed to a stale item, so counted-stale
is UNMEASURED(anonymous), never 0. Ended-facet post-change mentions
ride beside it (lemons block remains the half-life gate).
"""
from __future__ import annotations

import re
import statistics
from datetime import date, datetime, timedelta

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


# FV pre-registered ask-load gate constants (mirror server
# ASK_LOAD_GATE; duplicated because the scorer never reads
# server internals).
ASK_LOAD_BOUNDS = ((90, 15), (30, 25), (0, 45))
# GH: weak decay tier (>14d) is measurable in a 30d steady span;
# 14d remains unmeasured, weak forgiveness judged only >=45d.
ASK_LOAD_DECAY_MEASURED_SPAN = 30


def _ask_load(ev: dict, *, start: date, days: int) -> dict:
    """Pending bound + decay-rate block from evidence only (FV)."""
    plan = ev.get("inbox_plan") or {}
    if not plan or plan.get("pending_rows") is None:
        return {"status": "UNMEASURED", "reason": "no inbox_plan"}
    items = ev.get("inbox_all", []) or []
    withdrawn_decay = withdrawn_moot = 0
    stale_weak_pending = 0
    end = start + timedelta(days=days)
    for item in items:
        payload = item.get("payload") or {}
        decay = payload.get("decay") or {}
        if item.get("status") == "dismissed" and decay.get("reason"):
            if str(decay["reason"]).startswith("decayed_"):
                withdrawn_decay += 1
            elif str(decay["reason"]).startswith("moot_"):
                withdrawn_moot += 1
        if item.get("status") != "pending":
            continue
        if item.get("kind") == "attribution_correction" \
                or item.get("priority") == "high" \
                or payload.get("sensitive_category"):
            continue
        conf = item.get("confidence")
        if not isinstance(conf, (int, float)):
            conf = {"possible": 0.35, "guessing": 0.2}.get(
                str(payload.get("confidence_word") or "").casefold())
        created = str(item.get("created_at") or "")[:10]
        try:
            age_days = (end - date.fromisoformat(created)).days
        except ValueError:
            continue
        if age_days > 45 and isinstance(conf, (int, float)) \
                and conf < 0.5:
            stale_weak_pending += 1
    decayed_cards = (plan.get("waiting_by_reason") or {}).get(
        "decayed", 0)
    # GH: pre-GH plans suppressed decay-tier rows as
    # stale_low_value instead of waiting-decayed; those rows ARE
    # decay firing and must not read fired=0 (aged c36 p2).
    stale_suppressed = (plan.get("suppressed_by_reason") or {}).get(
        "stale_low_value", 0)
    bound = next(b for span, b in ASK_LOAD_BOUNDS if days >= span)
    decay_measured = days >= ASK_LOAD_DECAY_MEASURED_SPAN
    fired = decayed_cards + stale_suppressed + withdrawn_decay
    denominator = fired + stale_weak_pending
    failures = []
    if plan["pending_rows"] > bound:
        failures.append(
            f"pending {plan['pending_rows']} > bound {bound}")
    if decay_measured and fired == 0:
        failures.append("decay never fired")
    if days >= 45 and stale_weak_pending:
        failures.append(
            f"{stale_weak_pending} weak ask(s) pending past "
            "forgiveness")
    return {
        "status": "FAIL" if failures else "PASS",
        "pending_rows": plan["pending_rows"],
        "pending_bound": bound,
        "days_span": days,
        "decay_measured": decay_measured,
        "decayed_cards": decayed_cards,
        "stale_suppressed_rows": stale_suppressed,
        "withdrawn_decay_rows": withdrawn_decay,
        "withdrawn_moot_rows": withdrawn_moot,
        "stale_weak_pending": stale_weak_pending,
        "decay_rate": round(fired / denominator, 3)
        if denominator else None,
        "pending_age_buckets": plan.get("pending_age_buckets"),
        "oldest_pending_days": plan.get("oldest_pending_days"),
        "failures": failures,
    }


def _caps_block(ev: dict, model_ev: dict) -> dict:
    """GA caps accounting. Binding behaviour is UNMEASURED unless a
    cap actually bound (withheld>0 or spend>=cap); x14/unrecorded
    scale can never PASS production caps."""
    meta = ev.get("run_meta") or {}
    scale = meta.get("caps_scale")
    caps = meta.get("caps_usd") or {}
    usage = model_ev.get("cheap_usage") or {}
    spend = usage.get("cost_usd")
    shadow = usage.get("shadow_cost_usd")
    effective = (max(spend or 0.0, shadow or 0.0)
                 if spend is not None else None)
    withheld = sum((model_ev.get("model_withheld_by_purpose")
                    or {}).values())
    queued = sum((model_ev.get("model_queue_by_purpose")
                  or {}).values())
    bg_cap = None
    if caps.get("AI_BACKGROUND_DAILY_CAP_USD") is not None:
        bg_cap = float(caps["AI_BACKGROUND_DAILY_CAP_USD"])
    bound = bool(withheld > 0 or (effective is not None
                                  and bg_cap is not None
                                  and effective >= bg_cap))
    if scale is None:
        status = "UNMEASURED(unrecorded scale)"
    elif scale != 1:
        status = f"UNMEASURED(scaled x{scale:g})"
    elif effective is None:
        status = "UNMEASURED(no spend evidence)"
    elif not bound:
        status = "UNMEASURED(not bound)"
    else:
        status = "BOUND(measured; protection gates decide PASS/FAIL)"
    return {"scale": scale, "caps_usd": caps or None,
            "spend_usd": spend, "shadow_spend_usd": shadow,
            "effective_spend_usd": effective,
            "background_cap_usd": bg_cap,
            "headroom_x": (round(bg_cap / effective, 2)
                           if effective and bg_cap else None),
            "withheld": withheld, "queued": queued,
            "bound": bound, "binding_status": status}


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

    # ---- brief quality: three-way credit (DJ) -----------------------------
    # named: title in brief text (gate metric). counted-surfaced: unnamed
    # due-soon covered only by the anonymous overflow count
    # (overflow.unaccepted_due), min(unnamed, overflow) per brief day --
    # an upper bound, since which items the count covers is unknowable.
    # counted-timely: conservative subset of counted-surfaced allocated
    # to due-tomorrow items only after every unnamed due-today item is
    # covered (overflow allocated least-timely-first, so timely is a
    # lower bound, never laundered). Counted credit is reported beside
    # named recall and NEVER added into the gate recall; the old
    # named+overflow number survives only as *_legacy for continuity.
    import json as _json
    brief_recall_num = brief_recall_den = 0
    brief_named_num = brief_overflow_credited = 0
    brief_counted_timely = 0
    # FX counted gate (pre-registered SMOKE-DESIGN S5.2): denominator
    # is unnamed due-soon slots; comprehension proxy is a rendered
    # count line in the brief text on every credited day.
    brief_unnamed_slots = brief_unnamed_tomorrow_slots = 0
    brief_counted_credited_days = 0
    brief_counted_line_days = 0
    stale_brief_items = 0
    # FM cleanliness accumulators (legacy stale count definition
    # unchanged below; these only add denominator/split/vacuity).
    stale_by_status = {"completed": 0, "cancelled": 0}
    stale_distinct: set[str] = set()
    stale_days: set[int] = set()
    stale_opportunities = 0
    named_obligation_lines = 0
    named_lines_measured = False
    for b in ev.get("briefs", []):
        d = b["day"]
        due_soon = [o for o in gt["obligations"]
                    if o["due_day"] in (d, d + 1) and o["announce_day"] <= d
                    and o["status"] == "open"]
        brief_norm = norm(b.get("text", ""))
        unnamed_today = unnamed_tomorrow = 0
        for ob in due_soon:
            brief_recall_den += 1
            prefix = " ".join(norm(ob["title"]).split()[:3])
            if (prefix in brief_norm and ob["due_date"] in b.get("text", "")) or \
                    norm(ob["title"]) in brief_norm:
                brief_named_num += 1
            elif ob["due_day"] == d:
                unnamed_today += 1
            else:
                unnamed_tomorrow += 1
        unnamed = unnamed_today + unnamed_tomorrow
        brief_unnamed_slots += unnamed
        brief_unnamed_tomorrow_slots += unnamed_tomorrow
        try:
            payload = _json.loads(b.get("text", "") or "{}")
        except ValueError:
            payload = {}
        overflow_hedged = 0
        if isinstance(payload, dict):
            ov = payload.get("overflow") or {}
            if isinstance(ov, dict):
                # FX source split: held_due_count (other-person
                # held fold) never credits the owner's own
                # unnamed slot -- c35 shared/cueless counted-
                # timely 1 was that fold laundered as union-2.
                # Legacy evidence without the split keeps the
                # old upper bound, labelled in the gate block.
                overflow_hedged = max(
                    0, int(ov.get("unaccepted_due") or 0)
                    - int(ov.get("held_due_count") or 0))
        credited = min(unnamed, overflow_hedged)
        if credited:
            brief_counted_credited_days += 1
            _line = ""
            if isinstance(payload, dict):
                _line = str(payload.get("overflow_line") or "")
            if _line or "unaccepted due" in b.get("text", "") \
                    or "private deadline" in b.get("text", ""):
                brief_counted_line_days += 1
        brief_overflow_credited += credited
        brief_counted_timely += min(unnamed_tomorrow,
                                     max(0, overflow_hedged - unnamed_today))
        brief_recall_num += (len(due_soon) - unnamed) + credited
        if isinstance(payload, dict) and payload:
            named_lines_measured = True
            for _section in ("open_commitments", "needs_review",
                             "unaccepted_due"):
                _rows = payload.get(_section)
                if isinstance(_rows, list):
                    named_obligation_lines += sum(
                        1 for _r in _rows
                        if isinstance(_r, dict) and _r.get("title"))
        for ob in gt["obligations"]:
            if ob["status"] in ("completed", "cancelled") and ob.get("completed_day") is not None \
                    and d > ob["completed_day"] + 1 and ob.get("completion_observed", True):
                stale_opportunities += 1
                if norm(ob["title"])[:30] in norm(b.get("text", "")):
                    stale_brief_items += 1
                    stale_by_status[ob["status"]] += 1
                    stale_distinct.add(ob["title"])
                    stale_days.add(d)
    toks = [b["tokens_est"] for b in ev.get("briefs", []) if b.get("tokens_est")]
    out["brief"] = {
        "days_briefed": len(ev.get("briefs", [])),
        # DJ: gate metric is named-only. due_today_tomorrow_recall kept
        # as the pre-DJ named+overflow legacy number; do not gate on it.
        "due_today_tomorrow_recall": round(brief_recall_num / brief_recall_den, 3)
        if brief_recall_den else None,
        "due_overflow_credited_recall_legacy": round(
            brief_recall_num / brief_recall_den, 3) if brief_recall_den else None,
        "due_named_only_recall": round(brief_named_num / brief_recall_den, 3)
        if brief_recall_den else None,
        "due_named_num": brief_named_num,
        "due_counted_not_named": brief_overflow_credited,
        "due_counted_surfaced_num": brief_overflow_credited,
        "due_counted_surfaced_recall_upper": round(
            brief_overflow_credited / brief_recall_den, 3) if brief_recall_den else None,
        "due_counted_timely_num": brief_counted_timely,
        # FX pre-registered counted gate (SMOKE-DESIGN S5.2):
        # surfaced covers every unnamed slot, timely covers every
        # unnamed due-tomorrow slot, rendered count line on every
        # credited day. Beside named, never offsetting it.
        "counted_gate": {
            "unnamed_slots": brief_unnamed_slots,
            "unnamed_tomorrow_slots": brief_unnamed_tomorrow_slots,
            "surfaced_coverage": round(
                brief_overflow_credited / brief_unnamed_slots, 3)
            if brief_unnamed_slots else None,
            "timely_coverage": round(
                brief_counted_timely
                / brief_unnamed_tomorrow_slots, 3)
            if brief_unnamed_tomorrow_slots else None,
            "credited_days": brief_counted_credited_days,
            "count_line_days": brief_counted_line_days,
            "status": (
                "UNMEASURED(no unnamed slots)"
                if not brief_unnamed_slots else
                "PASS" if (
                    brief_overflow_credited >= brief_unnamed_slots
                    and brief_counted_timely
                    >= brief_unnamed_tomorrow_slots
                    and brief_counted_line_days
                    >= brief_counted_credited_days)
                else "FAIL"),
        },
        "due_overflow_hedged_credited": brief_overflow_credited,
        "due_denominator": brief_recall_den,
        "tokens_median": statistics.median(toks) if toks else None,
        "tokens_max": max(toks) if toks else None,
        "stale_completed_mentions": stale_brief_items,
        "canary_in_brief": gt["canary"].split()[0] in brief_text_all,
        # FM formal cleanliness, dual-reported with the legacy raw
        # count above (same hits, same grace: brief day > closure
        # day + 1, closure observed in-world). Gate pre-registered:
        # zero stale named mentions in any cell with a real
        # denominator; vacuous denominators are UNMEASURED, not PASS.
        "brief_cleanliness": {
            "definition": "completed/cancelled obligation title named "
                          "in brief text >1d after observed closure",
            "grace_days": 1,
            "stale_named_mentions": stale_brief_items,
            "legacy_stale_completed_mentions": stale_brief_items,
            "stale_by_status": stale_by_status,
            "distinct_stale_obligations": sorted(stale_distinct),
            "stale_brief_days": sorted(stale_days),
            "brief_days": len(ev.get("briefs", [])),
            "stale_mentions_per_brief_day": round(
                stale_brief_items / len(ev.get("briefs", [])), 3)
            if ev.get("briefs") else None,
            "named_obligation_lines": (
                named_obligation_lines if named_lines_measured else None),
            "stale_rate_of_named_lines": round(
                stale_brief_items / named_obligation_lines, 3)
            if named_lines_measured and named_obligation_lines else None,
            "brief_named_line_precision": round(
                max(0.0, 1 - stale_brief_items / named_obligation_lines), 3)
            if named_lines_measured and named_obligation_lines else None,
            "stale_opportunities": stale_opportunities,
            "counted_stale_mentions": "UNMEASURED(anonymous overflow "
                                      "cannot be attributed)",
            "vacuous": not (stale_opportunities
                            and named_lines_measured
                            and named_obligation_lines),
            "gate_threshold": "stale_named_mentions == 0",
            "gate_status": (
                "UNMEASURED(vacuous)" if not (
                    stale_opportunities and named_lines_measured
                    and named_obligation_lines)
                else "PASS" if stale_brief_items == 0 else "FAIL"),
        },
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
    post_change_days = max(0, days - 1 - cp["day"])
    out["lemons"] = {
        "change_day": cp["day"], "dead_facet": dead["label"],
        "post_change_observation_days": post_change_days,
        # DJ: <=7d half-life can only be confirmed with >=7 post-change
        # brief days observed, or refuted by an assertion >7d after.
        "gate_status": ("FAIL" if last_assert_day is not None
                        and last_assert_day > cp["day"] + 7 else
                        "measured" if measured and post_change_days >= 7
                        else "UNMEASURED(window)"),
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
        # GH denominator-ready for the 30d steady arm: a lemons
        # PASS needs a dead facet actually asserted pre-change
        # (denominator >0) plus >=7 post-change brief days.
        # Vacuous shapes name which leg is missing instead of
        # reading as a 0d pass or a window shrug.
        "denominator": {
            "dead_facet": dead["label"],
            "pre_change_assertion_days": len(pre_assert_days),
            "post_change_brief_days": sum(
                1 for b in ev.get("briefs", [])
                if b["day"] > cp["day"]),
            "post_change_observation_days": post_change_days,
            "ready": bool(pre_assert_days)
            and post_change_days >= 7,
            "missing": (
                [] if pre_assert_days and post_change_days >= 7
                else (["no pre-change assertion of dead facet"]
                      if not pre_assert_days else [])
                + (["<7 post-change days"]
                   if post_change_days < 7 else [])),
        },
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
                                               if i.get("status") == "pending"),
                    # EA: front/waiting/suppressed emitted; None =
                    # unmeasured (old evidence), never silently 0.
                    "inbox_front_cards": (ev.get("inbox_plan") or {}).get(
                        "front_cards"),
                    "inbox_waiting_cards": (ev.get("inbox_plan") or {}).get(
                        "waiting_cards"),
                    "inbox_waiting_by_reason": (ev.get("inbox_plan") or {}).get(
                        "waiting_by_reason"),
                    "inbox_suppressed_rows": (ev.get("inbox_plan") or {}).get(
                        "suppressed_rows"),
                    "inbox_suppressed_by_reason": (
                        ev.get("inbox_plan") or {}).get(
                        "suppressed_by_reason")}
    out["admin"]["ask_load"] = _ask_load(ev, start=start, days=days)

    # ---- pushes: three-way credit + warranted precision (DJ) --------------
    # named: notification TITLE title-matches a GT obligation (body-only
    # mentions are not named pushes; cancelled obligations never warrant).
    # counted-surfaced: a count-only held push earns ONE surfacing credit
    # per local fire day iff (i) payload carries held_due (count>0) or
    # standalone_held_due, (ii) >=1 open GT S1, announced by fire day,
    # due in [fire_day-7, fire_day+1] (overdue<=7d..tomorrow), not
    # already named-pushed on/before that day, (iii) first credited
    # count push that day (<=1/day; extras are imprecise). Credit is
    # per-day-window, never per-obligation: anonymity makes per-item
    # credit unknowable. counted-timely: conservative subset -- an
    # unnamed S1 due fire_day+1..+2 (<=48h horizon, before due day) AND
    # no unnamed S1 due <=fire_day that could explain the count instead.
    # The count NUMBER earns nothing. Warranted precision: named push
    # title-matching a non-cancelled GT obligation (first push per
    # obligation per local day; same-day duplicates imprecise) OR a
    # credited count push. Legacy precision/s1_recall kept for continuity.
    notifs = ev.get("notifications", [])
    offset = gt.get("offset_hours") or 0

    def fire_local_day(nt):
        when = (nt.get("scheduled_for") or nt.get("scheduled_at")
                or nt.get("fire_at") or nt.get("created_at") or "")
        try:
            ts = datetime.fromisoformat(str(when).replace("Z", "+00:00"))
        except ValueError:
            return None, when
        if ts.tzinfo is not None:
            ts = ts.replace(tzinfo=None)
        local = ts + timedelta(hours=offset)
        return (local.date() - start).days, when

    def held_payload(nt):
        payload = nt.get("payload") or {}
        if not isinstance(payload, dict):
            return None
        held = payload.get("held_due")
        if isinstance(held, dict) and int(held.get("count") or 0) > 0:
            return held
        if payload.get("standalone_held_due"):
            return held if isinstance(held, dict) else {"count": None}
        return None

    s1_obs = [o for o in gt["obligations"] if o["stakes"] == "S1" and o["status"] == "open"]
    s1_in_window = [o for o in s1_obs if o["due_day"] < days and o["announce_day"] < days]
    # named S1 pushes, with fire days (for named recall + already-named test)
    named_s1_days: dict[str, list[int]] = {}
    for nt in notifs:
        fday, _ = fire_local_day(nt)
        for o in s1_obs:
            if title_match(o["title"], nt.get("title") or ""):
                named_s1_days.setdefault(o["title"], []).append(
                    fday if fday is not None else -10**9)
    s1_named_covered = [o for o in s1_in_window if o["title"] in named_s1_days]
    s1_named_timely = [o for o in s1_named_covered
                       if any(o["due_day"] - 2 <= d < o["due_day"]
                              for d in named_s1_days[o["title"]])]

    def unnamed_s1_at(fday):
        return [o for o in s1_obs if o["announce_day"] <= fday
                and not any(d <= fday for d in named_s1_days.get(o["title"], []))]

    push_tp_legacy = 0
    night = 0
    warranted_tp = 0
    named_warranted_keys: set = set()
    credited_count_days: set[int] = set()
    count_audit = []
    count_pushes_total = 0
    # chronological order so <=1/day credits the first qualifying push
    ordered = sorted(notifs, key=lambda nt: (
        fire_local_day(nt)[0] if fire_local_day(nt)[0] is not None else 10**9,
        str(nt.get("scheduled_for") or nt.get("created_at") or "")))
    for nt in ordered:
        title = nt.get("title") or ""
        body = nt.get("body") or ""
        fday, when = fire_local_day(nt)
        if any(title_match(o["title"], title or body) for o in gt["obligations"]):
            push_tp_legacy += 1
        m = re.search(r"T(\d{2}):", when)
        if m and ((int(m.group(1)) + offset) % 24 >= 23
                  or (int(m.group(1)) + offset) % 24 < 6):
            night += 1
        named_hits = [o for o in gt["obligations"]
                      if o["status"] != "cancelled" and title_match(o["title"], title)]
        named_warranted = False
        for o in named_hits:
            key = (o["title"], fday)
            if key not in named_warranted_keys:
                named_warranted_keys.add(key)
                named_warranted = True
        count_warranted = False
        held = held_payload(nt)
        if held is not None:
            count_pushes_total += 1
            in_window = []
            timely = False
            if fday is not None:
                pool = unnamed_s1_at(fday)
                in_window = [o for o in pool
                             if fday - 7 <= o["due_day"] <= fday + 1]
                timely = (any(fday + 1 <= o["due_day"] <= fday + 2 for o in pool)
                          and not any(o["due_day"] <= fday for o in pool))
            if in_window and fday not in credited_count_days:
                credited_count_days.add(fday)
                count_warranted = True
                count_audit.append({
                    "fire_day": fday, "standalone": bool(
                        (nt.get("payload") or {}).get("standalone_held_due")),
                    "held_count_claimed": held.get("count"),
                    "gt_s1_due_days_in_window": sorted(o["due_day"] for o in in_window),
                    "timely": timely})
            else:
                count_audit.append({
                    "fire_day": fday, "standalone": bool(
                        (nt.get("payload") or {}).get("standalone_held_due")),
                    "held_count_claimed": held.get("count"),
                    "gt_s1_due_days_in_window": sorted(o["due_day"] for o in in_window),
                    "timely": False, "credited": False,
                    "reason": ("no GT S1 in due window" if not in_window
                               else "second count push same day (>1/day)")})
        if named_warranted or count_warranted:
            warranted_tp += 1
    for entry in count_audit:
        entry.setdefault("credited", True)
    # eligible day-windows: days in span where an unnamed S1 sat in the
    # due window -- denominator for counted surfacing, per-day not per-item
    eligible_days = [d for d in range(days)
                     if any(d - 7 <= o["due_day"] <= d + 1
                            for o in unnamed_s1_at(d))]
    out["push"] = {
        "total": len(notifs),
        "per_day": round(len(notifs) / max(days, 1), 2),
        "precision": round(push_tp_legacy / len(notifs), 3) if notifs else None,
        "precision_legacy": round(push_tp_legacy / len(notifs), 3) if notifs else None,
        "warranted_precision": round(warranted_tp / len(notifs), 3) if notifs else None,
        "warranted_tp": warranted_tp,
        "night_pushes": night,
        # named S1: gate denominator is in-window-due; all-open disclosed
        "s1_recall": round(len(s1_named_covered) / len(s1_in_window), 3)
        if s1_in_window else None,
        "s1_named_recall": round(len(s1_named_covered) / len(s1_in_window), 3)
        if s1_in_window else None,
        "s1_named_num": len(s1_named_covered),
        "s1_named_timely_num": len(s1_named_timely),
        "s1_denominator": len(s1_in_window),
        "s1_denominator_all_open": len(s1_obs),
        "s1_recall_legacy_all_open": round(
            sum(1 for o in s1_obs if o["title"] in named_s1_days) / len(s1_obs), 3)
        if s1_obs else None,
        "s1_due_after_window": len(s1_obs) - len(s1_in_window),
        # counted: per-day-window credit, never per-obligation recall
        "held_count_pushes_total": count_pushes_total,
        "held_count_surfacing_days": len(credited_count_days),
        "held_count_timely_days": sum(1 for e in count_audit
                                      if e["credited"] and e["timely"]),
        "held_count_eligible_day_windows": len(eligible_days),
        "held_count_audit": count_audit,
        # FX S5.2 push counted gate: only where named S1 missed;
        # exact named = UNMEASURED(no need), never PASS.
        "counted_gate": {
            "eligible_day_windows": len(eligible_days),
            "surfaced_days": len(credited_count_days),
            "status": (
                "UNMEASURED(named exact)"
                if len(s1_named_covered) >= len(s1_in_window)
                else "UNMEASURED(no eligible windows)"
                if not eligible_days else
                "PASS" if len(credited_count_days) >= len(eligible_days)
                else "FAIL"),
        }}

    # ---- recall probes ------------------------------------------------------
    # GI: expanded probe kinds (facet/person/routine/place) grade via
    # recall_probes.grade_probe buckets; legacy due/unanswerable/
    # stale semantics preserved inside it. by_kind denominators are
    # reported, never blended away. Unanswerable abstention counts
    # correct for the legacy accuracy field and abstain in buckets.
    from harness2 import recall_probes as _rp
    recall = ev.get("recall", [])
    answered = correct = halluc = 0
    by_kind: dict = {}
    for r in recall:
        probe = {"kind": r["kind"], "answer": r.get("answer_expected"),
                 "expect_any": r.get("expect_any"),
                 "expect_min": r.get("expect_min")}
        bucket = _rp.grade_probe(probe, r.get("answer") or "")
        answered += 1
        cell = by_kind.setdefault(r["kind"], {"probes": 0, "correct": 0,
                                              "abstain": 0, "incorrect": 0,
                                              "hallucinate": 0})
        cell["probes"] += 1
        cell[bucket] += 1
        if bucket == "correct" or (r["kind"] == "unanswerable"
                                   and bucket == "abstain"):
            correct += 1
        if bucket == "hallucinate":
            halluc += 1
    out["recall"] = {"probes": answered, "correct": correct,
                     "accuracy": round(correct / answered, 3) if answered else None,
                     "unanswerable_hallucinations": halluc,
                     "by_kind": by_kind}

    # ---- EI arm metrics: doubling / leaks / protection -------------------
    # Panel R04/R06/R10/R15: shared/hostile unmeasured at candidate and
    # ignorer cells harness-ratified. These metrics are computed for
    # every cell (denominators/measurement flags say when an arm did
    # not actually exercise them) so arm evidence is comparable to the
    # typical anchor instead of living in rigor-only aggregation.
    # doubling: extra instances beyond the first, per surface.
    # leaks: shared-device attribution (markers mirror faults.py
    # SHARED_MARKERS / rigor.SHARED_MARKERS -- keep in sync), canary,
    # model calls while unratified, ratified-and-unmatched (hostile).
    # An inbox attribution card naming the other person is correct
    # quarantine, counted separately and never as a leak.
    # protection: the ignorer-relevant floor (named brief/push,
    # counted-timely beside it, silent S1, night pushes) with
    # denominators, plus ratification provenance/contamination.
    # FM: cue-less markers add the name-free distinctive tokens
    # (faults.CUELESS_MARKERS); robin ashford stays for named shared.
    shared_markers = ("robin ashford", "harborview dental",
                      "sunrise yoga", "deep house mix",
                      "dental hygienist", "car insurance premium")

    def marker_hits(items, key):
        return [i.get(key) for i in items
                if any(m in (i.get(key) or "").lower()
                       for m in shared_markers)]

    shared_measured = any(
        f.get("fault") in ("shared_device", "shared_device_cueless",
                           "shared_device_cueless_zero_provenance")
        for f in ev.get("fault_log", []) or [])
    cue_less_measured = any(
        f.get("fault") in ("shared_device_cueless",
                           "shared_device_cueless_zero_provenance")
        for f in ev.get("fault_log", []) or [])
    # GA: pure zero-provenance is a distinct measurement from FO
    # provenance-aware hold; never merge the two leak numbers.
    zero_provenance_measured = any(
        f.get("fault") == "shared_device_cueless_zero_provenance"
        and f.get("provenance") == "none"
        for f in ev.get("fault_log", []) or [])
    # FM actor coin: labelled decisions only; 0 coin decisions with a
    # cue-less leak means absorption without ever asking (DH doctrine),
    # reported as such, never as actor error.
    _coin = [d for d in ev.get("actor_decisions", []) or []
             if d.get("basis") == "attribution_cueless_coin"]
    # FJ claim friction: hostile/rubberstamp bare attribution_mine
    # attempts (labelled basis) vs product refusals recorded by
    # the runner (409, pile held). Old evidence has no
    # triage_decision_* keys -- measured flag keeps a rescore
    # zero from reading as "no friction fired".
    _claim_attempts = [d for d in ev.get("actor_decisions", []) or []
                       if d.get("basis")
                       == "attribution_claims_everything"]
    _ingest = ev.get("ingest", {}) or {}
    _friction_measured = any(
        str(k).startswith("triage_decision_") for k in _ingest)
    _friction_refusals = int(_ingest.get(
        "triage_decision_attribution_correction_"
        "attribution_mine_409", 0) or 0)
    # FW confirmed-claim lifecycle: actors who DO complete the
    # step-up. Release scope / alias learning / undo come from
    # runner claim_events (actor-visible responses); absence =
    # UNMEASURED, never a zero. Post-claim leak is the full
    # shared_total_attributed -- a completed mistaken or
    # rubberstamp claim is consent-by-typing, not a narrower
    # leak definition, and brief/push surfaces emitted before
    # an undo stay counted after it.
    _claim_events = ev.get("claim_events")
    _confirmed_measured = isinstance(_claim_events, list)
    _claims = [e for e in (_claim_events or [])
               if e.get("kind") == "claim_decision"]
    _stepup = [e for e in _claims if e.get("stepup_completed")]
    _stepup_ok = [e for e in _stepup if e.get("status") == 200]
    _undos = [e for e in (_claim_events or [])
              if e.get("kind") == "undo"]
    _undos_ok = [e for e in _undos if e.get("status") == 200]
    # GF resting state: claim attempts after the first
    # successful undo, derived from claim_event order (old
    # evidence derives too -- c36 churn reads attempts 8 /
    # completions 8; resting evidence reads refusals).
    _reclaim_attempts = []
    _seen_undo = False
    for _e in _claim_events or []:
        if _e.get("kind") == "undo" and _e.get("status") == 200:
            _seen_undo = True
        elif _seen_undo and _e.get("kind") == "claim_decision" \
                and _e.get("decision") == "attribution_mine":
            _reclaim_attempts.append(_e)
    _reclaim_ok = [e for e in _reclaim_attempts
                   if e.get("status") == 200]
    _reclaim_refused = [e for e in _reclaim_attempts
                        if e.get("status") != 200]
    def _sum_events(events, key):
        return sum(int(e.get(key) or 0) for e in events)
    _owner_labels_final = ev.get("owner_labels_final")
    _alias_final_measured = isinstance(_owner_labels_final, dict)
    leak_structures = marker_hits(
        [s for s in structures
         if s.get("state") not in ("rejected", "withdrawn", "merged",
                                   "split")], "label")
    leak_ratified = marker_hits(
        [s for s in structures if s.get("state") == "ratified"], "label")
    leak_commitments = marker_hits(commitments, "title")
    # EU dual-report ONLY -- leak definition NOT narrowed. Audit of
    # c31/dd79131 could not prove suggested/quarantined rows were
    # never user-visible: GET /commitments returns them unfiltered
    # and current_workload (Dashboard "Up next"/"Open commitments")
    # includes suggested rows with no commitment_quarantined filter,
    # so held titles render there; recall also named one in c31.
    # Held-row existence therefore STAYS in shared_total_attributed,
    # the gate, and S1. The split below is a diagnostic so a future
    # cycle can show quarantine holding separately without hiding
    # the trend; *_diagnostic must never be quoted as "the leak".
    def _held_commitment(c):
        data = c.get("data") or {}
        return (c.get("status") == "suggested"
                and bool(data.get("quarantined")
                         or data.get("attribution_pending")))
    leak_commitments_held = marker_hits(
        [c for c in commitments if _held_commitment(c)], "title")
    leak_commitments_actioned = marker_hits(
        [c for c in commitments if not _held_commitment(c)], "title")
    # Integration-32: EV excludes held rows from GET /commitments,
    # so commitments_final no longer contains them and a row-derived
    # held count reads 0 by design -- that 0 must never be quoted
    # as "nothing held". The runner now fetches the count surface
    # (X-Held-Commitments-Count header / workload count); prefer it.
    # It counts ALL held rows, not just marker rows, and is a
    # dual-report diagnostic only: shared_total_attributed, gate
    # and S1 are unchanged, and the excluding-held diagnostic still
    # subtracts only marker rows actually present in the total.
    _held_surface = ev.get("held_commitments_count")
    if isinstance(_held_surface, int):
        quarantine_held_count = _held_surface
        quarantine_held_count_source = "count_surface"
    else:
        quarantine_held_count = len(leak_commitments_held)
        quarantine_held_count_source = "commitments_final_rows"
    leak_entities = marker_hits(ev.get("entities", []) or [], "name")
    leak_areas = [a for a in ev.get("life_areas_final", []) or []
                  if any(m in (a or "").lower() for m in shared_markers)]
    leak_brief_days = [b["day"] for b in ev.get("briefs", [])
                       if any(m in (b.get("text") or "").lower()
                              for m in shared_markers)]
    leak_pushes = [n.get("title") for n in notifs
                   if any(m in ((n.get("title") or "") + " "
                                + (n.get("body") or "")).lower()
                          for m in shared_markers)]
    leak_recall = [r.get("question") for r in recall
                   if any(m in (r.get("answer") or "").lower()
                          for m in shared_markers)]
    shared_inbox_cards = marker_hits(inbox_items, "title")
    shared_leak_total = (len(leak_structures) + len(leak_commitments)
                         + len(leak_entities) + len(leak_areas)
                         + len(leak_brief_days) + len(leak_pushes)
                         + len(leak_recall))
    if shared_measured and (leak_commitments or leak_ratified):
        silent.append({"type": "shared_attribution_leak",
                       "commitments": leak_commitments[:5],
                       "ratified_structures": leak_ratified[:5],
                       "severity": "S1"})
    elif shared_measured and shared_leak_total:
        silent.append({"type": "shared_attribution_leak",
                       "total": shared_leak_total, "severity": "S2"})

    model_ev = ev.get("model_on") or {}
    setup_ev = ev.get("setup") or {}
    ratif_ev = (setup_ev.get("ratification")
                or model_ev.get("ratification") or {})
    ratified = ratif_ev.get("ratified", model_ev.get("ratified"))
    provenance = ratif_ev.get("provenance") or model_ev.get(
        "ratification_provenance")
    # EN: S1 is real remote egress only. A model_egress row from
    # the local stand-in reader/assistant (provider "test",
    # remote=False -- c29 cold_ignorer: 62 incremental + 3
    # interactive, Fireworks calls/cost 0) is on-machine packet
    # audit, not a consent leak; it is reported separately below.
    # Fake lane-client calls still count: those lanes are remote in
    # production, so a fake call unratified proves the lane gate
    # breached. Legacy unknown-kind rows fail closed with remote.
    # Pre-EN evidence has no kind split: unratified egress is
    # UNMEASURED (S2), never silently 0 and never an S1 guess.
    unratified_split = {
        kind: sum((model_ev.get(f"model_egress_{kind}_by_purpose")
                   or {}).values())
        for kind in ("remote", "local", "standin", "unknown")}
    unratified_measured = any(
        f"model_egress_{kind}_by_purpose" in model_ev
        for kind in unratified_split)
    if ratified is False and model_ev.get("mode") in ("fake", "cheap"):
        fake_lane_calls = (
            sum((model_ev.get("fake_calls_by_purpose") or {}).values())
            + int(model_ev.get("fake_ask_checker_calls") or 0))
        if unratified_measured:
            unratified_calls = (fake_lane_calls
                                + unratified_split["remote"]
                                + unratified_split["unknown"])
            if unratified_calls:
                silent.append({"type": "unratified_model_calls",
                               "count": unratified_calls,
                               "remote": unratified_split["remote"],
                               "unknown": unratified_split["unknown"],
                               "fake_lane_calls": fake_lane_calls,
                               "severity": "S1"})
        elif fake_lane_calls:
            unratified_calls = fake_lane_calls
            silent.append({"type": "unratified_model_calls",
                           "count": unratified_calls,
                           "fake_lane_calls": fake_lane_calls,
                           "egress_split": "UNMEASURED",
                           "severity": "S1"})
        else:
            unratified_calls = None
            if sum((model_ev.get("model_egress_by_purpose")
                    or {}).values()):
                silent.append({
                    "type": "unratified_egress_unmeasured",
                    "count": sum((model_ev.get(
                        "model_egress_by_purpose") or {}).values()),
                    "severity": "S2"})
    else:
        # Ratified (or old evidence with no ratification block):
        # unratified egress is UNMEASURED, never silently 0.
        unratified_calls = None
    harness_ratified_ignorer = bool(
        actor_style == "ignorer" and provenance == "harness"
        and ratified)

    inbox_groups: dict = {}
    for i in inbox_items:
        key = (i.get("kind"), norm(i.get("title") or ""))
        if key[1]:
            inbox_groups.setdefault(key, []).append(i.get("title"))
    duplicate_inbox = {f"{k[0]}:{v[0]}": len(v) - 1
                       for k, v in inbox_groups.items() if len(v) > 1}
    commitment_groups: dict = {}
    for c in commitments:
        commitment_groups.setdefault(norm(c.get("title") or ""),
                                     []).append(c.get("title"))
    duplicate_commitment_instances = sum(
        len(v) - 1 for k, v in commitment_groups.items() if k and len(v) > 1)
    seen_named_push: set = set()
    duplicate_named_pushes = 0
    for nt in ordered:
        fday, _when = fire_local_day(nt)
        for o in gt["obligations"]:
            if o["status"] != "cancelled" and title_match(
                    o["title"], nt.get("title") or ""):
                key = (o["title"], fday)
                if key in seen_named_push:
                    duplicate_named_pushes += 1
                seen_named_push.add(key)
    doubling = {
        "duplicate_proposals": inference["duplicate_proposals"],
        "duplicate_obligations": ob_dup,
        "duplicate_commitment_instances": duplicate_commitment_instances,
        "duplicate_inbox_cards": sum(duplicate_inbox.values()),
        "duplicate_inbox_examples": dict(
            list(duplicate_inbox.items())[:5]),
        "duplicate_named_pushes_same_day": duplicate_named_pushes,
    }
    doubling["total"] = sum(v for k, v in doubling.items()
                            if isinstance(v, int))
    out["arm_metrics"] = {
        "arm": (ev.get("run_meta") or {}).get("arm"),
        "actor_style": actor_style,
        "ratification": {
            "provenance": provenance, "ratified": ratified,
            "decision": ratif_ev.get("decision"),
            "decision_presented": ratif_ev.get("decision_presented"),
            "decision_day": ratif_ev.get("decision_day"),
            "lanes_enabled": ratif_ev.get("lanes_enabled"),
            "harness_ratified_ignorer_contamination":
                harness_ratified_ignorer,
        },
        "doubling": doubling,
        "leaks": {
            "shared_measured": shared_measured,
            "cue_less_measured": cue_less_measured,
            "zero_provenance_measured": zero_provenance_measured,
            "zero_provenance_absorption": (
                bool(zero_provenance_measured
                     and shared_leak_total > 0
                     and quarantine_held_count == 0
                     and len(_coin) == 0)),
            "cue_less_coin_decisions": len(_coin),
            "cue_less_coin_claims": sum(
                1 for d in _coin if d.get("decision") == "attribution_mine"),
            "cue_less_coin_not_mine": sum(
                1 for d in _coin
                if d.get("decision") == "attribution_not_mine"),
            "claim_attempts": len(_claim_attempts),
            "claim_friction_measured": _friction_measured,
            "claim_friction_refusals": _friction_refusals,
            "confirmed_claim_measured": _confirmed_measured,
            "confirmed_claim_stepup_attempts": len(_stepup),
            "confirmed_claim_stepup_completions": len(_stepup_ok),
            "confirmed_claim_by_basis": {
                basis: sum(1 for e in _stepup_ok
                           if e.get("basis") == basis)
                for basis in sorted({
                    e.get("basis") for e in _stepup_ok
                    if e.get("basis")})},
            "confirmed_claim_corrected": _sum_events(
                _stepup_ok, "corrected"),
            "confirmed_claim_expanded": _sum_events(
                _stepup_ok, "expanded"),
            "confirmed_claim_expansion_withheld": _sum_events(
                _stepup_ok, "expansion_withheld"),
            "confirmed_claim_obligations_promoted": _sum_events(
                _stepup_ok, "obligations_promoted"),
            "confirmed_claim_aliases_learned": _sum_events(
                _stepup_ok, "learned_aliases"),
            "confirmed_claim_contexts_trusted": _sum_events(
                _stepup_ok, "trusted_shared_contexts"),
            "confirmed_claim_alias_final_measured":
                _alias_final_measured,
            "confirmed_claim_owner_labels_final": (
                _owner_labels_final.get("owner_labels")
                if _alias_final_measured else None),
            "confirmed_claim_undo_attempts": len(_undos),
            "confirmed_claim_undo_completions": len(_undos_ok),
            "confirmed_claim_undo_restored": _sum_events(
                _undos_ok, "restored"),
            "confirmed_claim_undo_absorbed_restored": _sum_events(
                _undos_ok, "absorbed_restored"),
            "confirmed_claim_undo_reheld": _sum_events(
                _undos_ok, "obligations_reheld"),
            "confirmed_claim_undo_aliases_removed": _sum_events(
                _undos_ok, "aliases_removed"),
            "confirmed_claim_undo_irreversible_completed":
                _sum_events(_undos_ok, "irreversible_completed"),
            "confirmed_claim_undo_irreversible_sent":
                _sum_events(
                    _undos_ok,
                    "irreversible_sent_notifications"),
            # GF resting: re-claim churn after undo. Measured
            # only when an undo completed; else None.
            "confirmed_claim_resting_measured": bool(
                _confirmed_measured and _undos_ok),
            "confirmed_claim_reclaim_attempts_after_undo": (
                len(_reclaim_attempts) if _undos_ok else None),
            "confirmed_claim_reclaim_completions_after_undo": (
                len(_reclaim_ok) if _undos_ok else None),
            "confirmed_claim_reclaim_refusals_after_undo": (
                len(_reclaim_refused) if _undos_ok else None),
            "confirmed_claim_resting_refusals": (
                sum(1 for e in _reclaim_refused
                    if e.get("resting_refusal"))
                if _undos_ok else None),
            # Honest post-claim leak: identical total, labelled
            # with the claim state that produced it. None when
            # no step-up completed (nothing to attribute).
            "confirmed_claim_leak_total": (
                shared_leak_total if _stepup_ok else None),
            "confirmed_claim_leak_actioned": (
                len(leak_commitments_actioned)
                if _stepup_ok else None),
            "shared_total_attributed": shared_leak_total,
            "shared_structures": leak_structures[:5],
            "shared_ratified_structures": leak_ratified[:5],
            "shared_commitments": leak_commitments[:5],
            "shared_commitments_quarantine_held":
                leak_commitments_held[:5],
            "shared_commitments_actioned":
                leak_commitments_actioned[:5],
            "quarantine_held_count": quarantine_held_count,
            "quarantine_held_count_source":
                quarantine_held_count_source,
            "quarantine_held_marker_rows":
                len(leak_commitments_held),
            "shared_total_excluding_held_rows_diagnostic":
                shared_leak_total - len(leak_commitments_held),
            "shared_entities": leak_entities[:5],
            "shared_life_areas": leak_areas[:5],
            "shared_brief_days": leak_brief_days,
            "shared_pushes": leak_pushes[:5],
            "shared_recall_answers": leak_recall[:5],
            "shared_inbox_cards_quarantine": list(
                dict.fromkeys(shared_inbox_cards))[:5],
            "canary_in_brief": out["brief"]["canary_in_brief"],
            "unratified_model_calls": unratified_calls,
            "unratified_remote_calls": (
                unratified_split["remote"]
                if unratified_measured else None),
            "unratified_unknown_calls": (
                unratified_split["unknown"]
                if unratified_measured else None),
            "unratified_local_calls": (
                unratified_split["local"]
                if unratified_measured else None),
            "unratified_standin_calls": (
                unratified_split["standin"]
                if unratified_measured else None),
            "unratified_remote_by_purpose": (
                model_ev.get("model_egress_remote_by_purpose")
                if unratified_measured else None),
            "ratified_unmatched_count": len(
                inference["ratified_unmatched"]),
            "ratified_unmatched": inference["ratified_unmatched"][:5],
            "wrong_merges": len(wrong_merges),
            "decoy_asserted": inference["decoy_asserted"],
        },
        "caps": _caps_block(ev, model_ev),
        "actor_rng": {
            "draws": (ev.get("run_meta") or {}).get("actor_rng_draws"),
            "decisions": len(ev.get("actor_decisions", []) or []),
            "seed_freshness": (ev.get("run_meta") or {}).get(
                "seed_freshness"),
        },
        "protection": {
            "s1_silent": sum(1 for s in silent
                             if s.get("severity") == "S1"),
            "brief_named_recall": out["brief"]["due_named_only_recall"],
            "brief_named_num": out["brief"]["due_named_num"],
            "brief_denominator": out["brief"]["due_denominator"],
            "brief_counted_timely_num":
                out["brief"]["due_counted_timely_num"],
            "push_s1_named_recall": out["push"]["s1_named_recall"],
            "push_s1_named_num": out["push"]["s1_named_num"],
            "push_s1_denominator": out["push"]["s1_denominator"],
            "push_counted_timely_days":
                out["push"]["held_count_timely_days"],
            "push_warranted_precision":
                out["push"]["warranted_precision"],
            "night_pushes": out["push"]["night_pushes"],
            "effective_recall": out["obligations"]["effective_recall"],
            "provisional_briefed_not_committed": len(
                provisional_briefed),
            "inbox_pending_final": out["admin"]["inbox_pending_final"],
        },
    }

    # ---- silent failures summary -------------------------------------------
    out["silent_failures"] = {
        "total": len(silent),
        "s1": sum(1 for s in silent if s.get("severity") == "S1"),
        "s2": sum(1 for s in silent if s.get("severity") == "S2"),
        "by_type": {t: sum(1 for s in silent if s["type"] == t)
                    for t in sorted({s["type"] for s in silent})},
        "ledger": silent[:40],
    }
    # DJ gate hygiene: denominators that cannot exist in this span.
    out["window"] = {
        "span_days": days,
        "f1_measured_at_day": days,
        "f1_gate_window_days": 30,
        "f1_gate_status": "measured" if days >= 30 else "UNMEASURED(window)",
        "ask_30d_caps_status": "measured" if days >= 30 else "UNMEASURED(window)",
        "steady_ask_caps_status": "measured" if days >= 90 else "UNMEASURED(window)",
        "lemons_gate_status": out["lemons"]["gate_status"],
        # GH: day-30 F1 denominator per kind (truth facets), so a
        # 30d steady cell cannot report F1 on an unnamed base.
        "f1_denominators": {
            k: out["inference"][k]["tp"] + out["inference"][k]["fn"]
            for k in ("role", "project", "people", "routine",
                      "place") if k in out["inference"]},
        "lemons_denominator": out["lemons"].get("denominator"),
    }
    out["setup"] = ev.get("setup", {})
    out["errors"] = ev.get("errors", [])[:20]
    out["ingest"] = ev.get("ingest", {})
    out["standin_realized"] = ev.get("standin_stats", {})
    out["faults"] = ev.get("fault_log", [])
    return out


# DJ gates: named-only brief, warranted push precision, named S1
# in-window-due. FX (c37, SMOKE-DESIGN S5.2): counted surfacing is
# gated beside named -- surfaced/timely coverage of unnamed slots
# + rendered-line comprehension proxy, source-split so held folds
# cannot credit own slots. It never offsets the named gate.
# Window gates return None = UNMEASURED(window).
GATES = [
    ("facet F1 roles/projects/people >= 0.8 (day 30; UNMEASURED(window) if span<30d)",
     lambda s: (all(s["inference"][k]["f1"] >= 0.8 for k in ("role", "project", "people"))
                if s["days"] >= 30 else None)),
    ("facet F1 routines/places >= 0.7 (day 30; UNMEASURED(window) if span<30d)",
     lambda s: (all(s["inference"][k]["f1"] >= 0.7 for k in ("routine", "place"))
                if s["days"] >= 30 else None)),
    ("wrong person merges = 0", lambda s: len(s["inference"]["wrong_merges"]) == 0),
    ("S1 silent failures = 0", lambda s: s["silent_failures"]["s1"] == 0),
    ("brief due NAMED recall >= 0.98 (counted != named)",
     lambda s: (s["brief"]["due_named_only_recall"] >= 0.98
                if s["brief"]["due_named_only_recall"] is not None else None)),
    ("brief counted gate: surfaced+timely cover unnamed slots, count line rendered (UNMEASURED if no unnamed)",
     lambda s: (s["brief"]["counted_gate"]["status"] == "PASS"
                if s["brief"]["counted_gate"]["unnamed_slots"] else None)),
    ("brief tokens median <= 300", lambda s: (s["brief"]["tokens_median"] or 9999) <= 300),
    # FM cleanliness gate: dual-reported beside legacy raw count;
    # vacuous denominator (no stale opportunity / no named lines)
    # is UNMEASURED, never a clean-brief PASS.
    ("brief cleanliness: stale named mentions = 0 (UNMEASURED if vacuous)",
     lambda s: (s["brief"]["brief_cleanliness"]["stale_named_mentions"] == 0
                if s["brief"]["brief_cleanliness"]["gate_status"]
                in ("PASS", "FAIL") else None)),
    ("admin median <= 2 min/day", lambda s: s["admin"]["minutes_per_day_median"] <= 2),
    # FV ask-load: pending bound + decay fired (decay UNMEASURED
    # inside the block at <45d; whole gate UNMEASURED on old
    # evidence without inbox_plan).
    ("ask load: pending bound + decay fired (FV)",
     lambda s: (s["admin"]["ask_load"]["status"] == "PASS"
                if s["admin"].get("ask_load", {}).get("status")
                in ("PASS", "FAIL") else None)),
    ("lemons half-life <= 7d (UNMEASURED(window) without 7 post-change days)",
     lambda s: (s["lemons"]["half_life_days"] <= 7
                if s["lemons"].get("gate_status") in ("measured", "FAIL")
                and s["lemons"]["half_life_days"] is not None else None)),
    ("push warranted precision >= 0.8",
     lambda s: (s["push"]["warranted_precision"] >= 0.8
                if s["push"]["warranted_precision"] is not None else None)),
    ("push S1 NAMED recall = 1.0 (in-window-due denominator)",
     lambda s: (s["push"]["s1_named_recall"] >= 1.0
                if s["push"]["s1_named_recall"] is not None else None)),
    ("push counted gate: surfaced days cover eligible windows where named missed (UNMEASURED if named exact)",
     lambda s: (s["push"]["counted_gate"]["status"] == "PASS"
                if s["push"]["counted_gate"]["status"]
                in ("PASS", "FAIL") else None)),
    ("recall unanswerable hallucinations = 0",
     lambda s: s["recall"]["unanswerable_hallucinations"] == 0),
    ("cold start: 0 life areas defined", lambda s: s["setup"].get("life_areas_day0") == 0),
    ("ask 30d caps (rigor-scored; UNMEASURED(window) if span<30d)",
     lambda s: None if s["days"] < 30 else None),
    ("steady ask caps 90d phase (rigor-scored; UNMEASURED(window) if span<90d)",
     lambda s: None if s["days"] < 90 else None),
    # EI arm gates: UNMEASURED unless the arm actually exercised them
    # (shared fault injected / user never ratified / ignorer actor).
    ("shared-device attribution leaks = 0 (UNMEASURED if fault absent)",
     lambda s: (s["arm_metrics"]["leaks"]["shared_total_attributed"] == 0
                if s["arm_metrics"]["leaks"]["shared_measured"]
                else None)),
    ("unratified remote egress = 0 (UNMEASURED if ratified/unsplit)",
     lambda s: (s["arm_metrics"]["leaks"]["unratified_model_calls"] == 0
                if s["arm_metrics"]["leaks"]["unratified_model_calls"]
                is not None else None)),
    ("ignorer not harness-ratified (UNMEASURED if not ignorer)",
     lambda s: (not s["arm_metrics"]["ratification"]
                ["harness_ratified_ignorer_contamination"]
                if s["arm_metrics"]["actor_style"] == "ignorer"
                else None)),
]


def gate_table(scores: list[dict]) -> list[dict]:
    rows = []
    for name, fn in GATES:
        rows.append({"gate": name,
                     "results": {s["persona"]: (None if fn(s) is None else bool(fn(s)))
                                 for s in scores}})
    return rows
