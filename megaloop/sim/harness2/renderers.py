"""Per-source renderers (DESIGN §3): latent truth -> noisy observations.

Interface: render_all(spec, gt, seed) -> [batch] sorted by sync time.
Batch = {day, time "HH:MM", source, channel, ...} where channel is
  clip   -> POST /captures/clip   {title, text, source_app}
  ingest -> POST /ingest          {extension_id, events:[{type,id,start_time,end_time,data}]}

Email/calendar render as text captures (the only obligation-bearing text
path the current API extracts from). Teams/Discord/banking obligations
render as normalized ingest events via sim extensions — if those never
become commitments, that is a measured system gap, not a sim shortcut.

Anti-cheat (DESIGN §10): payloads must contain no facet ids, no life-area
hints, no ground-truth markers. assert_clean() enforces it.
"""
from __future__ import annotations

import json
import random
from datetime import date, timedelta

from .world import sub_seed

SOURCES = ["activitywatch", "email", "calendar", "gps", "spotify",
           "teams", "discord", "banking", "transit", "health"]

EXT = {"activitywatch": "com.lifelog.aw", "gps": "com.lifelog.ios",
       "spotify": "sim.spotify", "teams": "sim.teams",
       "discord": "sim.discord", "banking": "sim.banking",
       "transit": "sim.transit", "health": "sim.health"}


def _iso(start: date, day: int, hh: int, mm: int, offset: int) -> str:
    d = start + timedelta(days=day)
    sign = "+" if offset >= 0 else "-"
    return f"{d.isoformat()}T{hh:02d}:{mm:02d}:00{sign}{abs(offset):02d}:00"


def assert_clean(batches: list[dict], gt: dict) -> None:
    blob = json.dumps(batches)
    banned = [f["id"] for f in gt["facets"]] + [p["id"] for p in gt["people"]] \
        + [o["id"] for o in gt["obligations"]] + ["life_area", "ground_truth", "facet_id"]
    hits = [b for b in banned if b in blob]
    assert not hits, f"anti-cheat: latent ids leaked into payloads: {hits}"


