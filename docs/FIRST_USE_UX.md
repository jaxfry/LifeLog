# First-use UX cleanup

The source inspection found a product mismatch despite optional backend composition: login opened collection statistics; School returned a setup form before showing any work; and every administrative feature had equal navigation weight.

| Question | Finding and correction |
| --- | --- |
| What must a new user do first? | Sign in with the installed account. Home now offers a free-form note, an assistant question draft and current commitments. There is no Life Area wizard. |
| Which setup was necessary? | An account and a configured provider for AI features. School-year dates, a fixed weekday capacity, quiet hours and a recording acknowledgement were not necessary to enter assignments. They no longer gate School. |
| Can someone act immediately? | Home saves notes through the existing capture pipeline. Ask opens the existing assistant with a draft for review and privacy selection. School → Add assignment accepts a title and complete instructions without a term, course or effort estimate. |
| Is navigation about user needs? | Home, Things to do, Ask LifeLog, Memory & capture, Timeline, optional School and Inbox are primary. Exploration, source management, analytics and settings remain under Explore & manage. Mobile navigation starts closed. |
| Are Life Areas optional? | Home, capture, assistant and whole-life commitments require no area creation. School is omitted from navigation and Home when the backend disables it; its route gives a return-home explanation and makes no School requests. Creating other lenses remains optional. There is no new UI toggle for enabling/disabling backend modules. |

## Implementation boundaries

`web/src/pages/Dashboard.jsx` replaces the statistics-first landing screen using existing capture and workload APIs. It does not create a second assistant or memory store. Questions are not silently sent when navigating. Home notes disclose their whole-life visibility and offer an AI processing opt-out; restricted captures still use the existing privacy controls.

`web/src/pages/School.jsx` removes mandatory setup and recording-first primary actions. Courses may be selected or created within assignment entry. Terms can be explicitly added under Courses. Existing recording, timetable, planning, course memory, progress and separate finished/submitted workflows remain available.

`server/app/services/school.py` lazily resolves manual entry containers in the assignment's transaction. When no term exists, a clearly named “Schoolwork added in YEAR” calendar filing bucket is created. Its dates are organizational boundaries, not inferred attendance dates; metadata marks this distinction. An omitted course becomes General schoolwork. PostgreSQL owner locks serialize concurrent first-use writes; a failed assignment rolls back the new containers. Repeated course selection reuses the same course. Explicit course creation still rejects duplicates and preserves existing metadata.

`/api/v1/features` reports the authenticated UI's available School module. This is capability discovery, not a new configuration framework. No database schema change is required.

## Verification and limits

- Frontend component interaction tests cover saving unrestricted notes, processing opt-out, save failures retaining text, assistant draft handoff, assignment entry without setup, mobile navigation defaults, disabled School, and assistant loading state.
- Non-live backend suite: 420 passed, 5 skipped, 3 live tests deselected. Focused tests on a freshly migrated PostgreSQL/pgvector database: 38 passed, including concurrent first-use writes, rollback, ownership checks and assignment workflows.
- Web lint, production build and backend lint pass. Pilot deployment is preceded by a database/storage/Redis backup and preserves existing records.
- Zen browser control was denied. Component tests and HTTP checks do not establish browser layout, keyboard usability or the subjective quality of this experience.
- This is a simpler first use, not adaptive UX. General commitments are visible through Things to do; detailed action/progress controls remain in School for the pilot. Richer archive search and arbitrary-domain commitment editing have not been redesigned. No Teams adapter or autonomous submission is added.
