# FK — invented obligation: title evidence at source-obligation mint

Local/synthetic only, nothing pushed. Base `39119fa` (integration-33).
Gate **0/20 honest** — no sim, no panel, targeted tests only.

Board: FK kills the c33 invented quarterly report at mint — source-
obligation titles must cite their span (majority + numbers), recurrence
words need recurrence evidence or are stripped; legitimate recurring
titles keep their cadence; gate 0/20.

## Trace: why EK's title-evidence never saw it

c33 evidence (`megaloop/sim/runs/smoke-candidate-2026-12-27-39119fa-*`):
shared seed7 p1+p2 and typical p2 each carry "Submit invented quarterly
report" as a **planned, user_confirmed, dateless** commitment
(`source: confirmed_source`). The minting path is not bn_extraction:

1. Reader standin appends the invented title on a borrowed real quote
   (shared p2: "Reminder: Prepare union bargaining notes 1 is due
   2027-01-09"; typical p2: the lemon-juice note), confidence 0.92.
2. `review_source_obligation_claim` minted a `source_obligation` card
   unconditionally — no title-vs-quote check at mint.
3. Title grounding existed only in the preview as a **bulk-accept
   blocker** (`title_ungrounded`); single accept stayed open by design.
4. The typical/shared actor accepted singly (gate_outcomes blockers
   `[no_due_date, title_ungrounded]`, score 0.92) →
   `confirm_source_obligation` → planned commitment. Present since c28
   because this lane was never gated; EK gated
   `obligation_extraction.gate_proposals`, which this path never calls,
   and EK's report mislabelled the residual as pre-existing
   `confirmed_source` rather than tracing the card.

## Fix

- **Mint gate** (`inbox.review_source_obligation_claim`): title content
  tokens must cite the source span (quote + deadline_quote) — majority
  grounded (`_title_is_grounded`) and every distinguishing number
  present (EK rule). Wholly unevidenced → no card, gate-logged
  (`source_obligation_title_evidence/no_card`); the claim stays memory.
- **Recurrence strictness** (`textnorm.unevidenced_recurrence_tokens`,
  shared by both lanes): cadence tokens (quarterly/monthly/weekly/
  daily/annual/every/recurring/…) need their own evidence in the span —
  the cadence word, a synonym cadence, or every/each + period noun
  ("every quarter" evidences "quarterly"; bare "due this month" does
  not evidence "monthly"). Majority grounding no longer smuggles
  "quarterly" in on submit/report. Unevidenced cadence on an otherwise
  evidenced title is **stripped** (`unevidenced_recurrence_stripped`
  surface flag, original kept on the claim), never presented; the
  evidenced remainder cards/commits on its merits.
- **bn lane** (`obligation_extraction.gate_proposals`): same strip
  before EK's title-evidence check, same flag.
- **Preview**: legacy pending cards with unevidenced recurrence get
  `recurrence_unevidenced` flag+blocker (bulk-blocked, visible).
- **Abstention judge**: no new hint minted inside the gate — that would
  double-nag and lie about tracked_count. Downstream
  `surface_abstention_for_scope` already runs per capture, and
  `uncovered_obligation_lines` already refuses to let a hallucinated
  title cover the real line, so the borrowed-quote obligation surfaces
  as a coverage hint (or is covered by its own real proposal). The
  invented title itself is never named on any ask surface.

Behaviour change, deliberate: `test_loop_c1_ocr` hallucinated-title
test now asserts no card mints (was: card surfaces, bulk-blocked).
Owner agency preserved via manual entry / coverage rescue, not via
accepting an invented title.

## Tests (targeted, borrowed venv `mega-impl-ah/server/.venv`, serial)

New `test_megaloop_fk_invented_obligation.py` (5, 3 red first):
c33-shape invented quarterly mints no card; invented recurrence
stripped from evidenced title (card + claim title + flag); legitimate
recurring keeps cadence (verbatim quarterly and every-quarter shapes);
bn invented recurrence stripped, bn legitimate recurring unchanged.

Neighbours: FK+EK+loop_c1_ocr 29 passed + 1 updated test (the
deliberate behaviour change above, re-run green with FK: 6 passed);
bn+EC+email/calendar+inbox_trust **37 passed**;
context/inbox+EX+EO+AJ **22 passed**. No full suite, no sim, gate 0/20.

## Smoke must prove (manager sequences; not run here)

Hallucinated/stranger back to 0 in shared/typical (quarterly report
gone, not renamed); legitimate dated obligations and recurring-title
obligations (quarterly tax instalment shape) still card/commit;
coverage/abstention counts not inflated by the no-mint path.
