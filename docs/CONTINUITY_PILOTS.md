# Can I stop copying things between apps?

Start with a board full of deadlines. The useful outcome is being able to put
the phone away after one photo, then rely on the right dates days later. A
second client is useful only if it saves another lookup or catches a change
you would have missed.

## What counts as a useful result?

LifeLog helps you pick up where you left off. A photo can turn into a
deadline you choose to track. A conversation can answer an old question.
An ordinary afternoon with family can simply stay a memory. All three
belong to the same person and can be found again without setting up School.

## Try the photo workflow first

From `server/`, run the isolated examples with invented records.

```sh
SCHOOL_ENABLED=false uv run pytest -qs -m 'not live' tests/test_homework_photo.py tests/test_everyday_continuity.py tests/probes/context_investigation.py
uv run pytest -qs tests/test_wake_brief.py::test_solace_handoff_and_revocation
```

The [photo test](../server/tests/test_homework_photo.py) covers direct upload
and the iPhone draft, chunk, resume and verification endpoints. Two cases
use scripted model responses. A third simulates a provider outage and sends
an image with two printed deadlines through the local reader. It uses the
real Tesseract executable in the server image and substitutes text on hosts
without Tesseract. Each case accepts Chemistry, declines History,
checks the date and original photo link, and erases the photo. The assistant's
deadline tool and the workload view should agree about the accepted task.
A date without a time stays a date in the capture's timezone.

On iPhone, sign in through **Settings → Connect LifeLog** using a server
address reachable from the phone. Use **Capture → Camera** or **Choose
photos**. The latest import shows local preservation first. While that screen
is active, the app checks processing for about a minute after upload. Use
**Refresh status** or reopen the original in **Memories** later. If processing
fails, open the original, check any provider message and use **Retry processing**
after correcting the cause. Retrying may use model credits.

For a real trial, use a photo of two different assignments, one with a time
and one without. Save it without a caption. Open **Review suggestions** and compare the Inbox suggestions
with the photo, track only the ones you want and reopen the original from
the work item. Then ask LifeLog what's due. Check the answer against the
board, including anything missing. Keep the existing assignment list for
comparison. Record where you had to type a date, fix a mistake or look
elsewhere. Next, test a changed date and a repeated photo.

The full reader needs a vision model, background interpretation and a
running worker. If the vision service is unavailable, the Docker worker
can still read a single photo with local English OCR. Try a clear printed
line such as “Return camera due Friday at 3 PM”. The fallback offers up to
12 explicit due lines for review. It leaves interpretation incomplete so
you can retry later. It can miss handwriting, ambiguous dates, and complex
layouts. Review dates against the photo before accepting. The automated
test cannot establish real-world handwriting accuracy or phone delivery.
The Inbox choices here are **Track obligation** and **Keep as memory**.
Confirming a photo schedules a due reminder automatically, and erasing the
photo withdraws both the auto-created task and its pending reminder.
The iPhone [schedules local notifications](../ios/LifeLog/AppModel.swift)
from the next 48 eligible alerts when it refreshes. Its acknowledgement
follows scheduling. An acknowledgement cannot establish that you saw an alert.
Reopen the app after making changes elsewhere. Without a successful sync,
old alerts can still fire. Check a real alert with the phone locked, then
repeat after rescheduling and turning one off.

## Try a promise outside School

In **Settings → New deadlines** on iPhone or **Settings → Attention** on
the web, choose **Evening before at 7 PM**. Save a dated note about returning a
borrowed camera. Once the obligation is tracked, check the reminder in the
work detail. Turn it off, rename the task and confirm that it stays off.
The deadline's timezone and quiet hours affect the actual alert time.
Changing the default applies to new deadlines and leaves existing ones alone.

To try a conditional instruction, select **Follow About Me** on iPhone and add
a global entry in **About Me → How LifeLog should help**. For example,
“Whenever I borrow equipment, remind me one day before it is due back.”
The reader can suggest one matching instruction for a dated personal note.
The server checks that it is current, permitted and explicitly asks for
the day before, evening before or morning of. Matching can miss. Use a fixed
default when timing matters, or set the reminder on the individual task.
Changing or removing an instruction affects future matches. Turn off any
existing reminders individually.

