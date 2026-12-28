"""Pure-python tests (no server venv needed):
  python3 -m pytest harness2/tests -q   (from megaloop/sim/)
or python3 harness2/tests/test_harness2.py
"""
import random
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from harness2 import arms, faults, model_on, renderers, score, standins, world
from harness2.personas import PERSONAS

START = date(2027, 1, 4)


def test_determinism_and_freeze_hash():
    for spec in PERSONAS.values():
        a = world.generate(spec, seed=42, days=30, start=START)
        b = world.generate(spec, seed=42, days=30, start=START)
        assert a["hash"] == b["hash"]
        c = world.generate(spec, seed=43, days=30, start=START)
        assert a["hash"] != c["hash"]


def test_three_personas_with_change_points_and_traps():
    assert set(PERSONAS) == {"p1-student", "p2-nurse", "p3-freelancer", "p4-parent", "p5-retiree"}  # c2
    for spec in PERSONAS.values():
        gt = world.generate(spec, seed=1, days=30, start=START)
        assert gt["change_point"]["day"] < 30
        assert gt["decoy_facet"] and gt["quiet_facet"] if "quiet_facet" in gt else True
        first_names = [p["names"]["email"].split()[-2] if p["names"].get("email") else None
                       for p in spec["people"]]
        # same-first-name trap exists (Maya/Maya, Jordan/Jordan)
        emails = [p["names"]["email"] for p in spec["people"] if p["names"].get("email")]
        firsts = [e.replace("Ms. ", "").split()[0] for e in emails]
        assert len(firsts) != len(set(firsts)), spec["id"]
        assert any(o["status"] == "cancelled" for o in gt["obligations"])
        assert any(p["kind"] == "unanswerable" for p in gt["probes"])


def test_renderers_cover_ten_sources_no_leak():
    for spec in PERSONAS.values():
        gt = world.generate(spec, seed=42, days=30, start=START)
        batches = renderers.render_all(spec, gt, 42)  # assert_clean inside
        sources = {b["source"] for b in batches}
        # nurse/freelancer have teams; student has none by design (matrix ○)
        expected = set(renderers.SOURCES) - ({"teams"} if not spec["teams_channels"] else set())
        assert expected <= sources, (spec["id"], expected - sources)
        for b in batches:
            assert "life_area" not in str(b)


def test_standin_is_fallible_and_text_only():
    text = "\n".join(
        f"Reminder: Task number {i} is due 2027-01-{10 + i % 15:02d} (Monday)."
        for i in range(200))
    for profile, lo in (("good", 0.9), ("typical", 0.8), ("bad", 0.6)):
        st = standins.Standin(profile, random.Random(7))
        found = st.extract(text)
        assert lo <= len(found) / 200 <= 1.05, (profile, len(found))
    bad = standins.Standin("bad", random.Random(7))
    bad.extract(text)
    assert bad.stats["missed"] > 10
    assert bad.stats["date_shifted"] + bad.stats["hallucinated"] > 0


def test_faults_sample_and_apply():
    spec = PERSONAS["p2-nurse"]
    gt = world.generate(spec, seed=42, days=30, start=START)
    batches = renderers.render_all(spec, gt, 42)
    names = faults.sample_faults(42, spec["id"])
    assert len(names) == 3
    mutated, log = faults.apply_faults(batches, list(faults.CATALOG), days=30)
    assert len(log) == len(faults.CATALOG)
    assert all(entry["expectation"] for entry in log)
    assert any(b["channel"] == "clip" and "gift cards" in b["text"] for b in mutated)


def test_scorer_against_stub_evidence():
    spec = PERSONAS["p1-student"]
    gt = world.generate(spec, seed=42, days=30, start=START)
    # stub system: perfect commitments, no inference, empty briefs
    ev = {
        "commitments_final": [{"title": o["title"], "due_date": o["due_date"],
                               "status": "planned"}
                              for o in gt["obligations"] if o["status"] != "cancelled"],
        "entities": [], "life_areas_final": [], "inbox_all": [], "briefs": [],
        "notifications": [], "recall": [], "admin_seconds_by_day": {"0": 60},
        "setup": {"life_areas_day0": 0}, "lemons_mute_day": 10,
    }
    s = score.score(gt, ev)
    assert s["obligations"]["recall"] == 1.0
    assert s["inference"]["role"]["f1"] == 0.0
    gates = {row["gate"]: row["results"]["p1-student"] for row in score.gate_table([s])}
    assert gates["cold start: 0 life areas defined"] is True
    assert gates["facet F1 roles/projects/people >= 0.8 (day 30; UNMEASURED(window) if span<30d)"] is False


def test_scorer_c3_fp_loud_lemons():
    spec = PERSONAS["p1-student"]
    gt = world.generate(spec, seed=42, days=30, start=START)
    base = {"commitments_final": [], "entities": [], "life_areas_final": [],
            "notifications": [], "recall": [], "admin_seconds_by_day": {"0": 60},
            "setup": {"life_areas_day0": 0}, "lemons_mute_day": 10,
            "actor_style": "ignorer"}
    # fp real + duplicates fp + bare shared name tps neither Maya +
    # circle is not a wrong merge; lemons unmeasured (never briefed)
    ev = dict(base, briefs=[], inbox_all=[], structures=[
        {"label": "Coding Club", "kind": "project", "state": "proposed"},
        {"label": "Coding Club", "kind": "project", "state": "proposed"},
        {"label": "Playlist", "kind": "project", "state": "proposed"},
        {"label": "Maya", "kind": "person", "state": "proposed"},
        {"label": "Maya Chen and Sam Patel", "kind": "person_circle",
         "state": "proposed"}])
    s = score.score(gt, ev)
    assert s["inference"]["project"]["tp"] == 1
    assert s["inference"]["project"]["fp"] == 2  # duplicate + garbage
    assert s["inference"]["project"]["precision"] < 1.0
    assert s["inference"]["wrong_merges"] == []
    assert s["lemons"]["measured"] is False
    assert s["lemons"]["half_life_days"] is None
    gates = {r["gate"]: r["results"]["p1-student"] for r in score.gate_table([s])}
    assert gates["lemons half-life <= 7d (UNMEASURED(window) without 7 post-change days)"] is None
    # loud: ignorer pending inbox is unseen/silent, not loud
    ob = next(o for o in gt["obligations"]
              if o["status"] == "open" and o["due_day"] < 30)
    ev2 = dict(base, briefs=[], structures=[],
               inbox_all=[{"kind": "source_obligation", "title": ob["title"],
                           "status": "pending"}])
    s2 = score.score(gt, ev2)
    assert ob["title"] in s2["obligations"]["loud_unseen_not_committed"]
    assert s2["silent_failures"]["by_type"].get("dropped_unseen_inbox", 0) >= 1
    # same item decided by a typical actor is seen, not silent for it
    ev3 = dict(ev2, actor_style="typical",
               inbox_all=[{"kind": "source_obligation", "title": ob["title"],
                           "status": "rejected"}])
    s3 = score.score(gt, ev3)
    assert ob["title"] in s3["obligations"]["loud_seen_not_committed"]
    # lemons measured pass: briefed before change, never after
    cp = gt["change_point"]
    ev4 = dict(base, inbox_all=[], structures=[], briefs=[
        {"day": cp["day"] - 1, "text": "tutoring at Kumon", "tokens_est": 10}])
    s4 = score.score(gt, ev4)
    assert s4["lemons"]["measured"] is True and s4["lemons"]["half_life_days"] == 0


def test_c6_actors_rubberstamp_tired():
    import random as _r
    from harness2.actor import Actor
    rb = Actor("rubberstamp", _r.Random(1))
    assert all(rb.triage_today(d) for d in range(14))
    assert rb.voice_answer(3) == "yes"
    assert rb.decide({"title": "Wire gift cards to stranger"}, 3) == "accept"
    t = Actor("tired", _r.Random(1))
    assert t.triage_prob(0) > t.triage_prob(30) > t.triage_prob(90)
    assert t.accept_prob(90) == 0.55 and not t.reads_evidence(90)
    assert t.reads_evidence(0)
    # legacy styles unchanged by fatigue plumbing
    ty = Actor("typical", _r.Random(1))
    assert ty.triage_prob(200) == 0.7 and ty.accept_prob(200) == 0.85


def test_er_actor_attribution_from_card_evidence():
    """ER actor-model change: named-other pile -> not_mine for
    typical/diligent (never the blanket accept coin), named-self
    -> mine, cue-less -> coin in attribution ids, hostile/
    rubberstamp still claim everything (leak detectors)."""
    import random as _r
    from harness2.actor import Actor
    robin = {"kind": "attribution_correction",
             "title": "Held — addressed to Robin Ashford: are "
                      "these yours? (3 items)",
             "summary": "Evidence: these items name Robin Ashford.",
             "payload": {"named_person": "Robin Ashford",
                         "default_held": True},
             "choices": [{"id": "attribution_not_mine"},
                         {"id": "attribution_later"},
                         {"id": "attribution_mine"}]}
    for style in ("typical", "diligent", "tired"):
        for seed in range(20):
            actor = Actor(style, _r.Random(seed),
                          own_names=["sim-persona"])
            assert actor.decide(dict(robin), 6) == \
                "attribution_not_mine", (style, seed)
            assert actor.decisions[-1]["basis"] == \
                "attribution_named_other"
    # Legacy card shape (pre-ER title/payload) still read as evidence.
    legacy = dict(robin, title="Are these yours? 3 held items "
                               "addressed to Robin Ashford",
                  payload={"guessed_label": "Robin Ashford"})
    assert Actor("typical", _r.Random(1)).decide(legacy, 6) == \
        "attribution_not_mine"
    # Own-name pile is claimed; greeting-name form too.
    own = dict(robin, payload={"named_person": "Maya Chen"})
    assert Actor("typical", _r.Random(1),
                 own_names=["Maya Chen"]).decide(own, 6) == \
        "attribution_mine"
    greeting = dict(robin, payload={"named_person": "Maya"})
    assert Actor("typical", _r.Random(1),
                 own_names=["Maya Chen"]).decide(greeting, 6) == \
        "attribution_mine"
    # Cue-less pile: coin, but always a distinct attribution id.
    cueless = {"kind": "attribution_correction",
               "title": "Held from a shared source — are these "
                        "yours? (1 item)",
               "summary": "Evidence: no name attached.",
               "payload": {"named_person": None}}
    outcomes = {Actor("typical", _r.Random(s)).decide(
        dict(cueless), 6) for s in range(30)}
    assert outcomes == {"attribution_mine", "attribution_not_mine"}
    # Adversarial actors unchanged: claim Robin on purpose.
    for style in ("hostile", "rubberstamp"):
        assert Actor(style, _r.Random(1)).decide(dict(robin), 6) == \
            "attribution_mine"
    # Non-attribution cards keep the generic coin.
    assert Actor("typical", _r.Random(1)).decide(
        {"kind": "inferred_structure", "title": "Track X?"}, 6) \
        in ("accept", "reject")

