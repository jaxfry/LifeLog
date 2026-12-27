# ED — ask volume / admin / http_409

Branch `mega/impl-ed`, base `56c3169` (integration-28), local/
synthetic/no-push. Context: c28 typical ask cards 61/33 (c24
34/24), p1 admin median 2.12 FAIL>2, errors 19/8 http_409
already-decided/unsupported ask_pipeline (c24 0). Gate honest 0/20.

Board: ED one subject one ask — ask lane no longer duplicates a
pending det/LLM/obligation card, ask_pipeline cards are decidable
(verdict routes to subject, already-decided closes clean),
re-decide is idempotent, deciding settles duplicate twins; no cap,
ranking/front10 untouched; gate 0/20.

## Diagnosis (one root, three symptoms)

The model-on ask lane (BU/DW) minted a card for every
candidate/proposed structure — the same structures
`surface_proposals` already asks about deterministically, beside
the LLM model_layer card. EA deduped det+LLM by (kind,label) but
ask_pipeline payloads carried no label/kind/subject (EA residual),
so each structure stood as up to 3 cards, one of them separate.
That is the c24->c28 volume delta: model off, no ask lane cards;
model on, +~1 card per structure.

Worse, `kind="ask_pipeline"` had **no decide handler**: choices
were yes/not_quite/no, accept-style triage fell through to the
first choice ("yes"), and yes/no fell to `Unsupported review
kind` 409. The card stayed pending, ranked in the front, and was
re-asked + re-409ed every triage day — admin charged daily for a
card that could never be decided. Already-decided 409s are the
same shape: deciding the det card left its twins pending; the
stale triage snapshot then posted to a settled/dismissed twin.

## Implemented

- **Subject identity end to end**: `AskCandidate` carries
  subject_type/id/label/kind/value; generation stamps them (plus
  `structure_id`/`label`/`structure_kind` proposal identity, or
  `commitment_id`/`claimed_date`) on the card payload.
- **Don't duplicate at generation**: if a pending card already
  asks the subject (det card by source_id, LLM card by
  kind+label, obligation card by payload commitment_id), creation
  is skipped and counted (`skipped_duplicate_subject`). The ask
  lane now only asks what nobody else is asking (e.g. candidate
  structures the det surface hasn't proposed).
- **Don't re-ask decided**: each generation run retires pending
  ask_pipeline cards whose subject is ratified/rejected/closed/
  gone (`retired_stale`, resolved_by named). Deciding a det or
  ask card settles its pending duplicate twins
  (`resolved_by=duplicate_of_decided`).
- **Decidable**: `ask_pipeline` decide handler routes the verdict
  to the subject — structure accept/reject via `decide_structure`,
  commitment-date accept sets `due_date` + clears uncertainty with
  provenance, not_quite/dismiss defers. Subject already decided
  elsewhere closes the card cleanly (no resurrect, no 409).
  Legacy subjectless cards close on the verdict record alone.
  New choice ids are accept/not_quite/reject (labels Yes/Not
  quite/No); legacy yes/no ids alias both ways.
- **Idempotent decide**: re-posting the recorded outcome, or any
  decision on an auto-retired card (dismissed, no owner verdict
  row), is a no-op success. A conflicting owner verdict still
  409s (existing contract/test preserved).
- **Planner**: legacy ask_pipeline claim titles
  ("<label> is a real <kind> in your life", our own template)
  recover proposal identity and group with the det/LLM card.
- No ask cap reintroduced; EA ranking/front10/waiting/suppressed
  untouched. Volume falls because duplicates are not minted and
  undecidable cards cannot squat in the front, not because asks
  are rationed.

## Tests (targeted, sibling venv python)

- New `test_megaloop_ed_ask_volume.py`: **7 passed** — generation
  skips already-asked subject (1 skipped/1 created, subject +
  choice ids stamped), retires decided-subject card, decide
  routes to structure (legacy yes/no card, accept tap), already-
  ratified subject closes clean, commitment-date yes sets date,
  det decide settles twin + idempotent re-posts + conflicting
  verdict still raises, legacy card groups with det card.
- Neighbours: EA + DP + BU ask-generation + context/inbox choices
  + DW **22 passed**; integration-28 + DG **passed** in a batch
  with AB (15 passed, 1 failed).
- AB `test_provisional_safety_...` fails identically on base
  `56c3169` (verified by stash) — pre-existing, not ED.
- `git diff --check` clean. Ruff not in borrowed venv, not run.

## Residuals / re-measure

- c28 re-smoke should show: ask_pipeline 409s 0, card volume back
  toward det+LLM-only levels, front slots spent on decidable
  cards (admin median is the verdict, not claimed here).
- Model_layer decide still doesn't settle det twins by label
  (EA grouping covers presentation; member settles on its own
  decide or generation sweep for ask twins only).
- Commitment-date reject leaves uncertainty for the obligation
  surface; no date is invented.
