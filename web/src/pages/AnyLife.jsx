import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import {
  anylifeAPI, capturesAPI, openLoopsAPI, personalDayAPI,
} from '../services/api';
import { confidenceWord } from '../utils/confidenceWords';

// Any-life surface (cycle 4 impl V). The machinery — personal day,
// commitment shapes, attribution, open loops, voice ratification —
// existed behind APIs with no owner-visible surface. This page shows
// each proposal with its evidence and lets the owner ratify or correct
// in one tap. Nothing here applies itself: a proposal changes nothing
// until the owner says yes. Subject walls (megaloop Y) are enforced
// partitions; the page reports consent state and what is not built.

const LOOP_KINDS = {
  waiting_on_them: 'Waiting on them',
  owe_reply: 'You owe a reply',
  owe_deliverable: 'You said you’d send something',
  owed_to_me: 'They said they’d send something',
  confirmed_watch: 'Watching',
  inferred_gap: 'Something may be missing',
};

const STATE_FR = {
  unknown: 'inconnu', upcoming: 'à venir', due_soon: 'bientôt',
  due: 'à faire', overdue: 'en retard',
};

function shapeLine(item, language = 'en') {
  const state = item.shape_state || {};
  const shape = item.shape || {};
  const fr = language === 'fr';
  if (shape.type === 'interval') {
    const days = shape.every_minutes / 1440;
    // Slow cadences read as rhythms, not minute counts: an annual
    // thing is "chaque année", never "every 525600 minutes".
    const every = days >= 2555 ? (fr ? 'tous les dix ans' : 'every ten years')
      : days >= 550 ? (fr ? 'tous les quelques années' : 'every few years')
        : days >= 300 ? (fr ? 'chaque année' : 'every year')
          : days >= 90 ? (fr ? 'chaque saison' : 'every season')
            : shape.every_minutes >= 1440
              ? (fr ? `tous les ${Math.round(days)} jours`
                : `every ${Math.round(days)} day(s)`)
              : shape.every_minutes >= 60
                ? (fr ? `toutes les ${Math.round(shape.every_minutes / 60)} heures`
                  : `every ${Math.round(shape.every_minutes / 60)} hour(s)`)
                : (fr ? `toutes les ${shape.every_minutes} minutes`
                  : `every ${shape.every_minutes} minutes`);
    const stateText = fr
      ? (STATE_FR[state.state] || state.state)
      : state.state.replaceAll('_', ' ');
    if (state.state === 'unknown') {
      return fr
        ? `${every} · dernière fois inconnue, aucun horaire inventé`
        : `${every} · last done unknown, so no schedule is invented`;
    }
    const since = state.minutes_since_last == null ? ''
      : days >= 90
        ? (fr
          ? ` · il y a ${Math.round(state.minutes_since_last / 1440)} jours`
          : ` · ${Math.round(state.minutes_since_last / 1440)} days since last done`)
        : (fr
          ? ` · il y a ${state.minutes_since_last} min`
          : ` · ${state.minutes_since_last} min since last done`);
    const cadence = state.cadence
      ? (fr
        ? ` · prochaine fois dans ${Math.max(0, Math.round(state.cadence.days_until_next))} jours`
        : ` · next in ${Math.max(0, Math.round(state.cadence.days_until_next))} days`)
      : '';
    return `${every} · ${stateText}${since}${cadence}`;
  }
  if (shape.type === 'threshold') {
    return `${shape.metric} ${shape.comparator === 'lte' ? '≤' : '≥'} `
      + `${shape.threshold_value}${shape.unit ? ` ${shape.unit}` : ''} · `
      + (state.current_value == null
        ? 'current value not observed yet'
        : `now ${state.current_value} · ${state.state.replaceAll('_', ' ')}`);
  }
  if (shape.type === 'owed_to_me') {
    const amount = shape.amount != null
      ? `${shape.currency ? `${shape.currency} ` : '$'}${shape.amount}` : '';
    return `${shape.counterparty} owes you ${amount} · `
      + `${state.state.replaceAll('_', ' ')}`
      + (state.days_late ? ` · ${state.days_late} day(s) late` : '')
      + ' · sent is not paid';
  }
  if (shape.type === 'window') {
    return `sometime ${String(shape.window_start || '').slice(0, 10)} → `
      + `${String(shape.window_end || '').slice(0, 10)} · `
      + state.state.replaceAll('_', ' ');
  }
  return state.state || shape.type || '';
}

