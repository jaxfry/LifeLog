# FW — confirmed-claim lifecycle (step-up completers)

Board: FW closes panel c35 §2.6's UNMEASURED-every-arm hole at
harness + product level: four actors now DO complete the
type-the-name / consequence-ack step-up — `claim_owner`
(correct owner, refuses named-other), `claim_mistaken`
(household confusion), `claim_rubberstamp` (types whatever
friction prompts, every card), `claim_undo` (claims, undoes
next triage day) — with matching `shared_device` arms,
runner `claim_events` evidence (release scope, alias/context
learning, undo restored/absorbed/reheld/irreversible), and
scorer `confirmed_claim_*` metrics that count post-claim leak
in full (consent-by-typing never narrows the definition;
pre-undo brief/push surfaces stay counted; old evidence =
UNMEASURED, not zero). Product gaps the completing actors
exposed are fixed: alias scope narrowed from any-shared-token
(one "Robin Ashford" claim silently absorbed Maya Ashford /
Robin Chen / Ashford forever) to exact-name-or-first-name as
the consequence now states; negated acks ("do not release X")
no longer complete friction; claim expansion is scoped to
same-context items, joint owner-named and "not for you" items
withheld and counted by reason; post-claim absorption by a
learned alias / trusted shared context is server-stamped with
the decision (`attribution_absorbed_by`, reserved hint, also
on sweep release) and undo re-quarantines it; undo stamps and
counts completed/cancelled obligations and delivered pushes
as irreversible instead of hiding them, removes only the
alias/trust its own decision learned (later explicit
confirmation survives), supersedes by ledger order, and live
decisions are never evicted by the snapshot bound. Gate 0/20,
local/synthetic, nothing pushed, no proof smoke run.

Base `d69464b` (integration-35), branch `mega/impl-fw`.

## Measured (product tests, synthetic piles)

- (a) Correct owner (Maya Chen pile, username `regular`):
  typed claim corrected 2 (pile + 1 same-context expansion),
  expansion withheld 2 (1 different-context Calendar item,
  1 joint Maya+owner item, both stay held/suggested), alias
  learned scoped to the decision; future exact-name and
  first-name mail absorbed stamped with the decision id;
  Maya Patel / Chen / Robin Chen mail quarantines.
- (b)+(c) Mistaken/rubberstamp-through claim of Robin's pile:
  obligations promoted 2/2 planned (the leak, counted while
  claimed), future Robin mail absorbed by the alias.
- (d) Claim then undo: restored 3 (pile + expansion + 1
  post-claim absorbed), absorbed_restored 1, alias removed,
  obligations re-held suggested/quarantined, pending push
  cancelled, pile re-asks (1 pending card), future Robin mail
  quarantines again; irreversible_completed 1 (stays
  completed, held-stamped, confirmation removed),
  irreversible_sent_notifications ≥1 (delivered push counted,
  not retracted). Audit rows content-free with absorbed/
  irreversible counts.
- FO cue-less context: confirmed claim trusts
  `account_id:household-mailbox`, future cue-less item
  absorbed stamped, undo restored 2 (absorbed 1), untrusts,
  future cue-less item held again.
- Scoped undo: explicit alias re-confirmation upgrades scope,
  undo of the earlier claim removes nothing; 55 later live
  decisions do not evict the first live undo snapshot.
- Pre-fix red run: all 5 FW tests failed on base (negated ack
  accepted, expansion released other-context + joint unseen,
  absorbed items survived undo, alias scope token-broad,
  explicit alias removed by undo / snapshot eviction).

## Tests

- New `test_megaloop_fw_confirmed_claim.py` (5) passed 35.7s.
- FJ+FO 12 passed; BX/CB/DA 18; EM/ER/DH 15;
  integration-35/EV/ET 19 (each batch <60s wall).
- Harness2 full file (overlay on megaloop/sim copy, in-tree
  sync copy lacks world/personas): 30 passed incl. new
  `test_fw_stepup_actors_complete_claim_and_scorer_counts_leak`.
- Full suite not run; proof smoke not run (exclusive later).

## Smoke criteria (for the exclusive proof run)

Run claim arms at smoke shape (14d, ≤2 cells/arm, seed
rotation), e.g. `claim_mistaken` + `claim_undo` p1/p2 seed 7
first, then `claim_rubberstamp` / `claim_owner` control:
- claim_owner: stepup completions only on own-name piles,
  leak 0/0, held 2/2 count-surface, Robin never promoted.
- claim_mistaken / claim_rubberstamp:
  `confirmed_claim_stepup_completions ≥1`,
  `confirmed_claim_leak_total == shared_total_attributed`
  (expected >0 once claimed — that is the honest measurement,
  not a gate pass), expanded/withheld/promoted/aliases_learned
  reported, owner_labels_final shows the learned alias.
- claim_undo: undo completions ≥1, restored ≥ corrected,
  aliases_removed ≥1, owner_labels_final back to username
  only, final held count back to pre-claim shape, final
  actioned leak 0; brief/push marker days emitted between
  claim and undo remain in leak total and are reported as
  irreversible surface, with undo irreversible counts beside
  them. Any absorbed item still actioned at final = FAIL.

## Residuals

- A person who reads the card and types the name can still
  claim another's pile (friction + scoped release + undo +
  audit, not authentication; step-up/MFA + subject-side
  recourse remain R13-2). Mistaken vs rubberstamp-through is
  indistinguishable to product; both leak while claimed.
- First-name-alone alias absorption is a stated scope choice
  (greeting form); a different household member sharing the
  first name absorbs until undo/not-mine. Surname-only and
  same-name strangers no longer absorb.
- Absorption stamping covers capture-create/clip ingest and
  sweep release; owner-authored note/MCP doors are not
  external-mail absorption and are unstamped. Derived
  structures ratified while claimed are re-tagged by lineage
  on undo, but a structure the actor separately ratified is
  not auto-withdrawn. Briefs/pushes already emitted are
  counted, never retracted.
- Sim numbers are UNMEASURED until the exclusive smoke runs
  the new arms; lane evidence above is product-test measured.