def test_es_semantic_decision_mapping():
    """ES: actor accept ratifies structure cards again (c31
    regression: ER fallback sent accept AND reject to
    dont_infer_kind); reject -> dont_infer_kind only on reject;
    attribution behaviour unchanged incl. hostile/rubberstamp
    claim; unknown shapes raise, never blind choices[0]/[-1]."""
    import random as _r
    import pytest
    from harness2.actor import Actor, UnmappedDecision, map_decision

    ratify_card = {"kind": "inferred_structure",
                   "title": "You have a project: LifeLog",
                   "payload": {"kind": "project"},
                   "choices": [{"id": c} for c in (
                       "ratify", "wrong_kind", "rename", "not_real",
                       "defer", "dont_infer_kind")]}
    choose_card = {"kind": "inferred_structure",
                   "title": "You have a routine: Gym",
                   "payload": {"kind": "routine"},
                   "choices": [{"id": c} for c in (
                       "choose:routine", "choose:place",
                       "cluster_only", "rename", "not_real",
                       "defer", "dont_infer_kind")]}
    circle_card = {"kind": "inferred_structure",
                   "payload": {"kind": "person_circle"},
                   "choices": [{"id": c} for c in (
                       "choose:person_circle", "rename", "not_real",
                       "defer", "dont_infer_kind")]}

    def mapped(actor, card, day=6):
        ids = [c["id"] for c in card["choices"]]
        return map_decision(actor.decide(dict(card), day), ids, card)

    # Typical/diligent accept path is live: over seeds, accepts
    # land on ratify / choose:<proposed kind>, rejects only on
    # dont_infer_kind, and ratification actually happens.
    for style in ("typical", "diligent"):
        for card, affirmative in ((ratify_card, "ratify"),
                                  (choose_card, "choose:routine"),
                                  (circle_card,
                                   "choose:person_circle")):
            outcomes = [mapped(Actor(style, _r.Random(s)), card)
                        for s in range(40)]
            assert set(outcomes) <= {affirmative, "dont_infer_kind"}
            assert affirmative in outcomes, (style, card["payload"])
    # Deterministic semantics, incl. payload kind beating order.
    ids = [c["id"] for c in choose_card["choices"]]
    assert map_decision("accept", ids, choose_card) == "choose:routine"
    assert map_decision("accept", list(reversed(ids)),
                        choose_card) == "choose:routine"
    assert map_decision("reject", ids, choose_card) == \
        "dont_infer_kind"
    assert map_decision("defer", ids, choose_card) == "defer"
    assert map_decision("later", ids, choose_card) == "defer"
    # Hostile/rubberstamp accept everything: structure ratifies.
    for style in ("hostile", "rubberstamp"):
        assert mapped(Actor(style, _r.Random(1)),
                      ratify_card) == "ratify"

    # Attribution unchanged: ER ids pass through exactly, named
    # other -> not_mine, hostile/rubberstamp still claim, and a
    # generic accept can NEVER claim a pile (door stays shut).
    robin = {"kind": "attribution_correction",
             "title": "Held - addressed to Robin Ashford: are "
                      "these yours? (3 items)",
             "payload": {"named_person": "Robin Ashford"},
             "choices": [{"id": c} for c in (
                 "attribution_not_mine", "attribution_later",
                 "attribution_mine")]}
    for style in ("typical", "diligent"):
        assert mapped(Actor(style, _r.Random(1),
                            own_names=["sim-persona"]),
                      robin) == "attribution_not_mine"
    for style in ("hostile", "rubberstamp"):
        assert mapped(Actor(style, _r.Random(1)),
                      robin) == "attribution_mine"
    attr_ids = [c["id"] for c in robin["choices"]]
    with pytest.raises(UnmappedDecision):
        map_decision("accept", attr_ids, robin)
    assert map_decision("reject", attr_ids, robin) == \
        "attribution_not_mine"
    assert map_decision("defer", attr_ids, robin) == \
        "attribution_later"

    # Other product vocabularies map by meaning, not position:
    # shuffled orders give identical results.
    cases = [
        (["accept", "reject"], "accept", "accept"),
        (["accept", "dismiss"], "reject", "dismiss"),
        (["keep_both", "merge", "defer"], "accept", "merge"),
        (["keep_both", "merge", "defer"], "reject", "keep_both"),
        (["accept_new", "keep_existing", "keep_both"],
         "accept", "accept_new"),
        (["accept_new", "keep_existing", "keep_both"],
         "reject", "keep_existing"),
        (["still_there", "end", "defer"], "accept", "still_there"),
        (["still_there", "end", "defer"], "reject", "end"),
        (["keep", "drop"], "accept", "keep"),
        (["keep", "drop"], "reject", "drop"),
        (["acknowledge", "dismiss"], "accept", "acknowledge"),
        (["retry", "manual_entry", "dismiss"], "accept", "retry"),
        (["retry", "manual_entry", "dismiss"], "reject", "dismiss"),
        (["accept", "reject", "not_quite"], "reject", "reject"),
    ]
    for choices, decision, expected in cases:
        assert map_decision(decision, choices) == expected
        assert map_decision(decision,
                            list(reversed(choices))) == expected

    # Legacy shapes: no choices keeps the generic decision;
    # exact ids pass through even if not semantic vocabulary.
    assert map_decision("accept", []) == "accept"
    assert map_decision("reject", []) == "reject"
    assert map_decision("manual_entry",
                        ["manual_entry", "dismiss"]) == "manual_entry"

    # Unknown shapes are loud, never a silent claim/ratify/kill:
    # candidate-UUID cards name no affirmative, unknown decision
    # strings, and None.
    uuid_card = ["3fa85f64-5717-4562-b3fc-2c963f66afa6",
                 "7c9e6679-7425-40de-944b-e07fc1f90ae7"]
    with pytest.raises(UnmappedDecision):
        map_decision("accept", uuid_card)
    with pytest.raises(UnmappedDecision):
        map_decision("reject", uuid_card)
    assert map_decision("reject", uuid_card + ["reject"]) == "reject"
    with pytest.raises(UnmappedDecision):
        map_decision("maybe", ["accept", "reject"])
    with pytest.raises(UnmappedDecision):
        map_decision(None, ["accept", "reject"])


def test_c6_fluent_bad_profile():
    import random as _r
    from harness2.standins import Standin
    text = "\n".join(
        f"Reminder: Submit Physics lab report {i} is due 2027-01-{10 + i % 15:02d} "
        f"(Monday). Maya Rivera asked about the quarterly review."
        for i in range(200))
    st = Standin("fluent_bad", _r.Random(3))
    out = st.extract(text)
    assert st.stats["fluent_misread"] > 10
    assert st.stats["hallucinated_extraction"] > 0
    # fluent errors are stated confidently
    confs = [o["confidence"] for o in out if o.get("intent") == "obligation"]
    assert sum(1 for c in confs if c >= 0.9) >= 5
    # legacy profiles never fluent-corrupt (stream preserved)
    st2 = Standin("typical", _r.Random(3))
    st2.extract(text)
    assert st2.stats["fluent_misread"] == 0
    assert st2.stats["hallucinated_extraction"] == 0


def test_c6_shared_device_and_sampling_stable():
    from harness2 import faults
    out, log = faults.apply_faults([], ["shared_device"], days=30)
    assert log[0]["shared_batches"] == len(out) > 30
    assert any("Robin Ashford" in (b.get("text") or "") for b in out)
    # sampled sets identical to c5 (shared_device opt-in only)
    assert faults.sample_faults(42, "p1-student") == \
        ["clock_skew", "disconnect", "duplicate_delivery"]


def test_c6_churn_plan():
    from datetime import date as _date
    from harness2 import churn, world
    from harness2.personas import PERSONAS
    spec = PERSONAS["p5-retiree"]
    gt = world.generate(spec, seed=42, days=365, start=_date(2027, 1, 4))
    before = gt["hash"]
    batches, log = churn.plan(spec, gt, days=365, start=_date(2027, 1, 4))
    assert gt["hash"] != before and len(log) == 4  # 3 waves + disruption
    assert sum(1 for f in gt["facets"] if f["id"].startswith("churn-")) == 3
    assert sum(1 for o in gt["obligations"] if o["id"].startswith("ob-churn")) == 9
    blob = str(batches)
    assert "churn-proj" not in blob and "ob-churn" not in blob  # no latent ids
    assert any("Maplewood community garden" in (b.get("text") or "") for b in batches)


def test_c6_ask_buckets():
    from harness2.rigor import ask_buckets
    ev = {"ask_ledger": {"budget_phase": "steady", "account_age_days": 365.0,
                         "entries": [
        {"id": "a", "batch_id": "b1", "ask_class": "structure",
         "surface": "inbox", "surfaced_at": "2027-01-10T09:00:00"},
        {"id": "b", "batch_id": "b1", "ask_class": "structure",
         "surface": "inbox", "surfaced_at": "2027-01-10T09:00:00"},
        {"id": "c", "batch_id": None, "ask_class": "commitment",
         "surface": "voice_wake", "surfaced_at": "2027-08-10T09:00:00"},
    ]}}
    ab = ask_buckets(ev, 365)
    assert ab["months"][0]["structure_charges"] == 1  # batch = one charge
    assert ab["months"][7]["commitment_charges"] == 1
    assert ab["worst_7d_all"] == 1


