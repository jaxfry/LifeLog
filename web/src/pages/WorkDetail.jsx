import { useState } from 'react';
import { useParams, Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import MemoryCorrection from '../components/MemoryCorrection';
import { personalAPI } from '../services/api';
import { dueLabel } from '../utils/commitmentDates';

export default function WorkDetail() {
  const { id } = useParams();
  const client = useQueryClient();
  const [minutes, setMinutes] = useState(15);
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
    <Link className="text-blue-700" to="/work">← Things to do</Link>
    <header><h1 className="text-3xl font-bold">{record.title}</h1><p className="text-slate-600 mt-2">{dueLabel(record)}</p><p className="text-sm text-slate-500 mt-1">{record.status.replaceAll('_', ' ')} · {record.data?.source_verified ? 'Source verified' : 'User-reported; not independently verified'}</p></header>
    {record.data?.kept_as_memory && <p role="status">Kept as a memory. Task and pending reminders removed.</p>}
    {!!record.data?.capture_ids?.length && <section className="memory-card space-y-3">
      <h2 className="section-title">Where this came from</h2>
      <div className="flex gap-4 flex-wrap text-sm">{record.data.capture_ids.map((source, index) =>
        <Link className="text-teal-800 underline" key={source} to={`/captures/${source}`}>Open original{record.data.capture_ids.length > 1 ? ` ${index + 1}` : ''} →</Link>)}</div>
      {correctable && !focus && <MemoryCorrection id={id} />}
    </section>}
    {!closed && next && <section className="card border border-indigo-200"><p className="font-semibold text-indigo-700">Suggested Start</p><h2 className="text-xl font-bold mt-1">{next.title}</h2>{next.evidence_quote && <blockquote className="border-l-4 border-indigo-200 pl-3 mt-3">{next.evidence_quote}</blockquote>}<p className="text-sm text-slate-500 mt-2">A short start; remaining effort is unknown.</p></section>}
    <section className="card border border-slate-200"><h2 className="font-bold">Steps</h2><ol className="mt-3 space-y-2">{parts.data?.filter((part) => part.status !== 'cancelled').map((part) => <li key={part.id}>{part.title} <span className="text-sm text-slate-500">· {part.status}</span></li>)}</ol>{!parts.data?.length && <p className="text-slate-500 mt-2">No separate steps recorded.</p>}</section>
    {record.description && <details className="card"><summary className="cursor-pointer font-medium">Original instruction / supporting note excerpt</summary><p className="whitespace-pre-wrap mt-3 text-slate-700">{record.description}</p></details>}
    {current && <p className="text-sm text-slate-600">Recorded work: {current.confirmed_minutes || 0} minutes. This is progress, not a completion estimate.</p>}
    {active.data?.commitment_id && active.data.commitment_id !== id && <Link className="text-indigo-700" to={`/work/${active.data.commitment_id}`}>A focus session is already running. Open it to continue or finish.</Link>}
    <section className="card"><div className={closed && !focus ? "hidden" : "flex flex-wrap items-end gap-3"}><label className="text-sm font-medium">Minutes<input className="input-field mt-1 w-28" type="number" min="1" max="240" value={minutes} onChange={(event) => setMinutes(Number(event.target.value))} /></label>{focus ? <button className="btn-primary" disabled={finish.isPending} onClick={() => finish.mutate()}>Finish focus block</button> : <button className="btn-primary" disabled={start.isPending || record.status === 'completed'} onClick={() => start.mutate()}>Start work</button>}<button className="btn-secondary" disabled={change.isPending} onClick={() => change.mutate({ state: 'worked' })}>Record progress</button><button className="btn-secondary" disabled={change.isPending} onClick={() => change.mutate({ state: 'finished' })}>I finished the work</button>{delivery && <button className="btn-primary" disabled={change.isPending} onClick={() => change.mutate({ state: delivery[0] })}>{delivery[1]}</button>}</div>{record.data?.fulfillment_pending && <p className="text-amber-700 mt-3">Preparation is finished. Delivery or submission is still outstanding.</p>}{delivered && <p className="text-sm text-slate-600 mt-3">Outcome: {delivered.state}. {delivered.verified ? 'Verified by a source receipt.' : 'Reported by you; not independently verified.'}</p>}{(change.error || start.error || finish.error) && <p role="alert" className="text-rose-700 mt-3">Could not save that change. Please try again.</p>}{focus && <p role="status" className="text-indigo-700 mt-3">Focus session started. Finish the block to record its elapsed time.</p>}</section>
  </div>;
}