## Try a memory with no task

Save “I call my sister Junebug.” Later save “Junebug says I never appear in
the family album.” Ask “What did my sister say about taking pictures?”
Check both dated originals in Sources. No work item or reminder should
appear. The first search can follow a name shared across short memories or
extracted passages. A shared name is only a clue. If the assistant is
unavailable or the daily AI budget is used up, LifeLog can still show
matching excerpts with a warning. This requires a reachable LifeLog server.

## Try the wake brief

The [Solace simulator](../server/scripts/solace_wake.py) displays one possible
answer to a selected question note. It never receives homework photos,
tasks, the rest of either note, account credentials or an assistant session.

> You asked “Who has the cabin keys?”
> A later note might answer it. “Nina has the cabin keys.”

The [demo](../server/tests/test_wake_brief.py) runs two separate background
readings, with a fresh HTTP client for the clock. It checks silence before
the answer and HTTP 401 after revocation. Run with `LIFELOG_MEASURE_BRIEF=1`
to count tokens with tiktoken, which may download the tokenizer on first use.
One local run against migrated PostgreSQL returned **257 bytes, 96 cl100k_base
tokens** in **32 ms** in process. IDs and dates vary. This timing excludes
background interpretation, network transit and physical hardware.

### Connect a separate client

Apply migration 037 after 036 through the usual [deployment procedure](QUICK_CAPTURE_RUNBOOK.md).
The grant is an opt-in capability. The owner uses normal login authentication
for grant management. All paths below are relative to `/api/v1`.

1. Create a question note through `POST /input` with `text` and an explicit
   `life_area_ids` list. Use its `capture.id` as the question ID. Choose a
   note containing just the question you want to share. The grant covers
   any qualifying question in that note.
2. Send `POST /brief/grants` with `{"area_id":"<area UUID>","question_id":"<capture UUID>"}`.
   Save the returned grant ID. Give only the returned `token` to the client.
   The server stores its hash and references. The token expires in seven days.
3. Save a later answer note with the same explicit area. Wait for the reader
   to propose an exact, grounded connection. Check the question on the owner
   side if the client stays quiet.
4. Set `LIFELOG_URL` to the server origin and provide `LIFELOG_BRIEF_TOKEN`
   through the client's environment. From `server/`, run
   `uv run scripts/solace_wake.py`. It sends a bearer token to
   `GET /brief?moment=wake` over HTTPS or loopback. This is a display-only
   simulator. No physical alarm or scheduled push is connected.
5. List active grants with `GET /brief/grants`. Revoke with
   `DELETE /brief/grants/{id}` and repeat the client request. Revocation stops
   future reads. It cannot remove text a recipient already saved.

### Why it stays quiet

- The only ambient state is the chosen moment. No personal profile is cached.
  An indexed, bounded query reads existing question evidence. A read makes
  zero model calls. Further investigation uses the owner's existing tools.
- Both originals must be explicitly linked notes in the authorized active
  area. The service rechecks the original text, evidence, owner and current
  permissions. It ignores automatically inferred membership. A wake token
  cannot access general retrieval or change owner decisions.
- The later note must be less than 24 hours old by capture time. The service
  withholds multiple competing matches and candidate overflow. Keeping an
  answer closes the question note for this pilot. Dismissing a pair hides it.
  Attention off silences the brief. A valid silent read returns
  `{"moment":"wake","possible_answer":null}`. Repeated reads can show the
  same eligible answer during the window.
- Successful responses are limited to 512 UTF-8 bytes including escaping,
  timestamps and both capture IDs. That also caps byte-level BPE encoding
  at 512 tokens. Oversized pairs are withheld intact. Responses use
  `Cache-Control: private, no-store`.

The existing capture export downloads a ZIP with a JSON manifest and originals.
Erasing an answer withdraws it from later briefs, and any capture can be muted
from ambient briefs without deleting it. Full account export is available from
**Settings → Your Data** (`GET /api/v1/account/export`), and `solace_wake.py`
supports both single-question `wake_...` tokens and scoped Connected App
`llg_...` tokens (see [LIFELOG_MCP.md](LIFELOG_MCP.md)). Physical alarm
hardware integration remains outside this repository.
