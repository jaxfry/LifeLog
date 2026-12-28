# GK — product ingest stamping + held pile facets (c37)

Branch `mega/impl-gk`, base `81e350b` (integration-37).
Local/synthetic, nothing pushed, privacy never weakens.
Gate **0/20 honest** — no proof smoke, no full suite;
targeted fixture tests only, each batch ≤2min.

**Board one-liner:** GK done: c37's two GD failures closed
product-side — (1) own collapse was an unstamped-adapter
artifact (adapter tax 0/brief 1.0 vs as-is/standard brief 0.0
8/8+steady): ingest now stamps server-derived provenance
(connected source identity/config always, paired-device id,
adapter account assertion, owner-authored; external
shared-unknown stays unstamped and GD-held), and the harness
own renderer stamps in standard shape as the adapter contract
(not a gift — pile/stranger stay unstamped, as-is fault strips
own stamps keeping the measured-cost reading); (2) leak FAIL
both readings (adapter 2/2, as-is 2/4 ratified Harborview/
Yoga despite held obligations): weak pile texture no longer
egresses into the model structure packet or seed labels, and
one held-pile-facet wall blocks naming/ratifying pile facets
on model-card mint, model-card accept, and deterministic
decide, with a sweep demoting/un-naming pre-wall ratified
facets. Claiming the pile lifts the wall; strong own evidence
exempts the owner's own facet.

## Diagnosis (GD.md, RESULTS c37A/B/C)

- c37A standard/typical/ignorer/shared/fresh/steady cells:
  brief named 0.0 in 8/8, push S1 0, obligations 0/0, held
  9–14/cell. c37B adapter arm same seed/personas: brief 1.0,
  push 2/2+4/4, warranted 1.0, silent 0. The discriminator is
  stamping, not the hold: product ingest discarded an
  unmarked connection's identity (only shared provenance
  landed), device clips carried no provenance hint, and the
  harness own renderer only stamped inside the adapter fault.
- c37B leak both readings is the structure channel: pile
  obligations held count-only (actioned 0), but Harborview
  Dental Studio + Sunrise Yoga Studio ratified. Mechanism:
  non-consequential weekly-update texture is weak-tagged (DT
  deterministic seeding wall holds), yet
  `collect_evidence_items` carried weak captures into the
  model nightly packet as ordinary self evidence; the model
  proposed the facets named and a generic accept ratified
  them. EM's wall knew only pending person names and
  quarantined source refs — a cue-less pile facet has neither.

## Design

### Ingest stamping (`shared_device.server_stamp_provenance`)

Server-derived from authenticated facts, stored as the
reserved `source_provenance` hint with `stamped_by` /
`stamp_channel` origin (client-echoed origin stripped):

| Arrival | Stamp |
|---|---|
| owner-connected source | connection identity + config always (own or shared); config wins over explicit claim, shared flags union, never clear |
| paired device | authenticated device id (+ adapter account assertion if riding it) |
| adapter assertion alone | account/calendar kept, `adapter_assertion` (FO/GD contract, own and shared symmetric) |
| owner-authored | `owner_authored` |
| external, none of above | **unstamped** — GD shared-unknown hold unchanged; source-app name asserts nothing |

Wired in `_new_capture` (clip/note/draft) and the note-event
bridge (`intake.preserve_note_event`, RawLog device/connection;
poller pseudo-device does not stamp). Channel taxonomy reads
the stamp origin (`paired_device`→own_device,
`connected_source`→connected_source), so GD/FO/DH behaviour is
unchanged for asserted channels and the hold is not relaxed.

### Harness alignment (adapter contract, not gift)