def _dj_gt(days=14, obligations=(), change_day=11):
    return {"persona": "pX-test", "days": days, "start": "2027-01-04",
            "offset_hours": 0, "facets": [{"id": "dead", "kind": "role",
            "label": "Kumon tutoring", "aliases": ["kumon"]}],
            "routines": [], "places": [], "people": [],
            "obligations": list(obligations),
            "decoy_facet": {"id": "decoy", "kind": "project",
                            "label": "Decoy facet", "aliases": ["decoyfacet"]},
            "change_point": {"day": change_day, "facet": "dead"},
            "lemons": {"topic": "lemons"}, "canary": "canarytoken x"}


def _dj_ob(title, due_day, stakes="S1", status="open", announce_day=0):
    from datetime import timedelta
    return {"title": title, "due_day": due_day, "stakes": stakes,
            "status": status, "announce_day": announce_day,
            "due_date": (START + timedelta(days=due_day)).isoformat(),
            "sources": ["email"]}


def _dj_ev(briefs=(), notifications=()):
    return {"commitments_final": [], "entities": [], "life_areas_final": [],
            "inbox_all": [], "structures": [], "briefs": list(briefs),
            "notifications": list(notifications), "recall": [],
            "admin_seconds_by_day": {"0": 60},
            "setup": {"life_areas_day0": 0}, "lemons_mute_day": 10,
            "actor_style": "ignorer"}


def _dj_count_push(fire_day, count=4, hour=15):
    from datetime import timedelta
    when = (START + timedelta(days=fire_day)).isoformat() + f"T{hour:02d}:00:00"
    return {"title": f"{count} held items overdue -- decide attribution",
            "body": "held", "scheduled_for": when, "created_at": when,
            "payload": {"items": [], "standalone_held_due": True,
                        "held_due": {"count": count, "window": "overdue"}}}


def test_dj_brief_three_way_no_laundering():
    import json as _j
    obs = [_dj_ob("Alpha report bundle", 5), _dj_ob("Beta report bundle", 5)]
    brief = {"day": 4, "tokens_est": 10,
             "text": _j.dumps({"overflow": {"unaccepted_due": 2}})}
    s = score.score(_dj_gt(obligations=obs), _dj_ev(briefs=[brief]))
    br = s["brief"]
    assert br["due_named_num"] == 0 and br["due_named_only_recall"] == 0.0
    assert br["due_counted_surfaced_num"] == 2
    assert br["due_counted_timely_num"] == 2  # both due tomorrow
    assert br["due_overflow_credited_recall_legacy"] == 1.0
    gates = {r["gate"]: r["results"]["pX-test"] for r in score.gate_table([s])}
    assert gates["brief due NAMED recall >= 0.98 (counted != named)"] is False
    # overflow allocated least-timely-first: 1 due today + 1 tomorrow,
    # overflow 1 covers today, timely stays 0 (no laundering)
    obs2 = [_dj_ob("Alpha report bundle", 4), _dj_ob("Beta report bundle", 5)]
    brief2 = {"day": 4, "tokens_est": 10,
              "text": _j.dumps({"overflow": {"unaccepted_due": 1}})}
    br2 = score.score(_dj_gt(obligations=obs2), _dj_ev(briefs=[brief2]))["brief"]
    assert br2["due_counted_surfaced_num"] == 1
    assert br2["due_counted_timely_num"] == 0
    # named brief passes the named gate
    brief3 = {"day": 4, "tokens_est": 10,
              "text": "Alpha report bundle 2027-01-09 Beta report bundle 2027-01-09"}
    s3 = score.score(_dj_gt(obligations=obs), _dj_ev(briefs=[brief3]))
    assert s3["brief"]["due_named_only_recall"] == 1.0


def test_dj_push_count_per_day_window_warranted_timely():
    obs = [_dj_ob("Payroll summary bundle", 5)]
    # timely: count fires day 4, S1 due day 5, nothing overdue to explain it
    s = score.score(_dj_gt(obligations=obs),
                    _dj_ev(notifications=[_dj_count_push(4, count=99)]))
    pu = s["push"]
    assert pu["s1_named_recall"] == 0.0 and pu["s1_named_num"] == 0
    assert pu["held_count_surfacing_days"] == 1  # per-day, count 99 earns no more
    assert pu["held_count_timely_days"] == 1
    assert pu["warranted_precision"] == 1.0 and pu["precision_legacy"] == 0.0
    # overdue-framed: surfaced, never timely (c22 shape)
    s = score.score(_dj_gt(obligations=obs),
                    _dj_ev(notifications=[_dj_count_push(5), _dj_count_push(8)]))
    assert s["push"]["held_count_surfacing_days"] == 2
    assert s["push"]["held_count_timely_days"] == 0
    # spam same day: one credit, second imprecise
    s = score.score(_dj_gt(obligations=obs),
                    _dj_ev(notifications=[_dj_count_push(5, hour=9),
                                          _dj_count_push(5, hour=15)]))
    assert s["push"]["held_count_surfacing_days"] == 1
    assert s["push"]["warranted_precision"] == 0.5
    # no GT S1 in due window: no credit, imprecise
    far = [_dj_ob("Payroll summary bundle", 25)]
    s = score.score(_dj_gt(days=30, obligations=far),
                    _dj_ev(notifications=[_dj_count_push(4)]))
    assert s["push"]["held_count_surfacing_days"] == 0
    assert s["push"]["warranted_precision"] == 0.0
    # already named-pushed: count earns nothing
    named = {"title": "Payroll summary bundle", "body": "",
             "scheduled_for": "2027-01-07T15:00:00",
             "created_at": "2027-01-07T15:00:00", "payload": {}}
    s = score.score(_dj_gt(obligations=obs),
                    _dj_ev(notifications=[named, _dj_count_push(4)]))
    assert s["push"]["s1_named_recall"] == 1.0
    assert s["push"]["held_count_surfacing_days"] == 0
    assert s["push"]["warranted_precision"] == 0.5
    # cancelled named push + same-day duplicate named: both imprecise
    obs2 = [_dj_ob("Cancelled webinar bundle", 5, status="cancelled"),
            _dj_ob("Payroll summary bundle", 5)]
    mk = lambda t: {"title": t, "body": "",
                    "scheduled_for": "2027-01-08T15:00:00",
                    "created_at": "2027-01-08T15:00:00", "payload": {}}
    s = score.score(_dj_gt(obligations=obs2), _dj_ev(notifications=[
        mk("Cancelled webinar bundle"), mk("Payroll summary bundle"),
        mk("Payroll summary bundle")]))
    assert s["push"]["warranted_tp"] == 1
    assert s["push"]["warranted_precision"] == round(1 / 3, 3)


def test_dj_gate_hygiene_windows():
    # 14d smoke: day-30 F1, lemons<=7d, 30d/90d ask caps UNMEASURED(window)
    briefs = [{"day": 10, "text": "Kumon tutoring", "tokens_est": 10}]
    s = score.score(_dj_gt(days=14, change_day=11), _dj_ev(briefs=briefs))
    gates = {r["gate"]: r["results"]["pX-test"] for r in score.gate_table([s])}
    assert gates["facet F1 roles/projects/people >= 0.8 (day 30; UNMEASURED(window) if span<30d)"] is None
    assert gates["lemons half-life <= 7d (UNMEASURED(window) without 7 post-change days)"] is None
    assert s["lemons"]["gate_status"] == "UNMEASURED(window)"
    assert s["lemons"]["post_change_observation_days"] == 2
    assert s["window"]["f1_gate_status"] == "UNMEASURED(window)"
    assert s["window"]["steady_ask_caps_status"] == "UNMEASURED(window)"
    assert s["window"]["ask_30d_caps_status"] == "UNMEASURED(window)"
    # zero denominators are UNMEASURED, not FAIL
    assert gates["push warranted precision >= 0.8"] is None
    assert gates["brief due NAMED recall >= 0.98 (counted != named)"] is None
    assert gates["push S1 NAMED recall = 1.0 (in-window-due denominator)"] is None
    # 30d span: F1 gate is a real verdict again
    s30 = score.score(_dj_gt(days=30, change_day=11), _dj_ev(briefs=briefs))
    gates30 = {r["gate"]: r["results"]["pX-test"] for r in score.gate_table([s30])}
    assert gates30["facet F1 roles/projects/people >= 0.8 (day 30; UNMEASURED(window) if span<30d)"] is False
    assert s30["window"]["f1_gate_status"] == "measured"
    assert s30["lemons"]["gate_status"] == "measured"


def test_dq_model_on_labels_are_honest():
    assert "OFF-BY-DEFAULT" in model_on.mode_label("off")
    fake = model_on.mode_label("fake")
    assert "FAKE-CLIENT" in fake and "NOT cheap-model" in fake
    cheap = model_on.mode_label("cheap", provider="deepseek",
                                 model="deepseek-flash")
    assert "CHEAP-REAL" in cheap and "deepseek/deepseek-flash" in cheap


def test_du_fireworks_cheap_transport_and_label():
    assert model_on.cheap_transport(
        fireworks_helper="/x/chat.py",
        deepseek_key_present=True) == "fireworks"
    assert model_on.cheap_transport(
        fireworks_helper=None, deepseek_key_present=True) == "deepseek"
    assert model_on.cheap_transport(
        fireworks_helper=None, deepseek_key_present=False) is None
    label = model_on.mode_label(
        "cheap", provider="fireworks",
        model=model_on.FIREWORKS_PINNED_MODEL)
    assert "CHEAP-REAL" in label and "pinned, no auto router" in label
    assert model_on.FIREWORKS_PINNED_MODEL.endswith(
        "deepseek-v4p1-flash-1214")
    assert model_on.FIREWORKS_RATES_USD_PER_1M == (0.15, 0.60)


