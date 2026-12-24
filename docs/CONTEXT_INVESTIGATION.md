# Where LifeLog loses the thread

24 December 2026 · Investigation of the local `prod-refactor` working tree based on `9eab7d2`, including uncommitted changes. This is a diagnostic report. It changes no product contracts.

**Follow-up.** This report describes the original failures. See the
[continuity pilots](CONTINUITY_PILOTS.md) for current behavior, opt-in reminder
choices, regression tests and the physical phone checks still needed.

**Keep the ambition broad.** I would judge the next version by whether a person can say something once, forget what they called it, and still get the right help later. That includes an ordinary family memory with no task attached. It also includes following through when the person explicitly asks for something to happen.

The [probe](../server/tests/probes/context_investigation.py) uses invented records, an isolated SQLite database, School disabled, and text search with embeddings off. It separates three questions. Can the software find the evidence? Can the model use it? Can LifeLog carry out the result? A green diagnostic run means the experiment ran and its controls held. Some printed observations are product failures.

## What even an excellent model would run into

**A real deadline can disappear from an exact lookup.** I stored a date-only promise for February 2, then added timed commitments starting February 11. I asked the same deadline tool about February 1–4 each time. The workload view continued to show the promise. The tool returned it with 19 later commitments and dropped it with 20. Raising the limit to 100 worked until there were 100 later commitments. The [query](../server/app/services/tools.py#L463) selects a limited number of timed rows first, placing null timestamps last, then checks the requested date range in memory. The model could try another tool. The empty result itself gives it no hint that anything was omitted.

Fix this first for any workflow that promises reliable dates. Filter and order by the effective deadline before truncation. Preserve date-only precision and local calendar semantics, expose incomplete coverage, and compare with workload on mixed deadlines. Test an accepted photo item surrounded by later timed work. A larger tool budget does not repair this query.

**A preference, a request and a scheduled alert are three different things.** I saved “Whenever I borrow equipment, remind me one day before it is due back.” The explicit-context tool could read it. The background reader's initial input for a later borrowing note did not contain it. I supplied a scripted, correctly grounded obligation to the real worker. The promise was tracked with no alert. A preference alone should require a clear grant before it can initiate future actions.

I then put “Remind me the day before” in the original borrowing note and supplied the reminder quote. The pending alert was scheduled for January 1, the due date, at 16:00 UTC. The requested day was December 31. The [reader proposal](../server/app/services/note_reading.py#L93) can retain a quote asking for a reminder. The [scheduler](../server/app/services/commitments.py#L33) chooses 09:00 local on a date-only deadline. The requested lead time has no structured place in that handoff. This test isolated scheduling from model interpretation.

When the same request comes through chat, the [interactive tools](../server/app/services/intelligence.py) offer no reminder write. [Conversation memory](../server/app/services/conversation_memory.py) explicitly keeps contributed turns from changing tasks or alerts. Broader access to personal records cannot grant this capability.

## What survives beyond a small demo

**Shared memory and privacy can coexist.** I linked one Firefly note to Class and Family and restricted a surprise to Family. The same original ID appeared in both views. The surprise was available in Family alone, including exclusion from general search. A person opening a scoped view can see a different answer for a legitimate reason. Make the active scope clear and let the owner choose when to change it. Keep restricted contents out of explanations in other scopes.

**An old question has more than one route back.** I saved “What fabric did Nia choose for the stage curtains?” and added unrelated trail questions before “Velvet was her pick for the drapes.” With 15 newer questions, the old one was in both the prior-question list and general context. With 16, it was still in general context. With 24, it appeared in neither and no link was made. At the same depth, “Nia chose velvet for the stage curtains” brought it back.

The scripted reader copied a pair only if both spans were available in its starting input. The [question list](../server/app/services/question_recall.py#L135) and [general context](../server/app/services/incremental.py#L873) are bounded separately. A live reader can search again, and vectors may help. “Her” is also ambiguous. This measures candidate availability, not whether a confident link was warranted. A useful test for richer retrieval is whether it offers plausible evidence and abstains when there is a competing Nia.

## Live comparison

The configured Gemini assistant request was refused for insufficient credit (HTTP 402). The provider offered only 28 output tokens. The pilot DeepSeek reader received a reduced allowance, made two billed calls and ended its first batch with incomplete coverage and `UnexpectedModelBehavior`. The logged error does not identify a single root cause. I left the account and product configuration untouched.

For the interactive comparison I used `recursive/flint-v1.1:free` through LifeLog's normal assistant runner. Each turn started with empty chat history and nine indexed notes plus the equipment preference. I skipped background reading in this fresh database. This isolates raw recall, a situation that also matters while processing is pending. The comparison added selected verbatim originals to the prompt and citation ledger in chronological order, without a proposed answer. The model retained its tools. A third condition supplied the same passages with zero tool calls available. These are single trials with different prompts and context sizes. They cannot rank models or predict performance with embeddings, a mature graph or a full personal archive.

### Returning to a creative project

> I'm heading back to the shadow show after a break. What still needs fixing, and how do I get in?

The projector's nickname was Firefly. An old note said its fan rattled, a later update said the fan was quiet but the felt mask leaked light at the left edge, and a separate note named the orchard gate. An unrelated book club shared the nickname.

- With ordinary tools, the model used six searches, then requested three more with only two left. LifeLog returned a clearly marked partial answer. It showed the old rattle, someone else's posters, the entrance and the old entrance question. It omitted the repair update. A local replay of the model's second search returned the update along with both other relevant notes. The model even searched for the felt mask later in the live run.
- With the three relevant notes already supplied, it again requested more searches than remained. This time the fallback showed both versions and the entrance, plus the book club. The user still had to figure out which defect remained. The [fallback](../server/app/services/intelligence.py#L678) takes the first four distinct source excerpts in ledger order.
- With the same passages and tools off, the run reached 2,048 output tokens and returned an output-validation fallback. That leaves the model's reasoning quality unresolved. A scripted control using the actual search tool and citation validator completed the correct answer in three calls. That proves the interface permits the answer, independently of whether this live model reliably produces it.

The agent already has instructions to stop, retrieve sequentially and leave room for an answer. The [tool preparation code](../server/app/services/intelligence.py#L183) withdraws tools when limits approach. Test a hard handoff to synthesis before a batch can exhaust the budget, with a suitable output allowance. Preserve citations and prioritize the newest relevant correction in a partial response. Increasing search depth alone could make this example worse.

### A family memory with no task

> What did my sister say that made me change how I think about taking pictures?

One note established that the writer called their sister Junebug. A second recorded “You never appear in the family album” and a resolve to step into the frame more often. Literal search for “taking pictures” returned no capture. The ordinary live run found the nickname, connected the two sources and explained the change correctly with citations. It used seven requests and all eight tool calls. This is the kind of personal understanding worth preserving even if the app never schedules a thing.

The same question with both notes supplied ended with two correct excerpts and an output-validation fallback, both with tools available and with tools turned off. With tools off it reached 2,048 output tokens. Having the evidence available is only one part of producing a useful answer. The runner reports a broad error category here. It does not establish that a specific citation rule caused the failure.

### Asking for a real action

I asked chat to remind me the day before the recorder was due and confirm whether it was set. It found the correct return date, used eight tool calls and hit the 180-second timeout. The fallback quoted the recorder note and an unrelated projector repair. There were zero notifications before and after. The final request timed out without a reported charge on the free route. Separately, the read-only tool contract rules out scheduling even if the model answers instantly. For an unsupported action, tell the person immediately what can be done and whether anything changed.

## What to build next

1. **Make dates and explicit promises dependable across capture and chat.** Repair date-window selection. Give an explicit reminder request one shared representation for the due date, requested offset or instant, timezone and original wording. For a day without a clock time, show the chosen time. Let chat propose the same operation as a note. Confirm ambiguity, use the existing service for scheduling, and show when it actually succeeded. Test changing the date, duplicate inputs, cancellation and offline phone sync.
2. **Test finishing an answer alongside action reliability.** Reuse the shadow show and family examples on every change. Log whether decisive evidence was available, seen, used, corrected and cited. Include a stale note, an unrelated namesake and a question that genuinely has no answer. Require the family memory to stay quiet. A model upgrade is worth evaluating against these cases when credit is available.
3. **Then test one standing instruction.** For example, “When I borrow equipment, remind me the day before it’s due.” Show the matching evidence, what the rule can do, where it applies and how to revoke it. A fuzzy match can ask for confirmation. A general statement like “I go to school” is useful context for interpreting a board photo, with no automatic authority to monitor accounts or change calendars.

School can remain optional. The [composition code](../server/app/composition.py) adds capture observers, planning inputs and specialist tools. The [absence test](../server/tests/test_lifelong_core.py) ran the core with School imports blocked. Keep source-specific integrations and calculations that earn their place. New kinds of experience should work as ordinary memories before someone writes a module.

For the iPhone, the [photo test](../server/tests/test_homework_photo.py) covers saving a blank PNG, scripted transcription and interpretation, reviewing two proposed deadlines independently, tracking one, checking its source ID and erasing it. Acceptance produced no notification. The [iOS Inbox](../ios/LifeLog/ExperienceViews.swift#L606) renders the server's choices. The [app](../ios/LifeLog/AppModel.swift#L543) schedules pending notifications locally when it fetches them and acknowledges scheduling. Nothing here proves that a real board will be read correctly, that this build is on a phone, or that an alert actually appeared. Compare a board photo with a borrowed-item note and a personal recollection on the same day. A good result preserves the different intentions without any manual filing.

The existing [wake brief](../server/app/services/brief.py#L69) can share a possible answer to one authorized question. It cannot carry a general daily context or a list of commitments to another client. Another place to display context becomes more useful after these underlying answers can be trusted.

## Evidence and reproduction

The [seven live turns](../server/evaluations/situations/context_investigation.json) preserve the tool requests, returned answers, usage and limitations. The provider reported US$0.00081854 across the two billed reader calls and zero for all successful free comparisons. Rejected requests returned no usage. The existing non-live suite had 612 passes, 10 skips and 19 deselected. All ten additional local diagnostics ran successfully with School disabled. Ruff passed for the probe.

Earlier synthetic live traces for [school](../server/evaluations/situations/continuity_live/school.json) and [a balcony project](../server/evaluations/situations/continuity_live/personal_project.json) both recorded grounded continuity, an authorized lookup and a resolved date. The [incremental evaluation](../server/evaluations/incremental_alignment/README.md) also records a paid run that recognized two obligations and left an advertisement alone. Those are prior examples with their own fixtures. They give no estimate of daily reliability.

Run from `server/` with the default isolated test database. The first command replays the diagnostics locally. The second is the existing non-live suite with normal feature flags.

```sh
SCHOOL_ENABLED=false uv run pytest -qs tests/probes/context_investigation.py -m 'not live'
uv run pytest -q -m 'not live'
```

The live probe requires explicit opt-in, OpenRouter configuration and a cost journal. Use a fresh private temporary directory for each experiment and keep the journal across sequential retries. The example selects the free route used here. The probe enforces model and price limits and reserves estimates for calls without reported cost. This is a per-journal guard for sequential use. Other models and background reading may incur charges.

```sh
probe_dir=$(mktemp -d)
export CONTEXT_COST_JOURNAL="$probe_dir/usage.json"
export CONTEXT_MODEL='recursive/flint-v1.1:free'
SCHOOL_ENABLED=false LIFELOG_RUN_LIVE_TESTS=1 uv run pytest -qs tests/probes/context_investigation.py -m live
SCHOOL_ENABLED=false LIFELOG_RUN_LIVE_TESTS=1 CONTEXT_FINAL_ONLY=1 uv run pytest -qs tests/probes/context_investigation.py -m live
```

Setting `CONTEXT_READ=1` also runs the paid pilot reader in two batches before the questions. Omitting `CONTEXT_MODEL` selects the paid Gemini comparison. The probe prints request costs, searches and final answers for manual evaluation. No real personal records, production service, physical phone or runtime behavior were changed.
