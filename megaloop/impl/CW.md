# CW — nav + capture-fork diet (c16)

Base `mega/impl-cw @945a30a`, local/synthetic only, no push. Input:
REAUDIT-c16 ranked #4 (More-nav diet + dev checkbox behind flag,
items 18/15/25) and #5 (kill the capture fork, item 22); CK plain
headings and CI ratification untouched.

## What a user meets now

- **More drawer: 7 peer rows, not 13–14** (`Layout.jsx`). Four primary
  doors unchanged (Today / Capture / Ask LifeLog / Things to do).
  Inside More: Memories, Inbox, **Your day** (was "Your day & loops",
  now matching the page's own CK heading), School when enabled, then
  two plain-words disclosures — **Look back** (Find a memory, Your
  timeline, Your life, so far) and **Your data & connections** (Where
  this comes from, Apps that can see this, Your files, Phones &
  devices, Parts of your life, Download your data) — then Settings.
  Every old destination keeps its exact route (incl.
  `/settings?tab=clients|ownership`) and stays reachable in the
  drawer; nothing was deleted, only grouped. A deep link (e.g.
  `/files`) lands with More and its group open and the link marked
  `aria-current`. Native `<details>` groups, 44px rows, focus rings:
  keyboard/touch accessible on mobile and desktop; existing drawer
  focus/Escape/inert behavior preserved.
- **No developer checkbox in the drawer.** The one switch lives in
  Settings ("Developer tools", off by default, plain explanation).
  Turning it on adds the System tab there and a Developer tools group
  in the drawer, same-tab, no reload (`lifelog:developer-changed`
  event in `utils/developer.js`); turning it off removes both and
  leaves the System tab if you were on it. Developer routes still
  work by deep link either way, as before.
- **Plain labels land on plain pages**: Sources → "Where this comes
  from", Life Areas → "Parts of your life" (page H1s renamed to
  match), Settings tabs renamed to match the drawer (Apps that can
  see this / Download your data / Phones & devices).
- **One hero capture: say it, photograph it, or type it**
  (`CaptureComposer.jsx`). The two big buttons and the type box are
  now one card with one heading and one save ("Remember"). The
  Remember-vs-"Talk it through" fork and its explanatory paragraph
  are gone; typing summons no choice. **Talk it through is a receipt
  action**: after saving, the receipt (`CaptureUnderstanding`) offers
  it with the exact saved words as the chat draft (subject anchor
  preserved for subject updates; generic draft + capture anchor for
  photo/voice), still unsent until the person sends it in chat.
  Photographing or recording with typed words/staged files present
  now stages the media with the words as caption instead of silently
  dropping them. Attach, paste, drag-drop, Cmd/Ctrl+Enter, Options
  (process on/off), idempotency, and privacy payloads unchanged.
- **Capture page is the same hero** (`Captures.jsx`): its duplicate
  note-form + file-drop with separate Save note / Save files buttons
  is deleted; recent captures list, export/hide/delete/retry kept,
  icon actions gained accessible names and 44px targets. Same APIs
  and payloads (explicit `process: true` = the old omitted default;
  Options can still turn it off).

## Tests (synthetic; borrowed node_modules, load-starved VM)

- New `web/src/components/NavCaptureDiet.test.jsx`: **5 passed** —
  7 peer rows in More, no ontology labels/dev checkbox, all 14 old
  destinations reachable with exact hrefs, deep link opens its group
  with `aria-current`, Settings switch reveals/hides System tab +
  drawer developer group same-tab, hero say/photo/type with no fork
  before save and Talk on the receipt, typed caption preserved when
  photographing.
- Updated tests that encoded the old fork/drawer: FirstUse
  (Talk-after-save with exact draft, Capture page = hero),
  TrackerPixels (no drawer checkbox; flag reveals group), FrontDoor
  (renamed Settings tab).
- Regression: FirstUse + TrackerPixels **32 passed**; FrontDoor +
  Dashboard + ManualDefinitionDemotion **11 passed**. ESLint clean on
  touched files; `vite build` succeeds. Full web suite not run.

## Honest gaps

- Grouping is not deletion: all 14 destinations still exist one tap
  deeper. If a destination should die outright (e.g. Life Areas as a
  page, REAUDIT-c16 still-reachable #4), that is a product call this
  lane did not make.
- Talk on the receipt is still gated on understanding being available
  and not privacy-disabled, as the old "Ask about this original" was;
  a save-only (`process: false`) capture gets no Talk link.
- Real camera/microphone, mobile layout, and screen-reader passes are
  unproven (jsdom only); hero buttons stack under 420px by class, not
  by device check.
- iOS untouched (still uncompiled); its nav/capture parity is owed
  whenever it compiles.
