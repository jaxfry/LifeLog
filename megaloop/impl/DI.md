# DI — MODEL DEFAULTS-ON

Worktree `~/workspace/lifelog/mega-impl-di`, branch `mega/impl-di`,
base `8e6a41d` (integration-23), commit `9a6e933`. Local only, nothing
pushed, synthetic only. Gate **0/20** — unchanged, honest. No
sim/reviewers/full suite run.

## What shipped

Spec: defaults half of `DISEASES-defaults-scorer.md` §1 (scorer half is DJ's).

- **Tri-state env flags.** The five `MODEL_*_ENABLED` settings are now
  `bool | None = None`. Unset (auto): lane ON for an owner who ratified
  the bundle in product, unless they switched that lane off. `True` =
  operator force-on (legacy). `False` = operator hard-off kill switch
  beating ratification. Env is an override, not the only switch.
  Verified parsing: `true`→True, `false`→False, unset→None.
- **Ratification + per-lane switches** (`server/app/services/model_lanes.py`):
  owner audit events (`model_lanes_ratification`, `model_lane_switch`,
  append-only, seq-ordered, latest wins — same ledger egress lands in,
  no migration). API: `POST /api/v1/model/ratification`,
  `POST /api/v1/model/lanes/{lane}/switch` (404 unknown lane), both
  return fresh status. A lane switch-on without bundle ratification is
  not egress consent. Revoking ratification turns the bundle off;
  per-lane off choices survive re-ratification.
- **Settings UI** (web surface exists): Model panel shows egress packet
  per lane + cost caps before the decision, ratify/revoke button,
  per-lane switch buttons (post-ratification, auto lanes only), env
  overrides labelled as held on/off rather than fought.
- **Enabled-no-key abstains honestly**: ratified + no key ⇒ all lanes
  `on_no_key`, overall `enabled_no_key`, headline "Enabled but not
  working…", stub paths make zero calls, zero egress rows, zero
  `model_run_complete` rows; deterministic fallback carries. Also fixed
  ask pipeline writing a complete row when zero candidates meant the
  checker never ran (would have marked the lane ever-succeeded).
- **Cost caps now actually bind these lanes.** Found during the lane:
  the four DeepSeek-direct lanes bypassed `cost_controls.check_caps`
  entirely (only ask, via `call_llm`, was capped) — default-on would
  have spent uncapped. Every real-provider lane run now checks nested
  caps (purpose/background/monthly+reserve) **before** its
  egress-ledger row; a capped run ledgers no egress (none happens),
  queues on the banner with `budget_cap:<cap>`, and returns
  `budget_capped`. Completed runs record shadow-priced `AIUsage`
  (real token counts where the reply carries them, labelled estimates
  otherwise) so spend accumulates instead of counting as $0.
  Fake/stub/local clients spend nothing and are not gated (existing
  injected-client convention).
- **Walls unchanged**: packet builder, sealed/revoked/other-subject/
  sensitive exclusions, ledger-before-call — untouched. Test proves the
  egress row exists in-session at the moment the client is called.
- **Scheduler**: nightly/extraction jobs no longer gate on env in
  `main.py`; they run and no-op per owner when nobody is enabled.
  Ratified owners are unioned into nightly owner discovery so a fresh
  ratified owner gets an honest abstention row instead of vanishing.
- **Healthy defaults kept**: school `None` dormant-until-ratified,
  signup bootstrap-only, raw-boundary per-connection opt-in, APNs off —
  asserted in tests.

## Exact test counts

- New `server/tests/test_di_model_defaults.py`: **8 passed** (ratify+key
  all-on + revoke; switch-off respected in extraction/brief + restore;
  env hard-off/force-on; no-key abstain + visible state + zero
  egress/complete; ledger-before-call; cost cap binds pre-egress +
  banner queue + gate on other lanes; ratification/switch API incl.
  404; healthy defaults).
- Neighbouring suites: BU wiring + CC usability + integration-13
  **28 passed**; cost controls + model layer BF + stakes BQ + ask BR
  **48 passed**. Web `ModelStatusPanel.test.jsx`: **3 passed**
  (1 new ratification/switch/caps test).
- Total run this lane: **87 passed, 0 failed**. Not full suite.

## Residuals

- **Cheap-model quality still unmeasured.** This lane puts the model in
  the product path by default once ratified; it does not measure
  DeepSeek-Flash-incremental F1. Arm-B frontier numbers remain an upper
  bound; smoke must now run the default (ratified) configuration or
  label lanes OFF-BY-DEFAULT (disease §1 fix shape, smoke side not in
  this lane).
- `AUTOMATIC_MEMORY_SYNTHESIS_ENABLED` still default-off env-only
  (disease called its justification stale; task scope was the five
  lanes; its caller is a global consolidation bool, needs per-owner
  gating).
- Budget gate is per lane-run, not per call: a multi-batch stakes run
  is checked once pre-run with a conservative estimate and usage is
  recorded after; a single run cannot be stopped mid-batch by a cap
  it crosses during the run. Caps bind across runs/days.
- Ask lane spends via `call_llm` providers, not the DeepSeek key;
  ratification enables it, but its key/config story is the general
  provider config, stated only via overall status.
- iOS has no ratification surface (web Settings only); APNs still off,
  iOS still uncompiled — delivery proof still owed.
- No migration: decisions live in `agent_audit_events`. Account
  export/import of ratification state not checked.
