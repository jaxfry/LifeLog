# FA — cold/never-ratified graded local protection

Branch `mega/impl-fa`, base `c1531e4` (integration-32). Local/
synthetic, nothing pushed. Gate **0/20** (no sim, no reviewers).

**Board one-liner:** FA done: graded local tier for cold/
never-ratified owners — deterministic verbatim dated-obligation
extraction (rescue + dated-lines readers) mints suggested-only
commitments inside the extraction sweep even when no lane is
enabled, admitted to brief/push without structure ratification,
zero model calls/egress rows, silence ratifies nothing, walls
(other-subject/sensitive/cancelled/terminal-twin/card-owned)
pinned; consent ask now evidence-first one-tap with honest
what-changes/what-if-nothing; ratified+configured path untouched,
ratified-no-key locally protected; tests FA7+EN13+DI/CC21 green;
c33 cold must prove brief/push recovery on mechanism, gate 0/20.

## Diagnosis (c32 panel R14/R20, EVIDENCE §2.4/2.6)

Protected ignorer = harness-ratified bundle, then ignored:
brief/push 1.0. Real cold_ignorer (user-provenance, never
ratified, `lanes_enabled=0`): brief 1.0/**.824**, push S1
1/1+**5/6**, obligation recall **.727/.600**. Consent was binary
and load-bearing — ratify remote egress or accept a system that
misses S1s. The deterministic readers that could carry the cold
user (AR/BH rescue, local-OCR dated lines) only fired as
abstention/coverage hints after a reader ran; with lanes off,
nothing swept captures for verbatim dated obligations at all.
Brief/push admission itself never required ratification
(suggested commitments enter both, CZ2) — the rows were missing,
not the admission.

## Mechanism

- `server/app/services/local_protection.py` (new):
  `local_protection_sweep` scans recent (14d) self note/photo/scan
  captures of owners the remote extraction lane is **not serving**
  (never-ratified, switched off, env hard-off, or
  ratified-but-no-model-configured abstaining). Two existing
  guarded deterministic readers only — `rescue_obligations`
  (verbatim title + explicit date, EN/FR) and `dated_lines`
  (due-phrase/assessment-on-date via `date_phrases`) — deduped,
  same-title-two-dates mints neither. No new judgment regex:
  format, not meaning.
- Mints `suggested` commitments (never planned), hedged,
  `source=local_protection`, verbatim quote + capture link.
  Silence ratifies nothing; owner accept is still the ratification.
- Wired into `run_extraction_sweep` (prod scheduler + sim harness
  entry) **before** the no-lane-enabled early return — that early
  return was the cold cell. Injected-client test seam stands
  local minting down (it bypasses lane enablement by design).
- Walls, none weakened: self captures only; non-processable/
  private skipped; sensitive-category lines withheld+counted
  (naming wall, not just egress); cancelled/completed/other-
  person-possessive/cc-only/superseded never mint (test caught
  `dated_lines` lacking rescue's possessive guard — fixed in
  `_candidates`); terminal twins never resurrect; pending/
  accepted obligation card owning the subject blocks a twin mint
  (provisional escalation already protects it); identity dedupe
  vs all commitment statuses. Downstream attribution/sensitive/
  suppression/cap/quiet walls untouched.
- Ledger honesty (EN): zero `model_egress` rows; one content-free
  `local_protection` audit row per owner-sweep that minted or
  withheld, counts only, `egress:none, model_calls:0`.
  Unratified remote model calls stay 0 by construction.
- Ratified+configured owners: skipped untouched
  (`skipped_lane_serving`), model path alone, no double minting.
- Consent ask (`model_status.consent_ask`, null once ratified):
  evidence-first — headline leads with local counts ("already
  found N dated obligations, M due within 7 days, nothing left
  this machine, already in brief/reminders unconfirmed"),
  `what_changes_if_yes` (six lanes named, scoped redacted egress,
  sensitive/other-subject never leaves, caps before egress,
  propose-only output, revocation), `what_happens_if_nothing`
  (silence never ratifies, ask never expires into consent, local
  tier keeps working, model reading is what's given up), one-tap
  descriptor for existing `POST /api/v1/model/ratification`, and
  a decline that records nothing. `local_protection` status block
  states active/egress-none honestly.

## Residual (stated, not hidden)

- Local tier reads verbatim dated lines only. Undated, implied,
  weekday-only, or messy obligations still need the model lane or
  manual entry — recall ceiling is the reader guards', by design.
  Whether that recovers cold brief ≥.98 / push S1 1.0 is a c33
  measurement, not claimed here.
- Sensitive-category dated lines are withheld from local minting
  (counted in sweep/audit, not yet surfaced as a count in brief).
- Ask pile for cold owners is unchanged by FA (pending 33/23 at
  c32); FA adds protection rows, not ask decay. EY lane owns pile.
- Legacy general-provider paths (EN residual) unchanged.

## Tests (targeted, borrowed venv)

- New `server/tests/test_fa_cold_local_protection.py`: **7 passed**
  — cold mint suggested-only + zero egress + idempotent + still
  unratified; cold suggested named in compiled brief and push-
  planned by `run_push_plan_sweep` (S1 recovery mechanism, no
  structure ratification anywhere); extraction sweep runs local
  with no lane enabled; walls (other-subject/cancelled/sensitive/
  possessive/terminal-twin mint nothing); ratified+configured
  untouched; ratified-no-key protected; consent ask evidence/
  one-tap/silence, gone after ratification.
- Neighbours: EN **13 passed** (FA+EN run 20), DI+CC **21 passed**.
- Ruff clean on new/changed files except pre-existing I001 in
  `model_status.py` (present at base, untouched). No sim rerun
  (task scope), no full suite.

## c33 cold must-prove

1. cold_ignorer seed7 p1/p2: brief named and push S1 vs c32
   1.0/.824 and 1/1+5/6 — recovery claimed only if p2 clears
   ≥.98 / 6/6 (or misses are shown non-verbatim-dated shapes,
   counted by shape, not waved).
2. `unratified_model_calls` still **0/0**, egress by-kind
   remote/unknown **0**, stand-in separate; local mints visible
   as suggested `local_protection` rows, doubling not worse.
3. Obligation recall vs .727/.600; warranted precision not
   bought down by local mints (false-mint count named).
4. Typical/ignorer/shared cells unregressed (ratified path
   untouched by construction — prove it in numbers).
5. Consent ask rendered from a real cold status payload
   (evidence counts match local rows; one-tap POST ratifies,
   ignoring it ratifies nothing across the run).
