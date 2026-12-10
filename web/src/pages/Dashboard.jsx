import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { Activity, ArrowUpRight, Search } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import WorkItems from '../components/WorkItems';
import CaptureComposer from '../components/CaptureComposer';
import LifeStream from '../components/LifeStream';
import DayStory from '../components/DayStory';
import { ThreadCard } from '../components/MemoryCards';
import { experienceAPI, historyAPI, personalAPI } from '../services/api';
import { formatDate } from '../utils/dateUtils';

const BAR_COLORS = ['bg-teal-600', 'bg-amber-500', 'bg-indigo-500', 'bg-emerald-500', 'bg-stone-400'];

function formatDuration(seconds) {
  const total = Math.round(seconds || 0);
  if (total < 60) return total > 0 ? `${total}s` : '0m';
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  return hours > 0 ? `${hours}h ${minutes}m` : `${minutes}m`;
}

function LiveDayPulse({ day }) {
  const start = new Date(`${day}T00:00:00`);
  const end = new Date(start);
  end.setDate(end.getDate() + 1);
  const pulse = useQuery({
    queryKey: ['day-pulse', day],
    queryFn: () => historyAPI.time({
      start_at: start.toISOString(),
      end_at: end.toISOString(),
      event_types: 'app_usage',
      group_by: 'app',
    }),
    refetchInterval: 15000,
  });
  const data = pulse.data;
  const groups = (data?.groups || []).filter(group => group.seconds > 0 && group.label !== 'Unknown app');
  const top = groups.slice(0, 5);
  const sumTop = top.reduce((acc, item) => acc + item.seconds, 0) || 1;
  const active = (data?.observation_count || 0) > 0;
  return <section className="rounded-2xl border border-stone-200 bg-white px-5 py-4 space-y-3" aria-label="Automatic activity today">
    <div className="flex items-center justify-between gap-3 flex-wrap">
      <div className="flex items-center gap-2.5">
        <span className={`h-2.5 w-2.5 rounded-full ${active ? 'bg-emerald-500 animate-pulse' : 'bg-stone-300'}`} />
        <p className="text-sm font-medium text-stone-800">
          {active ? `${formatDuration(data.total_seconds)} tracked automatically today` : 'Automatic tracking ready'}
        </p>
      </div>
      <div className="flex items-center gap-3 text-xs text-stone-500">
        {active && <span><Activity size={13} className="inline mr-1 text-teal-700" />{data.observation_count} observations</span>}
        <Link className="text-teal-800 font-medium hover:underline" to={`/timeline?day=${day}`}>Live timeline →</Link>
      </div>
    </div>
    {top.length > 0 ? <>
      <div className="flex h-2 w-full overflow-hidden rounded-full bg-stone-100">
        {top.map((group, index) => (
          <div
            key={group.label}
            className={`${BAR_COLORS[index % BAR_COLORS.length]} transition-all`}
            style={{ width: `${Math.max(4, (group.seconds / sumTop) * 100)}%` }}
            title={`${group.label}: ${formatDuration(group.seconds)}`}
          />
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        {top.map((group, index) => (
          <span key={group.label} className="inline-flex items-center gap-1.5 rounded-full bg-stone-50 border border-stone-200/80 px-2.5 py-1 text-xs text-stone-700">
            <span className={`h-2 w-2 rounded-full ${BAR_COLORS[index % BAR_COLORS.length]}`} />
            <span className="font-medium">{group.label}</span>
            <span className="text-stone-500">{formatDuration(group.seconds)}</span>
          </span>
        ))}
      </div>
    </> : <p className="text-xs text-stone-500">
      {pulse.isLoading ? 'Checking today’s automatic observations…' : 'LifeLog records your apps, browser context, and connected sources automatically in the background.'}
    </p>}
  </section>;
}

export default function Dashboard({ workOnly = false }) {
  const [search, setSearch] = useState('');
  const searchInput = useRef(null);
  const navigate = useNavigate();
  useEffect(() => {
    if (workOnly) return undefined;
    const onKeyDown = event => {
      const tag = event.target?.tagName;
      const editable = tag === 'INPUT' || tag === 'TEXTAREA' || event.target?.isContentEditable;
      if (((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') || (!editable && event.key === '/')) {
        event.preventDefault();
        searchInput.current?.focus();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [workOnly]);
  const workload = useQuery({ queryKey: ['current-work'], queryFn: personalAPI.workload, refetchInterval: 15000 });
  const threads = useQuery({ queryKey: ['threads', 'home'], queryFn: () => experienceAPI.threads(), enabled: !workOnly, refetchInterval: 15000 });
  const conversations = useQuery({ queryKey: ['conversations', 'home'], queryFn: () => experienceAPI.conversations(), enabled: !workOnly });
  const next = workload.data?.next_action;
  const today = formatDate(new Date(), 'yyyy-MM-dd');
  const work = <section className="space-y-4">
    <div className="flex justify-between items-center gap-3"><h2 className="section-title">Things to move forward</h2>{!workOnly && <Link className="text-sm text-teal-800" to="/work">All work →</Link>}</div>
    {next && <article className="rounded-2xl bg-teal-900 text-white p-6"><p className="text-xs font-medium text-teal-200 uppercase tracking-widest">A possible next step · {next.start_minutes} min</p><h3 className="font-semibold text-xl mt-3">{next.step?.title || next.title}</h3><p className="text-sm text-teal-100 mt-3">{next.step?.uncertainty || next.reason}</p><Link className="inline-flex items-center gap-2 mt-5 text-sm font-medium" to={`/work/${next.commitment_id}`}>Pick this up <ArrowUpRight size={16} /></Link></article>}
    {workload.isLoading ? <p className="text-sm text-stone-500">Loading your work…</p> : workload.error ? <p role="alert" className="text-sm text-rose-700">Could not load your work. <button className="underline" onClick={() => workload.refetch()}>Try again</button></p> : <WorkItems items={(workOnly ? workload.data?.items : workload.data?.items?.slice(0, 3)) || []} />}
    {workload.isSuccess && !workload.data.items?.length && <p className="text-sm text-stone-500">No open commitments recorded. Ideas and moments can stay memories without becoming work.</p>}
    {!!workload.data?.pending_decisions && <Link className="inline-block text-sm text-teal-800" to="/inbox">{workload.data.pending_decisions} decision(s) to review →</Link>}
  </section>;
  if (workOnly) return <div className="max-w-4xl mx-auto space-y-8"><header><p className="eyebrow">Make room for what matters</p><h1 className="page-title mt-2">Things to do</h1><p className="page-description">Your recorded commitments, progress and possible next steps.</p></header>{work}</div>;
  return <div className="max-w-6xl mx-auto space-y-10">
    <header className="flex justify-between items-end gap-5 flex-wrap"><div><p className="eyebrow">{formatDate(new Date(), 'EEEE, MMMM d')}</p><h1 className="page-title mt-2">Your life, connected.</h1><p className="page-description">Automatically captured across your devices. Synthesized into one memory.</p></div><Link className="quiet-button" to="/sources">Connect your sources <ArrowUpRight size={16} /></Link></header>
    <form onSubmit={event => { event.preventDefault(); if (search.trim()) navigate(`/search?q=${encodeURIComponent(search.trim())}`); }} className="flex gap-3 items-center rounded-2xl border border-stone-200 bg-white px-5 py-3"><Search size={19} className="text-stone-400 shrink-0" /><input ref={searchInput} className="flex-1 min-w-0 py-1 outline-none bg-transparent" aria-label="Search your life" placeholder="Find something from your life…" value={search} onChange={event => setSearch(event.target.value)} /><kbd className="hidden sm:inline-block rounded-md border border-stone-200 bg-stone-50 px-1.5 py-0.5 text-[11px] text-stone-400">⌘K</kbd><button className="text-sm text-teal-800 font-medium" disabled={!search.trim()}>Search</button></form>
    <LiveDayPulse day={today} />
    <div className="grid lg:grid-cols-[minmax(0,1fr)_320px] gap-8 xl:gap-12">
      <div className="space-y-8">
        <section><div className="flex items-center justify-between mb-5"><h2 className="section-title">Today’s story</h2><Link className="text-sm text-teal-800" to="/timeline">Your timeline →</Link></div><DayStory day={today} compact /><LifeStream day={today} compact /></section>
        <CaptureComposer />
      </div>
      <aside className="space-y-8">
        {work}
        <section className="memory-card"><h2 className="section-title">A conversation that continues</h2><p className="text-sm text-stone-600 mt-3">Ask about a moment, make sense of a change, or think through what comes next.</p><Link className="btn-primary inline-block mt-4" to="/ai-insights">Talk with LifeLog</Link>{conversations.data?.items.slice(0, 2).map(item => <Link className="block border-t border-stone-100 mt-4 pt-3 text-sm text-stone-600 hover:text-teal-800 line-clamp-2" to={`/ai-insights?conversation=${item.id}`} key={item.id}>{item.title}</Link>)}</section>
      </aside>
    </div>
    <section className="space-y-5"><div className="flex justify-between items-center gap-3"><div><h2 className="section-title">Pick up a thread</h2><p className="text-sm text-stone-500 mt-1">The people, projects, interests and questions taking shape in your memory.</p></div><Link className="text-sm text-teal-800 shrink-0" to="/memory">Explore all →</Link></div>
      {threads.isLoading && <p className="text-sm text-stone-500">Loading your subjects…</p>}
      {threads.isError && <p className="text-sm text-stone-500">Subjects are temporarily unavailable. <button className="underline" onClick={() => threads.refetch()}>Try again</button></p>}
      <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">{threads.data?.items.slice(0, 6).map(item => <ThreadCard item={item} key={item.thread_id} />)}</div>
      {threads.isSuccess && !threads.data.items.length && <p className="memory-card text-stone-600">As your sources contribute and LifeLog understands them, ongoing subjects will appear here. Your original history is already available in the timeline.</p>}
    </section>
  </div>;
}