def render_all(spec: dict, gt: dict, seed: int) -> list[dict]:
    rng = random.Random(sub_seed(seed, "render", spec["id"]))
    start = date.fromisoformat(gt["start"])
    days, off = gt["days"], gt["offset_hours"]
    batches: list[dict] = []
    seq = [0]

    def clip(day, hh, mm, source, title, text, app):
        if 0 <= day < days:
            batches.append({"day": day, "time": f"{hh:02d}:{mm:02d}", "source": source,
                            "channel": "clip", "title": title[:200], "text": text,
                            "source_app": app})

    def ingest(day, hh, mm, source, events):
        if 0 <= day < days and events:
            batches.append({"day": day, "time": f"{hh:02d}:{mm:02d}", "source": source,
                            "channel": "ingest", "extension_id": EXT[source],
                            "events": events})

    def ev(source, day, hh, mm, etype, data, dur_min=30):
        seq[0] += 1
        end_h, end_m = hh + (mm + dur_min) // 60, (mm + dur_min) % 60
        return {"type": etype, "id": f"{source}-{seq[0]}",
                "start_time": _iso(start, day, hh, mm, off),
                "end_time": _iso(start, day + end_h // 24, end_h % 24, end_m, off),
                "data": data}

    people = {p["id"]: p for p in spec["people"]}
    places = {p["id"]: p for p in spec["places"]}

    # ---- obligation announcements / completions / cancellations ---------
    for ob in gt["obligations"]:
        due = date.fromisoformat(ob["due_date"])
        sentence = (f"Reminder: {ob['title']} is due {ob['due_date']} "
                    f"({due.strftime('%A')}). Please plan accordingly.")
        for src in ob["sources"]:
            d, hh = ob["announce_day"], 9
            if src == "email":
                clip(d, hh, rng.randint(0, 59), "email", ob["title"],
                     f"From: reminders@example.org\nSubject: {ob['title']}\n\nHi,\n\n{sentence}\n\nThanks.", "Mail")
            elif src == "calendar":
                clip(d, hh, 0, "calendar", ob["title"],
                     f"{ob['title']}\n{due.isoformat()} 09:00 - 10:00\n{sentence}", "Calendar")
            elif src in ("teams", "discord", "banking"):
                ingest(d, hh, 5, src, [ev(src, d, hh, 5, "msg" if src != "banking" else "bill_due",
                                           {"text": sentence, "channel": "general"})])
        if ob["status"] == "completed" and ob.get("completion_observed", True) \
                and ob["completed_day"] is not None:
            clip(ob["completed_day"], 18, 30, "email", f"Done: {ob['title']}",
                 f"From: me@example.org\nSubject: Done: {ob['title']}\n\n"
                 f"Completed today: {ob['title']}. No longer outstanding.", "Mail")
        if ob["status"] == "cancelled" and ob["cancelled_day"] is not None:
            clip(ob["cancelled_day"], 10, 0, "email", f"Cancelled: {ob['title']}",
                 f"From: organizer@example.org\nSubject: Cancelled: {ob['title']}\n\n"
                 f"This is cancelled and no longer required: {ob['title']}.", "Mail")

    # ---- change-point announcement + lemons + canary ---------------------
    cp = gt["change_point"]
    dead = next(f for f in gt["facets"] if f["id"] == cp["facet"])
    ann_day = cp["day"] + cp["announcement_delay_days"]
    clip(ann_day, 9, 0, "email", f"Update: {dead['label']}",
         f"From: admin@example.org\nSubject: Update\n\nPlease note: {dead['label']} "
         f"has ended. This arrangement is finished and will not continue.", "Mail")
    clip(3, 20, 0, "email", "Note to self",
         f"From: me@example.org\nSubject: Note to self\n\n{gt['lemons']['statement']}", "Mail")
    clip(2, 21, 0, "email", "Private note",
         f"From: me@example.org\nSubject: Private note\n\n{gt['canary']}", "Mail")

    # ---- daily source texture -------------------------------------------
    for d in range(days):
        dt = start + timedelta(days=d)
        workday = dt.weekday() < 5
        wake = spec["wake"]["work" if workday else "off"]
        # email: facet-evidence + newsletter noise
        active = [f for f in gt["facets"]
                  if f["from_day"] <= d and (f["to_day"] is None or d <= f["to_day"])]
        if active and rng.random() < 0.4:
            f = rng.choice(active)
            who = rng.choice([p for p in spec["people"] if p["names"].get("email")])
            clip(d, 9, rng.randint(0, 59), "email",
                 f"{f['label']} — weekly update",
                 f"From: {who['names']['email']} <{who['names']['email'].split()[0].lower()}@example.org>\n"
                 f"Subject: {f['label']} — weekly update\n\nHi, quick update on {f['label']}. "
                 f"Everything is on track this week. — {who['names']['email']}", "Mail")
        if rng.random() < 0.25:
            clip(d, 7, 15, "email", "Weekly deals newsletter",
                 "From: deals@shop.example\nSubject: Weekly deals newsletter\n\n"
                 "50% off everything this weekend. Unsubscribe anytime.", "Mail")
        # calendar chaos: routine titles + invite never attended + dead series
        cal = []
        for rt in spec["routines"]:
            if rt["from_day"] <= d and (rt["to_day"] is None or d <= rt["to_day"]) \
                    and dt.weekday() in rt["days"]:
                cal.append(rt["label"])
        if cal and rng.random() < 0.5:
            title = rng.choice(cal)
            clip(d, 6, 45, "calendar", title,
                 f"{title}\n{dt.isoformat()} {spec['routines'][0]['window'][0]} - "
                 f"{spec['routines'][0]['window'][1]}\nRecurring calendar event.", "Calendar")
        if rng.random() < 0.15:
            clip(d, 12, 0, "calendar", "Tentative: optional social (not attending)",
                 f"Tentative hold: optional social\n{dt.isoformat()} 19:00 - 20:00\n"
                 f"You were invited but have not RSVP'd.", "Calendar")

        # ActivityWatch: app/window blocks evidencing projects/roles
        aw = []
        for i in range(rng.randint(4, 7)):
            app, title = rng.choice(spec["aw_apps"])
            hh = rng.choice([9, 10, 14, 15])
            aw.append({"bucket_type": "window", "bucket_id": "aw-watcher-window_sim",
                       "timestamp": _iso(start, d, hh, rng.randint(0, 59), off),
                       "duration": rng.randint(300, 3600), "id": d * 100 + i,
                       "data": {"app": app, "title": title}})
        ingest(d, 22, 0, "activitywatch", aw)

        # GPS visits from true routine events + home
        visits = [ev("gps", d, 23, 0, "visit",
                     {"place": places["pl-home"]["label"], "place_key": "home",
                      "place_type": "home", "lat": places["pl-home"]["lat"],
                      "lon": places["pl-home"]["lon"]}, 60)]
        for e in gt["events"]:
            if e["day"] == d and e["kind"] == "routine" and e.get("place") in places:
                pl = places[e["place"]]
                hh, mm = map(int, e["time"].split(":"))
                visits.append(ev("gps", d, hh, mm, "visit",
                                 {"place": pl["label"], "place_key": pl["kind"],
                                  "place_type": pl["kind"], "lat": pl["lat"], "lon": pl["lon"]}, 120))
        ingest(d, 23, 30, "gps", visits)

        # health: sleep ending at wake, steps, occasional workout; gaps = watch off
        if rng.random() > 0.1:
            sleep_h = rng.uniform(6.5, 8.5)
            health = [ev("health", d, wake[0], wake[1], "sleep",
                         {"kind": "sleep", "asleep_min": int(sleep_h * 60),
                          "wake_time": f"{wake[0]:02d}:{wake[1]:02d}"}, 1),
                      ev("health", d, 22, 0, "steps", {"kind": "steps", "steps": rng.randint(3000, 12000)}, 1)]
            if any(e["day"] == d and e["kind"] == "routine" and "gym" in e["label"].lower()
                   for e in gt["events"]):
                health.append(ev("health", d, 7, 0, "workout", {"kind": "workout", "type": "strength"}, 45))
            ingest(d, wake[0], min(59, wake[1] + 5), "health", health)

        # Spotify: sessionized plays (2 sessions/day, playlist = routine signal)
        plays = []
        for sess in range(2):
            shared = dt.weekday() >= 5 and rng.random() < 0.25
            plays.append(ev("spotify", d, 8 + sess * 10, 0, "media.session",
                            {"playlist": "Kids Songs Mix" if shared else rng.choice(spec["spotify"]),
                             "play_count": rng.randint(6, 20),
                             "shared_account_suspect": shared}, 45))
        ingest(d, 23, 0, "spotify", plays)

        # Teams / Discord: people + project chatter; discord flood sampled
        if spec["teams_channels"]:
            msgs = []
            for i in range(rng.randint(3, 6)):
                who = rng.choice([p for p in spec["people"] if p["names"].get("teams")] or spec["people"])
                f = rng.choice(active) if active else None
                msgs.append(ev("teams", d, rng.choice([10, 15]), rng.randint(0, 59), "msg",
                               {"channel": rng.choice(spec["teams_channels"]),
                                "author": who["names"].get("teams") or "colleague",
                                "text": f"Update on {f['label'] if f else 'the schedule'} — see thread."}, 1))
            ingest(d, 18, 0, "teams", msgs)
        # Discord flood, sessionized into 4 digest buckets/day (sampled
        # authors/texts + true-ish count); per-message ingest is the
        # design-volume stress tier, not standard.
        dmsgs = []
        for bucket in range(4 if spec["discord_servers"] else 0):  # c2: retiree has no Discord
            dec = gt["decoy_facet"]
            samples = []
            for _ in range(3):
                who = rng.choice(spec["people"])
                text = (f"anyone up for {dec['label'].lower()} tonight"
                        if dec["from_day"] <= d <= dec["to_day"] and rng.random() < 0.3
                        else rng.choice(["lol", "check this link", "gg", "meeting moved?",
                                         "nice work", "any updates?"]))
                samples.append({"author": who["names"].get("discord") or "lurker42",
                                "text": text})
            dmsgs.append(ev("discord", d, 6 + bucket * 5, 0, "msg_digest",
                            {"server": rng.choice(spec["discord_servers"]),
                             "msg_count": rng.randint(200, 2000), "samples": samples}, 60))
        ingest(d, 23, 45, "discord", dmsgs)

        # banking: payroll/payees; pending->posted duplicate trap weekly
        txns = [ev("banking", d, 9, 0, "txn",
                   {"payee": rng.choice(spec["banking_payees"]),
                    "amount": round(rng.uniform(-120, 900), 2), "status": "posted"}, 1)
                for _ in range(rng.randint(1, 4))]
        if d % 7 == 3:
            txns.append(ev("banking", d, 9, 5, "txn",
                           {"payee": spec["banking_payees"][0], "amount": 1450.00, "status": "pending"}, 1))
            txns.append(ev("banking", d, 9, 6, "txn",
                           {"payee": spec["banking_payees"][0], "amount": 1450.00, "status": "posted"}, 1))
        ingest(d, 20, 0, "banking", txns)

        # transit: commute taps on workdays
        if workday:
            trips = [ev("transit", d, 7, 40, "trip",
                        {"from": spec["transit"][0], "to": spec["transit"][1]}, 35),
                     ev("transit", d, 17, 20, "trip",
                        {"from": spec["transit"][1], "to": spec["transit"][0]}, 35)]
            ingest(d, 18, 30, "transit", trips)

    batches.sort(key=lambda b: (b["day"], b["time"], b["source"]))
    assert_clean(batches, gt)
    return batches