function proposalLine(proposal, language) {
  return shapeLine({ shape: proposal.shape, shape_state: { state: 'proposed' } }, language);
}

function PersonalDaySection({ data, invalidate, labels }) {
  const [correction, setCorrection] = useState('');
  const [note, setNote] = useState('');
  const propose = useMutation({
    mutationFn: personalDayAPI.propose,
    onSuccess: (result) => {
      setNote(result.proposal
        ? 'Here’s what I inferred. Nothing changes until you say yes.'
        : 'Not enough evidence yet to propose a day boundary.');
      invalidate();
    },
  });
  const ratify = useMutation({
    mutationFn: (body) => personalDayAPI.ratify(body),
    onSuccess: () => { setNote('Your day now starts at that boundary.'); invalidate(); },
  });
  const clear = useMutation({
    mutationFn: personalDayAPI.clear,
    onSuccess: () => { setNote('Back to calendar days.'); invalidate(); },
  });
  const { current, anchor, proposal } = data;
  return <section className="memory-card space-y-3" aria-label="Your personal day">
    <h2 className="section-title">{labels?.your_day || 'Your day'}</h2>
    <p className="text-sm text-stone-700">
      {anchor
        ? <>Your day starts at <strong>{current.boundary_time}</strong> ({data.timezone}),
          so “today” is the day that began then — currently labelled {current.label}.</>
        : <>Days currently follow the calendar (midnight, {data.timezone}).
          If you sleep or work across midnight, I can infer your real boundary.</>}
    </p>
    {proposal && <div className="rounded-xl bg-teal-50 border border-teal-200 p-4 space-y-2">
      <p className="text-sm text-teal-950">
        I think your day starts around <strong>{proposal.boundary_time}</strong>
        {proposal.sleep_start && proposal.sleep_end
          ? <> and you sleep roughly {proposal.sleep_start}–{proposal.sleep_end}</> : null}
        {confidenceWord(proposal.confidence)
          ? <> ({confidenceWord(proposal.confidence)})</> : null}.
      </p>
      {proposal.evidence && <p className="text-xs text-teal-900">
        Evidence: {Array.isArray(proposal.evidence)
          ? proposal.evidence.join('; ') : String(proposal.evidence)}
      </p>}
      <p className="text-xs text-teal-900">
        This is only a proposal — briefs and reminders keep the current
        boundary until you confirm it.
      </p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn-primary" disabled={ratify.isPending}
          onClick={() => ratify.mutate({})}>Yes, that’s my day</button>
        <label className="text-sm text-stone-700">
          Or correct it:{' '}
          <input type="time" className="input-field w-auto" value={correction}
            onChange={(event) => setCorrection(event.target.value)}
            aria-label="Correct day boundary" />
        </label>
        <button type="button" className="btn-secondary"
          disabled={!correction || ratify.isPending}
          onClick={() => ratify.mutate({ boundary_time: correction })}>
          Use this boundary
        </button>
      </div>
    </div>}
    <div className="flex flex-wrap gap-2">
      <button type="button" className="btn-secondary" disabled={propose.isPending}
        onClick={() => propose.mutate()}>
        {propose.isPending ? 'Looking…' : 'Look for my day pattern'}
      </button>
      {anchor && <button type="button" className="quiet-button"
        disabled={clear.isPending} onClick={() => clear.mutate()}>
        Use calendar days instead
      </button>}
    </div>
    {note && <p role="status" className="text-sm text-stone-600">{note}</p>}
    {(propose.isError || ratify.isError || clear.isError) && (
      <p role="alert" className="text-sm text-rose-700">
        That didn’t save. Nothing was changed; try again.
      </p>)}
  </section>;
}

