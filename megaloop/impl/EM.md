# EM — shared attribution leak (smoke c29 arms seed7)

Worktree `~/workspace/lifelog/mega-impl-em`, base `47f2663`
(integration-29). Local/synthetic, nothing pushed. Gate **0/20**
(no sim/reviewers/full suite, per lane scope).

**Board one-liner:** EM: attribution is now an explicit distinct
choice (`attribution_mine/not_mine/later`, default held) — generic
accept can no longer release another person's pile, ratify their
structures, or commit their obligations on any door (single, bulk,
corroboration, model card, structure API), bulk excludes
quarantined work, and brief/push walls hold until owner
attribution; targeted 150 tests green, gate 0/20.

## Diagnosis (c29 shared seed7, leak 13/16 both cells)

Quarantine existed (5 marker cards/cell) and the typical actor
accepted through it, because every door spoke generic `accept`:

1. The attribution pile card's choices were `accept/reject/dismiss`
   ("These are mine"). Actor accept → `batch_correct(owner)` →
   Robin Ashford's captures released, her name learned as the
   owner's alias, held commitment promoted to planned, briefed
   days 10–13, pushed 4/3.
2. "Pay Robin Ashford car insurance premium" minted from a
   non-quarantined capture with no held flags, corroboration-
   tracked to planned and source-obligation-accepted — no wall
   keyed on the pending-attribution name in its title.
3. The Robin Ashford person structure ratified via
   `choose:person` (actor accept), and model-layer cards
   (Harborview/Sunrise, p2) ratified from quarantined-capture
   evidence with no attribution check.

Brief/push walls were flag/link-based, so once generic accept
cleared the flags, naming resumed everywhere.

## Fix

- **Distinct attribution decision** (`shared_device`):
  `ATTRIBUTION_CHOICES` = `attribution_mine` /
  `attribution_not_mine` / `attribution_later`, payload stamps
  `requires_explicit_attribution` + `default_held`; legacy pending
  cards get choices refreshed on re-ensure. Generic
  accept/reject/dismiss/yes/confirm on the pile card raises and
  leaves it pending/held; alias learning only follows
  `attribution_mine`. Ratification-surface right/wrong was already
  an explicit attribution door and is unchanged.
- **Pending-attribution name wall** (`shared_device`):
  `pending_attribution_labels` (guessed/actor/subject labels on
  quarantined non-explicit captures + pending pile cards) and
  `attribution_wall_label` (whole-name mention). While a name is
  undecided, work naming that person is other-person work.
- **Generic-accept wall** (`inbox.decide_review_item`, the choke
  point for single/bulk/corroboration): ratifying decisions
  (`accept/yes/ratify/confirm/choose:*/cluster_only/...`) on a
  card whose title/label names a pending-attribution person, or
  with a quarantined linked capture (incl. model-card
  `source_refs`), or a held commitment behind it, raise
  "Held for attribution" and stay pending. Reject/defer stay open.
  Same wall in `inference.decide_structure` (direct API door) and
  `model_layer.decide_model_card`.
- **Bulk excludes quarantined**: obligation preview gains the
  `attribution_quarantined` blocker (title names pending person or
  quarantined source capture), which bulk-accept,
  bulk-confirm-duplicates and corroboration all respect; bulk
  plan reports attribution cards as `attribution_quarantined`.
- **Brief/push walls**: `commitment_link_quarantined(..., title=)`
  now also quarantines a plain twin naming the pending person
  (flags or not); callers in commitments (reminder/push),
  escalation, subject brief, MCP brief, suggested-card minting and
  bulk expansion pass the title. `review_item_quarantined` walls
  cards naming the pending person for digest/brief/push.
  Held-due hedged owner signal still counts held rows (DH tiers
  unchanged); broadcast/grant/model stay count-only.

Release is exactly one door: `attribution_mine` (or explicit
correction/ratification right), after which the name leaves the
pending set and the same accept/ratify paths work — pinned by test.

## Tests

- New `server/tests/test_megaloop_em_attribution_leak.py` (3):
  generic decisions cannot release the pile (choices distinct,
  default held, alias not learned, bulk excludes); other-person
  obligation preview/bulk/single-accept walls, person-structure
  `choose:person` wall, model-card source-refs wall, plain-twin
  brief/push wall (`ensure_due_reminder` → None, no pending
  notice), then `attribution_mine` releases and ratification
  proceeds; `attribution_later` keeps held.
- Existing attribution tests updated to the explicit ids
  (DA, DB, DD, integration-18/19); DA held-acceptance test now
  pins raise + pending + held instead of close-and-hold.
- Targeted runs (shared venv python, this worktree's code):
  EM+DA+integration18/19+DB+DD 27 passed; BX/CB/DC/DH/DT/EA/EE/
  DE/DF/DP/DS/model-layer 79 passed; context/inbox-trust/
  inference-engine/wiring 44 passed. No full suite, no sim rerun.

## Residual / next

- Sim actor still speaks generic accept: on rerun it should fail
  to release the pile (card stays pending, leak → 0) — that is
  the c30 shared-arm check, not run here. If the actor is taught
  the distinct ids, it must choose `attribution_not_mine` for
  Robin on purpose; product no longer decides for it.
- A legitimate owner task naming a pending-attribution person
  ("Call Robin Ashford") is held until the attribution decision —
  conservative by design; deciding the pile unblocks it.
- Gate **0/20** unchanged.
