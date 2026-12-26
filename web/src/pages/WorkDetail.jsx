import { useState } from 'react';
import { useParams, Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import MemoryCorrection from '../components/MemoryCorrection';
import { personalAPI } from '../services/api';
import { dueLabel } from '../utils/commitmentDates';
import { formatDate } from '../utils/dateUtils';

export default function WorkDetail() {
  const { id } = useParams();
  const client = useQueryClient();
  const [minutes, setMinutes] = useState(15);
  const [newStep, setNewStep] = useState('');
  const [localFocus, setFocus] = useState(null);
  const active = useQuery({ queryKey: ['active-focus'], queryFn: personalAPI.activeFocus, refetchInterval: 10000 });
  const focus = localFocus || (active.data?.commitment_id === id ? active.data : null);
  const detail = useQuery({ queryKey: ['commitment', id], queryFn: () => personalAPI.commitment(id) });
  const parts = useQuery({ queryKey: ['breakdown', id], queryFn: () => personalAPI.breakdown(id) });
  const workload = useQuery({ queryKey: ['current-work'], queryFn: personalAPI.workload, refetchInterval: 10000 });
  const invalidate = () => ['commitment', 'capture-understanding', 'inbox', 'breakdown', 'current-work', 'school-workload', 'school-work', 'school-today'].forEach((key) => client.invalidateQueries({ queryKey: [key] }));
  const change = useMutation({
    mutationFn: async ({ state }) => state === 'worked'
      ? personalAPI.progress(id, { amount: minutes, unit: 'minutes', note: `Worked for ${minutes} minutes` })
      : personalAPI.outcome(id, state), onSuccess: invalidate,
  });
  const start = useMutation({ mutationFn: () => personalAPI.startFocus({ commitment_id: id, planned_minutes: minutes }), onSuccess: (value) => { setFocus(value); client.setQueryData(['active-focus'], value); } });
  const finish = useMutation({ mutationFn: () => personalAPI.finishFocus(focus.id, { status: 'completed' }), onSuccess: () => { setFocus(null); client.setQueryData(['active-focus'], null); invalidate(); } });
  const reminder = useMutation({
    mutationFn: (payload) => personalAPI.setReminder(id, { ...payload, deadline_timezone: detail.data?.data?.deadline_timezone || Intl.DateTimeFormat().resolvedOptions().timeZone }),
    onSuccess: invalidate,
  });
  const addStep = useMutation({
    mutationFn: (title) => personalAPI.addBreakdown(id, { title }),
    onSuccess: () => { setNewStep(''); invalidate(); },
  });
  if (detail.isLoading) return <p>Loading your work…</p>;
  if (detail.error) return <p role="alert">Could not load this commitment. <Link to="/work">Return to Things to do</Link></p>;
  const record = detail.data;
  const next = workload.data?.next_action?.commitment_id === id ? workload.data.next_action.step : null;
  const current = workload.data?.items?.find((item) => item.id === id);
  const closed = ['completed', 'cancelled'].includes(record.status);
  const correctable = current?.can_keep_as_memory;
  const delivered = record.data?.completion_verification;
  const delivery = { submit: ['submitted', 'I submitted it'], send: ['delivered', 'I sent it'], deliver: ['delivered', 'I delivered it'], pay: ['paid', 'I paid it'] }[record.data?.fulfillment_action];
  return <div className="max-w-4xl mx-auto space-y-5">
    <Link className="text-sm text-teal-800 hover:underline" to="/work">← Things to do</Link>
    <header><h1 className="page-title">{record.title}</h1><p className="text-stone-600 mt-2">{dueLabel(record)}</p><p className="text-sm text-stone-500 mt-1 capitalize">{record.status.replaceAll('_', ' ')}{record.data?.source_verified ? ' · Confirmed by source' : ''}</p></header>
    {record.data?.kept_as_memory && <p role="status" className="rounded-xl bg-teal-50 px-4 py-3 text-sm text-teal-900">Kept as a memory. Task and pending reminders removed.</p>}
    {!!record.data?.capture_ids?.length && <section className="memory-card space-y-3">
      <h2 className="section-title">Where this came from</h2>
      <div className="flex gap-4 flex-wrap text-sm">{record.data.capture_ids.map((source, index) =>
        <Link className="text-teal-800 underline" key={source} to={`/captures/${source}`}>Open original{record.data.capture_ids.length > 1 ? ` ${index + 1}` : ''} →</Link>)}</div>
      {correctable && !focus && <MemoryCorrection id={id} />}
    </section>}
    {!closed && next && <section className="rounded-2xl border border-teal-200 bg-teal-50/60 p-5"><p className="text-xs font-semibold uppercase tracking-wide text-teal-800">Suggested Start</p><h2 className="text-xl font-semibold text-stone-900 mt-1">{next.title}</h2>{next.evidence_quote && <blockquote className="border-l-2 border-teal-500 pl-3 mt-3 text-sm text-stone-700">“{next.evidence_quote}”</blockquote>}<p className="text-xs text-stone-500 mt-2">A small first step to get moving.</p></section>}
    {!closed && (record.due_at || record.data?.due_date) && <section className="rounded-2xl border border-stone-200 bg-white p-5 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold text-stone-900">Reminder</h2>
        {current?.reminder_at ?
          <span className="text-sm text-teal-800">{formatDate(current.reminder_at, 'MMM d, yyyy · p')}{current.reminder_default === 'instructions' ? ' · From what you told LifeLog' : current.reminder_default ? ' · From your settings' : ''}</span>
          : current?.reminder_disabled ? <span className="text-sm text-stone-500">Off</span>
          : current ? <span className="text-sm text-stone-500">No upcoming reminder</span> : null}
      </div>
      {current?.reminder_message && current.reminder_state !== 'none' &&
        <p role="status" className={`text-sm ${['awaiting_phone_sync', 'missed'].includes(current.reminder_state) ? 'text-amber-800' : 'text-stone-600'}`}>{current.reminder_message}</p>}
      <div className="flex flex-wrap gap-2">
        {[
          { label: 'Day before (9 AM)', payload: { reminder_phrase: 'the day before' } },
          { label: 'Evening before (7 PM)', payload: { reminder_phrase: 'evening before' } },
          { label: 'Morning of (9 AM)', payload: { reminder_phrase: 'morning of' } },
          ...(record.due_at ? [{ label: '2 hours before', payload: { reminder_phrase: '2 hours before' } }] : []),
          { label: 'Off', payload: { clear: true } },
        ].map((opt) => (
          <button
            key={opt.label}
            type="button"
            disabled={reminder.isPending}
            onClick={() => reminder.mutate(opt.payload)}
            className="rounded-xl border border-stone-300 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 hover:border-teal-600 hover:text-teal-900 disabled:opacity-50"
          >
            {opt.label}
          </button>
        ))}
      </div>
      {reminder.isSuccess && <p role="status" className="text-xs text-teal-800">{reminder.data?.cleared ? 'Pending reminder cleared.' : reminder.data?.scheduled_for ? `Reminder scheduled for ${formatDate(reminder.data.scheduled_for, 'MMM d, yyyy · p')}.` : 'Reminder preference saved. It will activate once this task is confirmed.'}</p>}
      {reminder.isError && <p role="alert" className="text-xs text-rose-700">Could not update reminder timing.</p>}
    </section>}
    <section className="rounded-2xl border border-stone-200 bg-white p-5 space-y-3">
      <h2 className="font-semibold text-stone-900">Steps</h2>
      <ol className="space-y-2 list-decimal list-inside text-sm text-stone-800">{parts.data?.filter((part) => part.status !== 'cancelled').map((part) => <li key={part.id}>{part.title} <span className="text-xs text-stone-500">· {part.status}</span></li>)}</ol>
      {!parts.data?.length && <p className="text-sm text-stone-500">No separate steps recorded.</p>}
      {!closed && personalAPI.addBreakdown && (
        <form onSubmit={(event) => { event.preventDefault(); if (newStep.trim()) addStep.mutate(newStep.trim()); }} className="flex gap-2 pt-2">
          <input
            aria-label="Add a step"
            value={newStep}
            onChange={(e) => setNewStep(e.target.value)}
            placeholder="Break it down — add a small step…"
            className="flex-1 rounded-xl border border-stone-300 px-3 py-1.5 text-sm"
          />
          <button type="submit" disabled={!newStep.trim() || addStep.isPending} className="btn-secondary text-xs">
            {addStep.isPending ? 'Adding…' : 'Add step'}
          </button>
        </form>
      )}
    </section>
    {record.description && <details className="rounded-2xl border border-stone-200 bg-white p-5"><summary className="cursor-pointer font-medium text-stone-800">Notes &amp; details</summary><p className="whitespace-pre-wrap mt-3 text-sm text-stone-700">{record.description}</p></details>}
    {current && <p className="text-sm text-stone-600">Time logged so far: {current.confirmed_minutes || 0} minutes.</p>}
    {active.data?.commitment_id && active.data.commitment_id !== id && <Link className="text-teal-800 underline" to={`/work/${active.data.commitment_id}`}>A focus session is already running. Open it to continue or finish.</Link>}
    <section className="rounded-2xl border border-stone-200 bg-white p-5"><div className={closed && !focus ? "hidden" : "flex flex-wrap items-end gap-3"}><label className="text-sm font-medium text-stone-700">Minutes<input className="input-field mt-1 w-28" type="number" min="1" max="240" value={minutes} onChange={(event) => setMinutes(Number(event.target.value))} /></label>{focus ? <button className="btn-primary" disabled={finish.isPending} onClick={() => finish.mutate()}>Finish focus block</button> : <button className="btn-primary" disabled={start.isPending || record.status === 'completed'} onClick={() => start.mutate()}>Start work</button>}<button className="btn-secondary" disabled={change.isPending} onClick={() => change.mutate({ state: 'worked' })}>Record progress</button><button className="btn-secondary" disabled={change.isPending} onClick={() => change.mutate({ state: 'finished' })}>I finished the work</button>{delivery && <button className="btn-primary" disabled={change.isPending} onClick={() => change.mutate({ state: delivery[0] })}>{delivery[1]}</button>}</div>{record.data?.fulfillment_pending && <p className="text-amber-800 text-sm mt-3">Preparation is finished. Delivery or submission is still outstanding.</p>}{delivered && <p className="text-sm text-stone-600 mt-3">Outcome: {delivered.state}. {delivered.verified ? 'Verified by a source receipt.' : 'Reported by you; not independently verified.'}</p>}{(change.error || start.error || finish.error) && <p role="alert" className="text-rose-700 text-sm mt-3">Could not save that change. Please try again.</p>}{focus && <p role="status" className="text-teal-800 text-sm mt-3">Focus session started. Finish the block to record its elapsed time.</p>}</section>
  </div>;
}
