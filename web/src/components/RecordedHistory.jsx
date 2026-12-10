import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { historyAPI } from '../services/api';

const utc = value => value && new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`).toLocaleString();

export default function RecordedHistory() {
  const [day, setDay] = useState(() => {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  });
  const [cursors, setCursors] = useState([null]);
  const start = new Date(`${day}T00:00:00`);
  const end = new Date(start);
  end.setDate(end.getDate() + 1);
  const cursor = cursors.at(-1);
  const query = useQuery({
    queryKey: ['recorded-history', day, cursor],
    queryFn: () => historyAPI.list({ start_at: start.toISOString(), end_at: end.toISOString(), limit: 100, cursor }),
    enabled: Boolean(day),
  });
  const coverage = useQuery({
    queryKey: ['processing-day', day],
    queryFn: () => historyAPI.day({ day, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }),
    enabled: Boolean(day),
  });
  return <section aria-label="Recorded history" className="space-y-4">
    <p>Timestamped source records remain available while interpretation is pending or unavailable. Calendar entries describe plans.</p>
    <label>Day <input aria-label="History day" type="date" value={day} onChange={e => { setDay(e.target.value); setCursors([null]); }} /></label>
    <button className="btn-secondary ml-4" onClick={() => { query.refetch(); coverage.refetch(); }}>Refresh records</button>
    {coverage.data && <aside className="card text-sm" aria-label="Daily processing coverage">
      <p>AI usage on this day (processing time): C${coverage.data.usage.known_or_estimated_cad.toFixed(4)}
        {coverage.data.usage.cost_complete ? ' recorded or estimated' : ' known subtotal — some request costs are unavailable'}.
        {' '}{coverage.data.usage.requests} provider requests.</p>
      <p>Evidence from this day: {Object.entries(coverage.data.coverage).map(([status, count]) => `${count} ${status.replaceAll('_', ' ')}`).join(', ') || 'No records'}.</p>
      <p>Successful processing does not establish complete understanding.</p>
      {coverage.data.raw_batches_awaiting_normalization > 0 && <p>{coverage.data.raw_batches_awaiting_normalization} received batches await normalization.</p>}
    </aside>}
    {coverage.isError && <p>Processing coverage is temporarily unavailable; recorded evidence is still accessible.</p>}
    {query.isLoading && <p role="status">Loading recorded history…</p>}
    {query.isError && <p role="alert">Recorded history could not be loaded. Try refreshing.</p>}
    {query.data?.items.length === 0 && <p>No recorded evidence for this day.</p>}
    {query.data?.items.map(item => <article key={`${item.source_type}:${item.id}`} className="card">
      <p className="text-sm text-slate-500">{item.record_kind === 'planned' ? 'Planned event' : 'Recorded evidence'} · {item.event_type}{item.event_type === 'photo_library' ? ' · Metadata only' : ''}</p>
      <h2 className="font-semibold">{item.data?.title || item.data?.app || item.event_type}</h2>
      <p>Occurred: {utc(item.occurred_at)}{item.ended_at ? ` → ${utc(item.ended_at)}` : ''}</p>
      <p className="text-sm text-slate-500">Received: {utc(item.received_at)}</p>
      {item.text && <p className="whitespace-pre-wrap">{item.text}</p>}
      <details><summary>Inspect source record</summary><pre className="whitespace-pre-wrap break-all text-sm">{JSON.stringify(item.data, null, 2)}</pre></details>
      {item.source_type === 'capture' && <a className="underline" href={`/captures/${item.id}`}>Open capture</a>}
    </article>)}
    <div className="flex gap-4">
      {cursors.length > 1 && <button className="btn-secondary" onClick={() => setCursors(cursors.slice(0, -1))}>Previous records</button>}
      {query.data?.next_cursor && <button className="btn-secondary" onClick={() => setCursors([...cursors, query.data.next_cursor])}>Older records</button>}
    </div>
  </section>;
}
