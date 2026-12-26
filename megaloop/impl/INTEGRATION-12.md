# Megaloop INTEGRATION 12 — BN/BO/BP/BQ/BR/BS (cycle 12)

Branch `experiment/megaloop-2026-12-26`, base tip `653a412`
(integration-11). Local/synthetic only, nothing pushed.

Merged (all verified at tasked tips, zero textual conflicts):
BN `b7097d9`, BO `9512c48`, BP `b62cb81`, BQ `b202bf9`,
BR `82e23fd`, BS `18b9df7` — sequential `--no-ff` merges.
No new migration; Alembic head stays **059**.

Lane summaries: BN extraction LLM schema+date gate, Dec-18 roll fix,
guarded rescue, regex vetoes demoted to hints; BO nightly
adjudication end-to-end, similarity merges demoted to candidate
pairs, possible-filter, cancel/reinstate last-event-wins; BP
connector boundary (raw-shape adapters, per-record quarantine, drift
alarm, ratified mapping proposals); BQ gate-first lemons + cached
stakes tier + push planning; BR ask candidate pipeline + DayStory
post-checks/extractive fallback; BS paraphrase/open recall gate +
29 strict-xfail unmeasured-row counterexample packs.

## Semantic conflicts found and fixed at integration

All six merges were textually clean; every conflict below was
semantic, found by cross-lane audit + lane/full suites:

- **BN × BO uncertain-by-merge**: BO commitment pairs hid BN
  extraction uncertainty, so merging an uncertain dateless record
  into a dated twin would silently commit the dated reading.
  Pair sides now carry `extraction_uncertain`/`date_needs_review`/
  `date_candidates`; merge/conflict cards disclose candidates and
  state merging picks no date; `_merge_commitments` keeps the
  survivor dateless with the candidate union until the user picks.
  Possible-word "same" still cards/merges nothing.
- **BO evidence-ref flake**: nightly evidence sorted by date only,
  so same-day refs (`e0001`…) were DB-order arbitrary — BO's own
  end-to-end test failed post-merge (passed on the lane). Ordering
  is now deterministic `(occurred_at, source_ref)` with id
  tiebreaks in queries; the test derives refs from the packet the
  way a real model reads them.
- **EvidenceItem default-self hole** (integration-11 caveat, now
  load-bearing with BN/BO callers): `subject_kind` default flipped
  `self` → `unknown`, fail-closed pre-egress. BN
  `extract_obligations` takes explicit
  `subject_kind/subject_id/partition_state` (default unknown =
  withheld, model never called). BF/BO/BN tests assert self
  explicitly where they mean it.
- **BP × BO identity `None == None`**: missing author id equalled
  missing self id across BP adapters + ratified adapter + Spotify
  poller, minting `authorship=self` for unknown senders — which
  then egressed in BO's self packet. `_is_self` returns
  True/False only when both ids are stated, else unknown
  (playlist/activity/reaction/message/transcript/mentions).
  AniList list entries no longer hardcode self.
- **BP × BO `subject_kind`**: system observations of the owner's
  own account (Spotify play/episode/top, banking, transit, Steam
  library/achievement, health-self) now state `subject_kind=self`
  so BO's packet can use them; shared-account plays, joint-account
  txns, derived Steam sessions, conversations/voice/threads stay
  `unknown` (quarantined); bot/other messages are `other`.
  `_event` rejects provenance/attribution smuggled via `**fields`.
- **BQ × BR lemons in asks/DayStory**: BR only checked suppression
  text; BQ's state gate now runs pre-context in both.
  `AskCandidate`/`DayEvent` carry state/valid_until/schedule/
  neighbours; dormant/ended/unknown/expired/off-schedule die
  before the answered-checker/story model (tentative admits
  hedged — it is the ask's point). Summarizer maps claim
  reconciliation/modality to lemons state, gates claims before the
  prompt, and brief-muted captures are filtered unconditionally
  (previously only when suppression patterns existed).
- **BS × BN recall/extraction abstention**: `partition_visible`
  refuses uncertain-extraction rows as recall evidence, so BS
  paraphrase widening cannot quote a candidate date as fact;
  settled rows remain speakable. Canonical abstention unchanged.
- **Older expectations vs BN/BO contracts** (full-suite triage):
  moved-deadline update is exact-title only (BO similarity ≠
  confident; uncertain path already covered separately);
  bulk-poison negated/conditional seeds now carry reader
  polarity/modality concurrence (BN: regex alone is a hint,
  reader-concurred blocks); ask-ledger voice-cap test anchored at
  noon UTC (23:40 run +2h crossed midnight — time-of-day flake).

Preserved throughout: gate-first ordering, walls fail-closed,
silence ≠ consent (merge/uncertain cards `auto_apply: False`,
defer/dismiss decides nothing), uncertain never committed
(including by merge), possible-filter, lemons gate.

## Cross-lane wall tests

`server/tests/test_integration12_megaloop.py` (6 tests): BN×BO
uncertain merge disclosure + dateless survivor + possible-filter;
BQ×BR ask lemons before checker; BQ×BR DayStory lemons before
context (LLM + extractive); BP×BO connector subject_kind →
packet (unknown identity, own-account self, shared/joint unknown,
bot other, forgotten lineage quarantined); BS×BN uncertain row
not recall evidence; BN extraction without lineage withheld with
zero model calls.

## Verification

- **Targeted**: six lane suites + BF + integration-11/12 walls
  re-run green after fixes (first combined run 123 passed /
  8 failed / 29 xfailed; failures were the seams above).
  Ruff: no new findings on touched files (2 pre-existing UP035
  in BR imports left as lane code).
- **Backend full suite**: **1594 passed, 4 failed, 29 skipped,
  29 xfailed** (5009s under swarm load). Triage: 3 failures were
  the BN/BO expectation + midnight flake above — fixed and
  re-run green (3 passed). The 4th is the known
  `test_lifelong_core` school-absent probe exceeding its 45s
  subprocess timeout under load; the probe itself passes direct
  (`PASS: School absent; …`, rc=0, 156s wall under load).
  Green-equivalent **1598 passed** = 1479 (integration-11) +
  119 new (BN 10, BO 12, BP 36, BQ 12, BR 9, BS 34, walls 6).
  BS's 29 strict-xfail verdict fixtures xfail as designed.
- **Web full suite**: **10 files, 65 tests passed** (unchanged;
  `node_modules` borrowed via symlink from impl-ax, removed after).
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0,
  `ok: true` — export → restore → continue, forget + cascade,
  revoke, source-erase all true.
- **PG migration chain** (AW script, ephemeral pgserver):
  passed. Empty → 057 → head **059** (058 backfill + 059
  derived-tag columns), downgrade/re-upgrade/downgrade-to-base
  assertions all ok. No BN–BS migration to add.

## Caveats / remainders

- BN extractor, BQ nightly stakes/phrasing, BR ask pipeline, and
  BP `ingest_raw` still have no scheduler/poller wiring (lane
  design); integration made their defaults fail-closed so wiring
  cannot silently egress or commit. BO nightly is wired
  (default off, stub abstains without a key).
- Ask/DayStory lemons state defaults to `current` for legacy
  candidates/events whose callers don't state it; summarizer
  claims are mapped, other producers should pass state.
- BS 29 xfail packs are verdicts, not fixes: row-23 default-self
  attribution and row-20 sensitive-screen misses remain the
  highest-stakes owed work, now bounded by fail-closed defaults.
- Cheap-model quality (extraction, adjudication, stakes, mapping,
  answered-check, paraphrase phrasing) remains unmeasured; fake
  models prove gates/mechanics only.
- Nothing pushed.
