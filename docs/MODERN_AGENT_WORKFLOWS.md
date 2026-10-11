# Modern personal agents: email, tasks, calendars and open loops

Researched 2026-10-11. This is the focused follow-up to PERSONAL_SYSTEM_RESEARCH.md. The user's intended comparison is with people currently using agents to ingest communications, reconcile tasks, maintain context and manage everyday obligations. School is the immediate LifeLog use case; the long-term goal remains one evolving lifetime system.

## Findings from actual setups

The examples below are firsthand posts or author-owned repositories. They are evidence of described implementations and reported usage, not independently audited reliability. Avoid treating time/cost savings, self-improvement claims or a successful screenshot as proof of complete unattended operation. Some accounts are AI-assisted and some promote the author's services.

### 1. Jonathan Rivera: Hermes + Gmail/Calendar + Todoist + Obsidian

Rivera describes a workflow that combines calendar, email and tasks, tracks progress and updates a personal vault. Tasks carry labels for approval, progress and follow-up. In a later comment, he reports changing Todoist acquisition to a local script that writes selected data into Obsidian: the previous broad pull was about 30,000 tokens per run; the replacement was around 500. He also describes ongoing model/tool-selection tuning. This is a useful evolving implementation, not a turnkey finished product. [Firsthand setup and follow-up comments](https://www.reddit.com/r/hermesagent/comments/1s4qhl2/hermes_agent_personal_assistant_in_development/)

LifeLog adaptation: acquire source data deterministically and incrementally, preserve full records, and give the model only the relevant changes/current commitments. Keep execution state separate from the chat transcript.

### 2. u/crypt0amat00r: OpenClaw checks email and calendar throughout the day

This user describes a Mac Mini assistant with read-only email, bounded calendar changes, morning preparation, daytime outstanding-reply checks, evening email review and a weekly missed-items sweep. They report that the weekly sweep caught an outstanding school form. Things supplies tasks and Plaud is another input. They also report initially expensive, poorly configured model-based cron runs and subsequent cost reduction. Costs and the caught obligation are self-reported, not measurements reproduced here. [Firsthand account](https://www.reddit.com/r/openclaw/comments/1rx31x2/3_weeks_of_claw_my_basic_assistant_set_up/)

LifeLog adaptation: track what remains unresolved and perform a bounded catch-up sweep. A morning summary alone is insufficient if an obligation arrives or changes later.

### 3. Corey Ganim: OpenClaw triages Todoist and prepares work

Ganim describes an early-morning task sweep that groups tasks by how much the assistant can contribute. It prepares drafts, asks for missing context and leaves physical/judgement tasks to the user. A follow-up example reads previous messages/task comments, prepares a different follow-up and logs the attempt after the user sends it. The account's headline says work is done, while its examples often mean drafts are prepared for human review. [Author's account](https://www.coreyganim.com/blog/the-4-category-system-that-lets-ai-handle-my-to-do-list-autonomously/)

LifeLog adaptation: produce the usable next artifact where appropriate—lesson evidence, a study checklist, a draft question or a short practice set. Distinguish prepared, accepted, started, completed and submitted states.

### 4. Nathan Le Ray: a custom system also named Hermes

Le Ray explicitly distinguishes his private project from Nous Research's Hermes Agent. It connects Gmail, Things, GitHub/Sentry, financial records and notes. Scheduled scripts collect stable state; narrow agents prepare briefs, identify aging threads and maintain client/project context. The account describes deduplication and separating passive information, actions and urgent decisions. It is a firsthand implementation description with a commercial-services context. [Author's account, June 7, 2026](https://sxnlabs.com/en/ai/2026/06/07/hermes-assistant-personnel/)

LifeLog adaptation: preserve one actionable item per underlying obligation, and avoid notifying again just because an unchanged source was reread. Put newly useful context at the decision point.

### 5. kalyvask/chief-of-staff: inspectable email/calendar triage and an action queue

This Claude-based repository documents scheduled email triage and calendar preparation, an interactive morning sweep, a persistent queue and Slack access. Actions are classified into bounded categories and drafts remain distinct from sending. The repo includes deterministic checks and separate model-output evaluations. This audit inspected its documentation and sample output; it did not install or execute the system. [Author-owned repository](https://github.com/kalyvask/chief-of-staff)

Its redacted sample identifies a third consecutive email-triage failure and refuses to invent results. The calendar output flags estimated travel time and schedule ambiguity. This is unusually useful evidence of a failure path alongside a success path. [Published sample run](https://raw.githubusercontent.com/kalyvask/chief-of-staff/main/docs/sample-am-sweep.md)

LifeLog adaptation: show whether acquisition actually succeeded and how fresh each part of a briefing is. “No urgent emails found” is an invalid conclusion if email retrieval failed.

### 6. u/ismailx: Hermes above existing personal tools

The described stack connects Obsidian, Google Calendar, Todoist and Actual Budget. The user asks for recorded spending, overdue tasks and explicit decision logging; calendar changes are confirmed through Telegram. Importantly, a comment says the author did **not** connect Gmail, and budget acquisition is manual/CSV. Do not turn this into an example of fully automatic email/bank ingestion. [Firsthand account and clarifications](https://www.reddit.com/r/hermesagent/comments/1vjt7c3/i_built_a_personal_ai_assistant_on_a_7month_vps/)

LifeLog adaptation: connect existing sources of truth and disclose which data is automatic, imported or absent. An assistant can add value through coordination without rebuilding every external application.

### 7. Zejian Tan: lightweight Hermes routines in Telegram

Tan describes scheduled research briefs, a morning question about the single highest-priority task and nightly consolidation of rough task logs into an Obsidian daily note. He deliberately uses an existing messaging surface and a separate agent email identity. This is a narrower personal operations loop; it does not establish comprehensive main-inbox ingestion. [Author's account, July 18, 2026](https://zejiantan.com/blog/personal-assistant)

LifeLog adaptation: offer a small, predictable interaction and preserve decisions from ordinary use. Avoid requiring the user to maintain a second elaborate documentation ritual.

### 8. lazyd3v: useful small automations, with honest failed experiments

This author describes Hermes booking via email, scheduling a haircut after presenting slots, updating a personal website through Telegram and a work routine that checks calendar conflicts and relevant Slack messages. A polished travel plan missed practical constraints. Language-learning analysis produced useful insights, but an exercise website was never revisited and consistent learning remained unsolved. [Firsthand account, May 29, 2026](https://lazyd3v.com/posts/ai-assistant-setup/)

LifeLog adaptation: the study workflow must get used and support actual learning; generating attractive recap/practice pages alone is insufficient. Evaluate follow-through, not only output quality.

### A tempting but weaker example

u/rumjahn describes Gmail/calendar queries, a daily health import and continuous Obsidian wiki updates. Comments correct the post's automatic-routing claim; the author also acknowledges that its month-over-month improvement claim was an expectation rather than an observed comparison. This is an integration idea source, not evidence of measured improvement. [Post and corrections](https://www.reddit.com/r/hermesagent/comments/1svfkc0/how_i_actually_use_hermes_daytoday_telegram/)

## The common product loop

The most relevant pattern is a system maintaining operational state across tools:

1. Acquire new or revised emails, calendar items, tasks, notes and other selected inputs.
2. Identify requests, commitments, decisions, unanswered questions and changes.
3. Join them to the relevant person/project/context and existing obligation.
4. Maintain current open/blocked/waiting/completed state.
5. Prepare context or a useful artifact before the user needs it.
6. Deliver a brief or notification when the information warrants attention.
7. Observe the user's decision or an authoritative outcome and update the state.
8. Preserve evidence and decisions for later recall.

This is a synthesis of the examples, not proof that every listed setup reliably implements every step. Keeping the loop honest requires source revisions, stable identities, explicit unknowns and completion evidence.

## What this changes for LifeLog

LifeLog already has capture, source connections/checkpoints, commitments, source revision handling, planning, notifications, evidence and owner-scoped retrieval. The current extension inventory contains ActivityWatch, iOS/calendar observations, Canvas and Classroom. It has no dedicated Gmail/Outlook/Todoist adapter in the inspected source directories. The research therefore exposes a concrete acquisition/workflow gap, not just a need for more memory sophistication.

Prioritize the user's existing channels rather than selecting integrations for their popularity. For this user, a plausible first loop combines school email, Canvas/Classroom, calendar and class captures. An external task app is optional; LifeLog already has internal schoolwork and commitment state.

### A proposed School scenario

This is a fictional acceptance scenario, not a claim about the user's actual providers:

- A teacher emails a worksheet and a due date. Preserve the message, attachment, thread/message IDs and sent time.
- The LMS lists the same assignment. Attach both sources to one obligation when identity is sufficiently supported; unresolved matching gets review.
- A class recording supplies a clarification. Keep the relevant quote and recording locator.
- A later email changes the deadline. Retain the old revision, surface the consequential change and invalidate stale plan/reminder proposals through the existing reconciliation path.
- Before available study time, prepare the correct materials and a feasible first step.
- The user records progress. Completion and submission remain different; only an actual submission receipt supports a submission claim.
- A later query can reconstruct the decision and evidence even after the course ends.

The important user benefit is fewer obligations falling between channels and less effort reconstructing their state.

## Design choices worth borrowing

| Concern | Proposal | Observable check |
|---|---|---|
| Acquisition | Deterministic source polling/webhooks, incremental cursors and stable revisions. | The same input is not processed repeatedly as new work; failures and sync gaps are visible. |
| Model context | Retrieve changed/relevant records and current obligations. | Large task backlogs do not get copied into every prompt; missed-recall cases remain testable. |
| Open loops | Track waiting on me, waiting on someone else, blocked and resolved with evidence. | A real reply/completion closes the correct obligation; rereading an old message does not reopen it. |
| Duplicate obligations | Join email/LMS/note references with durable source links and review where uncertain. | One assignment with three sources yields one current actionable item, retaining all originals. |
| Prepared work | Return useful drafts/checklists/materials while preserving their status. | “Prepared” does not silently become “completed” or “submitted.” |
| Attention | Group low-priority changes, respect quiet hours and suppress unchanged alerts. | Repeated unchanged syncs produce no duplicate notifications. |
| Source freshness | Each summary carries acquisition/processing completeness. | Email failure produces an explicit partial brief rather than “nothing urgent.” |
| Corrections | Capture the user's decision and test it in subsequent sessions. | A rejected mistaken assignment match is not suggested repeatedly without new evidence. |
| Existing tools | Choose execution authority per workflow; preserve external IDs and user overrides. | Changes in the chosen task/calendar system reconcile without conflicting duplicate truth. |

Classify email/calendar/task acquisition as **Sources**; open-loop tracking, source matching, calculations, preparation, delivery and feedback as shared **Capabilities**; school vocabulary and views as **Life Area** concerns. Do not create an email-specific assistant or an independent school memory.

## Background behavior and the current boundary

These modern examples frequently use background model runs and writes. LifeLog's current normative assistant contract is interactive and read-only. Researching those behaviors does not enable them.

Source acquisition and deterministic reconciliation can use the existing background infrastructure. Begin model-based triage/briefing/preparation on request, using fresh tool results. If future scheduled intelligence is selected, define its input changes, budgets, output/proposal scope, failure state and delivery contract explicitly; follow the existing deferred-autonomy design rather than allowing an unconstrained agent to monitor and act on everything.

## Does this require Hermes?

Not necessarily. The transferable product is the operational loop. Hermes can supply the assistant harness, familiar chat interface and reusable procedures; LifeLog can supply acquisition/evidence/state. A native LifeLog implementation can also compose its existing typed tools into the same bounded procedures.

Compare those approaches on the same school cases before committing to another runtime. Keep an alternative baseline in view: an agent over existing email/calendar/tasks plus an inspectable notes archive. LifeLog's additional machinery is justified only by measured advantages in evidence, reconciliation, correctness, retention or maintenance burden.

## Suggested first experiment

Build a reviewable scenario set from the user's real channels before adding adapters blindly. Test new requests, replies, changes, duplicates, recurring items, completed tasks and failed acquisition. Begin with three outcomes:

1. **Daily orientation:** today's actual commitments, significant changes, waiting replies and one feasible next action.
2. **Missed-obligation sweep:** actionable school emails and source items that have no corresponding accepted/reviewed obligation.
3. **Preparation:** exact materials and a short first step for the next class or work block.

Measure missed obligations, false/duplicate tasks, incorrect revisions, unsupported completion claims, repeated alerts, time spent reviewing and time saved finding context. A small pilot can establish whether the simpler modern agent style meets the need, or whether LifeLog's structured core materially improves it.