function ShapesSection({ data, invalidate, labels, language }) {
  const [proposals, setProposals] = useState(null);
  const scan = useMutation({
    mutationFn: () => anylifeAPI.scanShapeProposals(),
    onSuccess: (result) => setProposals(result.proposals || []),
  });
  const accept = useMutation({
    mutationFn: (proposal) => anylifeAPI.acceptShapeProposal(
      proposal.capture_id, proposal.proposal_key),
    onSuccess: (_result, proposal) => {
      setProposals((current) => (current || [])
        .filter((item) => item.proposal_key !== proposal.proposal_key));
      invalidate();
    },
  });
  return <section className="memory-card space-y-3" aria-label="Things that repeat, wait, or are owed to you">
    <h2 className="section-title">{labels?.shapes || 'Things that repeat, wait, or are owed to you'}</h2>
    {data.shaped.length === 0
      ? <p className="text-sm text-stone-600">
          None yet. Things that repeat, have a window, or are money owed
          to you can live here instead of being squeezed into a due date.
          {data.plain_due_count > 0
            ? ` (${data.plain_due_count} ordinary due-date item(s) are on Things to do.)`
            : ''}
        </p>
      : <ul className="space-y-2">
          {data.shaped.map((item) => <li key={item.id}
            className="rounded-xl border border-stone-200 p-3">
            <p className="text-sm font-medium text-stone-900">{item.title}</p>
            <p className="text-sm text-stone-600">{shapeLine(item, language)}</p>
            {item.subject?.kind === 'other' && (
              <p className="text-xs text-stone-500">
                About {item.subject.label || 'someone else'}, not you.
              </p>)}
            {item.shape?.inferred && (
              <p className="text-xs text-stone-500">
                LifeLog worked this out from your capture; you confirmed it.
              </p>)}
          </li>)}
        </ul>}
    <button type="button" className="btn-secondary" disabled={scan.isPending}
      onClick={() => scan.mutate()}>
      {scan.isPending ? 'Reading captures…' : 'Look in my captures for these'}
    </button>
    {scan.isError && <p role="alert" className="text-sm text-rose-700">
      Couldn’t scan captures. Nothing was created.</p>}
    {proposals !== null && (proposals.length === 0
      ? <p role="status" className="text-sm text-stone-600">
          Nothing explicit found. I only suggest one of these when your
          own words state it (“every 3 hours”, “owes me $450”, …).</p>
      : <ul className="space-y-2" aria-label="Suggestions from your captures">
          {proposals.map((proposal) => <li key={proposal.proposal_key}
            className="rounded-xl bg-amber-50 border border-amber-200 p-3 space-y-1">
            <p className="text-sm font-medium text-stone-900">{proposal.title}</p>
            <p className="text-sm text-stone-700">{proposalLine(proposal, language)}</p>
            <p className="text-xs text-stone-600">
              From your capture: “{proposal.evidence}”
              {confidenceWord(proposal.confidence)
                ? ` · ${confidenceWord(proposal.confidence)}` : ''}
            </p>
            <button type="button" className="btn-primary" disabled={accept.isPending}
              onClick={() => accept.mutate(proposal)}>
              Yes, track it like that
            </button>
          </li>)}
        </ul>)}
    {accept.isError && <p role="alert" className="text-sm text-rose-700">
      That suggestion no longer matches the capture, so nothing was created.
      Scan again.</p>}
  </section>;
}

