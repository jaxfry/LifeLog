# Assistant budget failure during the web pilot

## Reproduction

A broad current-work question exhausted the eight-call tool budget. Pydantic AI checks an entire proposed parallel batch before execution; an oversized batch raises `UsageLimitExceeded` rather than partially running it. LifeLog allowed that exception to become a generic “AI service unavailable” response, losing the evidence already retrieved. See [Pydantic AI's usage-limit contract](https://ai.pydantic.dev/agent/#usage-limits).

An isolated live reproduction also hit the 32,000-token limit. Repeated requests included the large tool catalog and accumulated search results. Increasing the tool limit would not address that cause.

## Correction

- Keep eight tool calls, twelve requests and 32,000 total tokens.
- Use the existing query planner to offer a small relevant tool set for straightforward current-work questions. Mixed analytical, historical or conflicting questions retain the broader catalog. This is a retrieval hint, not a permission grant or a new memory subsystem.
- Request sequential function calls from compatible providers and bound each assistant search to eight hits (six by default).
- Hide tools when their budget is used, reserving requests for an answer and citation repairs.
- If a hard request, token or tool limit is still reached, return an explicitly partial response using only evidence already returned through the owner/policy-scoped tools. Do not reset the budget, execute a blocked batch or make an additional provider request. Show human-readable claim statements rather than projection JSON.
- Include `retrieval.incomplete` and `retrieval.limitation` in API responses. Account for measured provider tokens even on budget-limited partial results.

## Verification

Three initial regression probes failed with the original usage-limit exception before implementation. Coverage now includes tool-budget finalization, oversized initial/subsequent batches, request/token boundaries, incomplete API responses, selective tool preparation and readable partial excerpts.

The non-live backend suite passes: 428 passed, 5 skipped, 3 live cases deselected. Backend lint passes. A live run with the configured provider and enabled School composition completed the original question with citations: seven tool calls, six requests, 23,772 input tokens and 2,018 output tokens, approximately 43 seconds. Verification recorded provider accounting without adding a conversation or creating commitments.

A database/storage/Redis backup was taken before deploying. There is no schema migration or database reset.

## Limits

A completed test run does not guarantee every model response will finish within budget. Complex questions may still return an explicitly partial answer. Provider outages, citation-validation failures and timeouts remain distinct possible failures. This fix does not automatically turn obligations interpreted from a note into workload items.
