import { useQuery } from '@tanstack/react-query';
import { experienceAPI } from '../services/api';
import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { ChevronLeft, ChevronRight, Search } from 'lucide-react';
import LifeStream from '../components/LifeStream';
import DayStory from '../components/DayStory';
import { formatDate } from '../utils/dateUtils';

function SelectedEvent({ id, areaId }) {
  const source = useQuery({
    queryKey: ['selected-original', 'event', id, areaId], gcTime: 0,
    queryFn: () => experienceAPI.selection('event', id, areaId), retry: false,
  });
  return <div className="max-w-2xl mx-auto space-y-5">
    <Link className="text-sm text-teal-800" to={`/memory${areaId ? `?area=${areaId}` : ''}`}>← Memories</Link>
    <h1 className="page-title">Source record</h1>
    {source.isLoading && <p role="status">Opening the original…</p>}
    {source.isError && <p role="alert">This record is no longer available here. <button className="underline" onClick={() => source.refetch()}>Try again</button></p>}
    {source.isSuccess && <article className="memory-card space-y-4">
      <p className="eyebrow">{formatDate(source.data.occurred_at, 'EEEE, MMM d, yyyy · p')}</p>
      <p className="whitespace-pre-wrap break-words text-lg">{source.data.content}</p>
      {!areaId && <Link className="inline-block text-teal-800 underline" to={`/timeline?day=${formatDate(source.data.occurred_at, 'yyyy-MM-dd')}`}>See the whole day →</Link>}
    </article>}
  </div>;
}

export default function Timeline() {
  const [params, setParams] = useSearchParams();
  const today = formatDate(new Date(), 'yyyy-MM-dd');
  const requested = params.get('day');
  const day = requested && /^\d{4}-\d{2}-\d{2}$/.test(requested) && !Number.isNaN(new Date(`${requested}T00:00:00`).getTime()) ? requested : today;
  const [recordsOnly, setRecordsOnly] = useState(false);
  if (params.get('event')) return <SelectedEvent id={params.get('event')} areaId={params.get('area')} />;
  const step = amount => { const date = new Date(`${day}T12:00:00`); date.setDate(date.getDate() + amount); setParams({ day: formatDate(date, 'yyyy-MM-dd') }); };
  return <div className="max-w-5xl mx-auto space-y-7">
    <header className="flex justify-between items-end gap-4 flex-wrap"><div><p className="eyebrow">The life you’re recording</p><h1 className="page-title mt-2">Your timeline</h1><p className="page-description">A readable history across your sources, with the evidence always close.</p></div><Link to="/search" className="quiet-button"><Search size={17} /> Search your whole archive</Link></header>
    <div className="flex items-center flex-wrap gap-3 rounded-2xl border border-stone-200 bg-white p-3">
      <button className="quiet-button" aria-label="Previous day" onClick={() => step(-1)}><ChevronLeft size={18} /></button>
      <input aria-label="Timeline day" type="date" value={day} onChange={event => { if (event.target.value) setParams({ day: event.target.value }); }} className="bg-transparent font-medium outline-none" />
      <button className="quiet-button" aria-label="Next day" onClick={() => step(1)}><ChevronRight size={18} /></button>
      {day !== today && <button className="quiet-button" onClick={() => setParams({ day: today })}>Today</button>}
      <div className="flex gap-1 sm:ml-auto bg-stone-100 rounded-xl p-1">
        <button className={`px-3 py-2 rounded-lg text-sm ${!recordsOnly ? 'bg-white shadow-sm text-teal-800' : 'text-stone-500'}`} onClick={() => setRecordsOnly(false)}>The story & evidence</button>
        <button className={`px-3 py-2 rounded-lg text-sm ${recordsOnly ? 'bg-white shadow-sm text-teal-800' : 'text-stone-500'}`} onClick={() => setRecordsOnly(true)}>Source records</button>
      </div>
    </div>
    {!recordsOnly && <DayStory day={day} />}
    <LifeStream day={day} recordsOnly={recordsOnly} />
  </div>;
}