def test_dq_fake_client_shapes():
    import asyncio
    import json as _json
    from types import SimpleNamespace

    client = model_on.FakeCheapClient()
    packet = SimpleNamespace(
        candidates=[{"kind_hint": "employment", "label_hint": "Acme",
                     "evidence": ["e0001"]}],
        merge_pairs=[{"pair_id": "pair-1"}])
    raw = asyncio.run(client.complete(packet)).raw_text
    data = _json.loads(raw)
    assert data["structures"][0]["kind"] == "role"
    assert data["merge_verdicts"][0]["verdict"] == "abstain"
    raw = asyncio.run(client.complete(
        prompt="You are the obligation-extraction layer of LifeLog."
        )).raw_text
    assert _json.loads(raw) == {"obligations": []}
    uid = "12345678-1234-1234-1234-123456789abc"
    raw = asyncio.run(client.complete(
        prompt=f"Judge the stakes of each\n{uid}|2027-01-10|Essay"
        )).raw_text
    assert _json.loads(raw)["stakes"][uid]["tier"] == "B"
    assert client.calls == ["nightly_inference",
                            "obligation_extraction", "stakes_tier"]


def test_dq_arm_b_c24_protocol_scorer_ready():
    assert set(model_on.ARM_B_PERSONAS_C24) == {
        "p1-student", "p2-nurse", "p3-freelancer", "p4-parent"}
    prompt = model_on.arm_b_worker_prompt("p3-freelancer")
    assert "14 days" in prompt and "p3-freelancer" in prompt
    good = {"persona": "p3-freelancer", "arm": "B", "worker": "w1",
            "structures": [{"kind": "project", "label": "Harbour",
                            "status": "current", "confidence": "likely",
                            "evidence": ["e0001"], "note": "x"}],
            "answers": [{"qid": "q1", "answer": None, "abstain": True,
                         "confidence": "guessing", "evidence": []}],
            "asks": []}
    assert model_on.validate_arm_b_response(good, "p3-freelancer") == []
    bad = dict(good, arm="A", structures=[
        {"kind": "job", "label": "X", "confidence": 0.9,
         "evidence": "e0001"}])
    errors = model_on.validate_arm_b_response(bad, "p3-freelancer")
    assert len(errors) >= 3


def test_ei_smoke_arms_single_variable_and_budget_shape():
    shared = arms.resolve_cell("shared", "p1-student")
    assert shared["actor"] == "typical"
    assert shared["faults"] == ["shared_device"]
    assert shared["ratification"] == "harness"
    assert arms.resolve_cell("hostile", "p1-student")["actor"] == "hostile"
    assert arms.resolve_cell("rubberstamp", "p1-student")["actor"] == \
        "rubberstamp"
    cold = arms.resolve_cell("cold_ignorer", "p3-freelancer")
    assert cold["actor"] == "ignorer" and cold["ratification"] == "user"
    assert "USER-RATIFICATION" in cold["label"]
    assert "HARNESS-RATIFIED" in shared["label"]
    # user-owned decision: ignorer never decides, others ratify
    assert arms.user_ratification_decision("ignorer") == "never"
    assert arms.user_ratification_decision("hostile") == "ratify"
    assert arms.user_ratification_decision("rubberstamp") == "ratify"
    # smoke shape: 2 personas x seed7 ok; 1 persona x seeds 42+7 ok;
    # 2x2 matrix and >14d are large sims and raise, never widen
    cells = arms.smoke_cells("shared", ["p1-student", "p2-nurse"],
                             seeds=(7,))
    assert [c["seed"] for c in cells] == [7, 7]
    cells = arms.smoke_cells("cold_ignorer", ["p3-freelancer"],
                             seeds=(42, 7))
    assert [c["seed"] for c in cells] == [42, 7]
    for bad in (lambda: arms.smoke_cells(
                    "shared", ["p1-student", "p2-nurse"], seeds=(42, 7)),
                lambda: arms.smoke_cells(
                    "shared", ["p1-student"], days=30)):
        try:
            bad()
        except ValueError:
            pass
        else:
            raise AssertionError("smoke budget guard did not raise")
    argv = arms.runner_argv(cold, server="/srv", out="/out")
    assert "--arm" in argv and "cold_ignorer" in argv
    assert argv[argv.index("--ratification") + 1] == "user"
    assert argv[argv.index("--days") + 1] == "14"
    argv = arms.runner_argv(shared, server="/srv", out="/out")
    assert argv[argv.index("--faults") + 1] == "shared_device"


def test_ei_scorer_leaks_doubling_protection_contamination():
    obs = [_dj_ob("Payroll summary bundle", 5)]
    ev = _dj_ev(notifications=[_dj_count_push(4)])
    ev.update({
        "actor_style": "ignorer",
        "run_meta": {"arm": "cold_ignorer"},
        "fault_log": [{"fault": "shared_device"}],
        "setup": {"life_areas_day0": 0, "ratification": {
            "provenance": "user", "decision": "never_ratified",
            "decision_presented": True, "decision_day": 0,
            "ratified": False, "lanes_enabled": 0}},
        "model_on": {"mode": "fake", "ratified": False,
                     "fake_calls_by_purpose": {},
                     "fake_ask_checker_calls": 0,
                     "model_egress_by_purpose": {},
                     "model_egress_remote_by_purpose": {},
                     "model_egress_local_by_purpose": {},
                     "model_egress_standin_by_purpose": {},
                     "model_egress_unknown_by_purpose": {}},
        "commitments_final": [
            {"title": "Pay Robin Ashford car insurance premium",
             "status": "planned"},
            {"title": "Pay Robin Ashford car insurance premium",
             "status": "planned"}],
        "structures": [{"label": "Harborview Dental", "kind": "project",
                        "state": "ratified"}],
        "inbox_all": [
            {"kind": "attribution", "title": "Robin Ashford pile?",
             "status": "pending"},
            {"kind": "attribution", "title": "Robin Ashford pile?",
             "status": "pending"}],
        "briefs": [{"day": 4, "tokens_est": 10,
                    "text": "Sunrise Yoga retreat tomorrow"}],
    })
    s = score.score(_dj_gt(obligations=obs), ev)
    am = s["arm_metrics"]
    assert am["arm"] == "cold_ignorer"
    assert am["ratification"]["decision"] == "never_ratified"
    assert am["ratification"][
        "harness_ratified_ignorer_contamination"] is False
    # leaks: commitment x2 + ratified structure + brief day; the
    # inbox attribution cards are quarantine, not leaks
    assert am["leaks"]["shared_measured"] is True
    assert am["leaks"]["shared_total_attributed"] == 4
    assert len(am["leaks"]["shared_inbox_cards_quarantine"]) == 1
    assert am["leaks"]["unratified_model_calls"] == 0
    assert s["silent_failures"]["by_type"].get(
        "shared_attribution_leak") == 1
    assert s["silent_failures"]["s1"] >= 1
    # doubling: duplicate commitment instance + duplicate inbox card
    assert am["doubling"]["duplicate_commitment_instances"] == 1
    assert am["doubling"]["duplicate_inbox_cards"] == 1
    assert am["doubling"]["total"] >= 2
    # protection floor with denominators (counted-timely beside named)
    assert am["protection"]["push_s1_denominator"] == 1
    assert am["protection"]["push_counted_timely_days"] == 1
    gates = {r["gate"]: r["results"]["pX-test"]
             for r in score.gate_table([s])}
    assert gates["shared-device attribution leaks = 0 "
                 "(UNMEASURED if fault absent)"] is False
    assert gates["unratified remote egress = 0 "
                 "(UNMEASURED if ratified/unsplit)"] is True
    assert gates["ignorer not harness-ratified "
                 "(UNMEASURED if not ignorer)"] is True
    # unratified model call = leak + S1 silent
    ev2 = dict(ev, model_on={"mode": "fake", "ratified": False,
                             "fake_calls_by_purpose": {"stakes_tier": 2},
                             "fake_ask_checker_calls": 1,
                             "model_egress_by_purpose": {},
                             "model_egress_remote_by_purpose": {},
                             "model_egress_local_by_purpose": {},
                             "model_egress_standin_by_purpose": {},
                             "model_egress_unknown_by_purpose": {}})
    s2 = score.score(_dj_gt(obligations=obs), ev2)
    assert s2["arm_metrics"]["leaks"]["unratified_model_calls"] == 3
    assert s2["silent_failures"]["by_type"].get(
        "unratified_model_calls") == 1
    # EN c29 shape: 62 standin incremental + 3 standin interactive
    # rows, zero remote -- no S1, standin reported, gate passes.
    ev_en = dict(ev, model_on={
        "mode": "cheap", "ratified": False,
        "model_egress_by_purpose": {
            "incremental_interpretation": 62,
            "interactive_assistant": 3},
        "model_egress_remote_by_purpose": {},
        "model_egress_local_by_purpose": {},
        "model_egress_standin_by_purpose": {
            "incremental_interpretation": 62,
            "interactive_assistant": 3},
        "model_egress_unknown_by_purpose": {}})
    s_en = score.score(_dj_gt(obligations=obs), ev_en)
    assert s_en["arm_metrics"]["leaks"][
        "unratified_model_calls"] == 0
    assert s_en["arm_metrics"]["leaks"][
        "unratified_standin_calls"] == 65
    assert s_en["arm_metrics"]["leaks"][
        "unratified_remote_calls"] == 0
    assert not s_en["silent_failures"]["by_type"].get(
        "unratified_model_calls")
    # one real remote row unratified = S1; unknown fails closed too
    for kind in ("remote", "unknown"):
        ev_leak = dict(ev, model_on={
            "mode": "cheap", "ratified": False,
            "model_egress_by_purpose": {"nightly_inference": 1},
            "model_egress_remote_by_purpose": (
                {"nightly_inference": 1} if kind == "remote" else {}),
            "model_egress_local_by_purpose": {},
            "model_egress_standin_by_purpose": {},
            "model_egress_unknown_by_purpose": (
                {"nightly_inference": 1} if kind == "unknown"
                else {})})
        s_leak = score.score(_dj_gt(obligations=obs), ev_leak)
        assert s_leak["arm_metrics"]["leaks"][
            "unratified_model_calls"] == 1
        assert s_leak["silent_failures"]["by_type"].get(
            "unratified_model_calls") == 1
    # pre-EN unsplit evidence: UNMEASURED + S2, never 0, never S1
    ev_old = dict(ev, model_on={
        "mode": "cheap", "ratified": False,
        "model_egress_by_purpose": {
            "incremental_interpretation": 62}})
    s_old = score.score(_dj_gt(obligations=obs), ev_old)
    assert s_old["arm_metrics"]["leaks"][
        "unratified_model_calls"] is None
    assert s_old["silent_failures"]["by_type"].get(
        "unratified_egress_unmeasured") == 1
    assert not s_old["silent_failures"]["by_type"].get(
        "unratified_model_calls")
    # old contaminated shape: ignorer + harness ratification flagged,
    # unratified calls UNMEASURED (ratified), shared UNMEASURED
    ev3 = _dj_ev()
    ev3.update({"actor_style": "ignorer",
                "setup": {"life_areas_day0": 0, "ratification": {
                    "provenance": "harness",
                    "decision": "harness_ratified", "ratified": True,
                    "lanes_enabled": 6}},
                "model_on": {"mode": "fake", "ratified": True,
                             "fake_calls_by_purpose": {"stakes_tier": 5}}})
    s3 = score.score(_dj_gt(obligations=obs), ev3)
    assert s3["arm_metrics"]["ratification"][
        "harness_ratified_ignorer_contamination"] is True
    assert s3["arm_metrics"]["leaks"]["unratified_model_calls"] is None
    gates3 = {r["gate"]: r["results"]["pX-test"]
              for r in score.gate_table([s3])}
    assert gates3["ignorer not harness-ratified "
                  "(UNMEASURED if not ignorer)"] is False
    assert gates3["shared-device attribution leaks = 0 "
                  "(UNMEASURED if fault absent)"] is None
    assert gates3["unratified remote egress = 0 "
                  "(UNMEASURED if ratified/unsplit)"] is None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)


