# EY — ask pile + doubling at restored structure volume

Local/synthetic only, nothing pushed. Base `c1531e4`
(integration-32). Gate **0/20 honest** — no sim rerun, targeted
tests + c32 evidence analysis only (D7 diet).

Board: EY converges the ask pile without capping it — one card
per merge cluster (minting + planner), ratified-twin proposals
demoted not re-asked, model cards no longer auto-dismissed by
the det sweep, evidence strength ranks asks; gate 0/20.

## Diagnosis (c32 evidence, all cells)

Structure volume restored (ratified typ 16/9) and the pile
returned as pairwise duplicates, not distinct questions:

- **Merge cards are pairwise per variant.** Typ p1 pending 17 =
  structure_merge 7 + entity_merge 1 + inferred 5 + missed 4;
  "Coding Club" (3 ratified rows: routine bare/windowed +
  project) sits in 4 cards — 3 pairwise structure pairs plus
  an entity_merge twin of one pair (entity ids vs structure
  ids, same labels). Ign p4: 9 merge cards = Hartman cluster 4
  + Willow Creek cluster 4 + 1. Shared p2: 4 merge cards, all
  identical-label pairs ("Sunshine Daycare" = itself, Nurses
  Lounge x2). Merge cards carry no expiry; each new variant
  minted pairs against every existing variant.
- **Proposal card beside its own merge card.** Anime Lounge
  proposed twin (conf .561) pending beside Anime=Anime merge
  card; Nurses Lounge likewise shared p2. Same subject, two
  cards, different kinds.
- **Ratified twin re-proposed.** Near-duplicate marking ran
  live-vs-live only, so a re-detected twin of a ratified
  structure proposed fresh (Anime Lounge proposed beside
  ratified; identical kind+label rows x2 typ p1, x3 shared p2).
  That is duplicate_proposals (typ 5/1, shared 4/7) and
  proposed-precision drag (.087/.143 typ) in one mechanism.
- **Model cards churned undecided.** model_layer cards
  dismissed 13/13 typ, 15/11 shared, 14/12 ign — decided next
  day even for the ignorer. Cause: `surface_proposals` sweep
  dismisses pending inferred_structure cards whose source_id
  is not a proposed structure; model source_ids never are.
  Cards minted, auto-dismissed, re-minted as variants
  ("Westbrook Secondary" role/place/routine variants,
  "Aunt Rosa"/"Rosa Alvarez"/"Monthly call with Aunt Rosa").
  Claim_confirmation likewise 11/11/11 dismissed (reminder
  restatements; not EY scope, EX-adjacent).
- **Evidence strength invisible to ranking.** Model cards
  confidence=None and merge cards similarity ignored both
  ranked neutral 0.5; "possible" 1-ref proposals and sim-0.5
  same-label merge pairs ranked like certain/contained ones.
  Low-value pending typ p1: 3 det proposals conf .56-.61 +
  2 model cards; ignorer front 10 holds conf .52-.65 variants
  of one subject (Willow Creek Parents x5, Acme x3).
- **Stale/superseded not retired:** merge sides candidate/
  proposed whose proposal was superseded by a ratified twin;
  model label twin ratified under a shifted kind (role vs
  education) not suppressed (exact kind+label only).

## Fix (convergence/batching/retirement/ranking, never a cap)

- `merge_adjudication.py`: one card per merge cluster at
  minting. A pair sharing a side id or the unordered label
  pair with a pending merge card is accounted on the owning
  card (`cluster_pairs`), not minted; candidate generation
  skips asked sides/clustered pairs (no nightly re-adjudication
  spend). Deciding the owner re-opens the next pair next
  nightly — sequential batching. Same in entity suggest
  (`inbox.py`, incl. uniform left/right side payload) and the
  life-area duplicate card (`inference.py`).
- `ask_quality.py` planner: merge-cluster batching for cards
  already pending (union over side ids + label pair across
  kinds; proposal card for a merge side joins its cluster),
  same-label subject batching across proposal kinds, members
  individually decidable. Ranking reads evidence strength:
  confidence_word, evidence_refs count, merge similarity /
  adjudication word; model structure_kind unlock parity;
  cluster cards unlock their converged pairs.
- `inference.py`: ratified rows are near-duplicate keepers;
  weaker live twin marked `merge_candidate` (keeper_state
  ratified) and demoted proposed→candidate, held tentative in
  `_proposed_or_candidate` until adjudicated different. Merge
  question stays user-decided; silence merges nothing.
  Surface sweep no longer dismisses model_layer cards.
- `ask_suppression.py`: model card whose exact label twin was
  ratified/rejected under any kind suppresses as already_*.
- `model_layer.py`: "possible" variant rephrasing an
  already-asked subject (token containment) demoted accounted
  (`already_known_subject`); likely/certain still card.

Push budget untouched (no push code changed); Inbox uncapped;
attribution/named-S1 front+never-suppressed unchanged.

## Tests (targeted, borrowed venv serial)

- New `test_megaloop_ey_ask_pile.py` (10, red first): cluster
  one card/5 members decidable, label batching across kinds,
  evidence ranking, 40 distinct subjects all ask accounted
  (uncapped), mint convergence + candidate skip, entity twin
  not minted, ratified twin demoted, model card survives
  sweep, label-twin suppression, weak variant demoted while
  distinct likely cards. **10 passed.**
- Neighbors: EA/DP/EE/EO/BO **38 passed**; BF/entity/context/
  DG/ED/BW 48 passed + 2 failed (DG attribution-title stale,
  verified failing at base c1531e4; entity pairwise-mint test
  updated to EY cluster contract); entity-cluster + ratification
  + AB + CA push accounting + integration24 **51 passed**;
  inference wiring/precision **23 passed**. Ruff: no new
  errors (3 pre-existing at base). `git diff --check` clean.

## Residuals / c33 must-prove

- Pending down: typ p1 merge pending 8→cluster-sequential
  (≤3 clusters), front cards merge-cluster batched; shared
  p2 pending 14 down; ignorer waiting down. Doubling down:
  duplicate proposals (ratified twins demoted) and duplicate
  cards (cluster minting + model churn ended). Ratified held
  (16/9 territory, ES path untouched; model cards now live to
  be decided may add ratifications or honest pending — watch
  model pending count, it must not become the new pile;
  label-twin suppression + weak-variant demote are the gates).
  Proposed precision up (twin proposals out of proposed).
  Push S1/warranted and brief 1.0 held; claim_confirmation
  churn (11/cell) remains for EX/closure lane.
