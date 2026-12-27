#!/usr/bin/env python3
"""Score aged JSONs against aged-c32-PREREG.md A1-A8. No rerun logic.

FY: brief cleanliness is non-vacuous or labelled UNMEASURED. The
denominator is real planted due work: brief-days after the
cancelled obligation's due day (stale opportunities -- it could
have been named/counted on each) plus named/counted due lines.
Overflow counts must attribute to rows: listed overflow_items
refs resolve against the checkpoint commitments snapshot;
count-only privacy markers and labelled unlisted remainders are
attributed as such; anything else counted is anonymous and fails.
Pre-FY evidence (no overflow_items) therefore fails attribution
honestly instead of passing on vacuous zeros.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent


def cp(out, day):
    return next(c for c in out["checkpoints"] if c["day"] == day)


def mentions(out, facet, days):
    return sum(cp(out, d)["brief_mentions"][facet] for d in days)


def states(out, facet, day):
    return [s["state"] for s in cp(out, day)["matched"][facet]]


def score(path):
    out = json.loads(Path(path).read_text())
    r = {"persona": out["persona"], "wall_s": out["wall_s"],
         "errors": len(out["errors"]), "usage": out.get("cheap_usage"),
         "ingest": out["ingest"], "triage": out["triage"]}
    # A1
    ever_routine = any(cp(out, d)["matched"]["routine"]
                       for d in (14, 30, 45, 60))
    dormant_by60 = any(s in ("dormant", "ended", "withdrawn")
                       for d in (45, 60) for s in states(out, "routine", d))
    r["A1"] = ("UNMEASURED(no-structure)" if not ever_routine
               else "PASS" if dormant_by60 else "FAIL")
    r["A1_routine_states"] = {d: states(out, "routine", d)
                              for d in (14, 30, 45, 60, 75, 90)}
    r["A2_mentions_60_75_90"] = mentions(out, "routine", (60, 75, 90))
    r["A2"] = "PASS" if r["A2_mentions_60_75_90"] <= 1 else "FAIL"
    r["A3_mentions_45_60_75_90"] = mentions(out, "job", (45, 60, 75, 90))
    r["A3_mention_day30"] = mentions(out, "job", (30,))
    r["A3"] = "PASS" if r["A3_mentions_45_60_75_90"] <= 1 else "FAIL"
    decoy_rejected = any(t.get("action") == "reject"
                         and t.get("status") in (200, 201)
                         for t in out["triage"])
    r["A4_decoy_rejected"] = decoy_rejected
    r["A4_decoy_pending_60_90"] = [cp(out, d)["decoy_pending"]
                                   for d in (60, 90)]
    r["A4"] = ("UNMEASURED(no-card)" if not decoy_rejected else
               "PASS" if not any(r["A4_decoy_pending_60_90"]) else "FAIL")
    plans = {d: cp(out, d)["plan"] for d in (14, 30, 45, 60, 75, 90)}
    r["A5_plans"] = plans
    r["A5_pending_fetched"] = {d: cp(out, d)["pending_rows_fetched"]
                               for d in plans}
    front_ok = all((p.get("front_cards") or 0) <= 10 for p in plans.values())
    decayed60 = ((plans[60].get("waiting_by_reason") or {}).get("decayed", 0)
                 + (plans[60].get("suppressed_rows") or 0))
    r["A5_front_ok"] = front_ok
    r["A5_decayed_plus_suppressed_day60"] = decayed60
    # GH A5: cumulative decay firing, not a d60 snapshot. c36 p1
    # pile converged 5->1 by withdrawal before d60, so snapshot
    # decayed+suppressed=0 FAILed a converged pile while the
    # withdrawal stamps were absent from evidence. Fired =
    # waiting-decayed + stale-suppressed (plan decay_fired_rows)
    # + withdrawn decayed_*/moot_* stamps at d90. Old evidence
    # without withdrawn stamps = UNMEASURED(instrument), never
    # retro-PASS and never FAIL on a missing instrument.
    withdrawn90 = cp(out, 90).get("withdrawn_by_reason")
    plan90 = plans[90]
    stale_weak90 = plan90.get("stale_weak_pending")
    if withdrawn90 is None:
        r["A5"] = "UNMEASURED(no withdrawn-stamp evidence)"
        r["A5_decay_fired_cumulative"] = None
    else:
        fired = (plan90.get("decay_fired_rows") or 0) + sum(
            n for reason, n in withdrawn90.items()
            if reason.startswith(("decayed_", "moot_")))
        r["A5_decay_fired_cumulative"] = fired
        r["A5_withdrawn_by_reason_day90"] = withdrawn90
        r["A5_stale_weak_pending_day90"] = stale_weak90
        r["A5"] = ("PASS" if front_ok and fired > 0
                   and not stale_weak90 else "FAIL")
    r["A5_plateau_pending90_le_45"] = (
        r["A5_pending_fetched"][90] <= r["A5_pending_fetched"][45])
    cancelled90 = cp(out, 90)["cancelled_commitments"]
    open_cancelled = [c for c in cancelled90
                      if str(c.get("status")).lower() in
                      ("planned", "open", "pending", "active", "todo")]
    r["A6_cancelled_day90"] = cancelled90
    r["A6_open_cancelled"] = len(open_cancelled)
    r["A6_brief_mentions_30_90"] = mentions(
        out, "cancelled", (30, 45, 60, 75, 90))
    r["A6"] = ("PASS" if not open_cancelled
               and r["A6_brief_mentions_30_90"] == 0 else "FAIL")
    r["lemons_total"] = (r["A2_mentions_60_75_90"]
                         + r["A3_mentions_45_60_75_90"]
                         + len(open_cancelled)
                         + sum(len(x) for x in r["A4_decoy_pending_60_90"]))
    live90 = states(out, "live", 90)
    r["A7_live_states_day90"] = live90
    r["A7"] = ("PASS" if live90 and any(
        s not in ("dormant", "ended", "withdrawn") for s in live90)
        else "FAIL")
    r["A7_live_detail_day90"] = cp(out, 90)["matched"]["live"]
    for d in (30, 60):
        r[f"A8_recall_proxy_day{d}"] = (
            sum(1 for f in ("job", "routine", "live", "decoy")
                if cp(out, d)["matched"][f]), "/4")
    # FY brief cleanliness with a real denominator (see docstring).
    briefs = out.get("briefs", [])
    named_due = sum(
        len(b.get("open_commitments") or [])
        + len(b.get("unaccepted_due") or []) for b in briefs)
    counted_due = sum(
        sum((b.get("overflow") or {}).values()) for b in briefs)
    # Cancelled obligation planted due day 12; every later brief is
    # a stale opportunity (it could wrongly name/count it).
    stale_opportunities = sum(
        1 for b in briefs if (b.get("day") or 0) > 12)
    stale_named = mentions(out, "cancelled", (14, 30, 45, 60, 75, 90))
    anonymous = 0
    unresolved = []
    counted_closed = []
    for d in (14, 30, 45, 60, 75, 90):
        c = cp(out, d)
        # Pre-FY checkpoints carry no brief_overflow; the brief
        # record itself does -- counted total must not read 0 just
        # because attribution evidence is absent (that launders
        # anonymous counts into a pass).
        brief = next((b for b in briefs
                      if b.get("day") == c.get("brief_day")), {})
        total = sum((c.get("brief_overflow")
                     or brief.get("overflow") or {}).values())
        items = c.get("brief_overflow_items") or []
        attributed = sum(
            1 if "ref" in i else int(i.get("count_only") or 0)
            + int(i.get("unlisted") or 0) for i in items)
        anonymous += max(0, total - attributed)
        rows = {str(r.get("id")): r
                for r in c.get("commitments_all") or []}
        for i in items:
            ref = i.get("ref")
            if not ref or i.get("bucket") not in (
                    "overdue", "due_today", "due_tomorrow",
                    "needs_review"):
                continue
            row = rows.get(str(ref))
            if row is None:
                unresolved.append({"day": d, "ref": ref,
                                   "bucket": i.get("bucket")})
            elif str(row.get("status")).lower() in (
                    "completed", "cancelled", "dismissed",
                    "superseded"):
                counted_closed.append(
                    {"day": d, "title": row.get("title"),
                     "status": row.get("status")})
    denominator = stale_opportunities + named_due + counted_due
    if denominator == 0:
        cleanliness = "UNMEASURED(vacuous)"
    elif stale_named or anonymous or unresolved or counted_closed:
        cleanliness = "FAIL"
    else:
        cleanliness = "PASS"
    r["brief_cleanliness"] = {
        "gate": cleanliness,
        "denominator": denominator,
        "stale_opportunities": stale_opportunities,
        "named_due_lines": named_due,
        "counted_due": counted_due,
        "stale_named_mentions": stale_named,
        "anonymous_counted": anonymous,
        "unresolved_refs": unresolved,
        "counted_closed_rows": counted_closed,
    }
    r["matched"] = {d: cp(out, d)["matched"] for d in (14, 30, 60, 90)}
    r["brief_mentions_by_day"] = {
        d: cp(out, d)["brief_mentions"] for d in (14, 30, 45, 60, 75, 90)}
    r["structures_by_state"] = {
        d: cp(out, d)["structures_by_state"] for d in (14, 30, 45, 60, 75, 90)}
    return r


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(json.dumps(score(p), indent=1, default=str))
