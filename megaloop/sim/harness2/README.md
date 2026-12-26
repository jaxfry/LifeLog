# harness2 — latent-life simulation (megaloop sim, cycle 1)

Implements `../DESIGN.md` build order §9 against the current LifeLog API
(`experience/server`, ASGI in-process). Removes the two cheats of
`swarm-sim/`: no oracle AI, no pre-defined structure.

## Layout

| File | Design § | What |
|---|---|---|
| `clock.py` | §9.1 | SimDateTime rebinding (copy-adapted from swarm-sim), persona-local pinned offset |
| `personas.py` | §2/§4 | Latent specs: p1 student, p2 night-shift nurse, p3 freelancer. Each: change-point, quiet facet, decoy facet, same-first-name trap |
| `world.py` | §4 | Latent generator → frozen, SHA-256-hashed ground truth (facets/people/places/routines/obligation ledger/probes/canaries/true-event ledger) |
| `renderers.py` | §3 | 10 sources: ActivityWatch, email, calendar, GPS, Spotify, Teams, Discord, banking, transit, health. Noisy observation ≠ truth; anti-cheat assert (no latent ids/hints in payloads) |
| `sim_extensions/` | §3 | Fake processors `sim.{spotify,teams,discord,banking,transit,health}` emitting normalized events; registered via a tmp extensions dir (symlinks to real extensions + copies). Product code untouched |
| `standins.py` | §5 | Fallible AI: reference extractor over rendered text + seeded corruptor (miss/hallucinate/date-shift/title-swap/miscalibration), OCR corruptor, summarizer omission/staleness, assistant date-swap. Profiles good/typical/bad |
| `faults.py` | §6 | offline queue, replay, clock skew, disconnect, duplicate delivery, adversarial injection. 3 sampled/persona in standard |
| `actor.py` | §2 | Persona policy: diligent / typical / ignorer; rubric admin-cost seconds; never rescues misses |
| `score.py` | §7 | Independent scorer: inference P/R per facet kind, person wrong-merges, obligation P/R/misdated/duplicates, silent-failure ledger, brief recall/tokens, admin min/day, push precision/S1 recall/night, lemons half-life, recall probes incl. unanswerable hallucination. Per-metric gates, no composite |
| `runner.py` | §9.1/9.8 | Cold-start boot (account+device+kind-3 values only, asserts 0 life areas), event-driven action queue, drain ticks, evidence collection, REPORT.md |
| `tests/` | — | Pure-python tests (determinism, coverage, stand-in fallibility, scorer vs stub) |

## Run

```sh
cd ~/workspace/lifelog/megaloop/sim
V=~/workspace/lifelog/experiment/server/.venv/bin/python   # any venv with server deps
$V -m harness2.runner smoke                                # p1 x 3d
$V -m harness2.runner standard --days 30 --seed 42         # p1-p3 x 30d, typical AI
$V -m harness2.runner standard --actor ignorer             # admin-gating check
$V -m harness2.runner persona --persona p2-nurse --days 90 --profile bad
python3 harness2/tests/test_harness2.py                    # no venv needed
```

Outputs in `../runs/<tier>-seed<seed>-<profile>-<actor>/`: `REPORT.md`,
per-persona `*-ground-truth.json` (frozen+hashed before boot),
`*-score.json`, `*-evidence.json`, `*-briefs.json`.

## Seams & honest limits (cycle 1)

- **Server**: `experience/server` via ASGI transport, tmp SQLite, no
  lifespan/Redis, rate limiter disabled (real-clock), embeddings stubbed
  offline (lexical recall), `INTELLIGENCE_QUIET_SECONDS=0`. One persona
  per subprocess (fresh DB/clock).
- **Text path**: email/calendar render as clip captures (the only
  obligation-bearing text the API extracts from). Teams/Discord/banking
  obligations render as normalized ingest events — if they never become
  commitments that is scored as a system gap
  (`dropped_unextractable_source`), not hidden.
- **Change-point scaled**: design day 45–60 → day 18–20 so lemons
  half-life is measurable in a 30-day standard run. Move back for 90d.
- **Volume scaled/sessionized**: Discord flood = 4 digest buckets/day
  (msg_count 200–2000, sampled texts), Spotify = 2 sessions/day, AW
  ~4–7 window blocks/day, texture clips halved. Design-volume per-event
  ingest is untested — and currently infeasible in-process:
  interpretation cost is quadratic in accumulated history (profiled:
  drain 135s of 162s for 7d; 14d no-ingest 37s vs 227s with ingest;
  5-day wall blocks 70→191→393s in parallel standard run). That cost
  curve is a product finding, not a sim artifact to hide.
- **Quiet period**: `INTELLIGENCE_QUIET_SECONDS=7200` in-sim (config
  default 60, max 600) so captures coalesce into interpretation scopes
  between drain ticks (brief/triage/midday/evening). With quiet=0 and
  drain-per-clip the run is ~3× slower again.
- **Brief at wake**: actor fetches at persona wake time (nurse 16:10 on
  shift days); the system does not choose brief timing, so wake-time
  appropriateness is not yet measured.
- **Inference surface**: scorer counts entities + life areas +
  non-obligation inbox proposals as proposed facets. If the impl team
  adds a proposals API, add it to `score.py`'s `proposed` list.
- Standard 3×30d runs personas in parallel subprocesses; wall time is
  dominated by quadratic interpretation cost + shared-CPU contention
  (see RESULTS-c1.md for measured numbers).