function OpenLoopsSection({ loops, invalidate, labels }) {
  const [draftNote, setDraftNote] = useState('');
  const act = useMutation({
    mutationFn: ({ id, action }) => {
      if (action === 'ratify') return openLoopsAPI.ratify(id);
      if (action === 'drop') return openLoopsAPI.drop(id);
      if (action === 'done') return openLoopsAPI.done(id);
      if (action === 'snooze') {
        return openLoopsAPI.snooze(
          id, new Date(Date.now() + 24 * 3600 * 1000).toISOString());
      }
      return openLoopsAPI.draft(id);
    },
    onSuccess: invalidate,
  });
  const approve = useMutation({
    mutationFn: (id) => openLoopsAPI.approveDraft(id),
    onSuccess: (result) => {
      setDraftNote(result.instruction
        || 'Draft is yours to send — LifeLog never sends it for you.');
      invalidate();
    },
  });
  return <section className="memory-card space-y-3" aria-label="Waiting on someone">
    <h2 className="section-title">{labels?.open_loops || 'Waiting on someone (or they on you)'}</h2>
    {loops.length === 0
      ? <p className="text-sm text-stone-600">
          Nobody is waiting on anybody. When a thread goes quiet past its
          usual rhythm, or you promise something in writing, it can appear
          here — as a suggestion first, never as a fact.</p>
      : <ul className="space-y-2">
          {loops.map((loop) => <li key={loop.id}
            className="rounded-xl border border-stone-200 p-3 space-y-1">
            <p className="text-sm font-medium text-stone-900">
              {LOOP_KINDS[loop.kind] || loop.kind}
              {loop.counterparty ? ` · ${loop.counterparty}` : ''}
              {' '}<span className="text-xs font-normal text-stone-500">
                {loop.state === 'proposed' ? 'proposed — not confirmed' : loop.state}
              </span>
            </p>
            <p className="text-sm text-stone-700">{loop.title}</p>
            {loop.why_now && <p className="text-xs text-stone-600">
              Why now: {loop.why_now}</p>}
            {(loop.evidence || []).slice(0, 2).map((item, index) => (
              <p key={index} className="text-xs text-stone-500">
                “{item.quote || item.text || ''}”</p>))}
            {loop.closure_state === 'proposed' && (
              <p className="text-xs text-amber-800">
                Something suggests this closed. Confirm done?</p>)}
            {loop.draft_text && <div className="rounded-lg bg-stone-50 p-3">
              <p className="text-sm whitespace-pre-wrap">{loop.draft_text}</p>
              <button type="button" className="btn-secondary mt-2"
                disabled={approve.isPending}
                onClick={() => approve.mutate(loop.id)}>
                Approve draft (you send it)
              </button>
            </div>}
            <div className="flex flex-wrap gap-2 pt-1">
              {loop.state === 'proposed' && (
                <button type="button" className="btn-primary" disabled={act.isPending}
                  onClick={() => act.mutate({ id: loop.id, action: 'ratify' })}>
                  Yes, that’s still open</button>)}
              <button type="button" className="btn-secondary" disabled={act.isPending}
                onClick={() => act.mutate({ id: loop.id, action: 'done' })}>Done</button>
              <button type="button" className="quiet-button" disabled={act.isPending}
                onClick={() => act.mutate({ id: loop.id, action: 'snooze' })}>
                Snooze a day</button>
              <button type="button" className="quiet-button" disabled={act.isPending}
                onClick={() => act.mutate({ id: loop.id, action: 'draft' })}>
                Draft a follow-up</button>
              <button type="button" className="quiet-button" disabled={act.isPending}
                onClick={() => act.mutate({ id: loop.id, action: 'drop' })}>
                Not waiting on anyone</button>
            </div>
          </li>)}
        </ul>}
    {draftNote && <p role="status" className="text-sm text-stone-600">{draftNote}</p>}
    {(act.isError || approve.isError) && (
      <p role="alert" className="text-sm text-rose-700">
        That didn’t save. Nothing was changed.</p>)}
  </section>;
}

