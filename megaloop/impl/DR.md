# DR — ignorer brief counted-not-named due items

Base `935a1f0`, worktree `mega-impl-dr`, local/synthetic only.
Smoke `smoke-candidate-2026-12-27-935a1f0-ignorer` p3: brief named
10/12 due occurrences (.833), counted 2. No sim, no full suite.
Gate stays **0/20**.

## Diagnosis

The 2 counted occurrences are one item: **"Update portfolio case
study 1"**, due 2027-01-13, unnamed on brief day 8 (due tomorrow)
and day 9 (due today). Both days named "Deliver Nova packaging
mockups 1" (same due date) in `unaccepted_due`, with
`unaccepted_due_count=2`, `overflow.unaccepted_due=1`, and no
`held_due` field — so the item had passed the DK naming predicate
and DH audience filtering and was a provisional entry, not a held
one. Brief admission undid it in `brief_quality.render_compact`:

- Trim popped every unaccepted title beyond the first
  (`len(unaccepted_due) > 1`) *before* ambient metadata
  (`inbox_review`, timezone, scope, missed-reminder detail) yielded.
- The adaptive wake cap counted only **one** provisional line
  toward raising 900 → 1200 chars, so a morning with two due-soon
  provisionals never spent the 300-token gate headroom (briefs were
  870–893 bytes, ~211–223 tokens).

`trim_brief` (full shape) had the same `>1` pop.

## Fix (`server/app/services/brief_quality.py` only)

- Due-soon (overdue/today/tomorrow) provisional titles are protected
  naming load, hedged (`provisional: true`); silence ratifies
  nothing — no state is touched, entries stay unaccepted.
- Compact trim: only not-due-soon provisional titles yield early;
  ambient fields yield before due-soon names. After ambient trim,
  an adaptive wake brief raises its cap to the actual deficit,
  capped at 1200 chars / ~300 tokens, before counting a due-soon
  provisional (or due-tomorrow commitment) away. Explicit
  non-adaptive caps are never raised; overflow counting there is
  unchanged and never silent.
- Adaptive heavy-load count: each due-soon provisional counts, not
  one total.
- Full-brief trim: only not-due-soon provisional titles pop; if
  due-soon titles cannot fit the skeleton, `trim_brief` returns
  `None` → compact fallback names them hedged.
- Walls untouched: held items stay count-only on grant/broadcast/
  compact shapes even if handed an owner-tier signal (DH pin in the
  new tests); DK predicate, suppression, quarantine, sensitive
  screens unchanged.

## Tests

New `server/tests/test_megaloop_dr_ignorer_brief_naming.py` (4):
day-8 due-tomorrow pair named hedged, day-9 due-today pair named,
held count-only on compact shape, full-brief trim fallback.
All 4 red on base (verified against `HEAD` brief_quality),
green after fix.

Run with sibling `mega-impl-bf` venv python (this worktree has no
venv; `uv`/ruff unavailable here):

- DR + AP brief: **9 passed**
- DH + DK + AD brief closure: **37 passed**
- AB ignorer + brief_quality: **16 passed, 1 failed** —
  `test_provisional_safety_excludes_identity_sensitive_conflict_lowconf`
  (pure `escalation_entries`, untouched by this diff; DK 0.50 floor
  / DL sensitive narrowing vs the old AB pin — pre-existing on base)

## Residual

- Sim impact unmeasured (no sim run per lane rules): expect p3
  named recall 10/12 → 12/12 on this shape, brief tokens up only on
  mornings that were dropping due names (≤300 cap).
- At an explicit small cap, due-soon provisionals beyond budget are
  still counted in overflow, not named — caller cap wins.
