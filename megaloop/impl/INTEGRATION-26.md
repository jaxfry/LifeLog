# INTEGRATION-26 — DN (test-suite) + DU (Fireworks helper)

Local only, nothing pushed, synthetic only. Base `14a2720`
(integration-25). Merged `--no-ff` sequentially: DN `3de6ff0`
(base integration-23) as `89a9aea`, then DU `ea0f1cf` (base
integration-25) as `363b309`. Cross-wall fix `adb41fe` on top;
this report commit is the tip. Gate **0/20 honest** — no sim,
no reviewers, no full suite (D7 diet, targeted only); manager
freezes candidate next.

## Conflicts (2 textual, both semantic seams)

1. DN x egress_ledger: DN predated the int24/25 refactor to
   shared `_write_ledger_row`; its busy_timeout=100 fail-fast
   was ported into that helper (egress + withheld rows), not
   resurrected as inline code.
2. DN x DU conftest: both inserted after `DEBUG` (bcrypt rounds
   vs helper strip) — both kept.

## Cross-walls (`test_integration26_megaloop.py`, 4 tests, 1 red pre-fix)

1. Pool leak (red pre-fix): the side session's busy_timeout=100
   is per-connection and leaked back into the pool, so later
   writers inherited a 100ms lock budget instead of conftest's
   10000ms (connect-only pragma never re-fires on pooled
   checkout) — a locked-flake factory under xdist, and DU
   helper lanes ledger before every call. First restore attempt
   still leaked under `-n 2` (session commit releases the
   connection; restore landed on a different pooled conn).
   Fix: pin one checked-out connection for the side write,
   restore the prior timeout on that same connection.
2. Held write lock: egress + withheld rows both fail fast
   (<2s for both, not 2x10000ms) and fall back to the caller's
   transaction; rows present after caller commit.
3. No live egress in tests: batch run with
   `FIREWORKS_HELPER_PATH=/nonexistent/chat.py` exported —
   conftest strips it pre-import, env absent in-process,
   default client is the abstaining stub, not the helper.
4. Caps pre-egress: cap refusal = helper never invoked, no
   egress row, `budget_cap` queue row present.

## Verification (D7 diet: targeted only, no full suite)

- Cross-walls + DU + migration chain: **11 passed**.
- Targeted touched-surface batch `-n 2 --dist loadfile`
  (int26/25/24/16/8/6/5/4, DU, DI, DQ, CN, CE, CC, DL, DK,
  model_layer_bf, stakes_bq, auth, migration chain), helper
  env exported to prove the strip: **142 passed** in 35s.
  (First batch run 141+1: the pool-leak red above.)
- Harness synced to shared `megaloop/sim/` (`runner.py` +
  `model_on.py` + `tests/test_harness2.py`, md5-identical to
  DU): harness tests **19/19** in shared tree.
- Web/iOS: 0 files touched. `git diff --check` clean.
- DN full-suite numbers stand as lane-reported (1918 passed,
  `-n 2 loadfile` 356s contended); not re-run here.

## Smoke command (manager, frozen candidate)

Caps are production daily caps x14 (14 sim-days compressed
into one real day; label scaled caps in the report). p2-nurse
in parallel, same shape. Report the `model_on` evidence block
verbatim. A timeout is a finding, salvaged partial.

```
cd ~/workspace/lifelog/megaloop/sim
AI_BACKGROUND_DAILY_CAP_USD=3.50 \
AI_PURPOSE_DAILY_CAP_INTERPRET_USD=2.10 \
AI_PURPOSE_DAILY_CAP_EXTRACT_USD=2.10 \
AI_PURPOSE_DAILY_CAP_BRIEF_USD=0.70 \
timeout 720 <venv>/python -m harness2.runner persona \
  --persona p1-student --days 14 --seed 42 --actor typical \
  --profile typical --model-on cheap \
  --fireworks-helper ~/workspace/custom-connectors/custom.fireworks/bin/chat.py \
  --server <abs frozen server> \
  --out runs/smoke-<candidate>-typical-modelon-cheap-fireworks
```

Cheap-model quality/cost/latency still unmeasured until that
smoke runs; gate 0/20.