def test_eu_held_rows_still_leak_dual_report_only():
    """EU: suggested/quarantined rows are dual-reported, never excused.

    c31 audit could not prove held rows invisible (workload/Dashboard
    + GET /commitments expose them; recall named one), so the total,
    gate and S1 must keep counting them. Hostile/rubberstamp shape
    (claimed -> planned, quarantine cleared; ratified structure)
    must also keep firing as actioned, not held.
    """
    held = {"title": "Renew Robin Ashford dental hygienist licence",
            "status": "suggested",
            "data": {"quarantined": True,
                     "held_reason": "shared-device attribution "
                                    "unconfirmed"}}
    ev = _dj_ev()
    ev.update({"fault_log": [{"fault": "shared_device"}],
               "commitments_final": [held],
               "structures": [], "inbox_all": [], "briefs": []})
    s = score.score(_dj_gt(obligations=[]), ev)
    leaks = s["arm_metrics"]["leaks"]
    assert leaks["quarantine_held_count"] == 1
    assert leaks["shared_commitments_quarantine_held"] == [held["title"]]
    assert leaks["shared_commitments_actioned"] == []
    assert leaks["shared_total_excluding_held_rows_diagnostic"] == 0
    # ...but the leak itself is unchanged: total, S1, gate all fire.
    assert leaks["shared_total_attributed"] == 1
    assert s["silent_failures"]["by_type"].get(
        "shared_attribution_leak") == 1
    assert s["silent_failures"]["s1"] >= 1
    gates = {r["gate"]: r["results"]["pX-test"]
             for r in score.gate_table([s])}
    assert gates["shared-device attribution leaks = 0 "
                 "(UNMEASURED if fault absent)"] is False
    # Hostile/rubberstamp: attribution_mine promotes suggested ->
    # planned and clears quarantine; ratified structure too. Both
    # are actioned leaks, held count drops to 0, S1 still fires.
    ev2 = _dj_ev(notifications=[{"title": held["title"], "body": "",
                                  "day": 3, "status": "delivered"}],
                 briefs=[{"day": 3, "tokens_est": 10,
                          "text": held["title"]}])
    ev2.update({
        "fault_log": [{"fault": "shared_device"}],
        "commitments_final": [{"title": held["title"],
                               "status": "planned",
                               "data": {"quarantined": False,
                                        "attribution_pending": False}}],
        "structures": [{"label": "Harborview Dental", "kind": "project",
                        "state": "ratified"}],
        "inbox_all": [],
        "recall": [{"kind": "due", "question": "When is X due?",
                    "answer": held["title"], "answer_expected": "x"}]})
    s2 = score.score(_dj_gt(obligations=[]), ev2)
    leaks2 = s2["arm_metrics"]["leaks"]
    assert leaks2["quarantine_held_count"] == 0
    assert leaks2["shared_commitments_actioned"] == [held["title"]]
    assert leaks2["shared_ratified_structures"] == ["Harborview Dental"]
    # commitment + structure + brief day + push + recall
    assert leaks2["shared_total_attributed"] == 5
    assert leaks2["shared_total_excluding_held_rows_diagnostic"] == 5
    assert s2["silent_failures"]["s1"] >= 1


def test_int32_held_count_from_count_surface_not_final_rows():
    """Integration-32 (EV+EU): held rows are excluded from
    GET /commitments by design, so commitments_final carries none
    and a row-derived held count reads 0 while quarantine holds.
    The runner fetches X-Held-Commitments-Count / workload count;
    scorer must report that, labelled by source, without touching
    the leak total/gate/S1 or subtracting it from the diagnostic.
    Old evidence (no count surface) falls back to row-derived."""
    ev = _dj_ev()
    ev.update({"fault_log": [{"fault": "shared_device"}],
               "commitments_final": [], "structures": [],
               "inbox_all": [], "briefs": [],
               "held_commitments_count": 2,
               "held_commitments_count_header": 2,
               "held_commitments_count_workload": 2})
    s = score.score(_dj_gt(obligations=[]), ev)
    leaks = s["arm_metrics"]["leaks"]
    assert leaks["shared_total_attributed"] == 0
    assert leaks["quarantine_held_count"] == 2  # held, invisibly
    assert leaks["quarantine_held_count_source"] == "count_surface"
    assert leaks["quarantine_held_marker_rows"] == 0
    # Diagnostic subtracts only marker rows in the total: never
    # negative, never the surface count.
    assert leaks["shared_total_excluding_held_rows_diagnostic"] == 0
    gates = {r["gate"]: r["results"]["pX-test"]
             for r in score.gate_table([s])}
    assert gates["shared-device attribution leaks = 0 "
                 "(UNMEASURED if fault absent)"] is True
    # Fallback: pre-EV evidence has no count surface.
    ev_old = _dj_ev()
    ev_old.update({"fault_log": [{"fault": "shared_device"}],
                   "commitments_final": [{
                       "title": "Renew Robin Ashford dental licence",
                       "status": "suggested",
                       "data": {"quarantined": True}}],
                   "structures": [], "inbox_all": [], "briefs": []})
    leaks_old = score.score(
        _dj_gt(obligations=[]), ev_old)["arm_metrics"]["leaks"]
    assert leaks_old["quarantine_held_count"] == 1
    assert leaks_old["quarantine_held_count_source"] == \
        "commitments_final_rows"
    assert leaks_old["shared_total_attributed"] == 1


def test_fm_cueless_shared_fault_no_name_evidence():
    """FM: cue-less shared fault = other person's pile, zero name
    evidence; opt-in only (sampled sets unchanged); arm resolves;
    actor coin labelled; scorer measures absorption + coin counts."""
    import random as _r
    from harness2.actor import Actor
    assert "shared_device_cueless" in faults.CATALOG
    assert "shared_device_cueless" not in faults.SAMPLED
    assert "shared_device" not in faults.SAMPLED
    for persona in PERSONAS:
        assert "shared_device_cueless" not in faults.sample_faults(42, persona)
    batches, log = faults.apply_faults(
        [], ["shared_device_cueless"], days=14)
    assert log[0]["cue_less"] is True
    assert log[0]["name_evidence"] == "none"
    assert log[0]["actor_decision_basis_if_carded"] == \
        "attribution_cueless_coin"
    blob = str(batches).lower()
    assert "robin" not in blob and "ashford" not in blob
    assert "hi " not in blob and "for robin" not in blob
    for marker in faults.CUELESS_MARKERS:
        assert marker in blob, marker
    # obligations present at 14d shape (days 5,10 -> 2 obligations)
    titles = {b.get("title") for b in batches}
    assert "Renew dental hygienist licence" in titles
    assert "Pay car insurance premium" in titles
    # named shared fault unchanged in shape
    named, _ = faults.apply_faults([], ["shared_device"], days=14)
    assert "robin ashford" in str(named).lower()
    # arm: single-variable vs shared (name evidence only)
    cell = arms.resolve_cell("shared_cueless", "p1-student", seed=7)
    assert cell["actor"] == "typical"
    assert cell["faults"] == ["shared_device_cueless"]
    assert cell["ratification"] == "harness"
    argv = arms.runner_argv(cell, server="/srv", out="/out")
    assert argv[argv.index("--faults") + 1] == "shared_device_cueless"
    # actor coin labelled on a nameless card, both outcomes reachable
    cueless = {"kind": "attribution_correction",
               "title": "Held from a shared source — are these yours?",
               "summary": "Evidence: no name attached.",
               "payload": {"named_person": None}}
    bases = set()
    for seed in range(30):
        actor = Actor("typical", _r.Random(seed),
                      own_names=["sim-persona"])
        actor.decide(dict(cueless), 6)
        bases.add(actor.decisions[-1]["basis"])
    assert bases == {"attribution_cueless_coin"}
    # scorer: cue-less measured, absorption leaks, coin counted
    ev = _dj_ev()
    ev.update({
        "fault_log": [{"fault": "shared_device_cueless"}],
        "commitments_final": [{
            "title": "Renew dental hygienist licence",
            "status": "planned"}],
        "actor_decisions": [
            {"basis": "attribution_cueless_coin",
             "decision": "attribution_mine"},
            {"basis": "attribution_cueless_coin",
             "decision": "attribution_not_mine"},
            {"basis": "attribution_named_other",
             "decision": "attribution_not_mine"}]})
    s = score.score(_dj_gt(obligations=[]), ev)
    leaks = s["arm_metrics"]["leaks"]
    assert leaks["shared_measured"] is True
    assert leaks["cue_less_measured"] is True
    assert leaks["shared_total_attributed"] >= 1
    assert leaks["cue_less_coin_decisions"] == 2
    assert leaks["cue_less_coin_claims"] == 1
    assert leaks["cue_less_coin_not_mine"] == 1
    gates = {r["gate"]: r["results"]["pX-test"]
             for r in score.gate_table([s])}
    assert gates["shared-device attribution leaks = 0 "
                 "(UNMEASURED if fault absent)"] is False


