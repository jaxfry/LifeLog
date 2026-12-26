# Megaloop INTEGRATION 8 — impl-af × impl-ah × impl-ai × impl-aj

Branch `experiment/megaloop-2026-12-26`, base tip `63921f0`
(integration-7). Local/synthetic only, nothing pushed.

Lane bases were not uniform: AF branched from integration-5
(`a37bc28`, before AC precision), AH/AI/AJ from integration-7
(`63921f0`). AF was therefore the real merge; AH/AI/AJ merged clean
(AJ's `mcp_server.py` auto-merged over AH's).

## Merges

| Lane | Commit | Merge | Notes |
|---|---|---|---|
| AF school/retiree inference (`e2d0f99`) | `da8a4ba` | 7 conflicts, all `inference.py` | AC gate credits phrase/institution anchors (below) |
| AH web connect/subject/reminder (`e28d4e6`) | `1b7df40` | clean | |
| AI security/session revocation (`9cdedab`) | `fbbd57f` | clean | migration 058, single head on 057 |
| AJ lead alert/closure/missed decay (`c6f221f`) | `4589d5b` | clean | |
| Cross-lane fixes + walls | `b9f850b` | — | decisions 4–5 below |

AF: phrase-first projects, institution place anchors at realistic
dwell, semantic/descriptive-only routine gate, sparse full-name
people, structured label fields into inference. AH: one-button OAuth
connect UI (cron/secret form deleted), subject/consent/grant UI with
proposed scopes, reminder maze deleted for learned timing +
too-early/too-late/never on the reminder, confidence in words. AI:
owner-scoped devices, hardened extension upload, link/policy target
ownership, device→extension ingest binding, logout/password-change/
refresh-reuse session revocation (migration 058). AJ: day-before lead
companion alert for source deadlines, closure quote governs + one
pending closure card per obligation, missed-reminder naming decay.

## Decisions the merges had to make

1. **AC label gate credits AF anchors (AF warning, the load-bearing
   one)** — AC scored projects by a single `anchor_token`; AF phrase
   candidates carry `anchor_phrase`, so "Community Garden" scored as
   an absent token and c3 zero-recall would have returned for exactly
   the school/retiree lives AF fixed. `label_quality` now credits a
   multiword `anchor_phrase` verified against the units' titles
   (declared detector quality counts only when the phrase recurs on
   ≥3 days; a phrase absent from titles earns nothing), credits AF
   single distinctive tokens up to their declared band when present,
   and credits institution anchors (`institution_anchor` flag now
   threaded through `detect_org_roles`, or an institution-named
   place) at 0.8 like a domain anchor — while a mechanical geo cell
   still gets 0.4. Routine quality is AF-shaped inside AC's gate:
   semantic-phrase routines 0.8, descriptive-only 0.4 (between floor
   0.35 and gate 0.55: persists tentative, capped, never surfaced —
   AC's surface `_label_quality_ok` and AF's descriptive exclusion
   both kept).
2. **Phrase identity everywhere AC keyed on `anchor_token`** — all
   phrase projects would have shared identity `project:None` and
   deduped into one row. Identity/derivation, persisted identity
   keys, anchor source kinds, org-containment dedupe, membership
   scoring, and claim anchors now read `anchor_phrase` (single-word
   phrases also set `anchor_token`). Routine identity keeps AC's
   stable signature alongside AF's semantic/descriptive extra;
   person labels prefer a full-name form (AF display name) over AC's
   canonical email-local form.
