# LifeLog: research into personal systems and a usable product loop

Research date: 2026-10-11. This is a research and design proposal, not an implementation-completion report or authorization for background autonomy.

**Focus correction:** The user clarified that the primary comparison is modern people using agents to ingest email, calendars and tasks and keep track of obligations. The concrete firsthand case studies and revised product recommendations are in [MODERN_AGENT_WORKFLOWS.md](MODERN_AGENT_WORKFLOWS.md). The historical material below is background, not the main answer to that request.

## Main finding

LifeLog's strongest opportunity is to connect its existing evidence-backed memory to a small set of daily decisions: what matters now, what changed, where to resume, what the records actually establish, and what deserves correction. Its existing data architecture supports much of this. The implementation gives infrastructure and collections more prominence than those decisions.

The user clarified that LifeLog should last a lifetime and develop a useful understanding of the person across changing life phases. School is the immediate personal use case and a proving ground, not the application boundary. School, projects, relationships and other contexts should share capture, memory, retrieval, planning and correction. The proposal follows PRODUCT_MODEL.md's Capability / Source / Life Area separation and INTELLIGENCE_LAYER.md's present read-only assistant boundary.

The strongest recommendation is to retain a portable, evidence-backed LifeLog core and make its everyday use simpler. Compare the assistant experience with a simpler Hermes-plus-archive baseline. Extra structure earns its maintenance cost through demonstrated correctness, longevity and reduced user effort—not through architectural breadth alone.

## Comparable systems and people

The sources below are primary descriptions, maintained documentation, research papers or explicitly labelled firsthand reports. They establish designs and reported experiences; they do not independently prove productivity gains or reliability. Several describe systems assembled with AI, so their attractive architecture descriptions need the same scrutiny as LifeLog's own documentation.

| System / person | Observed idea | What LifeLog can take from it |
|---|---|---|
| **Hermes / Nous Research** | Bounded curated personal memory, searchable session history, on-demand skills, messaging/voice surfaces and scheduled jobs. | Separate personal facts from reusable procedures; make useful routines accessible through a familiar surface. |
| **Daniel Miessler / PAI → LifeOS** | Explicit long-term intent, current work context, and testable desired-state claims with verification probes. | Store what the user is trying to accomplish and define success through observable outcomes. |
| **Jordan Carlisle / Personal OS** | A daily command center with priorities, next actions, waiting-for items and periodic review. | Make Today the place to act; measure the burden of maintaining the system. |
| **Koushal Dutt / KAIROS** | A calendar-first redesign after an earlier product lacked a clear center of use; context-enriched briefings and graph-backed memory. | Organize around real moments in a day and share memory across surfaces. |
| **Screenpipe** | Passive local desktop capture and searchable screen/audio history. | Reduce capture burden and preserve originals; evaluate an optional narrow source adapter. |
| **Hamel Husain / evaluation practice** | Review real traces, identify recurring failures and build application-specific checks around them. | Improve from actual user failures and outcomes rather than a polished synthetic score. |
| **LongMemEval researchers** | Tests covering extraction, cross-session reasoning, temporal reasoning, updates and abstention. | Use these abilities as prompts for failure discovery; scores are not a substitute for a personal pilot. |
| **Gordon Bell, Jim Gemmell and Roger Lueder / MyLifeBits** | A lifetime personal archive with SQL-backed search, links and annotations. | Design durable records and retrieval as a lasting foundation independently of an AI runtime. |
| **Stephen Wolfram / personal analytics** | Long-running personal archives and analysis across changing tools and life periods. | Preserve measurement definitions and source history across decades. |
| **karlicoss / HPI** | Python access to personal data from many sources, including historical exports and API updates. | Keep source adapters composable and archives available beyond one user interface. |

### Hermes: three distinct mechanisms

Hermes documents a small persistent user/profile store and agent-note store, plus search over prior sessions. Its bounded memory is not an exhaustive personal archive. The useful distinction is compact operating context versus retrievable history. LifeLog could render a small, inspectable current-context view from its authoritative records without moving truth into a second assistant-maintained notebook. [Persistent memory documentation](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)