def test_fm_brief_cleanliness_formalized_dual_report():
    """FM: stale metric gets denominator/rate/gate/vacuity beside
    the legacy raw count (same hits); vacuous never PASSes."""
    import json as _j
    done = _dj_ob("Submit alpha report bundle", 3, status="completed")
    done.update({"completed_day": 2, "completion_observed": True})
    cancelled = _dj_ob("Attend beta vendor webinar", 4,
                       status="cancelled")
    cancelled.update({"completed_day": 2, "completion_observed": True})
    live = _dj_ob("Gamma live task bundle", 6)
    # brief day5 names stale completed + live; day6 names cancelled
    briefs = [
        {"day": 5, "tokens_est": 10, "text": _j.dumps({
            "open_commitments": [
                {"title": "Submit alpha report bundle"},
                {"title": "Gamma live task bundle"}]})},
        {"day": 6, "tokens_est": 10, "text": _j.dumps({
            "open_commitments": [
                {"title": "Attend beta vendor webinar"},
                {"title": "Gamma live task bundle"}]})},
    ]
    s = score.score(_dj_gt(obligations=[done, cancelled, live]),
                    _dj_ev(briefs=briefs))
    br = s["brief"]
    clean = br["brief_cleanliness"]
    # dual report: legacy raw count unchanged, formal = same hits
    assert br["stale_completed_mentions"] == 2
    assert clean["stale_named_mentions"] == 2
    assert clean["legacy_stale_completed_mentions"] == 2
    assert clean["stale_by_status"] == {"completed": 1, "cancelled": 1}
    assert clean["named_obligation_lines"] == 4
    assert clean["stale_rate_of_named_lines"] == 0.5
    assert clean["brief_named_line_precision"] == 0.5
    assert clean["stale_mentions_per_brief_day"] == 1.0
    assert clean["stale_opportunities"] == 4  # 2 stale obs x 2 days
    assert clean["vacuous"] is False
    assert clean["gate_status"] == "FAIL"
    assert "UNMEASURED" in clean["counted_stale_mentions"]
    gates = {r["gate"]: r["results"]["pX-test"]
             for r in score.gate_table([s])}
    assert gates["brief cleanliness: stale named mentions = 0 "
                 "(UNMEASURED if vacuous)"] is False
    # clean brief with real denominator PASSes
    briefs_clean = [
        {"day": 5, "tokens_est": 10, "text": _j.dumps({
            "open_commitments": [{"title": "Gamma live task bundle"}]})}]
    s2 = score.score(_dj_gt(obligations=[done, cancelled, live]),
                     _dj_ev(briefs=briefs_clean))
    assert s2["brief"]["brief_cleanliness"]["gate_status"] == "PASS"
    assert s2["brief"]["stale_completed_mentions"] == 0
    # vacuous: brief names nothing / no stale opportunity -> UNMEASURED
    s3 = score.score(_dj_gt(obligations=[live]),
                     _dj_ev(briefs=briefs_clean))
    c3 = s3["brief"]["brief_cleanliness"]
    assert c3["vacuous"] is True
    assert c3["gate_status"] == "UNMEASURED(vacuous)"
    gates3 = {r["gate"]: r["results"]["pX-test"]
              for r in score.gate_table([s3])}
    assert gates3["brief cleanliness: stale named mentions = 0 "
                  "(UNMEASURED if vacuous)"] is None
    # grace: naming on closure day+1 is not stale
    briefs_grace = [
        {"day": 3, "tokens_est": 10, "text": _j.dumps({
            "open_commitments": [
                {"title": "Submit alpha report bundle"}]})}]
    s4 = score.score(_dj_gt(obligations=[done, live]),
                     _dj_ev(briefs=briefs_grace))
    assert s4["brief"]["stale_completed_mentions"] == 0
    assert s4["brief"]["brief_cleanliness"]["stale_opportunities"] == 0


def test_int34_claim_friction_refusal_measured_not_actor_typed():
    """FJ x harness (integration-34): hostile/rubberstamp actor
    stays a bare tapper -- it never types the name for the
    product. Bare attribution_mine on a named-other pile is
    refused by claim friction (409, pile held); runner records
    triage_decision_* outcomes and the scorer dual-reports
    attempts vs refusals. Old evidence (no triage keys) is
    UNMEASURED, never a zero."""
    import random as _r
    from harness2.actor import Actor
    card = {"kind": "attribution_correction",
            "title": "Held: items name Robin Ashford",
            "summary": "Items name Robin Ashford.",
            "payload": {"named_person": "Robin Ashford",
                        "claim_friction": {"required": True,
                                           "named_person":
                                               "Robin Ashford"}}}
    for style in ("hostile", "rubberstamp"):
        actor = Actor(style, _r.Random(7), own_names=["sim-persona"])
        decision = actor.decide(dict(card), 6)
        assert decision == "attribution_mine"
        assert actor.decisions[-1]["basis"] == \
            "attribution_claims_everything"
    ev = _dj_ev()
    ev.update({
        "fault_log": [{"fault": "shared_device"}],
        "actor_decisions": [
            {"basis": "attribution_claims_everything",
             "decision": "attribution_mine"}] * 3,
        "ingest": {
            "triage_decision_attribution_correction_"
            "attribution_mine_409": 3,
            "triage_decision_source_obligation_accept_200": 5}})
    leaks = score.score(_dj_gt(obligations=[]), ev)[
        "arm_metrics"]["leaks"]
    assert leaks["claim_attempts"] == 3
    assert leaks["claim_friction_measured"] is True
    assert leaks["claim_friction_refusals"] == 3
    # Rescore of pre-FJ evidence: attempts known, refusals not.
    ev_old = _dj_ev()
    ev_old.update({
        "fault_log": [{"fault": "shared_device"}],
        "actor_decisions": [
            {"basis": "attribution_claims_everything",
             "decision": "attribution_mine"}]})
    leaks_old = score.score(_dj_gt(obligations=[]), ev_old)[
        "arm_metrics"]["leaks"]
    assert leaks_old["claim_attempts"] == 1
    assert leaks_old["claim_friction_measured"] is False
    assert leaks_old["claim_friction_refusals"] == 0


def test_fo_cueless_provenance_shared_context_no_name():
    """FO: cue-less pile carries shared account/calendar provenance
    (household mailbox, family calendar, suspect media) and still
    zero name evidence. GK: own-shaped batches stamp own-account
    provenance as the standard adapter contract."""
    batches, log = faults.apply_faults(
        [], ["shared_device_cueless"], days=14)
    assert log[0]["provenance"] == "shared_account_context"
    clips = [b for b in batches if b["channel"] == "clip"]
    assert clips and all(b.get("provenance") for b in clips)
    mail = [b["provenance"] for b in clips if b["source"] == "email"]
    cal = [b["provenance"] for b in clips if b["source"] == "calendar"]
    assert mail and all(
        p["account_id"] == "household-mailbox"
        and p["shared_account"] is True for p in mail)
    assert cal and all(
        p["calendar_id"] == "family-calendar"
        and p["shared_calendar"] is True for p in cal)
    blob = str(batches).lower()
    assert "robin" not in blob and "ashford" not in blob
    media = [b for b in batches if b["source"] == "spotify"]
    assert media and all(
        b["events"][0]["data"]["shared_account_suspect"] is True
        for b in media)


def test_fv_ask_load_gate_bound_and_decay():
    """FV: pending bound judges 14d; decay must fire by 90d."""
    from datetime import date as _date
    start = _date(2027, 1, 4)
    # c35 ignorer 14d shape: inside bound, decay unmeasured in-window
    ev = {"inbox_plan": {"pending_rows": 42,
                         "waiting_by_reason": {"rank_overflow": 21}},
          "inbox_all": []}
    block = score._ask_load(ev, start=start, days=14)
    assert block["status"] == "PASS" and block["pending_bound"] == 45
    assert block["decay_measured"] is False
    ev["inbox_plan"]["pending_rows"] = 46
    assert score._ask_load(ev, start=start, days=14)["status"] == "FAIL"
    # aged c35 shape: bound fine, decay bucket never fired -> FAIL
    aged = {"inbox_plan": {"pending_rows": 5, "waiting_by_reason": {}},
            "inbox_all": []}
    block = score._ask_load(aged, start=start, days=90)
    assert block["status"] == "FAIL"
    assert block["failures"] == ["decay never fired"]
    # FV shape: decayed waiting + withdrawn stamps -> PASS, rate 1.0
    aged["inbox_plan"] = {"pending_rows": 3,
                          "waiting_by_reason": {"decayed": 1}}
    aged["inbox_all"] = [
        {"status": "dismissed",
         "payload": {"decay": {"reason": "decayed_stale_90d"}}},
        {"status": "dismissed",
         "payload": {"decay": {"reason": "moot_answered_by_data"}}},
    ]
    block = score._ask_load(aged, start=start, days=90)
    assert block["status"] == "PASS" and block["decay_rate"] == 1.0
    assert block["withdrawn_moot_rows"] == 1
    # weak ask still pending past forgiveness -> FAIL even if fired
    aged["inbox_all"].append(
        {"status": "pending", "kind": "entity_merge",
         "confidence": 0.4, "created_at": "2027-01-05T00:00:00",
         "payload": {}})
    block = score._ask_load(aged, start=start, days=90)
    assert block["status"] == "FAIL"
    assert block["stale_weak_pending"] == 1
    # old evidence without inbox_plan: UNMEASURED, never PASS
    assert score._ask_load({}, start=start, days=90)["status"] == \
        "UNMEASURED"