3. **Deliverable-texture phrases defer to the token project (AF ×
   AC)** — phrase mining swallowed AC's freelancer project as "Acme
   Rebrand Site" / "Rebrand Site Guidelines". Phrases with ≥2
   deliverable-texture words (site/rebrand/redesign/guidelines/…), or
   a proper noun plus texture and nothing else, are not phrase
   identities; the AC token detector owns "Acme" (capital/path-share
   ranking kept inside AF's token eligibility). Tradeoff named: a
   genuine "City Library Redesign" project now surfaces via its
   token/org anchor, not as that phrase.
4. **Closure quote governs even when it matches nothing (AJ ×
   walls)** — AJ fell back to the reader's proposed title when the
   quote candidate matched no tracked work, which resurrects the
   nurse title-swap cancel whenever the quote's target is untracked
   or in another subject's partition. Fallback now requires token
   overlap ≥0.5 between reader title and quote candidate (reader
   normalized the same work); an unrelated title mints no closure
   card. Quote matching itself stays partition-scoped via
   `source_capture_id` (integration-7), and AJ's one-pending-card
   dedupe keys on the matched record, so it cannot borrow a card
   across partitions.
5. **Web logout revokes server-side (AI × AH web)** — AI shipped
   `/logout`, `/token/revoke`, `/password/change`, but web sign-out
   still only cleared localStorage, leaving a copied refresh token
   alive. `authAPI.logout` now revokes this device's refresh token
   via `/token/revoke` (single-device: the phone stays signed in;
   logout-all remains the API kill switch), clearing locally
   whatever the network does. AH reminder feedback × AJ lead needed
   no code: feedback sets explicit timing, so `ensure_due_reminder`
   retires the lead companion (single alert as asked), and "never"
   cancels both — pinned by test.
6. **AJ pair contract in pre-existing count tests** — AJ's lane
   updated the count assertions it knew about; the full suite found
   seven more (b16 stale-reminder, c1 adversarial, everyday
   continuity, homework photo) still asserting a single pending
   reminder for source deadlines. They now pin the lead+main pair
   explicitly (kinds, main timing, old pair retired on move), and
   the integration-4/5/6 migration-chain tests now expect head 058.
7. **Cross-lane walls** (`tests/test_integration8_megaloop.py`, 4
   tests): gate credit for phrase/institution/semantic anchors,
   no credit for an absent phrase or geo anchor, distinct phrase
   identities, descriptive routine tentative band; feedback retires
   lead + never clears both; quote-governs with no unrelated-title
   fallback; migration 058 single head on 057 (also re-verified
   upgrade/backfill/downgrade on an ephemeral DB post-merge:
   token_version 0, device binding backfilled from raw-log history,
   unbound device stays `[]`).

Checked and left alone: AH subject-scoped grants × AI link/policy
ownership (grant issuance writes no context links; empty-area subject
grants stay wall-filtered per AH); AI ingest TOFU binding × AH
Classroom/source pollers (server-side pollers do not ingest via a
device key); AJ lead × AB provisional obligations (provisional items
are not commitments and mint no lead; digest/brief decay unchanged);
AF phrase mining × Y walls (integration-7 already excludes
partitioned events from owner-self inference, so phrases mine owner
units only).

## Verification

- **Targeted**: lane suites (AF/AH/AI/AJ) + AC precision +
  integration-7 walls: **39 passed**. Integration-8 walls + AJ/AH/
  inbox-trust: **27 passed**. Ruff clean on touched Python (one AH
  local-import sort fixed); eslint clean on touched web files.
- **Backend full suite**: **1364 passed, 29 skipped, 0 failed**
  (301.18s; experiment-worktree venv + `/tmp` uv shim, so
  `test_lifelong_core`'s uv probe passes). First run was 1354 + the
  10 count/head assertions decision 6 updates.
  Count check: 1336 (integration-7) + 3 (AF) + 6 (AH) + 9 (AI) +
  6 (AJ) + 4 (integration-8 walls) = 1364 expected.
- **Web full suite**: **8 files, 55 tests passed** (48 + 7 AH;
  vitest, `node_modules` borrowed via symlink from the impl-t
  worktree, removed after). `npm run build` ok.
- **Exit drill**: `server/scripts/exit_drill.py` → exit 0,
  `ok: true` — export → restore → continue, forget + cascade,
  revoke, source-erase all true.

## Caveats / remainders

- Synthetic/mock only as scoped: no Postgres run (migration 058
  upgrade/backfill/downgrade proven on ephemeral SQLite in-lane; PG
  chain re-proof still owed), no live OAuth provider (AH Connect
  redirect + Classroom scopes unverified live), no sim rerun — AF/AJ
  gate movement is predicted from c3 evidence shapes, not measured;
  cycle-4 sim is the proof.
- AI residuals stand: extensions still run in-process (upload is
  superuser-only; sandboxing untrusted code is a separate blocker),
  ingest TOFU first-bind window, no MFA / per-IP rate limits.
- AH residuals stand: non-OAuth source connect (Canvas token) has no
  web door; subject assignment of existing rows is API-only; iOS
  parity untouched.
- Descriptive-only routines still persist as candidates, so a sim
  scorer counting candidate state still charges them precision even
  though they can no longer be asked or ratified (AF's named limit).
- Nothing pushed; branch tip after this report is the
  integration-8 result.
