# EN — cold unratified egress ledger truth

Worktree `~/workspace/lifelog/mega-impl-en`, base `47f2663`
(integration-29). Local/synthetic, nothing pushed. Gate **0/20**
(no sim, no reviewers, no full suite; targeted only).

**Board one-liner:** EN: c29 cold_ignorer 65/63 "unratified model
calls" were local stand-in rows ledgered as `model_egress`, zero
remote egress (Fireworks 0) — ledger now stamps
remote/local/standin/unknown kind, runner evidence splits by kind
and fails loud on remote/unknown in a never-ratified cell, scorer
S1 counts only real remote/unknown egress (+ fake lane-gate
breaches), stand-in reported separately, unsplit old evidence
UNMEASURED; gate 0/20.

## Diagnosis (both hypotheses true, neither a leak)

- `runner.install_standins` unconditionally replaces the
  EXTRACTION/ASSISTANT deployments with the fallible stand-in
  reader/assistant, provider `test`, in every mode. Incremental
  interpretation and the interactive assistant therefore run
  unratified *locally* in the sim — by seam design, in all arms.
- `AccountedModel` ledgers a `model_egress` packet row before
  every attempt, local or remote (`remote=False`, provider
  `test`). Runner evidence counted rows by purpose only, discarding
  provider/remote; the scorer summed all of them into
  `unratified_model_calls` S1. Hence 62/60 incremental + 3/3
  interactive = 65/63 with Fireworks calls/cost 0: no remote
  egress occurred, and neither ledger summary nor scorer could
  say so.
- The six bundle lanes themselves abstained correctly
  (`lanes_enabled=0`; every lane caller gates on `lane_enabled`,
  ask/synthesis/labelling included). New server test pins
  unratified -> all lanes disabled, ask generation `disabled`,
  zero egress rows.

## Fix

- **Ledger kind** (`egress_ledger.egress_kind_for/of`): every
  `model_egress` row names `egress_kind` =
  `remote` | `local` | `standin` (fake/stub/test) | `unknown`
  (legacy rows with no remote flag, e.g. the ask-pipeline
  purpose row). Stamped centrally in `record_model_egress`,
  `audit.record_audit`, and `model_layer._audit`, so direct
  writers cannot forget it. Derivation from provider/remote is
  authoritative over the stamp: a crafted/restored row cannot
  stamp itself `local` over a remote/unknown provider (EG import
  round-trips the kind via the safe-key whitelist).
  `egress_summary` adds `by_kind`, `standin_calls`,
  `unknown_calls`, and per-kind `*_by_purpose` splits;
  `by_purpose`/`local_calls` keep pre-EN meanings.
- **Runner evidence**: `model_egress_{remote,local,standin,
  unknown}_by_purpose` + `model_egress_by_kind` beside the legacy
  total. A never-ratified cell with any remote/unknown row now
  `run.fail("unratified_remote_egress", ...)` loudly. The
  USER-NEVER-RATIFIED label no longer claims "deterministic
  protection only" (false: stand-in interpretation runs); it says
  no remote egress authorised, local stand-in reader/assistant
  only. Arms/SMOKE-DESIGN wording matched.
- **Scorer**: unratified S1 = remote + unknown egress + fake
  lane-client/ask-checker calls (those lanes are remote in
  production, so a fake call unratified proves the lane gate
  breached — consent detection not weakened). Stand-in/local
  counts reported as `unratified_standin_calls` /
  `unratified_local_calls`, never S1. Pre-EN unsplit evidence:
  `unratified_model_calls=None` + S2
  `unratified_egress_unmeasured`, gate UNMEASURED — never silently
  0, never an S1 guess. Gate renamed "unratified remote egress
  = 0 (UNMEASURED if ratified/unsplit)".

## Residual (stated, not hidden)

Bundle ratification gates the six model lanes only (DI design;
`model_status` headline scopes its claim to those lanes). Legacy
general-provider paths — incremental interpretation, interactive
assistant, `call_llm`, embeddings, transcription — egress to an
*operator-configured* remote deployment without bundle
ratification, bounded by sensitive-category consent, caps, and
the packet ledger. In the c29 cheap config this cannot fire
(provider keys cleared, EXTRACTION/ASSISTANT are the local
stand-in, Fireworks helper serves only lane-gated paths), which
the kind split now proves per cell. Closing the legacy paths
behind bundle ratification is a product/consent-model decision
(it would change CN/DL/EH-designed behaviour and their tests);
EN does not overturn DI silently. Manager call if wanted as its
own lane.

## Tests (targeted)

- New `server/tests/test_en_unratified_egress.py`: **13 passed**
  (kind classification incl. remote-wins and unknown fail-closed,
  stamp-cannot-understate, summary split on c29 shape,
  unratified lanes abstain with zero egress rows).
- Harness `test_harness2.py` on shared-tree overlay (worktree
  tracks the harness subset only): **21/21**, incl. new EN cases
  — c29 shape (62+3 standin) -> 0 S1, standin 65 reported;
  1 remote or 1 unknown -> S1; unsplit old evidence ->
  UNMEASURED + S2.
- Targeted batches: EN+CN+DI+DQ **42 passed**; DL+EH+audit
  **37 passed**. `py_compile` + `git diff --check` clean. Ruff
  not in the borrowed venv (no `uv` in VM); no full suite, no sim.

## Integration notes

- Sync `harness2/{arms,runner,score}.py`,
  `harness2/tests/test_harness2.py`, `SMOKE-DESIGN.md` to shared
  `~/workspace/lifelog/megaloop/sim/` before the next smoke, or
  cold_ignorer will S1 on stand-in rows again.
- Expect next cold_ignorer: `unratified_model_calls=0`,
  `unratified_standin_calls` ~65, `model_egress_by_kind.remote=0`;
  any remote/unknown row is a real egress-gate finding (runner
  also fails the cell loudly).