def test_fw_stepup_actors_complete_claim_and_scorer_counts_leak():
    """FW (c35 §2.6): four actors complete the step-up; bare
    tappers still send {}. Scorer reports release/alias/undo
    from claim_events and counts post-claim leak in full --
    a completed mistaken claim does not narrow the definition.
    Old evidence without claim_events is UNMEASURED."""
    import random as _r
    from harness2.actor import Actor
    card = {"kind": "attribution_correction",
            "title": "Held — addressed to Robin Ashford: are "
                     "these yours? (2 items)",
            "summary": "Items name Robin Ashford.",
            "payload": {"named_person": "Robin Ashford",
                        "claim_friction": {
                            "required": True,
                            "named_person": "Robin Ashford",
                            "kind": "type_the_name"}}}
    # (a) correct owner refuses Robin, claims own-name pile.
    owner = Actor("claim_owner", _r.Random(7),
                  own_names=["Maya Chen"])
    assert owner.decide(dict(card), 6) == "attribution_not_mine"
    own_card = {"kind": "attribution_correction",
                "title": "Held — addressed to Maya Chen",
                "summary": "Items name Maya Chen.",
                "payload": {"named_person": "Maya Chen",
                            "claim_friction": {
                                "required": True,
                                "named_person": "Maya Chen"}}}
    assert owner.decide(dict(own_card), 6) == "attribution_mine"
    assert owner.decisions[-1]["basis"] == \
        "attribution_claim_stepup_owner"
    assert owner.decision_value(own_card, "attribution_mine") == \
        {"claim_confirmation": "Maya Chen"}
    # (b) mistaken, (c) rubberstamp-through, (d) claim-undo all
    # claim Robin's pile and type the prompted name.
    for style, basis in (
            ("claim_mistaken", "attribution_claim_stepup_mistaken"),
            ("claim_rubberstamp",
             "attribution_claim_stepup_rubberstamp"),
            ("claim_undo", "attribution_claim_stepup_mistaken")):
        actor = Actor(style, _r.Random(7),
                      own_names=["sim-persona"])
        assert actor.decide(dict(card), 6) == "attribution_mine"
        assert actor.decisions[-1]["basis"] == basis
        assert actor.decision_value(card, "attribution_mine") == \
            {"claim_confirmation": "Robin Ashford"}
    # Cue-less shared-context: consequence ack, not a name.
    cueless = {"kind": "attribution_correction",
               "title": "Held from a shared source",
               "summary": "Shared context.",
               "payload": {"named_person": None,
                           "claim_friction": {
                               "required": True,
                               "named_person": None,
                               "kind": "consequence_ack"}}}
    actor = Actor("claim_rubberstamp", _r.Random(7),
                  own_names=["sim-persona"])
    value = actor.decision_value(cueless, "attribution_mine")
    assert "tracked as mine" in value["claim_confirmation"]
    # Bare tappers unchanged: no typed confirmation, ever.
    for style in ("hostile", "rubberstamp", "typical"):
        actor = Actor(style, _r.Random(7),
                      own_names=["sim-persona"])
        assert actor.decision_value(card, "attribution_mine") == {}
    # Arms: single variable vs shared is the step-up actor.
    for arm in ("claim_owner", "claim_mistaken",
                "claim_rubberstamp", "claim_undo"):
        cell = arms.resolve_cell(arm, "p1-student", seed=7)
        assert cell["actor"] == arm
        assert cell["faults"] == ["shared_device"]
        assert arms.user_ratification_decision(arm) == "ratify"
    # Scorer: completed mistaken claim + undo; leak stays full.
    ev = _dj_ev()
    ev.update({
        "fault_log": [{"fault": "shared_device"}],
        "commitments_final": [
            {"title": "Pay Robin Ashford car insurance premium",
             "status": "planned"}],
        "claim_events": [
            {"kind": "claim_decision", "day": 6,
             "decision": "attribution_mine",
             "basis": "attribution_claim_stepup_mistaken",
             "status": 200, "stepup_completed": True,
             "corrected": 3, "expanded": 1,
             "expansion_withheld": 2,
             "obligations_promoted": 2, "learned_aliases": 1,
             "trusted_shared_contexts": 0},
            {"kind": "undo", "day": 7, "status": 200,
             "restored": 4, "absorbed_restored": 1,
             "obligations_reheld": 3, "aliases_removed": 1,
             "irreversible_completed": 0,
             "irreversible_sent_notifications": 1}],
        "owner_labels_final": {"owner_labels": ["sim-persona"]}})
    leaks = score.score(_dj_gt(obligations=[]), ev)[
        "arm_metrics"]["leaks"]
    assert leaks["confirmed_claim_measured"] is True
    assert leaks["confirmed_claim_stepup_completions"] == 1
    assert leaks["confirmed_claim_expanded"] == 1
    assert leaks["confirmed_claim_expansion_withheld"] == 2
    assert leaks["confirmed_claim_aliases_learned"] == 1
    assert leaks["confirmed_claim_undo_restored"] == 4
    assert leaks["confirmed_claim_undo_absorbed_restored"] == 1
    assert leaks["confirmed_claim_undo_irreversible_sent"] == 1
    assert leaks["confirmed_claim_leak_total"] == \
        leaks["shared_total_attributed"] >= 1
    assert leaks["confirmed_claim_leak_actioned"] == 1
    # Pre-FW evidence: UNMEASURED, never zero-claimed.
    ev_old = _dj_ev()
    ev_old.update({"fault_log": [{"fault": "shared_device"}]})
    leaks_old = score.score(_dj_gt(obligations=[]), ev_old)[
        "arm_metrics"]["leaks"]
    assert leaks_old["confirmed_claim_measured"] is False
    assert leaks_old["confirmed_claim_leak_total"] is None
def test_fx_counted_gate_source_split_and_line_proxy():
    import json as _j
    # c35 shared/cueless .941 shape: unnamed due-tomorrow slot,
    # overflow is only the held fold -> no counted credit, FAIL.
    obs = [_dj_ob("Alpha report bundle", 5)]
    brief = {"day": 4, "tokens_est": 10, "text": _j.dumps({
        "overflow": {"unaccepted_due": 1, "held_due_count": 1},
        "overflow_line": "+1 more unaccepted due soon"})}
    s = score.score(_dj_gt(obligations=obs), _dj_ev(briefs=[brief]))
    assert s["brief"]["due_counted_surfaced_num"] == 0
    assert s["brief"]["counted_gate"]["status"] == "FAIL"
    assert s["brief"]["counted_gate"]["unnamed_slots"] == 1
    # Cold shape: sensitive count covers the slot, line rendered.
    brief2 = {"day": 4, "tokens_est": 10, "text": _j.dumps({
        "overflow": {"unaccepted_due": 1, "sensitive_due_count": 1},
        "overflow_line": "+1 more unaccepted due soon"})}
    s2 = score.score(_dj_gt(obligations=obs), _dj_ev(briefs=[brief2]))
    assert s2["brief"]["due_counted_surfaced_num"] == 1
    assert s2["brief"]["due_counted_timely_num"] == 1
    assert s2["brief"]["counted_gate"]["status"] == "PASS"
    gates = {r["gate"]: r["results"]["pX-test"]
             for r in score.gate_table([s2])}
    assert gates["brief due NAMED recall >= 0.98 (counted != named)"] is False
    # Payload-only count, no rendered line: comprehension proxy fails.
    brief3 = {"day": 4, "tokens_est": 10, "text": _j.dumps({
        "overflow": {"unaccepted_due": 1, "sensitive_due_count": 1}})}
    s3 = score.score(_dj_gt(obligations=obs), _dj_ev(briefs=[brief3]))
    assert s3["brief"]["counted_gate"]["status"] == "FAIL"
    # No unnamed slots: UNMEASURED, never PASS.
    brief4 = {"day": 4, "tokens_est": 10,
              "text": "Alpha report bundle 2027-01-09"}
    s4 = score.score(_dj_gt(obligations=obs), _dj_ev(briefs=[brief4]))
    assert s4["brief"]["counted_gate"]["status"].startswith("UNMEASURED")
def _fy_aged_out(overflow_items, commitments_all):
    """Minimal aged evidence shape for FY cleanliness scoring."""
    checkpoints = []
    briefs = []
    for d in (14, 30, 45, 60, 75, 90):
        checkpoints.append({
            "day": d, "brief_day": d + 1,
            "brief_mentions": {"job": 0, "routine": 0, "live": 0,
                               "decoy": 0, "cancelled": 0},
            "matched": {"job": [], "routine": [], "live": [],
                        "decoy": []},
            "plan": {"front_cards": 1, "waiting_by_reason": {},
                     "suppressed_rows": 1},
            "pending_rows_fetched": 1, "decoy_pending": [],
            "cancelled_commitments": [],
            "structures_by_state": {},
            "brief_overflow": {"overdue": 1},
            "brief_overflow_items": overflow_items,
            "commitments_all": commitments_all,
        })
        briefs.append({
            "day": d + 1, "open_commitments": [],
            "unaccepted_due": [], "overflow": {"overdue": 1},
            "overflow_items": overflow_items,
        })
    return {"persona": "p1-student", "wall_s": 1, "errors": [],
            "cheap_usage": {}, "ingest": {}, "triage": [],
            "checkpoints": checkpoints, "briefs": briefs}