`faults.stamp_own_adapter_provenance` runs in `apply_faults`
for every shape except the as-is zero-provenance fault, which
strips own stamps (measured-cost reading preserved verbatim).
Own email/calendar clips stamp own-mailbox/own-calendar;
pile/stranger batches are added by faults afterwards and stay
unstamped (zero-prov/adversarial) or shared-stamped (FO).
Churn own clips stamp in the runner under the same rule;
evidence carries `ingest.own_adapter_stamped`. Adapter arm
now differs from standard only by the unstamped pile.
SMOKE-DESIGN §13 pre-registers standard/adapter/as-is gates.
Integration must sync in-tree harness → shared as usual
(not synced here; parallel lanes untouched).

### Held pile facets (`held_pile_facet_wall`)

One predicate, every door. Wall when: label names a
pending-attribution person (EM); pattern is
attribution_weak_only (DT); any source_ref lands in a held
(quarantined) or weak capture; or the label's subject tokens
appear in held/weak captures and in no strong owner capture
(pile is the only evidence the facet exists). Strong own
evidence exempts the owner's facet (their Yoga studio beside
the pile's); claiming the pile clears quarantine + weak tags
so the wall lifts exactly on the attribution decision.

- Packet: `EvidenceItem.attribution_weak` (weak captures,
  weak/shared-suspect events) drops count-only in
  `build_evidence_packet`; weak-only candidate seed labels
  strip pre-egress.
- Mint: model nightly demotes wall-hit proposals count-only,
  no named card.
- Decide: model-card accept and deterministic
  `decide_structure` ratify/choose/cluster/wrong-kind refuse
  with the wall reason; reject/defer stay open.
- Sweep: `demote_held_pile_facets` in `run_inference` +
  `surface_proposals` demotes candidate/proposed/ratified
  pile facets to candidate with the DT hold recorded and
  retires their pending named cards accounted
  (`held_pile_facet`) — a ratified pile facet is a live leak,
  retracted not grandfathered.

## Tests (targeted, borrowed ev venv; no smoke)

- New `server/tests/test_megaloop_gk_ingest_stamping.py`:
  **5 passed** (14.7s final): stamp taxonomy (external
  unstamped, adapter origin, shared connection cannot be
  cleared by own claim, device, owner-authored); standard
  shape (own stamped untaxed, pile unstamped held, texture
  weak, facet wall hits); connected/device/owner-authored
  stamps land via API; pile facets cannot ratify or name
  (packet exclusion + seed strip, model-card refuse,
  deterministic refuse, pre-wall ratified demote + card
  retire, strong-own-evidence exemption).
- Harness fixture (shared-tree overlay, in-tree files):
  **4 passed** (0.9s): GK standard shape, GD both readings,
  FO cueless, faults sample/apply.
- Neighbours, each batch ≤2min: GD+FO 14 passed + 1 channel-
  taxonomy failure fixed (device stamp reads own_device),
  re-run 2 passed; EM **3 passed**; model-layer BF
  **8 passed**; DT + integration-37 **7 passed**.
- `py_compile` clean; ruff on touched files: 5 pre-existing
  findings, none in GK lines.

## Smoke must-prove

Standard/typical/steady cells: `own_adapter_stamped > 0`,
brief/push named restored toward c36 (not 0.0), silent S1 0.
GD both readings: leak 0 **including ratified structures**
(Harborview/Yoga neither ratified nor named on cards),
held >0, adapter own untaxed, as-is own tax labelled
measured-cost. Shared/claim arms: own brief untaxed beside
held pile (c37B claim_owner .714/.882 should recover).
Cold/unratified egress unchanged (deterministic walls, weak
evidence excluded pre-egress).

## Residuals

- Adapter assertion alone still trusts the owner-authenticated
  adapter naming its account (the FO/GD contract); a shared
  account behind an adapter that asserts own, or behind a
  paired device, remains an adapter-provenance requirement.
- Facet wall label scan is capture-evidence based; a facet
  evidenced only by held events (no capture) with no source
  refs relies on packet exclusion + weak-only pattern holds.
- Demoted ratified facets keep their projection entity/
  life-area rows (state candidate, cards retired); entity
  cleanup on demote is not attempted here.
- MCP grant notes / account import captures do not stamp
  (grant/import auth is their assertion, as GD residual).
