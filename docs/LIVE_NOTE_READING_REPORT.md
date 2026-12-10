# Live note-reading evaluation

**Run date:** 2026-10-22 (America/Vancouver)
**Model:** `openai/dots-studio/dots-3-note-preview:free` via Hack Club AI
**Reader version:** 3, prompt version 5
**Command:**

```bash
cd server
LIFELOG_RUN_LIVE_TESTS=1 uv run pytest tests/test_note_reading_live.py -m live -v
```

Machine-readable output: [`server/evaluations/note_reading/live/last_run.json`](../server/evaluations/note_reading/live/last_run.json)
and [`last_run.md`](../server/evaluations/note_reading/live/last_run.md).

## Final run

The note was a synthetic, messy, self-correcting voice-style note. The model
produced 4 grounded observations and 4 claims. Every quote resolved to an exact
source span; no proposed quote was dropped.

| Check | Result |
| --- | --- |
| Expected concepts noticed | 6 of 6 |
| Unsupported claims (invented temporal detail) | 0 |
| Incorrect corrections | 0 |
| Duplicate observations | 0 |
| Duplicate commitments | 0 |
| Invented consequential tasks | 0 |
| Unnecessary interruptions | 0 |
| Deadline correction applied to the right commitment | yes, to Friday |
| Reported attribution preserved | `teacher`; `user_confirmed = false` |

The model recorded the satellite-antenna idea, the computer-engineering and
cybersecurity interests, the teacher-reported chemistry-lab correction, the
homework-after-school experiment, and the exam timing without turning the ideas
into tasks. The original chemistry-lab commitment remained the only
commitment, and its deadline moved to the expected Friday.

## A finding the report caught before the final run

The first live run (prompt 4) exposed a real failure mode. The model returned a
correction whose quote was only the denial, "the chemistry lab isn't actually due
tomorrow", with `time_expression: "tomorrow"`. The pipeline applied that as a
correction and wrote the denied date back to the commitment. The evaluation
report flagged that the expected deadline had not been updated.

Two fixes followed:

1. The deterministic reconciliation layer now rejects a negative correction that
   provides no replacement date, or whose "replacement" equals the existing
   deadline. It preserves the disagreement for review instead of writing the
   denied date back.
2. The prompt now requires a withdrawal-plus-replacement to be one observation,
   with `time_expression` set to the replacement time, not the denied old time.

Prompt 5 then produced the clean final run above. This is why the evaluation is
reported as findings, not only pass/fail.

## Confidence separation exercised by the run

The live claims persisted three distinct values:

- **Interpretation confidence:** the model's confidence that it read the quoted
  words correctly.
- **Evidence authority:** deterministic, from modality and attribution. Direct
  user statements are `direct_user`; teacher reports are
  `reported_third_party`; inferences are `model_inference`.
- **Conclusion confidence:** interpretation confidence multiplied by authority
  and modality weights. A reported claim is capped below a direct user claim.

Reconciliation now uses conclusion confidence, not interpretation confidence or
a blended grounding score, to decide whether a claim becomes accepted knowledge.
A correction that disagrees with a verified source record is preserved for
review rather than silently overwriting either side.

## What this run does not prove

This is one synthetic note and one model. It does not establish reliability
across a real personal archive, noisy transcription, multiple speakers,
long documents, or different providers. The live suite should be run again
against other notes and providers, and the real-life pilot remains a separate
gate. The model's claim that it understood this note is not evidence that
LifeLog understands a person's life.