Hermes skills are on-demand procedure documents. Its `/learn` mechanism can turn a demonstrated workflow or reference material into a reusable skill. For LifeLog, examples are preparing for tomorrow's classes, reconstructing a project's last decisions or running a weekly review. A generated procedure should be a versioned candidate until its behavior is evaluated. [Skills documentation](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills)

Hermes supports MCP tool servers and tool filtering. That makes an external Hermes client a plausible experiment after LifeLog exposes a small authenticated tool surface. Hermes would be a consumer of LifeLog memory; the authoritative records and scope policy would remain in LifeLog. [MCP documentation](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)

The cron documentation distinguishes task execution from delivery failure and also supports scheduled scripts without an LLM. LifeLog should retain that distinction in reminders and briefs: a generated answer is not a delivered notification. Fixed scheduling/calculation can remain deterministic. Model-generated scheduled synthesis would require an explicit future expansion of the current intelligence contract. [Scheduled tasks](https://hermes-agent.nousresearch.com/docs/user-guide/features/cron)

### People building their own systems

Miessler's current account says PAI has evolved into LifeOS. It separates longer-term intent, current context and verifiable criteria for individual work. His desired-state article gives concrete examples of claims paired with probes. The transferable idea is explicit success conditions; adopting his complete stack is a separate decision. [Current personal infrastructure account](https://danielmiessler.com/blog/personal-ai-infrastructure), [desired-state articulation](https://danielmiessler.com/blog/ai-ideal-state-articulation)

Carlisle's Personal OS places daily outcomes, concrete next actions, blocked/waiting items and review in one command center. Its introduction explicitly acknowledges the maintenance required for consistent reflection and inbox processing. This is a useful design tradeoff: a system that demands substantial daily housekeeping may lose the user even if its reasoning is good. [Overview](https://jordantcarlisle.github.io/personal-os/getting-started/what-is-this), [daily command center](https://jordantcarlisle.github.io/personal-os/core-framework/the-cockpit)

Dutt reports redesigning KAIROS around the calendar after an earlier mix of chat, dashboard, explorer and task manager lacked a useful center. He describes enriching upcoming meetings with relevant people, decisions and commitments, and exposing the memory through MCP. This is an architectural account with self-reported use, not an independently audited outcome study. [KAIROS account](https://inventandsimplify.com/blog/building-a-personal-ai-operating-system-on-a-knowledge-graph/)

Screenpipe's official description offers searchable local screen/audio records and optional local or approved cloud workflows. It provides an acquisition idea, not proof that captured computer activity equals attention, intent, completion or comprehensive life coverage. An adapter belongs in Sources; interpretation, deduplication, privacy and retrieval belong in the LifeLog base. [Screenpipe description](https://screenpipe.com/resources/use-cases/personal-ai-memory)

### The lifetime lineage

Microsoft's MyLifeBits project, established in 2001, paired Gordon Bell's lifetime archive experiment with SQL-backed search, annotations and links built by Gemmell and Lueder. Its relevance is the persistence of personal evidence and retrieval independent of a conversational agent. It is historical research, not a currently recommended deployment. [MyLifeBits primary project page](https://www.microsoft.com/en-us/research/project/mylifebits/)

Wolfram's 2012 account analyzes an email archive beginning in 1989 and explains that acquisition scripts changed as underlying systems changed. This illustrates both the value and continuing work of a long-lived archive. It does not establish that the same collection methods or interpretations are suitable for everyone. [Personal analytics account](https://writings.stephenwolfram.com/2012/03/the-personal-analytics-of-my-life/)

HPI exposes personal data through composable Python modules, combining sources such as exports and periodic API updates. Its author explicitly aims to keep it extensible without centrally supporting every possible source. This is a close comparison for LifeLog's Python-native acquisition layer and a useful reminder that integrations need independent maintenance boundaries. [HPI primary repository](https://github.com/karlicoss/HPI)

HPI also presents an alternative to forcing every source into one enormous database before any use is possible. LifeLog's typed records are justified where reconciliation, ownership or action invariants require them; an integration need not deeply normalize every incidental field before its original evidence becomes useful. [HPI database discussion](https://github.com/karlicoss/HPI#why-dont-you-just-put-everything-in-a-massive-database)

## Is LifeLog's extra structure justified compared with Hermes?

This is a requirements comparison and engineering judgement, not a completed comparative trial. Hermes can be extended with tools, external memory providers and structured archives; there is no basis for claiming it is incapable of lifetime memory. Its provider documentation includes cross-session knowledge and user-modeling integrations. The comparison should include those capabilities and the effort needed to operate them. [Hermes memory providers](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory-providers)

| Requirement | A simpler Hermes + archive baseline | What the LifeLog core is intended to add |
|---|---|---|
| Recall preferences and past discussions | Curated context, session search and provider integrations may be sufficient. | Inspectable provenance and explicit current/historical personal state. |
| Execute recurring procedures | Skills and tools are directly relevant. | Procedures use one shared source of authoritative life records. |
| Preserve original recordings/documents | Possible through filesystem/storage tools and external integrations. | Capture durability, versioned extraction, locators and recoverable processing form an application contract. |
| Reconcile a changed deadline from multiple sources | Can be built as a workflow. | Typed commitment revisions, consequential review, invalidation and planner lineage are already explicit structures. |
| Answer quantitative life questions | Requires defined aggregation tools and coverage semantics. | Deterministic calculations with owner/scope policy; current overlap and coverage semantics still need validation. |
| Keep changing personal context over years | Depends on the archive/provider design and maintenance. | Evidence, knowledge time, validity, supersession and contexts are intended to preserve change without overwriting history. |
| Reduce setup and upkeep | Fewer custom components can reduce maintenance. | Additional components must demonstrate enough reliability/value to justify their cost. |

A prototype architecture supporting lifetime evidence has a plausible benefit for this goal. That is separate from proving this particular implementation is the simplest sustainable design. If the simpler baseline performs equally well on the user's important cases, simplifying LifeLog is a good result.

Keep complexity attached to a named failure it prevents: losing an original, silently changing a deadline, double-counting time, leaking excluded context, forgetting a correction or making an archive unusable after a model change. Reconsider machinery whose benefit cannot be demonstrated in the next pilot. Future autonomy, speculative broad extensions and unmeasured retrieval sophistication are poor reasons to add maintenance today.

### What “understands me” should mean

Make the understanding inspectable: what the user explicitly wants, what is currently true, what changed, what worked before and what remains uncertain. Distinguish declared preferences from behavior-derived hypotheses. Each important inference should have supporting observations, context, a validity period and a way to correct it. Avoid turning a temporary school routine into a permanent personality statement.

School can test evolution: the timetable changes; a course ends; study methods improve; effort estimates shift; commitments carry into a new term; old lessons remain useful. Later, work or another life context should reuse the same memories and capabilities without inheriting obsolete school assumptions.

### Lifetime acceptance checks

- **Portability:** export originals plus machine-readable metadata/lineage and useful human-readable views. Test restoring them on a clean installation. Inspect the gap between existing capture exports/backup scripts and a complete documented archive contract.
- **Rebuildability:** change a model or extractor and rebuild projections while preserving originals, corrections and accepted commitments.
- **Phase changes:** replay a term-to-term and school-to-work transition; historical records remain retrievable while current plans/preferences update appropriately.
- **Historical truth:** distinguish “what was the deadline then?”, “what is accepted now?” and “when did LifeLog learn it changed?”
- **Identity continuity:** test recurring names, renamed projects/courses and changing source identities without destructive conflation.
- **Selective retention:** explicit retention/exclusion decisions remain effective in search, derived summaries and restored data.
- **Maintenance:** measure storage/model costs, adapter repairs, migrations and manual upkeep; include that burden in the value comparison.

These checks are proposed targets. They are not established properties merely because corresponding tables or scripts exist.

### Experiences that complicate the positive stories

One three-month Hermes user reports abandoning external memory providers in favor of a simpler, inspectable setup and reducing profile complexity. Another reports that learning instructions were not reliably followed and describes a provider/configuration interaction that interfered with learning. These are anecdotal reports; the second report's exact bug may have changed since publication. Their design lesson is to test whether a correction persists and changes behavior, rather than assuming a memory feature does that. [Three-month report](https://www.reddit.com/r/hermesagent/comments/1u8fm0t/three_months_with_hermes_agent_what_i_wish_i_had/), [learning failure report](https://www.reddit.com/r/hermesagent/comments/1upvfe7/hermes_agents_selfimprovement_does_it_actually/)

## What LifeLog already has, and the gaps visible in code

These are static inspection findings, not a complete security audit or proof of every runtime path.

| Evidence in the current checkout | Product implication |
|---|---|
| `web/src/pages/Dashboard.jsx` leads with Total Events, Active Collectors, AI Processing and Storage Used. | The entry screen answers how the system is operating more directly than how the user should proceed. |
| `web/src/components/Layout.jsx` lists 15 navigation destinations. | Useful experiences are spread across a large top-level menu. |
| `ios/LifeLog/Views.swift` has six primary tabs; its Today view centers ambient status and buffered signals. | The implemented navigation differs from the four-destination UX specification and still exposes collection as a central experience. |
| School's “Best next step” renders `open_work[0]`. | A first task is presented as a recommendation without a visible feasibility/priority explanation. |
| PlanningProfile already stores capacity, preferred blocks, timezone, buffer days and quiet hours. | Build on existing preferences; add explicit intent/context only where required by actual workflows. |
| The assistant already has typed tools, source/fact/tool citation markers and coverage inspection. | Many correctness mechanisms exist; evaluate their semantics and consistent use before adding parallel infrastructure. |
| `validate_citations` checks known markers and heuristically detects uncited personal assertions. | A real citation can still accompany an unsupported interpretation. Citation identity is different from semantic support. |
| `_inspect_coverage` counts captures/events/evidence rows in a window and reports `has_any_data`. | One matching record cannot establish adequate coverage of a whole day, source or question. |
| Coverage and graph handlers accept extra keywords but do not apply the passed `area_id` locally. | Add targeted context/privacy noninterference checks; verify whether surrounding services provide every required restriction. Do not treat owner isolation alone as complete scope enforcement. |
| `aggregate_duration` clips and sums matching relation intervals. | Define whether a particular metric means interval union, foreground usage, category attribution or additive independent durations; test overlaps before presenting time spent. |
| The School evaluation consumes prerecorded text and `model_output` from 12 cases. | Passing this fixture does not demonstrate live OCR/transcription/extraction quality. |

The previous status check found 277 passing backend tests, one date-dependent School test failure and one skip; current Ruff reported two datetime-bound violations. Web lint/build and Swift syntax passed. These establish a useful baseline, not signed-device or deployed-system reliability.

## Proposed experience: five useful moments

The examples are fictional interface scenarios, not claims about the user's schedule or stored data.

### 1. Start the day: know what matters

Open Today and see the next fixed commitment, one feasible next action, significant changes and a compact data-status indicator. Whole life is the default; School and other areas filter the same underlying records.

Example: “You have 20 minutes before class. Review the lab instructions. The worksheet deadline changed; confirm it before replanning.” Each statement should expose its supporting record and freshness. “Suggested next action” is honest when several reasonable choices exist. Priority should consider accepted deadlines, dependencies, remaining effort, availability and user-selected goals.

Keep Capture always reachable. Put sources, devices, processing counts and detailed operations under You/status. Existing deep pages can remain reachable without all becoming primary navigation.

### 2. Preserve something in the middle of life

Record a class, photograph a board, share a link or dictate a short thought without choosing a taxonomy. A capture immediately reports local safety, then separately upload and searchable states. Show a small pending decision only when ambiguity matters. A recording in progress should not imply its assignment extraction is complete.

Every important derivative opens the original at the relevant image/page/time. Quality problems remain visible at the derivative, including when a transcript is incomplete or a date phrase is unresolved.

### 3. Resume a project without reconstructing it yourself

Ask “Where did I leave LifeLog?” and receive the accepted goal, last decision, unresolved blocker, most recent verified result and a concrete next step. Preserve user intent and decision notes as grounded shared records. Chat continuity alone must not become an authoritative project history.

This applies equally to a school project, coding project or household task. The system should distinguish what was discussed, what was attempted and what was completed.

### 4. Ask a question whose answer deserves trust

For recall: give the answer and precise supporting evidence. For calculations: show the period, metric definition, inclusion rules and coverage. For advice: explain the priorities and assumptions. For missing/conflicting evidence: provide a useful partial answer and the specific unresolved part.

Example: “The desktop collector recorded 4h 20m of foreground usage associated with this project. Phone/offline work is not covered.” This describes the measurement. It should not silently claim 4h 20m of attentive human work.

### 5. Review and improve the week

A short review compares accepted intentions with confirmed outcomes, shows changed deadlines and repeated blockers, and asks for one useful correction. The user can distinguish Wrong, Missing, Outdated and Not useful. Correctness and usefulness are separate judgements.

Repeated feedback can produce a proposed preference or procedure change: “Shorter first steps helped in three confirmed sessions; try them next week?” Store the evidence, scope and candidate status. The next interaction should demonstrate whether the approved correction changed behavior. Avoid creating a personality theory from sparse activity traces.

## Three memory roles over one authoritative system

1. **Evidence and current state:** captures, source revisions, claims, commitments, corrections and confirmed outcomes. Existing LifeLog records remain authoritative.
2. **Intent and preferences:** explicit goals, active projects, communication preferences and planning constraints, with provenance, scope and supersession. A compact session view can be derived from these records. Inferred preferences remain distinguishable from user choices.
3. **Procedures:** versioned instructions for recurring bounded workflows, with input requirements, allowed tools, output contract, failure behavior and evaluation examples. These are reusable capabilities, not a second timeline or store of personal truth.

A procedure can request facts through typed tools. Facts can supply context to a procedure. Captured emails/web pages cannot redefine tool authority or rewrite procedures merely by containing instructions. Preserve data/instruction separation when adding either an external agent or learned runbooks.

## How to establish correctness

Miessler's desired-state idea is useful as a product-development technique: attach an observable falsification check to each important promise. The criteria below are LifeLog-specific proposals; thresholds are acceptance targets to calibrate during a pilot, not measured achievements.

| Promise | Evidence/check | Failure behavior |
|---|---|---|
| Saved captures survive | Original hash survives offline capture, interruption, restart and upload; deterministic recovery drills. | Keep local-safe/upload/processed states separate; surface loss or incomplete verification. |
| Deadlines are current | Inspect source revision, accepted state, original due phrase, timezone and consequential-review history. | Keep ambiguity visible and avoid silently overwriting accepted deadlines. |
| Recall is supported | Verify the cited original supports the actual assertion, including speaker, timing, negation and qualifications. | Omit unsupported parts; disclose a partial answer. |
| Totals mean what the user asked | Deterministic unit/date/overlap checks plus metric definition and source coverage. | Report a measured subset or estimate explicitly, not a complete-life total. |
| Scope is enforced | Same request across owners/areas; excluded records must not influence answers, counts or recommendations. | Reject or filter before result construction. |
| Recommendations are feasible | Accepted deadlines, availability, dependencies, effort and capacity checked deterministically. | Return the infeasible constraint and a next decision. |
| Corrections persist | Correct a fact/preference, restart the session, ask a paraphrase and inspect later revisions. | Preserve explicit corrections and report unresolved conflicts. |
| Actions happened | Intended change, confirmation, idempotency key, destination state and receipt all agree. | Report failed/unknown delivery or execution rather than success. |
| The product helps | Time to find evidence/start work, manual upkeep, misleading answers and missed obligations tracked in actual use. | Simplify or remove features that add more upkeep than value. |

Coverage needs at least source enablement, expected window, latest successful acquisition, observed gaps, processing completeness and explicit exclusions. Its presentation must follow owner and Life Area policy. Capture time and learned-at time are different and should be evaluated separately.

Hamel Husain recommends starting with real-trace error analysis and constructing checks around recurring failures. For LifeLog, initially review 30–50 genuine questions or daily interactions, record what failed and why, and promote consequential cases into regressions. Revise the initial scenarios when actual use reveals different needs. [Evaluation guidance](https://hamel.dev/blog/posts/evals-faq/)

LongMemEval's five abilities help identify questions involving updates, multiple sessions and missing evidence. Its V2 preprint also evaluates environment/workflow experience, gotchas and false premises. These suggest tests such as “Has the deadline changed?”, “Did I actually finish it?” and “What assumption in my question is wrong?” Neither benchmark directly measures a reliable school week or whole-life management outcome. [LongMemEval](https://arxiv.org/abs/2410.10813), [LongMemEval-V2, work in progress](https://arxiv.org/abs/2605.12493)

## A bounded Hermes experiment

Classify this as a **Capability/interface integration** over existing memory. Hermes conversation import, if separately wanted, is a **Source** concern. School-specific routines are **Life Area** compositions of base capabilities.

Expose only existing owner/policy-scoped read operations: search, evidence inspection, current commitments, defined aggregates and plan simulation. Preserve LifeLog authentication and citation payloads. Test Hermes against the native assistant on the same approved evidence and questions. Compare correctness, context isolation, latency, cost and user effort.

Start with three on-demand procedures: prepare for tomorrow, resume a project and review the week. A generated runbook gets versioned, tested and reviewed. The integration is valuable only if it improves results or access enough to justify another runtime. The proposal does not install Hermes, provide raw database/shell access, enable an autonomous background model, or replace the Pydantic AI harness.

There are two comparisons to run, because they answer different questions. First compare native LifeLog versus Hermes as clients of the same LifeLog tools; this tests the harness/interface. Then compare the current structured core versus Hermes with a simpler evidence archive on a small common dataset; this tests whether the core's extra semantics and upkeep are worth it. Keep inputs, expected outcomes and permitted actions comparable. Avoid crediting a better model or more source access to the architecture itself.

Actions remain in explicit existing application flows. A future agent-write feature needs its own execution/confirmation/receipt contract. Sharing read tools with another client must not implicitly add that capability.

## Recommended sequence and decision points

1. **Choose three daily promises.** Start/resume work, recover exact evidence and maintain trustworthy commitments. Agree what visible success and failure look like. Keep broader life goals editable and test School as one lens.
2. **Stabilize the baseline.** Fix the date-dependent test and lint findings; preserve/commit the existing work through the ordinary development workflow. Add targeted scoped-tool and interval-semantics checks for the static findings before expanding access.
3. **Compose Today from existing services.** Replace infrastructure-first emphasis with current commitments, feasible next action, changes and coverage. Connect every consequential claim to evidence and correction.
4. **Run a small real-use pilot.** Begin with one week, expand across a second week if useful, retain an independent obligation list during the pilot, and collect real traces. Test noisy input, disconnected devices, source revisions and provider failure—not only happy-path fixtures.
5. **Close the correction loop.** Add an inspectable failure/feedback record, link high-impact failures to regressions, and demonstrate corrected behavior in a later session.
6. **Evaluate the Hermes client and procedures.** Run the bounded comparison above only after the base tools enforce the intended semantics and policy. Adopt components that show a measured advantage.

Do not select another graph database or memory provider merely because a comparable system uses one. First determine which observed failure the replacement would fix and compare it with the current PostgreSQL/evidence model on the same cases. Existing documents already specify many useful principles; delivery should reconcile those promises with the actual surfaces and measurements.

## A pilot scorecard

Track: captures recovered; consequential deadline errors; questions answered with correct support; appropriate abstentions; completion/submission claims with receipts; source gaps disclosed; time to resume/start work; minutes spent correcting/maintaining the system; and model cost/latency. Treat misleading consequential answers and privacy failures individually rather than hiding them inside an average score.

An initial definition of value is: on ordinary days, LifeLog reduces the time and uncertainty involved in remembering, deciding and starting, while its important claims remain inspectable and correctable. The pilot should determine whether this is true.

For this user, start with three School outcomes: recover exactly what the teacher said; maintain accepted, current assignments/deadlines; and choose/start a feasible piece of work. After a term transition, add an archival question and a changed-preference question. This evaluates both immediate usefulness and the lifetime continuity that motivated LifeLog.
