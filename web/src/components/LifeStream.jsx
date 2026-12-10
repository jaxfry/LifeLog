import { useInfiniteQuery } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { ArrowUpRight, Circle, Sparkles } from 'lucide-react';
import { historyAPI, timelineAPI } from '../services/api';
import { formatDate, formatTime } from '../utils/dateUtils';

function label(record) {
  const data = record.data || {};
  const candidate = data.title || data.subject || data.name || data.app;
  return (typeof candidate === 'string' && candidate) || record.text?.split('\n')[0]?.slice(0, 150) || record.event_type.replaceAll('_', ' ');
}

function sampleSignature(record) {
  // These are shared normalized event types, independent of the collecting
  // extension. Group repeated samples for display, never infer continuous work.
  if (record.source_type !== 'event' || !['app_usage', 'browsing', 'device_status'].includes(record.event_type)) return null;
  const volatile = new Set(['timestamp', 'start_time', 'end_time', 'duration', 'source_event_id', 'id']);
  const values = Object.entries(record.data || {}).filter(([key]) => !volatile.has(key)).sort(([a], [b]) => a.localeCompare(b));
  return JSON.stringify([record.event_type, record.extension_id, record.source_connection_id, record.device_id, values]);
}

function compactSamples(moments) {
  const result = [];
  for (const moment of moments) {
    const prior = result.at(-1);
    const signature = moment.record && sampleSignature(moment.record);
    const last = prior?.samples?.at(-1) || prior?.record;
    const gap = last && moment.record ? new Date(`${last.occurred_at}Z`) - new Date(`${moment.record.ended_at || moment.time}Z`) : Infinity;
    if (signature && prior?.record && sampleSignature(prior.record) === signature && gap <= 120000 && gap >= -120000) {
      prior.samples = [...(prior.samples || [prior.record]), moment.record];
    } else result.push(moment);
  }
  return result;
}

function SourceRecord({ record }) {
  return <div className="py-3 text-sm">
    <p className="font-medium break-words">{label(record)}</p>
    <p className="text-xs text-stone-500 mt-1">{formatTime(record.occurred_at)} · {record.event_type.replaceAll('_', ' ')} · {record.extension_id === 'capture' ? 'Capture' : record.extension_id}</p>
    {record.text && <p className="whitespace-pre-wrap text-stone-600 mt-3 break-words">{record.text}</p>}
    {record.source_type === 'capture' && <Link className="inline-block text-teal-800 underline mt-2" to={`/captures/${record.id}`}>Open original & understanding</Link>}
    <details className="mt-2 text-xs"><summary className="cursor-pointer text-stone-500">Source details</summary><p className="mt-2 text-stone-500">Received {formatDate(record.received_at, 'MMM d, yyyy · p')}</p><pre className="whitespace-pre-wrap break-all bg-stone-50 rounded-lg p-3 mt-2">{JSON.stringify(record.data, null, 2)}</pre></details>
  </div>;
}