function AttributionSection({ queue, invalidate, labels }) {
  const correct = useMutation({
    mutationFn: ({ id, value }) => capturesAPI.correctAttribution(id, value),
    onSuccess: invalidate,
  });
  return <section className="memory-card space-y-3" aria-label="Who is this about">
    <h2 className="section-title">{labels?.attribution || 'Who is this from, and about?'}</h2>
    {queue.length === 0
      ? <p className="text-sm text-stone-600">
          Nothing ambiguous. When a capture might be someone else’s — a
          shared device, a partner logging for the baby — it waits here
          instead of quietly becoming a fact about you.</p>
      : <ul className="space-y-2">
          {queue.map((item) => <li key={item.capture_id}
            className="rounded-xl border border-stone-200 p-3 space-y-1">
            <p className="text-sm text-stone-800">
              {item.snippet || '(no text)'} </p>
            <p className="text-xs text-stone-500">
              Currently: from {item.actor_label || item.actor_kind},
              about {item.subject_label || item.subject_kind}
              {confidenceWord(item.attribution_confidence)
                ? ` · ${confidenceWord(item.attribution_confidence)}` : ''}
              {' '}· <Link className="underline" to={`/captures/${item.capture_id}`}>
                open capture</Link>
            </p>
            <div className="flex flex-wrap gap-2">
              <button type="button" className="btn-secondary"
                disabled={correct.isPending}
                onClick={() => correct.mutate({ id: item.capture_id, value: {
                  actor_kind: 'owner', subject_kind: 'self' } })}>
                Mine, about me</button>
              <button type="button" className="btn-secondary"
                disabled={correct.isPending}
                onClick={() => correct.mutate({ id: item.capture_id, value: {
                  actor_kind: 'other' } })}>
                Someone else’s</button>
              <button type="button" className="quiet-button"
                disabled={correct.isPending}
                onClick={() => correct.mutate({ id: item.capture_id, value: {
                  actor_kind: 'unknown', subject_kind: 'unknown' } })}>
                Not sure — keep it out of my brief</button>
            </div>
          </li>)}
        </ul>}
    {correct.isError && <p role="alert" className="text-sm text-rose-700">
      Correction didn’t save.</p>}
  </section>;
}

function VoiceAndWallsSection({ voice, walls, labels }) {
  return <>
    <section className="memory-card space-y-3" aria-label="Questions by voice">
      <h2 className="section-title">{labels?.voice || 'Questions by voice'}</h2>
      {voice.any_active_ratify_grant
        ? <p className="text-sm text-stone-700">
            A voice client may ask you at most {voice.max_questions_per_day}{' '}
            question a day, and only about reversible things.
            {' '}{voice.pending_voice_ratifiable} item(s) could be asked about.
            {voice.last_answer
              ? ` Last answer: ${voice.last_answer.action.replace('ratified_', '')}.`
              : ' No voice answers yet.'}
          </p>
        : <p className="text-sm text-stone-700">
            No clock or voice device currently has permission to ask you
            questions. You can allow one under{' '}
            <Link className="underline" to="/settings?tab=clients">
              Connected Apps</Link> if you want one question at wake.</p>}
      <ul className="text-sm text-stone-600 space-y-1">
        {voice.ratify_grants.map((grant) => <li key={grant.id}>
          {grant.name} — {grant.active ? 'active' : 'revoked or expired'}
          {' '}· {grant.scope === 'whole_life' ? 'whole life' : 'scoped areas'}
        </li>)}
      </ul>
      <p className="text-xs text-stone-500">{voice.never_by_voice}</p>
    </section>
    <section className="memory-card space-y-3" aria-label="People this is about">
      <h2 className="section-title">{labels?.people || 'People this is about'}</h2>
      {walls.subjects.length === 0
        ? <p className="text-sm text-stone-600">Only you so far.</p>
        : <ul className="text-sm text-stone-700 space-y-1">
            {walls.subjects.map((subject) => (
              <li key={`${subject.kind}-${subject.label || ''}`}>
                {subject.label || (subject.kind === 'self' ? 'You' : subject.kind)}
                {' '}· {subject.captures} capture(s)
                {subject.commitments ? ` · ${subject.commitments} commitment(s)` : ''}
                {subject.quarantined_captures
                  ? ` · ${subject.quarantined_captures} kept out of your brief`
                  : ''}
              </li>))}
          </ul>}
      <div className="rounded-xl bg-stone-50 border border-stone-200 p-3 space-y-1">
        <p className="text-sm text-stone-800">
          Each person's records stay separate, and only move with
          recorded permission. When LifeLog is unsure whose something
          is, it keeps it out rather than guessing.</p>
        <p className="text-xs text-stone-600">
          Record someone’s permission, limit an app to just them, or
          close their records under{' '}
          <Link className="underline" to="/settings?tab=clients">
            Connected Apps</Link>.</p>
        <details className="text-xs text-stone-500">
          <summary className="cursor-pointer">What is and isn't enforced, in detail</summary>
          <p className="mt-1">Enforced today: {walls.enforced_today.join('; ')}.</p>
          <p className="mt-1">Not built yet: {walls.not_built.join('; ')}.</p>
        </details>
      </div>
    </section>
  </>;
}

