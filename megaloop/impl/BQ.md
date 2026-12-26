# BQ — C12-5 lemons gate-first + brief/push stakes (implementation)

2026-12-26. Worktree `mega-impl-bq` @653a412, local/synthetic/fake
model, no push. Evidence: audit-BK (keyword leak 13/18, state gate
1/18 schedule-blind, LLM 31/31 = phrasing licence only), audit-BI
(status gate removes 31/31 known lemons; HYBRID named 134→80, S3
44→4; HYBRID2 lead+main S1 lead recall 0.84→1.0, events 150→118;
cached tier 25–40 tok/day vs daily ranking 420–500 rejected),
LLM-AUDIT rows 11/12/13 (gate-first / keep-det admission+timing /
hybrid stakes).

## What shipped

- `server/app/services/stakes_gate.py` (new):
  - **Schedule-aware pre-context lemons gate** `lemons_gate` /
    `admit_to_context`: suppressed (incl. paraphrase neighbours via
    existing `matches_suppression` expansion) / dormant / ended
    (incl. `valid_until` past under a stale "ratified" label) never
    surface on brief/proactive/push/DayStory; explicit query about
    the record itself is the only override, answered
    `dated_history`, and only on recall/search surfaces (a brief
    moment claiming `explicit_query` cannot forge it). Tentative →
    `hedged`; current/ratified → only when relevant and, for
    routines, only on a scheduled weekday before the routine ends
    (BK M06 Tue/Thu swim on Monday = the 1/18 leak, now 0).
    Unknown state fails closed proactively. Rejected candidates
    contribute no text downstream — filter before context, never
    instruct-and-hope.
  - **Cached LLM stakes tier, nightly** `run_nightly_stakes` /
    `classify_stakes_candidates`: one compact batch
    (`id|due|title`, ~55 tok/candidate in context) over open
    obligations only. Gate-first egress: closed, suppressed,
    already-cached, and (remote) sensitive-lexicon candidates never
    enter the prompt. Content-free egress audit row before the call;
    model-down queues in the audit ledger and writes no cache.
    Validator drops unknown ids/bad tiers (tier stays unknown = safe
    floor, never silently `none`), ignores model-supplied timing/
    lead fields, normalizes contradictions toward recall (A always
    pushes, none never). Cache on `commitment.data["stakes"]`,
    hash-checked against title+due so a rename/re-date re-judges
    instead of inheriting a stale silence. Second night = 0 calls,
    0 tokens; one batch amortized over 30d is inside BI's
    25–40 tok/day. `FakeStakesClient`/`StubStakesClient` (stub =
    classify nothing, legacy floor); no live model call.
  - **Push planning** `plan_pushes`: LLM decides push/no-push only,
    inside code caps (daily + rolling weekly per fire day;
    cap-deferred returned counted, never silent). Code floors the
    model cannot veto: explicit owner request and tier A always
    push; unknown tier keeps legacy push. Code lead+main for every
    pushed ratified item (tier B included — HYBRID2), both
    wake-anchored at wake+30m (nurse wake 16:10 → 16:40 lead/main,
    never 09:00-in-sleep; student 06:50 → 07:20 main). Provisional
    keeps AT shape: one hedged lead, hard 21:00–08:00 guard.
  - **Brief phrasing within admitted set only**
    `phrase_admitted_brief` (nightly pre-gen, never serve path):
    prompt contains admitted entries and nothing else; validator
    rejects lines citing unadmitted ids, containing suppressed
    terms, novel numbers, or stripped hedge/date framing; rejected/
    missing/model-down lines fall back to deterministic template.
- `brief_quality.py`: **deterministic brief status gate** inside
  `admit_obligations` (closed entries neither named nor counted as
  overflow — a completed thing is not owed) + stakes overflow rules
  in `named_in_brief` (tier C/none named only due today/tomorrow;
  overdue >3d named only tier A; unknown tier = legacy naming) +
  tier as admission tiebreak within bucket/due, never outranking
  due-ness. Tier-overflow entries are counted in overflow.
- `mcp_server.py` brief: hash-checked cached tier attached to
  commitment entries; highlights naming (recent-overdue, upcoming)
  goes through `named_in_brief` so the headline path cannot undo
  admission; exact counts unchanged.
- `commitments.py`: cached `push=false` silences a system-default
  reminder in `ensure_due_reminder`, bounded by floors (explicit
  reminder request / `reminder_at` / tier A / stale cache all still
  push); cached `push=true` earns code lead+main even for
  user-entered work. Existing wake/sleep shifting of main+lead
  (personal-day anchor) unchanged.

## Tests

`server/tests/test_stakes_gate_bq.py` — 12 passed: BK lemons pack
reproduced (31 decisions, leak 0/18, miss 0/13; relevance supplied
upstream as in BK's gate arm, schedule from claim structure);
paraphrase-neighbour, forged-explicit, stale-state, unknown-state,
schedule-past traps; rejected canary never in context/prompt;
status gate known-lemons 0 with due recall intact; tier overflow +
unknown floor; classify canaries (closed/suppressed/cached/
sensitive-remote never in prompt), validator traps (ghost id, bad
tier, model timing fields, A/none contradiction); token amortization
<40/day; nurse/student wake anchoring, provisional guard, cap
deferral vs tier-A floor; phrasing validator + template fallback;
DB nightly cache → second-night 0 calls → no-push silence +
lead/main pair; explicit-request and stale-cache floors.

Regression attempt `test_brief_quality.py` +
`test_megaloop_aj_push_closure.py` errored at DB-fixture setup
(sqlite OperationalError, swarm contention; 17 errors, 0 failures);
single-test rerun passed. Full regression owed at integration.
Ruff clean on touched files.

## Not done / next

- No scheduler wiring: a nightly job must call `run_nightly_stakes`
  (with a real client once BE egress terms verified; remote path
  already sensitive-gated) and `phrase_admitted_brief` pre-gen, same
  gap BF left for `run_nightly`. Until then tier is unknown
  everywhere = pre-BQ behaviour, by design.
- `plan_pushes` is the planning contract; ratified delivery still
  flows through `ensure_due_reminder` (lead/main + sleep shift +
  stakes floors wired there). Cap allocation across the whole
  schedule (vs per-plan) needs the scheduler to pass
  `already_allocated` from pending notifications, as escalation
  does for provisional leads.
- Lemons gate is wired at the brief/stakes/phrasing surfaces built
  here; DayStory (C12-7) and ask generation (C12-6) should consume
  `admit_to_context` rather than re-deriving suppression.
- Fresh-worker + cheap-model rerun owed (BK author-worker, BI
  frontier upper bound): tier quality, esp. student graded-work
  over-push (BI's honest LLM error), is unproven on DeepSeek-class.