export default function LifeStream({ day, compact = false, recordsOnly = false }) {
  const navigate = useNavigate();
  const start = new Date(`${day}T00:00:00`);
  const end = new Date(start); end.setDate(end.getDate() + 1);
  const valid = !Number.isNaN(start.getTime());
  const history = useInfiniteQuery({ queryKey: ['life-stream', 'records', day], initialPageParam: null,
    queryFn: ({ pageParam }) => historyAPI.list({ start_at: start.toISOString(), end_at: end.toISOString(), limit: 100, cursor: pageParam }),
    getNextPageParam: last => last.next_cursor || undefined, enabled: valid, refetchInterval: 20000 });
  const interpretation = useInfiniteQuery({ queryKey: ['life-stream', 'meaning', day], initialPageParam: 0,
    queryFn: ({ pageParam }) => timelineAPI.getTimeline({ start_date: start.toISOString(), end_date: end.toISOString(), limit: 50, offset: pageParam }),
    getNextPageParam: (last, pages) => last.length === 50 ? pages.length * 50 : undefined,
    enabled: valid && !recordsOnly, refetchInterval: 20000 });
  const records = [...new Map((history.data?.pages.flatMap(page => page.items) || []).map(item => [`${item.source_type}:${item.id}`, item])).values()];
  const entries = recordsOnly ? [] : [...new Map((interpretation.data?.pages.flat() || []).map(item => [item.id, item])).values()];
  const covered = new Set(entries.flatMap(entry => entry.evidence_event_ids || []));
  const moments = entries.map(entry => ({ key: `meaning:${entry.id}`, time: entry.start_time, entry,
    sources: records.filter(record => record.source_type === 'event' && entry.evidence_event_ids?.includes(record.id)) }));
  for (const record of records) {
    if (record.source_type === 'event' && covered.has(record.id)) continue;
    moments.push({ key: `${record.source_type}:${record.id}`, time: record.occurred_at, record });
  }
  moments.sort((a, b) => b.time.localeCompare(a.time) || a.key.localeCompare(b.key));
  const readable = compactSamples(moments);
  const visible = compact ? readable.slice(0, 5) : readable;
  const loading = history.isLoading || (!recordsOnly && interpretation.isLoading);
  return <section className="space-y-4" aria-label="Your life timeline">
    {loading && !moments.length && <p role="status" className="text-stone-500 py-4">Bringing this day together…</p>}
    {history.isError && <p role="alert" className="text-sm text-amber-800">Original records couldn’t be loaded. <button className="underline" onClick={() => history.refetch()}>Try again</button></p>}
    {!recordsOnly && interpretation.isError && <p className="text-sm text-stone-500">Interpretations are unavailable right now. Your original records are still below.</p>}
    {!loading && !history.isError && !moments.length && <div className="memory-card border-dashed py-9"><h3 className="font-semibold">No moments recorded for this day yet</h3><p className="text-sm text-stone-500 mt-2">Connected sources and saved captures will appear here as they arrive.</p><Link className="inline-block mt-4 text-sm text-teal-800 underline" to="/sources">Connect a source</Link></div>}
    {visible.map(moment => <article key={moment.key} className="relative flex gap-4 sm:gap-6">
      <div className="w-14 sm:w-16 shrink-0 pt-5 text-right"><time className="text-xs font-medium text-stone-500">{formatTime(moment.time)}</time></div>
      <div className="absolute left-[4.5rem] sm:left-[5.5rem] top-0 bottom-0 border-l border-stone-200" />
      <div className="memory-card flex-1 min-w-0 ml-3 relative">
        <span className="absolute -left-[1.3rem] top-6 bg-[#f7f7f2] text-teal-700">{moment.entry ? <Sparkles size={14} /> : <Circle size={12} />}</span>
        {moment.entry ? <>
          <p className="eyebrow">Interpreted activity{moment.entry.tags?.includes('provisional') ? ' · Provisional' : ''}</p>
          <h3 className="text-lg font-semibold mt-2">{moment.entry.activity || 'A moment in your day'}</h3>
          {moment.entry.notes && <p className="text-stone-600 text-sm whitespace-pre-wrap mt-3">{moment.entry.notes}</p>}
          <details className="text-sm mt-4"><summary className="cursor-pointer text-teal-800">Supporting records{moment.sources.length ? ` · ${moment.sources.length} loaded` : ''}</summary><div className="divide-y divide-stone-100 mt-2">{moment.sources.map(source => <SourceRecord key={source.id} record={source} />)}</div>{(moment.entry.evidence_event_ids?.length || 0) > moment.sources.length && <p className="text-xs text-stone-500 mt-2">More supporting records may be on older pages. Load more of this day to see them.</p>}{!moment.entry.evidence_event_ids?.length && <p className="text-xs text-stone-500 mt-2">No individual record links are attached to this interpretation.</p>}</details>
        </> : <>
          <p className="eyebrow">{moment.record.record_kind === 'planned' ? 'Planned' : 'Recorded'} · {moment.record.event_type.replaceAll('_', ' ')}{moment.record.event_type === 'photo_library' ? ' · Metadata only' : ''}{moment.samples ? ` · ${moment.samples.length} matching observations` : ''}</p>
          <h3 className="text-lg font-semibold mt-2 break-words">{label(moment.record)}</h3>
          {moment.record.text && <p className="text-sm text-stone-600 mt-3 line-clamp-3 whitespace-pre-wrap">{moment.record.text}</p>}
          {moment.samples && <p className="text-xs text-stone-500 mt-2">Observed between {formatTime(moment.samples.at(-1).occurred_at)} and {formatTime(moment.time)}</p>}
          <details className="text-sm mt-4"><summary className="cursor-pointer text-teal-800">Open recorded evidence</summary><div className="divide-y divide-stone-100">{(moment.samples || [moment.record]).map(record => <SourceRecord key={record.id} record={record} />)}</div></details>
        </>}
        <button className="quiet-button mt-3 text-xs" onClick={() => navigate('/ai-insights?new=1', { state: { draft: `Help me understand ${moment.entry?.activity || label(moment.record)} around ${formatDate(moment.time, 'MMMM d, yyyy p')}. Look up the evidence from this time and connect it to my other memories.` } })}>Ask about this moment <ArrowUpRight size={14} /></button>
      </div>
    </article>)}
    {compact ? <Link className="inline-block text-sm font-medium text-teal-800 mt-3" to={`/timeline?day=${day}`}>Explore this day →</Link> : (history.hasNextPage || (!recordsOnly && interpretation.hasNextPage)) && <button className="btn-secondary" disabled={history.isFetchingNextPage || interpretation.isFetchingNextPage} onClick={() => { if (history.hasNextPage) history.fetchNextPage(); if (!recordsOnly && interpretation.hasNextPage) interpretation.fetchNextPage(); }}>Load more of this day</button>}
  </section>;
}