function ReminderTimingSection({ data, labels, language }) {
  if (!data) return null;
  const fr = language === 'fr';
  const learned = data.learned;
  return <section className="memory-card space-y-3" aria-label="Reminder timing">
    <h2 className="section-title">
      {labels?.reminder_timing || 'When reminders land'}</h2>
    {learned && data.learned_applies
      ? <p className="text-sm text-stone-700">
          {fr
            ? <>D’après vos habitudes ({learned.sample_count} signaux), les
              rappels arrivent {learned.lead_days > 0
                ? `${learned.lead_days} jour(s) avant, ` : 'le jour même, '}
              vers {learned.local_time}. Touchez « Trop tôt » ou
              « Trop tard » sur un rappel et cela s’ajuste.</>
            : <>From your habits, reminders
              land {learned.lead_days > 0
                ? `${learned.lead_days} day(s) before, ` : 'the same day, '}
              around {learned.local_time}. Tap “Too early” or “Too late”
              on a reminder and this adapts.</>}
        </p>
      : <p className="text-sm text-stone-700">
          {data.preset_chosen
            ? (fr
              ? 'Vous avez choisi un horaire fixe; l’apprentissage ne le remplace jamais. Vous pouvez le lui rendre dans Réglages.'
              : 'You chose a fixed timing earlier, so learning never overrides it. You can hand it back to learning in Settings.')
            : (fr
              ? 'Pas encore assez d’habitudes observées; les rappels suivent le matin même, vers 09:00.'
              : 'Not enough observed habit yet; reminders use the standard morning-of, around 09:00.')}
        </p>}
  </section>;
}

export default function AnyLife() {
  const client = useQueryClient();
  const surface = useQuery({
    queryKey: ['anylife-surface'], queryFn: anylifeAPI.surface,
  });
  const invalidate = () => client.invalidateQueries(
    { queryKey: ['anylife-surface'] });
  if (surface.isLoading) {
    return <p role="status" className="text-stone-500">Loading your day…</p>;
  }
  if (surface.isError) {
    return <p role="alert" className="text-rose-700">
      Couldn’t load this view.{' '}
      <button type="button" className="underline"
        onClick={() => surface.refetch()}>Try again</button></p>;
  }
  const data = surface.data;
  return <div className="max-w-4xl mx-auto space-y-6">
    <header className="space-y-2">
      <p className="eyebrow">Your day, as LifeLog understands it</p>
      <h1 className="page-title">{data.labels?.page_title || 'Your day'}</h1>
      <p className="text-sm text-stone-600">
        LifeLog works out how your life runs and suggests; you confirm or
        correct in one tap. Silence is fine — unconfirmed things stay
        tentative and change nothing.
      </p>
    </header>
    <PersonalDaySection data={data.personal_day} invalidate={invalidate}
      labels={data.labels} />
    <ReminderTimingSection data={data.reminder_timing} labels={data.labels}
      language={data.language} />
    <ShapesSection data={data.commitments} invalidate={invalidate}
      labels={data.labels} language={data.language} />
    <OpenLoopsSection loops={data.open_loops} invalidate={invalidate}
      labels={data.labels} />
    <AttributionSection queue={data.attribution_queue} invalidate={invalidate}
      labels={data.labels} />
    <VoiceAndWallsSection voice={data.voice_ratify} walls={data.subject_walls}
      labels={data.labels} />
  </div>;
}