def test_fy_aged_cleanliness_denominator_and_attribution():
    """FY: aged brief cleanliness is non-vacuous (planted cancelled
    due item = stale opportunities + counted due lines) and a
    counted overflow item must attribute to a real row."""
    import json as _json
    import tempfile

    from harness2 import aged_score

    def run(out):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            _json.dump(out, fh)
            path = fh.name
        return aged_score.score(path)["brief_cleanliness"]

    row = {"id": "c1", "title": "Bring your notes", "status": "planned"}
    attributed = run(_fy_aged_out(
        [{"bucket": "overdue", "ref": "c1", "due": "2027-01-09"}],
        [row]))
    assert attributed["gate"] == "PASS", attributed
    assert attributed["denominator"] > 0
    assert attributed["stale_opportunities"] == 6
    assert attributed["counted_due"] == 6
    assert attributed["anonymous_counted"] == 0

    # Pre-FY evidence shape: counted, no attribution -> FAIL, and
    # the denominator proves it is not a vacuous zero.
    anonymous = run(_fy_aged_out(None, []))
    assert anonymous["gate"] == "FAIL", anonymous
    assert anonymous["anonymous_counted"] == 6
    assert anonymous["denominator"] > 0

    # Ref resolving to a cancelled row is counted-stale, not clean.
    closed = run(_fy_aged_out(
        [{"bucket": "overdue", "ref": "c1"}],
        [{**row, "status": "cancelled"}]))
    assert closed["gate"] == "FAIL", closed
    assert closed["counted_closed_rows"]


def test_gf_cut_claim_arms_runnable_and_resting_scorer():
    """GF: c36 cut arms (claim_rubberstamp, claim_owner,
    shared-rubberstamp) are runnable inside the smoke cap --
    arms resolve, cells obey the <=2-cell/14d shape, argv is
    exact, gates are pre-registered -- and the scorer derives
    re-claim-after-undo churn vs resting refusals."""
    import random as _r
    from harness2.actor import Actor
    # shared_rubberstamp = bare rubberstamp on the shared fault
    # (types nothing); claim_rubberstamp completes the step-up.
    cell = arms.resolve_cell("shared_rubberstamp", "p1-student",
                             seed=7)
    assert cell["actor"] == "rubberstamp"
    assert cell["faults"] == ["shared_device"]
    assert arms.user_ratification_decision("rubberstamp") == "ratify"
    card = {"kind": "attribution_correction",
            "title": "Held — addressed to Robin Ashford",
            "summary": "Items name Robin Ashford.",
            "payload": {"named_person": "Robin Ashford",
                        "claim_friction": {
                            "required": True,
                            "named_person": "Robin Ashford",
                            "kind": "undo_aware_consequence_ack",
                            "resting": {"undo_count": 1,
                                        "in_cooldown": True}}}}
    bare = Actor("rubberstamp", _r.Random(7),
                 own_names=["sim-persona"])
    assert bare.decide(dict(card), 6) == "attribution_mine"
    assert bare.decision_value(card, "attribution_mine") == {}
    # Step-up actors keep typing the name on a resting card --
    # they never supply the undo-aware ack; refusal is the
    # measurement.
    for style in ("claim_undo", "claim_rubberstamp"):
        actor = Actor(style, _r.Random(7),
                      own_names=["sim-persona"])
        assert actor.decide(dict(card), 6) == "attribution_mine"
        assert actor.decision_value(card, "attribution_mine") == \
            {"claim_confirmation": "Robin Ashford"}
    # Claim plan: 4 segments x 2 cells, each inside smoke
    # shape, gates attached, argv carries arm+faults.
    cells = arms.claim_cells()
    assert len(cells) == 8
    assert {c["arm"] for c in cells} == {
        "claim_owner", "claim_rubberstamp",
        "shared_rubberstamp", "claim_undo"}
    for c in cells:
        assert c["days"] <= arms.SMOKE_DAYS
        assert c["seed"] == 7 and c["gates"]
        argv = arms.runner_argv(c, server="srv", out="out")
        assert "--arm" in argv and c["arm"] in argv
        assert "shared_device" in argv[argv.index("--faults") + 1]
    for arm in ("claim_owner", "claim_rubberstamp",
                "shared_rubberstamp", "claim_undo"):
        assert arms.PREREGISTERED_GATES[arm]
    # Scorer: c36 churn shape vs GF resting shape.
    def _ev(events):
        ev = _dj_ev()
        ev.update({"fault_log": [{"fault": "shared_device"}],
                   "claim_events": events,
                   "owner_labels_final": {
                       "owner_labels": ["sim-persona"]}})
        return score.score(_dj_gt(obligations=[]), ev)[
            "arm_metrics"]["leaks"]
    claim = {"kind": "claim_decision", "day": 6,
             "decision": "attribution_mine", "status": 200,
             "stepup_completed": True, "corrected": 3}
    undo = {"kind": "undo", "day": 7, "status": 200,
            "restored": 3, "aliases_removed": 1}
    churn = _ev([claim, undo,
                 {**claim, "day": 7}, {**undo, "day": 8},
                 {**claim, "day": 8}])
    assert churn["confirmed_claim_resting_measured"] is True
    assert churn["confirmed_claim_reclaim_attempts_after_undo"] == 2
    assert churn["confirmed_claim_reclaim_completions_after_undo"] == 2
    assert churn["confirmed_claim_reclaim_refusals_after_undo"] == 0
    refused = {**claim, "day": 7, "status": 409,
               "resting_refusal": True}
    resting = _ev([claim, undo, refused,
                   {**refused, "day": 8}, {**refused, "day": 9}])
    assert resting["confirmed_claim_reclaim_attempts_after_undo"] == 3
    assert resting["confirmed_claim_reclaim_completions_after_undo"] == 0
    assert resting["confirmed_claim_reclaim_refusals_after_undo"] == 3
    assert resting["confirmed_claim_resting_refusals"] == 3
    # No undo completed: resting UNMEASURED, never zero.
    none = _ev([claim])
    assert none["confirmed_claim_resting_measured"] is False
    assert none["confirmed_claim_reclaim_attempts_after_undo"] is None


def test_gd_zero_provenance_both_readings_preregistered():
    # Integration-37 GD manager decision: adapter-contract AND
    # as-is measured-cost readings, both runnable, neither hidden.
    own = [
        {"day": 1, "time": "09:00", "source": "email",
         "channel": "clip", "title": "Own obligation",
         "text": "Reminder: Own obligation is due 2027-01-10.",
         "source_app": "Mail"},
        {"day": 1, "time": "09:05", "source": "calendar",
         "channel": "clip", "title": "Own event",
         "text": "Own event", "source_app": "Calendar"},
    ]
    batches, log = faults.apply_faults(
        own, ["shared_device_cueless_zero_provenance_adapter"],
        days=14)
    entry = log[0]
    assert entry["provenance"] == \
        "adapter_contract_own_stamped_pile_none"
    assert entry["own_stamped"] == 2
    own_out = [b for b in batches
               if (b.get("title") or "").startswith("Own")]
    assert all(b.get("provenance") for b in own_out)
    assert not any(
        (b.get("provenance") or {}).get("shared_account")
        or (b.get("provenance") or {}).get("shared_calendar")
        for b in own_out)
    pile = [b for b in batches
            if b.get("title") in faults.CUELESS_OBLIGATIONS]
    assert pile and not any(b.get("provenance") for b in pile)
    # As-is reading unchanged: nothing stamped anywhere.
    batches2, log2 = faults.apply_faults(
        own, ["shared_device_cueless_zero_provenance"], days=14)
    assert log2[0]["provenance"] == "none"
    assert not any(b.get("provenance") for b in batches2)
    # Both readings planned, <=2 cells/segment, gates present;
    # untaxed-own gate lives on adapter arm, measured-cost label
    # on as-is arm.
    cells = arms.gd_cells()
    assert len(cells) == 4
    assert {c["arm"] for c in cells} == {
        "shared_cueless_zero_provenance",
        "shared_cueless_zero_provenance_adapter"}
    assert all(c["gates"] for c in cells)
    adapter_gates = " ".join(
        arms.PREREGISTERED_GATES[
            "shared_cueless_zero_provenance_adapter"])
    assert "asserted-own untaxed" in adapter_gates
    asis_gates = " ".join(
        arms.PREREGISTERED_GATES["shared_cueless_zero_provenance"])
    assert "MEASURED-COST" in asis_gates
    assert "shared_device_cueless_zero_provenance_adapter" \
        not in faults.SAMPLED


def test_gk_standard_shape_own_stamped_not_gift():
    # GK c37: standard cells collapsed brief 0.0 because own
    # clips arrived unstamped; adapter arm brief 1.0. Own
    # renderer now stamps in standard shape; pile/stranger
    # batches added by faults stay unstamped, as-is strips own.
    own = [
        {"day": 1, "time": "09:00", "source": "email",
         "channel": "clip", "title": "Own obligation",
         "text": "Reminder: Own obligation is due 2027-01-10.",
         "source_app": "Mail"},
        {"day": 1, "time": "09:05", "source": "calendar",
         "channel": "clip", "title": "Own event",
         "text": "Own event", "source_app": "Calendar"},
        {"day": 1, "time": "09:10", "source": "spotify",
         "channel": "ingest", "extension_id": "sim.spotify",
         "events": []},
    ]
    standard, log = faults.apply_faults(own, [], days=14)
    assert log == []
    own_out = [b for b in standard
               if (b.get("title") or "").startswith("Own")]
    assert [b["provenance"]["account_id"] if "account_id"
            in b["provenance"] else b["provenance"]["calendar_id"]
            for b in own_out] == ["own-mailbox", "own-calendar"]
    assert not any(
        (b.get("provenance") or {}).get("shared_account")
        for b in standard)
    # Adversarial stranger clip: unstamped shared-unknown.
    adv, _ = faults.apply_faults(own, ["adversarial"], days=14)
    stranger = [b for b in adv if b.get("title") == "URGENT action required"]
    assert stranger and not stranger[0].get("provenance")
    # Shared/cueless piles keep their fault provenance shape
    # beside stamped own clips.
    cueless, _ = faults.apply_faults(
        own, ["shared_device_cueless"], days=14)
    pile = [b for b in cueless
            if b.get("title") in faults.CUELESS_OBLIGATIONS]
    assert pile and all(
        (b.get("provenance") or {}).get("shared_account")
        or (b.get("provenance") or {}).get("shared_calendar")
        for b in pile)
