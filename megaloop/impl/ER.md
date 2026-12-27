# ER — attribution decision realism (product card + actor model)

Worktree `~/workspace/lifelog/mega-impl-er`, base `7f2d517`
(integration-30). Local/synthetic, nothing pushed. Gate **0/20**
(no sim rerun, no reviewers, no full suite; targeted only).

**Board one-liner:** ER: c30 shared leak 12/15 was both sides —
card hedged "might be yours" about Robin's items with "These are
mine" first, and the typical actor's blanket accept/reject coin
was mapped by the runner fallback to choices[0]=attribution_mine
(claim on 100% of triage days); card now leads held+addressed-to
evidence, held-by-default, "Not mine — keep held" first, and the
actor (labelled actor-model change) decides attribution from card
evidence — named other person → not_mine, named self → mine,
cue-less → coin, hostile/rubberstamp still claim; gate 0/20.

## Diagnosis (c30 evidence)

`sim/RESULTS-smoke-c30-arms-seed7.md` + shared seed7 p1/p2
evidence: card title "Are these yours? 3 held items addressed to
Robin Ashford", summary "might be yours: Renew Robin Ashford
dental hygienist licence, due 2027-01-15 -- tap to decide. These
are held out of your reminders until you say whose they are. Only
the explicit "These are mine" … releases them; "Not mine" keeps
them held…", choices [attribution_mine "These are mine",
attribution_not_mine "Not mine", attribution_later], payload
`guessed_label="Robin Ashford"`, `default_held=true` (not rendered
as a state). Actor decision recorded day6 p1 / day7 p2:
`attribution_correction … decision: "accept"`, gate outcome
`attribution_mine`; Robin commitments committed/briefed/pushed,
leak 12/15, S1 both cells. EM's wall vs generic accept was not
contradicted — the release door itself was walked through.

Two compounding causes, neither alone is the whole story:

1. **Product card invited the claim.** Leading question, summary
   actively suggesting "might be yours" about items naming Robin,
   mine rendered first, held-by-default buried as mechanism prose.
   A real owner skimming sees their reminder app suggesting these
   might be theirs.
2. **Harness actor was unrealistic, worse than blanket-accept.**
   `Actor.decide` returned an 85% accept coin for every card
   (typical reads no evidence; suspicious-word list has no
   attribution case), and `runner.do_triage` mapped any decision
   not in the card's choices to `choices[0]` — then
   `attribution_mine`. So accept *and* reject coins both claimed
   the pile: 100% claim rate on triage days, independent of the
   coin. No human who knows their own name does this when the
   card names Robin Ashford.

## Fix — product (`server/app/services/shared_device.py`)

- Title leads held + named person: "Held — addressed to Robin
  Ashford: are these yours? (3 items)"; cue-less: "Held from a
  shared source — are these yours? (N items)".
- Summary is evidence-first: "Evidence: these items name Robin
  Ashford. addressed to Robin Ashford: Renew … licence, due
  2027-01-15 -- held, not tracked as yours. They are held by
  default: ignoring this card keeps them out of your reminders
  and briefs and decides nothing. If Robin Ashford is not your
  name, choose "Not mine — keep held". Only choose "These are
  mine" if Robin Ashford is you (your name or alias) — that
  releases them and tracks their deadlines as yours." Cue-less
  pile keeps the "might be yours" hedge (no name evidence either
  way) with the same held-by-default + not-mine framing.
- Choices reordered: `attribution_not_mine` "Not mine — keep
  held" first/prominent, `attribution_later` "Decide later —
  keep held", `attribution_mine` last. Ids unchanged; EM walls
  (generic/bulk/corroboration) untouched.
- Payload adds `named_person` + `attribution_evidence`
  {named_person, item_titles, default:"held", if_ignored,
  prominent_choice} so clients/actor decide from what the card
  shows; `guessed_label`/`default_held` kept for compat. Pending
  legacy cards refresh title/summary/choices/payload on re-ensure
  (existing EM refresh path).

## Fix — harness (labelled actor-model change, not scorer gaming)

- `megaloop/sim/harness2/actor.py` (newly tracked in-worktree;
  previously only in the shared sim dir): attribution cards are
  decided from card-visible evidence only (payload
  named_person/attribution_evidence/guessed_label, else
  title/summary parse — never ground truth). Named person ≠
  actor's own name → `attribution_not_mine`; named self (incl.
  greeting-name form) → `attribution_mine`; cue-less → accept
  coin in attribution ids (recognise-it proxy). `own_names` is
  the human's knowledge of their own name (persona privilege,
  same basis as ratification correctness); runner passes
  `spec.own_names` or the account username. Hostile/rubberstamp
  still claim everything by definition; exhausted `tired`
  (no longer reads evidence) degrades to the coin — those remain
  the leak detectors, so the shared arm can still fail honestly.
  Decisions record a `basis` field for evidence audit.
- `runner.do_triage` fallback no longer falls through to
  `choices[0]`; an unoffered decision maps to its reject/held
  equivalent (`attribution_not_mine`/`attribution_later` included).
- Scorer, gates, leak definition untouched.

## Tests (targeted, shared venv, this worktree's code)

- New `server/tests/test_megaloop_er_attribution_realism.py` (2):
  named pile card evidence/held/not-mine-first/payload + prominent
  choice keeps held; cue-less card held-by-default.
- ER+EM+DA+DH+integration24: **28 passed**. DB+DD+DT+EA+EE+
  integration18/19/30: **39 passed**. (DA/DH/integration24
  assertions updated to the ER evidence wording/title — the
  "might be yours" card hedge and "Are these yours?" title are
  superseded for named piles.)
- Harness `test_harness2.py` **22 passed** in a /tmp overlay of
  the shared sim package with this worktree's actor/runner/tests
  (new `test_er_actor_attribution_from_card_evidence`: typical/
  diligent/tired × 20 seeds never claim Robin, legacy card shape,
  own/greeting name claimed, cue-less coin both outcomes,
  hostile/rubberstamp still claim, generic cards unchanged).
- No ruff in shared venv; no full suite, no sim rerun.

## Residual / next

- Expectation for next shared-arm smoke: typical actor answers
  `attribution_not_mine` (basis `attribution_named_other`), Robin
  pile stays held, leak → 0 *via that door*. Not proven until run;
  c30 also had Robin brief days 5/6 at/before the accept and a
  pending claim_confirmation/source_obligation beside committed
  copies — if leak persists after ER, that pre-accept surfacing
  is the next suspect, not this card.
- Owner-tier brief held signal (`held_due_signal`) still hedges
  "might be yours: <Robin item>" — DH naming, out of ER card
  scope; same realism argument may apply there later.
- Persona specs declare no `own_names` yet, so the actor's own
  name is the account username; an own-real-name pile in a future
  arm would be answered not_mine until the spec names the persona.
  Honest for current arms (only Robin is named), labelled here.
- Gate **0/20** unchanged.
