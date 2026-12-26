# Megaloop CYCLE5 IMPL Z — slow-time + language + reminder-learned

Branch `mega/impl-z`, local/synthetic only, nothing pushed.
Base: integration-4 tip `ed858e9`.

Three gaps, one theme: the system only understood fast, English,
09:00-shaped life.

## 1. Cadence-aware salience (annual/decadal)

Before: interval shapes capped at 31 days — an annual rhythm could not
even be represented; thread/capture salience was pure age decay (7-day
half-life), so an annual thing was invisible eleven months later,
exactly when it was about to recur; a slow interval's "due soon"
window was a quarter of its period.

Now (`app/services/cadence.py`, wired into shapes + brief):

- Interval period up to ~20 years. Default tolerance scales (~2% of
  period, capped 30d) instead of swallowing the approaching phase.
- Phase-shaped salience for slow cadences (>= 90d): dormant floor
  (~0.05, present but never nagging) most of the cycle, smooth rise
  inside a period-scaled lead window (annual ~29d, decadal capped
  180d), overdue growth scaled by lead. Milestone occurrences
  (5th/10th/25th) boost inside the lead window only.
- `thread_salience`/`capture_salience` accept `period_days` and use the
  phase curve for slow rhythms; legacy decay unchanged otherwise.
- Brief: slow interval entries carry a `cadence` block
  (kind/phase/days_until_next/salience), rank by cadence salience, and
  surface by name in highlights inside the lead window
  ("Coming up in 20 days: … (annual)"), max 2, dormant ones silent.
- Reminder buzz lead is narrower than surfacing lead (annual ~15d,
  decadal capped 60d) — reminding on expiry day is too late; an
  explicit lead always wins. Short intervals unchanged.
- Occurrence history is recorded on interval progress (bounded,
  deduped); `infer_cadence` derives a rhythm from >= 3 regular
  occurrences with confidence, and declines scattered/two-date
  history instead of fabricating one. Calendar-year next-occurrence
  handles Feb 29 -> Feb 28 with disclosure flag.

## 2. Per-person language rendering, brief/cards FR/EN

Before: every system-generated brief/card string was English.

Now (`app/services/language.py`):

- One knob per person: `PlanningProfile.data["language"]` via
  `GET/PUT /planning/language` (`en`/`fr`, null clears to default).
  Generic profile writes cannot clobber it (controlled key, like
  personal_day). `fr-CA`/`fr_FR` normalize to `fr`; unsupported falls
  back to English with `language_source` saying why.
- Brief (full + compact + silent): headline, highlights, overflow
  line, missed-reminder message, awaiting-sync line, needs-review
  reasons, cadence lines, all-day label render in the owner's
  language with correct plurals. Full brief carries
  `language`/`language_source`; compact carries `language` only when
  non-English (absence = English; the speakable budget does not pay
  to restate the default — pinned by the existing token-budget test).
- Cards: any-life surface carries `language`, localized `labels`
  (section/card titles) and the web page consumes them; shape lines
  render slow cadences as rhythms in both languages
  ("chaque année · bientôt · prochaine fois dans 20 jours", never
  "every 525600 minutes").
- The owner's own titles, quotes and captures are never translated —
  pinned by test (English title inside a French brief, verbatim).

Not localized (honest scope): inferred-structure lines, open-loop
`why_now` prose, and other surfaces (digest/Inbox) remain English;
they are generated elsewhere and need their own pass.

## 3. Reminder timing learned from behaviour/personal-day

Before: never-chose owners got morning-of 09:00 local forever, however
they actually behaved; the only alternative was picking a preset.

Now (`app/services/reminder_learning.py`, wired into
`apply_deadline_default`):

- Signals already in the record: snoozes (owner naming a better time;
  weighted by how far they pushed it) and completions (when work
  actually gets done relative to due), recency-decayed (90d half-life),
  plus a ratified personal-day anchor (wake far from morning =>
  reminders shortly after wake; learned time kept out of the sleep
  window). Dismissals are deliberately not signals — ambiguous.
- Learned default = lead days (snapped 0/1/2/3/7) + local time
  (quarter-hour), shrunk toward the 09:00 standard with a small prior,
  gated on effective weight >= 4 and confidence >= 0.5; weak,
  scattered or stale evidence learns nothing and standard stands.
- Consent: learning applies only while the owner never chose a
  preset. An explicitly chosen preset — including "standard" — and
  per-item explicit timing always win. No config maze: the one
  override is choosing a preset.
- Explainable: the stamped record carries `reminder_learned`
  (confidence, sample count, evidence by signal kind);
  `GET /commitments/reminder-default` and the any-life surface
  (`reminder_timing` + web card, FR/EN) show what was learned and
  whether it applies. `reminder_time` now honours
  `reminder_local_minute`; the minute participates in reminder
  idempotency keys.

## Verification

- New `server/tests/test_slow_time_z.py`: 19 tests — cadence
  classification/lead/salience curve, Feb-29, inference regularity
  walls, annual/decadal shape representation + due-soon window +
  buzz lead, language resolution/plurals, French brief + cadence
  highlight + verbatim titles, English default unchanged, language
  endpoint + no-clobber, learned timing (evening behaviour, weak/
  scattered/stale decline, anchor-only, moved-out-of-sleep),
  applies-only-without-preset, chosen-preset/explicit-item walls,
  endpoint + card explanation. All pass.
- Related backend suites: brief_quality, anylife_platform,
  anylife_surface, reminder_reliability, slow_time_z — 56 passed;
  brief_completeness, wake_brief, mcp_and_agency, sync_scale_c1,
  everyday_continuity — 54 passed.
  (One regression found and fixed en route: compact `language` field
  broke the speakable token budget; now non-English only.)
- Web: AnyLife.test.jsx 6 passed (incl. new French card test;
  node_modules borrowed via symlink from impl-t worktree, removed).
- Ruff clean on all touched files.
- No migration: language/learned state ride existing JSONB profile /
  commitment data. Note PlanningProfile is not in account export
  today (pre-existing, personal_day included), so language does not
  survive exit export yet — same boat, flagged not fixed here.
- Synthetic/mock only; no live device, Postgres, or real-owner data.
