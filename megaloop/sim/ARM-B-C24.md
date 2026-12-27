# Arm-B packs, c24 personas p1–p4 (DQ protocol)

Agent-as-model inference measurement at c24 smoke scope. Workers are
**frontier agents = upper bound** for the cheap production model;
every number is labelled frontier. Cheap-model quality is measured
only by `--model-on cheap` cells (or the same pack/prompt through a
real cheap client) — never by relabelling a pack result.

## Scope

| Persona | c24 cell | Pack |
|---|---|---|
| p1-student | typical | arm B, 14d, seed 42 |
| p2-nurse | typical | arm B, 14d, seed 42 |
| p3-freelancer | ignorer | arm B, 14d, seed 42 |
| p4-parent | ignorer | arm B, 14d, seed 42 |

Arm B = L3 eventlog + L1 clusters + L2 cheap proposals + questions
(PROTOCOL.md §2). L2 provenance is the c24 cell's structures for that
persona (actor labelled above; ignorer L2 is not typical L2). L3/L1/
questions regenerate deterministically from harness2 world/render/
faults at 14d/seed 42 (`experimental/build_packs.py` logic with
DAYS=14; pack-build is a manager step in the shared tree, leakage
audit unchanged: no truth ids/aliases/decoy markers, worker never
reads `scoring/`, `sim/`, or another persona's pack).

## Run (manager spawns; depth-2 lanes cannot)

1. Build packs `packs-c24/<persona>/` + truth `scoring/` (scoring
   side only). Freeze candidate + pack hashes in the manifest.
2. One fresh worker per persona, pack files only, prompt =
   `harness2.model_on.arm_b_worker_prompt(persona)` (PROTOCOL §3 at
   14d). Workers run **in parallel with** the model-on cells, 10-min
   cap each; late/invalid = unmeasured that cycle, one re-ask max
   with the validation error quoted, inside budget only.
3. Validate before scoring:
   `model_on.validate_arm_b_response(resp, persona)` must return
   `[]` (schema = exactly what the scorer reads).
4. Score deterministic, no LLM judge:
   `python3 megaloop/experimental/scorer.py responses/<persona>.B.<worker>.json`
   (truth auto-resolved from `scoring/`; `--all responses/` for the
   set). Report per-kind F1, proposed precision, QA, wrong merges,
   decoy, citation validity, calibration by confidence word, token
   estimate — beside, never merged into, the cell's DJ named gates.
5. Label every table: `FRONTIER PACK (upper bound; cheap unmeasured
   by this number)`. The cheap comparison is the same personas'
   `--model-on cheap` cell structures/precision, or a cheap-client
   rerun of this exact prompt.

## Budget inside a ≤30-min smoke

Per arm-cycle: 2 model-on cells + that arm's 2 packs in parallel
(typical p1/p2, then ignorer p3/p4) fits SMOKE-DESIGN §7 unchanged.
All four packs in one cycle only if the manager parallelizes four
workers and records it; cells stay at two — scope never grows by
adding personas to a cell run.
