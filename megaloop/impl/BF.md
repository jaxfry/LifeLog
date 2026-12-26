# BF — LLM nightly inference layer (implementation)

2026-12-26. Worktree `mega-impl-bf` @694216d, local/synthetic, no push.
Evidence: BB arm A real-LLM QA 9/9, halluc 0, proposed precision
.42–.60 vs pipeline .17–.28 (CLOSENESS.md); BE hybrid design.
Architecture landed: **T0 deterministic filter/walls/brief/push +
T1 LLM nightly proposes + deterministic validator gates + user ratifies.**

## What shipped

- `server/app/services/model_layer.py` (new):
  - **Evidence packet builder** `build_evidence_packet`: scoped to one
    subject partition (self = None), fail-closed pre-egress — sealed/
    revoked/ended/pending partitions and out-of-scope subjects never
    enter; sensitive categories (existing `sensitive_category_for`
    screen + explicit tag) blocked for remote models; email/phone/
    account/long-number redaction; snippet/item caps; stable citable
    refs `e0001…` mapped to source refs; exclusion counts (no content);
    packet hash. Candidate evidence refs are re-resolved through the
    kept set, so a sealed ref cannot ride in via a T0 candidate.
  - **Deterministic demotion**: `candidates_from_deterministic` turns
    pipeline structures into candidate hints (kind/label/stats/refs)
    for the model to adjudicate or reject — pipeline kept for recall,
    no longer the labeller/proposer of record.
  - **Model client abstraction**: `ModelClient` protocol;
    `FakeModelClient` (scripted, tests), `StubModelClient` (abstains,
    safe default), `DeepSeekModelClient` + `DeepSeekConfig` from
    settings (`DEEPSEEK_API_KEY/BASE_URL/MODEL=deepseek-flash`, added
    to `app/core/config.py`). No key → `ModelUnavailable`, no network;
    httpx imported only inside the real call. Prompt (`bf-nightly-v1`)
    delimits evidence as data, demands JSON schema, confidence words,
    abstention, no person-merging, corrections respected.
  - **Parser + validator** `parse_proposals`/`validate_proposals`
    (quote-or-demote): hallucinated or missing evidence refs →
    **rejected**; label with no token quoted in its cited evidence →
    demoted; numeric confidence → demoted (words only:
    certain/likely/possible/guessing); bad kind/duplicate handled;
    abstentions first-class (recorded, never cards); `merge_of` and
    `severity=S1` → `user_only` consequential cards, never
    model-decided; nothing auto-applies (`auto_apply: False`).
  - **Nightly run** `run_nightly`: egress ledger row
    (`AgentAuditEvent action=model_egress`) written *before* the call —
    purpose/provider/model/prompt+packet hash/bytes/item counts/
    exclusions, content-free. Validated proposals land as pending
    `ReviewItem kind=inferred_structure` ratification cards with
    model/prompt/packet snapshot + token counts, charged to the one
    ask ledger (`check_and_record_ask`, batch = one charge,
    merge/S1 = merge_split class); over-budget cards get
    `ask_deferred` (invisible, not dropped). Idempotent per packet
    hash + kind + label.
  - **Correction ledger feedback**: `collect_corrections` reads decided
    inferred-structure cards (kind/label/verdict) into the next packet,
    re-screened/redacted pre-egress.
  - **Model-down**: provider/parse failure → durable `model_queue`
    audit row with reason + retry time, zero cards, no silent drop;
    `interpretation_status` gives pending count + stale banner
    ("Interpretation paused, N pending; structure may be stale")
    after 48h without a successful run. T0 surfaces untouched.

## Tests

`server/tests/test_model_layer_bf.py` — 7 passed (91s under swarm
load): sealed/other-subject/sensitive canaries never in packet,
redaction, scoped-packet wall inversion; hallucinated refs rejected,
uncited label + numeric confidence demoted, person-merge/S1 user-only,
abstention recorded; candidate sealed-ref stripping; DeepSeek
no-key = unavailable without network; nightly cards + ask-ledger
charge + content-free egress row + idempotent re-run + correction
feedback; model-down queue + stale banner; stub abstains.

## Not done / next

- No scheduler/worker wiring or evidence-source adapter yet: callers
  must supply `EvidenceItem`s from captures/events (subject_id +
  partition_state from subjects.py) and invoke `run_nightly` in the
  off-peak window (BE: ≥02:30 PST). Brief/meter surfaces should read
  `interpretation_status` for the banner.
- No live DeepSeek call (no keys in loop; BE pricing/retention
  unverified — remote egress stays non-sensitive-only until verified).
  Next proof: arm-A packs against the real cheap model, measure
  precision gap vs frontier agent-as-model.
- Ask-ledger batching charges once per packet; per-card surfacing
  order/budget interplay with existing structure asks untested beyond
  the single-batch case.
