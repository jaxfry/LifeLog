# EC — proposal precision: junk never carded

Local/synthetic only, nothing pushed. Base `56c3169` (integration-28).
Gate **0/20 honest** — no sim rerun, no reviewers, targeted tests only
(D7 diet). No model probing was needed; diagnosis is from the c28
evidence in `megaloop/sim/runs/smoke-candidate-2026-12-27-56c3169-*-modelon-cheap-fireworks/`.

Board: EC kills duplicate assertion surfaces — redaction-made
uncertain cards, ask echoes of structure cards, double-carded merge
pairs; quality gate, uncapped ranked stays; gate 0/20.

## Diagnosis (c28, 4 cells)

Proposed precision .125/.105/.154/.156 = 28 matched / 207 proposed.
The denominator is mostly **not structure inference**:

| surface | count | what it is |
|---|---|---|
| `obligation_extraction_uncertain` cards | 51 | "Check this deadline?" — unclassified |
| `ask_pipeline` cards | 35 | "X is a real Y in your life" echoes |
| entities (non-app/self) | 29 | ratified projections |
| life areas | 9 | same labels as entities/projects again |
| `structure_merge` cards | 7 | incl. 2 pairs carded twice |
| structures (live, after scorer echo-dedupe) | ~75 | 103 live rows; 73 llm-labelled, 22 mechanical, 21 mechanical candidates never carded but scorer-counted |

Unclassified = 104/207. Three junk mechanisms, all deterministic:

1. **Redaction manufactured uncertainty (51 cards).** Egress redaction
   replaced dates with `[phone]` ("due [phone] (Thursday)"). The
   reader quoted that back; `_grounded` checked the quote against the
   *unredacted* source and failed (25 cards, `ungrounded_quote`,
   date actually resolved), or the reader flagged the obscured phrase
   uncertain (21 cards, resolver resolved, single candidate). The
   remaining 5 were genuinely unsettled. Cards were also keyed per
   capture, so the same deadline from two sources carded twice
   (p1: 19 cards, 13 unique titles), and most named obligations the
   deterministic lane already tracked (typical actors dismissed all).
2. **Ask echoes (35 cards).** Ask generation carded candidate/
   proposed structures with no label-quality gate ("Bus Ride",
   "Tim Hortons", "City Utilities" at label_confidence 0.1;
   "Place F1EF"/"Place FE64" at 0.4; timetable-string routines),
   duplicated the `inferred_structure` card for the same structure,
   asked twice about duplicate candidate rows (identical routine
   candidates, weekday vs mixed identity keys), and never withdrew
   asks after ratification — p1 ended with 17 stale asks pending
   beside ratified structures.
3. **Merge pairs carded twice (2 of 7).** Pair kind came from
   whichever detector was row `a`, so "Coding Club" (routine) vs
   "Coding Club" (project) carded as both `routine:` and `project:`;
   "Sunshine Daycare" got both the adjudication card and the EB
   life-area duplicate card for the same unordered pair.

Residual false proposals EC does **not** fix: llm-labelled structure
variants (Nurses Lounge routines x4 incl. 2am, Anime Lounge, Physics
Lab as project, Lurker42 person, Place-hex places proposed), 21
mechanical candidate rows the scorer counts though never carded, and
entity+life-area+structure triple surfaces for one ratified thing.
That residual is why this is a quality gate, not a precision cure:
counterfactual on c28 counts (remove ~46 manufactured uncertain,
~33 ask echoes/stale, 2 merge dupes; matched ~unchanged since the
underlying structures remain) is ~28/126 ≈ .22 — better than
.125–.156 and the c24 det .175/.167, still far from arm-B .615.
Labelled estimate, not a rerun.

## Fix (quality gate, not cap disease)

- `obligation_extraction.py`: grounding is redaction-tolerant
  (segments around `[phone]`-style placeholders must appear in order;
  a placeholder alone grounds nothing, hallucinated quotes still
  card). Reader uncertainty whose stated reason is obscured/redacted
  text commits when the deterministic resolver resolves the surviving
  phrase to exactly the reader's single candidate and the quote
  grounds — the gate settles the date, commit still lands *suggested*
  for owner ratification. Rival candidates/conflicts still card.
  Uncertain cards are keyed by obligation identity (normalized title
  + candidates), not capture; legacy capture-keyed cards count as
  already asked; already-tracked obligations (identity match against
  suggested/planned/in-progress commitments) never card.
- `ask_generation.py`: abstain `structure_label_below_floor`
  (label_below_floor/descriptive_only holds or label_confidence
  < 0.5), `structure_already_carded` (pending inferred_structure
  card exists), `structure_duplicate_label` (same label+kind).
  Stale asks are withdrawn (system dismissal, `by: system_not_user`,
  no ReviewDecision/constraint) when the structure is decided or now
  has its own card. Every candidate passing the gate is still
  generated — uncapped, ranked downstream (EA pile unchanged).
- `merge_adjudication.py` / `inference.py`: cross-detector pair kind
  is canonically `structure` (order-independent, matches the
  life-area card's pair_key); both card-minting paths skip if any
  merge/conflict card already exists for the unordered pair.

Silence never ratifies: nothing here auto-ratifies a structure,
auto-merges a pair, or treats withdrawal/dismissal as a user
decision; uncertain-date commits remain suggested-only.

## Tests (targeted, D7)

New `test_megaloop_ec_proposal_precision.py` (8): redaction quote
commits, obscured-uncertainty resolved commits, unsettled/hallucinated
still cards, uncertain card once per obligation across captures,
already-tracked skipped while untracked still cards, ask gate
below-floor/already-carded/duplicate abstentions with the good
candidate generated, stale ask withdrawn not decided, merge pair kind
order-independent + one card across minting paths.

Run with borrowed venv (`mega-impl-ah/server/.venv`), serial:
EC+BN **18 passed**; BU ask + EA pile + DP quality **13 passed**;
BO merge + EB + DZ + integration-13 **45 passed**; integration-28
cross-walls **8 passed**. No full suite, no sim, gate 0/20.
