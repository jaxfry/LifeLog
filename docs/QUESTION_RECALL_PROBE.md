# Can LifeLog connect a saved question with a later note?

12 December 2026 · Diagnostic supplement to [Where LifeLog should invest next](LIFELOG_NEXT_STEPS.md)

## Method

I used the local working tree based on `9eab7d2` with uncommitted changes. The [matcher](../server/app/services/question_recall.py) changed during the study. The 20 diagnostic results were identical for Git blob hashes `8fe7d8f6ecac5e57af967553600a0e01d39cb441` and `adc2eff4db7de49091b2fbd66a304f47fa8431b9`. Each example used a fresh isolated SQLite fixture and a test user. I used no private history or live model.

The [existing question tests](../server/tests/test_question_recall.py) and [return tests](../server/tests/test_return_experience.py) passed, 17 in total. I separately recorded 16 pairs and four timing cases with a temporary pytest harness. Its assertions checked API responses and the identity of returned quotes. The labels below are my judgments. A completed run does not mean every response was useful.

**Direct** means the passage supplies an answer as reported, even when confirmation would require another source. **Shown** means the unscoped question-links API for Today returned this pair. It presents possibilities and does not certify an answer. A passage about a cancellation or a missing key may still be useful context, despite supplying no new time or location. The distinction matters when choosing a label for the user.

## Paired notes

| # | Question | Later note | Direct | Shown |
| --- | --- | --- | --- | --- |
| 1 | Where did I put the spare mailbox key? | I tucked the spare mailbox key inside the blue tea tin. | Yes | Yes |
| 2 | Where did I put the spare mailbox key? | I stashed the extra letterbox key in the blue tin. | Yes | No |
| 3 | Where did I put the spare mailbox key? | I bought a spare mailbox key at the hardware store. | No | Yes |
| 4 | When is the chemistry lab report due? | The chemistry lab report is due Friday. | Yes | Yes |
| 5 | When is the chemistry lab report due? | Chemistry lab report deadline extended to Friday. | Yes | No |
| 6 | When is the chemistry lab report due? | We discussed the chemistry lab report due date on Monday. | No | Yes |
| 7 | When is the chemistry lab report due? | The chemistry lab report might be due Friday. | No | No |
| 8 | What did we decide about the balcony prototype? | We agreed to build the balcony prototype in cedar. | Yes | No |
| 9 | Who has the cabin keys? | We talked about the cabin keys over lunch. | No | Yes |
| 10 | Who has the cabin keys? | Nina has the cabin keys. | Yes | Yes |
| 11 | How many prints do we need for the gallery? | The gallery requires six prints. | Yes | No |
| 12 | When is the robotics induction? | The robotics induction was cancelled on Friday. | No | No |
| 13 | Did I submit the biology essay? | I submitted the biology essay yesterday. | Yes | No |
| 14 | Where is the spare mailbox key? | Maybe the spare mailbox key is in the blue tin. | No | No |
| 15 | When is the robotics induction? | Robotics induction starts Thursday at 10:30. | Yes | Yes |
| 16 | Where is the spare mailbox key? | The spare mailbox key is missing from its hook by the door. | No | Yes |

I selected the examples after reading the matcher to expose behavior around synonyms, uncertainty, word overlap, unsupported question forms and answer types. The set includes an existing positive control. No population-level estimate should be derived from these counts. Keep these cases for diagnosis and use fresh examples for evaluation.

## Timing checks

| Setup | Today pairs | Pairs on question detail |
| --- | ---: | ---: |
| Old question, then exact answer today | 1 | 1 |
| Same with 63 intervening question captures | 1 | 1 |
| Same with 64 intervening question captures | 0 | 1 |
| Old answer, then new exact question today | 0 | 1 |

The service considers up to 64 recent question-containing captures for passive discovery, and a 14-day candidate arrival window on Today. Opening the question directly can retrieve older evidence. The bounded windows are useful for cost control. The product question is whether a new answer should find an older question without requiring the user to remember it.

## Reproduction

From the server directory, run the existing checks with `uv run pytest tests/test_question_recall.py tests/test_return_experience.py -q`. For the additional cases use the project's test fixtures with the default isolated SQLite configuration. Each parameterized case starts clean.

1. Use the [note helper](../server/tests/test_return_experience.py) to post the question and then the later note to `/api/v1/input` in America/Vancouver time. With the same mock owner call `GET /api/v1/experience/question-links` without parameters. Record whether the returned items include the question and exact quote. Repeat with a new fixture for every row.
2. For the first three timing checks, use pair 1. Set the first capture's creation and capture time to 2024-01-01 UTC. Insert 0, 63 or 64 owner-scoped note captures dated 2025-01-01 UTC with text `When is the garden tour N?` for successive integers starting at zero. Commit, post the answer and read both the unfiltered endpoint and the same endpoint with `capture_id` set to the original question ID.
3. For the last check post the answer first, backdate it to 2024-01-01 UTC, commit and post the question today. Repeat both reads.

These checks cover a single API path. They do not measure what a person notices on screen, whether a worker later produces a different interpretation, or whether another assistant tool can retrieve the right answer.
