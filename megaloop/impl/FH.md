# FH — cold shape coverage (c33 union/overtime misses)

Branch `mega/impl-fh`, base `39119fa` (integration-33). Local/
synthetic, nothing pushed. Gate **0/20** (no sim, no reviewers).

**Board one-liner:** FH done: c33 cold misses diagnosed as
provisional-lane + sensitive-withhold, not reader blindness —
pending obligation cards (incl. capture-less teams/discord/
banking ingest claims) now get a hedged suggested local twin
with a push rung, sensitive titles mint owner-only annotated
(grant brief/push count-only, never named), reader titles
converge so variants cannot bypass card identity/veto,
rejected cards veto and retire twins, accepted/terminal/other-
subject walls held, zero egress, silence ratifies nothing;
tests FH4+FA/EN/DI/CC/int33 46+escalation10 green, ruff clean;
c34 cold must prove push S1 6/6 and union counted-surfaced
(named grant recall for sensitive stays wall-blocked by design).

## Diagnosis (c33 arms seed7, cold p2 brief .824, push S1 5/6)

Evidence rows, not vibes:

- **Prepare union bargaining notes 1/2** (email+teams, S2):
  the email clip is a `note` capture and the rescue reader
  matches "Reminder: … is due 2027-01-09" verbatim — FA never
  minted it because (a) `union+bargaining` is a
  `politics_union` sensitive pair and FA applied the egress
  screen as a mint withhold, and (b) a pending provisional
  card owned the subject and FA's card-owned block assumed
  provisional escalation protects it. It does not: the card is
  owner-only, so the grant brief never names it (0 mentions in
  14 briefs), corroboration auto-accept explicitly refuses
  sensitive titles, and push is count-only. The teams assertion
  is a capture-less ingest claim — no capture reader can see
  that source type at all. Union 2 never even got its own
  surfaced card (ask-group member only). Result: 3 of the 17
  brief denominator slots missed, exactly .824.
- **Submit overtime claim form 2** (teams+email, S1): one
  pending provisional card (second assertion never landed, so
  no corroboration), briefed hedged days 11–13, never
  committed, no push — the provisional card lane has no push
  rung, and FA's card-owned block stopped the suggested row
  that CZ2 push admission reads. That is the whole 5/6.
- Reader variant bug found by FH walls test: `dated_lines`
  titles the same line "Reminder: X is" where rescue titles
  it "X"; the variant bypassed card identity and the rejected
  veto and would double-mint beside the real title.

## Mechanism

- `local_protection.py`: pending `source_obligation` /
  `reader_abstention` cards for owners the remote lane is not
  serving now mint a hedged `suggested` twin
  (`provisional_card_id` linked). This is the source-type
  extension: cards are the already-gated assertions for
  capture-less ingest types (teams/discord/banking), so local
  protection reaches them without minting from raw
  unknown-subject events. Capture-reader mints are likewise no
  longer blocked by a pending card. Brief dedupes card vs
  twin (one hedged naming), push dedupes likewise, card
  accept promotes the twin to planned (no doubling), card
  reject/dismiss retires the twin in the next sweep.
- Sensitive titles mint **owner-only annotated** (DL
  `owner_sensitive_annotation`: `owner_only`,
  `broadcast_safe: False`, category) instead of being
  withheld: nothing leaves the machine, so the egress screen
  was the wrong gate for a local row. Downstream walls do the
  naming work — see below.
- `mcp_server.py` grant brief: unratified owner-only suggested
  rows are excluded from naming and, whole-life only, counted
  due-soon in `overflow.unaccepted_due` +
  `overflow.sensitive_due_count` (held-due count-only shape).
  Owner-accepted tracked work names as before. Push already
  counts sensitive entries without naming (DL tier-0).
- Reader title convergence in `_candidates`: strip
  `Reminder:`/`Subject:` prefixes and trailing "is" so both
  readers produce one identity.
- Capture kinds extended `note/photo/scan` → `+file`
  (verbatim text only, same guards).
- Walls kept, none weakened: self captures only,
  partitioned/other-subject card captures skipped,
  cancellation/conflict/moved-deadline/quarantined cards never
  mint, accepted card blocks, rejected/dismissed card vetoes
  capture mints and retires twins, terminal twins never
  resurrect, identity dedupe across statuses, lane-serving
  (ratified+configured) owners untouched, zero `model_egress`
  rows, audit row counts only, silence ratifies nothing
  (card stays pending, row stays suggested, lanes stay off).

## Residual (stated, not hidden)

- **Named** grant-brief recall for the union shape stays
  wall-blocked by design: naming unratified sensitive work to
  a grant/MCP client would weaken the DL privacy wall, which
  this lane does not do. Recovery claimed is counted-surfaced
  (overflow hedge) + owner-surface tracking + obligation
  recall, not named .98. If the gate wants named cold brief
  ≥.98 on a persona whose S2 is sensitive, that is a gate/
  persona decision, not a code fix inside the walls.
- `recent_captures` snippets in the full grant brief can still
  quote a sensitive capture verbatim (pre-existing
  recorded-provenance surface, untouched by FH; compact sim
  briefs did not surface it). Flagged for a privacy lane.
- Provisional-card minting trusts card facts (title+due)
  already gated upstream; a wrong card now also gets a wrong
  hedged twin until the owner decides — same hedged status,
  retired on reject.

## Tests (targeted, borrowed venv, no sim)

- New `server/tests/test_fh_cold_shape_coverage.py`: **4
  passed** — union email+teams shape mints one owner-only
  suggested twin, card pending, lanes unratified, zero egress,
  grant brief counts-not-names, no named sensitive push,
  idempotent; overtime provisional-only card gets suggested
  twin + named push rung; walls (accepted blocks, rejected
  vetoes, other-subject, terminal) mint 0; dismissed card
  retires twin.
- FA sensitive expectation updated to FH owner-only mint.
- Neighbours: FA+EN+DI+CC+integration33 **46 passed**,
  escalation guard **10 passed**. Ruff clean on changed files.

## c34 cold must-prove

1. Cold p2 push S1 **6/6** (overtime-2 twin push rung);
   brief named .824 expected unchanged with counted-surfaced
   **3/17** (union 1×2 slots + union 2×1) — named recovery
   must not be claimed for the sensitive shape.
2. `unratified_model_calls` **0/0**, egress remote/unknown 0;
   local suggested rows visible incl. owner-only union rows;
   doubling not worse (card/twin dedupe in brief/push).
3. Obligation recall up from .818/.700 (union rows tracked);
   warranted push precision not bought down (sensitive push
   count-only, never named).
4. Typical/shared/ignorer cells unregressed (lane-serving
   owners untouched by construction — prove in numbers).
