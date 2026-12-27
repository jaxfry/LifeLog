import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { ArrowUpRight, Calendar, Search } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import WorkItems from '../components/WorkItems';
import CaptureComposer from '../components/CaptureComposer';
import LifeStream from '../components/LifeStream';
import DayStory from '../components/DayStory';
import ReturnPoints from '../components/ReturnPoints';
import RatificationCards from '../components/RatificationCards';
import InterpretationBanner from '../components/InterpretationBanner';
import { experienceAPI, personalAPI } from '../services/api';
import { dueLabel } from '../utils/commitmentDates';
import { formatDate } from '../utils/dateUtils';

function greetingForHour(hour) {
  if (hour < 12) return 'Good morning';
  if (hour < 17) return 'Good afternoon';
  return 'Good evening';
}

function isDueByToday(item, todayStr) {
  if (item.is_overdue || item.is_due_today) return true;
  if (item.is_overdue === false && item.is_due_today === false) return false;
  const dueDate = item.due_date || item.data?.due_date;
  if (dueDate) return String(dueDate).slice(0, 10) <= todayStr;
  if (item.due_at) {
    const raw = String(item.due_at);
    const parsed = new Date(/(?:[zZ]|[+-]\d{2}:\d{2})$/.test(raw) ? raw : `${raw}Z`);
    if (!Number.isNaN(parsed.getTime())) return formatDate(parsed, 'yyyy-MM-dd') <= todayStr;
  }
  return false;
}

function formatCalendarTime(item) {
  if (item.all_day) return 'All day';
  if (!item.start_at) return '';
  const raw = String(item.start_at);
  const parsed = new Date(/(?:[zZ]|[+-]\d{2}:\d{2})$/.test(raw) ? raw : `${raw}Z`);
  if (Number.isNaN(parsed.getTime())) return '';
  return parsed.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}

export default function Dashboard({ workOnly = false }) {
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [searchOpen, setSearchOpen] = useState(false);
  const searchInput = useRef(null);
  const client = useQueryClient();
  // Search as he types (item 29): no press-to-search on the front
  // door. Enter still opens the full results page.
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);
  const liveSearch = useQuery({
    queryKey: ['memory-search-live', debouncedSearch],
    queryFn: () => experienceAPI.search(debouncedSearch, null),
    enabled: !workOnly && debouncedSearch.length >= 2
      && typeof experienceAPI.search === 'function',
  });
  // Suggested start acts in place (item 28): begin, record, or finish
  // from the card that suggests it — no hop to the task page first.
  const [startNote, setStartNote] = useState('');
  const actOnNext = useMutation({
    mutationFn: ({ id, action }) => action === 'start'
      ? personalAPI.startFocus({ commitment_id: id, planned_minutes: null })
      : action === 'worked'
        ? personalAPI.progress(id, { note: 'Worked on it' })
        : personalAPI.outcome(id, 'finished'),
    onSuccess: (_value, { action }) => {
      setStartNote(action === 'start'
        ? 'Started. Finish whenever — LifeLog remembers that you did.'
        : action === 'worked' ? 'Noted — you worked on it.'
          : 'Done. LifeLog will stop reminding you about it.');
      client.invalidateQueries({ queryKey: ['current-work'] });
      client.invalidateQueries({ queryKey: ['active-focus'] });
    },
  });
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
  const threads = useQuery({ queryKey: ['threads', 'home'], queryFn: () => experienceAPI.threads({ highlights: true }), enabled: !workOnly, refetchInterval: 15000 });
  const next = workload.data?.next_action;
  const tasks = workload.data?.items || [];
  const calendarToday = workload.data?.calendar_today || [];
  // Inbox keeps consequences only (REAUDIT-c3 item 8): a missed reminder
  // or an unreadable capture may surface here; generic decisions wait
  // quietly in the Inbox with no count anywhere.
  const decision = workload.data?.decisions?.find(item =>
    ['missed_reminder', 'capture_processing_failure'].includes(item.kind));
  const today = formatDate(new Date(), 'yyyy-MM-dd');
  const suggested = next && tasks.find(item => item.id === next.commitment_id);
  const remainingTasks = tasks.filter(item => item !== suggested);
  const urgentTasks = remainingTasks.filter(item => isDueByToday(item, today));
  const laterTasks = remainingTasks.filter(item => !isDueByToday(item, today));
  const visibleTasks = workOnly
    ? tasks
    : urgentTasks.length >= 2
      ? urgentTasks
      : [...urgentTasks, ...laterTasks.slice(0, 2 - urgentTasks.length)];
  const hiddenTaskCount = workOnly ? 0 : Math.max(0, tasks.length - (suggested ? 1 : 0) - visibleTasks.length);
  const step = next?.step?.grounded ? next.step : null;
  const work = <section className="space-y-4">
    <InterpretationBanner interpretation={workload.data?.interpretation} />
    <div className="flex justify-between items-center gap-3"><h2 className="section-title">{workOnly ? 'Open commitments' : 'Up next'}</h2>{!workOnly && <Link className="text-sm text-teal-800" to="/work">All work →</Link>}</div>
    {workload.data?.missed_reminders > 0 && <Link to="/inbox" className="block rounded-xl border border-rose-200 bg-rose-50 p-4 break-words">
      <p className="text-xs font-medium text-rose-900">Missed reminder</p>
      <p className="mt-1 font-medium text-stone-900">
        A reminder never reached your phone, so it did not fire. See what it was →
      </p>
    </Link>}
    {decision && <Link to={`/inbox?review=${decision.id}`} className="block rounded-xl border border-amber-200 bg-amber-50 p-4 break-words">
      <p className="text-xs font-medium text-amber-900">{
        decision.kind === 'missed_reminder' ? 'Missed reminder'
        : decision.kind === 'capture_processing_failure' ? 'Couldn’t read a capture'
        : 'Needs your input'}</p>
      <p className="mt-1 font-medium text-stone-900">{decision.title}</p>
      {decision.summary && <p className="mt-1 text-sm text-stone-600 line-clamp-2">{decision.summary}</p>}
    </Link>}
    {workload.data?.attribution_pending_count > 0 && <Link to="/inbox" className="block rounded-xl border border-amber-200 bg-amber-50 p-4 break-words">
      <p className="text-sm font-medium text-stone-900">
        {workload.data.attribution_pending_count} held item{workload.data.attribution_pending_count === 1 ? '' : 's'} waiting on whose {workload.data.attribution_pending_count === 1 ? 'it is' : 'they are'} — decide in your Inbox →
      </p>
    </Link>}
    {workload.data?.availability_warning && <p className="text-sm text-stone-600">{workload.data.availability_warning}</p>}
    {next && <article className="rounded-2xl bg-teal-900 text-white p-6 break-words">
      <p className="text-xs font-medium text-teal-200 uppercase tracking-widest">{step ? 'Suggested start' : 'Next on your list'}</p>
      <h3 className="font-semibold text-xl mt-3">{step?.title || suggested?.title || next.title}</h3>
      {suggested && step?.title && step.title !== suggested.title && <p className="mt-2 text-sm font-medium">{suggested.title}</p>}
      {step?.evidence_quote && <blockquote className="mt-3 text-sm border-l-2 border-teal-400 pl-3 text-teal-50 line-clamp-3">“{step.evidence_quote}”</blockquote>}
      {next.reason && <p className="text-sm text-teal-100 mt-3">{next.reason}</p>}
      {suggested?.fulfillment_pending && <p className="text-sm text-teal-100 mt-2">Delivery or submission still needs confirmation.</p>}
      {(suggested?.due_at || suggested?.due_date || suggested?.data?.due_date) && <p className="text-sm text-teal-100 mt-1">{dueLabel(suggested)}</p>}
      <div className="flex flex-wrap items-center gap-2 mt-5">
        <button type="button" disabled={actOnNext.isPending}
          onClick={() => actOnNext.mutate({ id: next.commitment_id, action: 'start' })}
          className="rounded-xl bg-white text-teal-900 px-4 py-2 text-sm font-semibold disabled:opacity-60">
          Start now</button>
        <button type="button" disabled={actOnNext.isPending}
          onClick={() => actOnNext.mutate({ id: next.commitment_id, action: 'worked' })}
          className="rounded-xl border border-teal-200/60 px-4 py-2 text-sm font-medium disabled:opacity-60">
          I worked on it</button>
        <button type="button" disabled={actOnNext.isPending}
          onClick={() => actOnNext.mutate({ id: next.commitment_id, action: 'finished' })}
          className="rounded-xl border border-teal-200/60 px-4 py-2 text-sm font-medium disabled:opacity-60">
          Done</button>
        <Link className="inline-flex items-center gap-2 px-2 py-2 text-sm font-medium" to={`/work/${next.commitment_id}`}>Open task <ArrowUpRight size={16} /></Link>
      </div>
      {startNote && <p role="status" className="text-sm text-teal-100 mt-3">{startNote}</p>}
      {actOnNext.isError && <p role="alert" className="text-sm text-rose-200 mt-3">Could not save that. Please try again.</p>}
    </article>}
    {workload.isLoading ? <p className="text-sm text-stone-500">Loading your work…</p> : workload.error ? <p role="alert" className="text-sm text-rose-700">Could not load your work. <button className="underline" onClick={() => workload.refetch()}>Try again</button></p> : <WorkItems items={visibleTasks} />}
    {hiddenTaskCount > 0 && <Link className="inline-block text-sm font-medium text-teal-800 hover:underline" to="/work">+ {hiddenTaskCount} more upcoming →</Link>}
    {workload.isSuccess && !tasks.length && !next && <p className="text-sm text-stone-500">No open tasks.</p>}
    {workload.data?.truncated && <p className="text-sm text-stone-500">Only part of your list is available here.</p>}
  </section>;
  if (workOnly) return <div className="max-w-4xl mx-auto space-y-8"><header><p className="eyebrow">Make room for what matters</p><h1 className="page-title mt-2">Things to do</h1><p className="page-description">Your recorded commitments, progress and possible next steps.</p></header>{work}</div>;
  return <div className="max-w-6xl mx-auto space-y-7">
    <header className="flex flex-wrap items-center justify-between gap-4">
      <div>
        <p className="eyebrow">{greetingForHour(new Date().getHours())} · {formatDate(new Date(), 'EEEE, MMMM d')}</p>
        <h1 className="page-title mt-1">Today</h1>
      </div>
      <div className="relative w-full sm:w-80 lg:w-96">
      <form role="search" onSubmit={event => {
        event.preventDefault();
        if (search.trim()) navigate(`/search?q=${encodeURIComponent(search.trim())}`);
      }} className="flex items-center gap-3 rounded-xl border border-stone-200 bg-white px-4 py-2 focus-within:ring-2 focus-within:ring-teal-600">
        <Search size={18} className="text-stone-500 shrink-0" />
        <input ref={searchInput} className="flex-1 min-w-0 py-1 outline-none bg-transparent" aria-label="Search your life"
          placeholder="Search your memories" value={search}
          onFocus={() => setSearchOpen(true)}
          onBlur={() => setTimeout(() => setSearchOpen(false), 150)}
          onKeyDown={event => { if (event.key === 'Escape') setSearchOpen(false); }}
          onChange={event => { setSearch(event.target.value); setSearchOpen(true); }} />
        {!search.trim() && <kbd className="hidden sm:block rounded border border-stone-200 px-2 text-xs text-stone-500">/</kbd>}
      </form>
      {searchOpen && debouncedSearch.length >= 2 && (
        <div className="absolute z-20 mt-2 w-full rounded-xl border border-stone-200 bg-white shadow-lg overflow-hidden" role="listbox" aria-label="Search results">
          {liveSearch.isFetching && <p role="status" className="px-4 py-3 text-sm text-stone-500">Searching your memory…</p>}
          {liveSearch.isSuccess && !liveSearch.data.hits.length && (
            <p className="px-4 py-3 text-sm text-stone-500">No matching memories yet.</p>)}
          {liveSearch.data?.hits.slice(0, 6).map(hit => (
            <Link key={`${hit.source_type}:${hit.source_id}`}
              className="block px-4 py-3 hover:bg-stone-50 border-b border-stone-100 last:border-0"
              to={hit.source_type === 'memory_claim'
                ? `/memory/claim:${hit.source_id}`
                : hit.source_type === 'capture'
                  ? `/captures/${hit.source_id}`
                  : `/search?q=${encodeURIComponent(debouncedSearch)}`}>
              <span className="block text-sm font-medium text-stone-900 truncate">{hit.title || 'Memory'}</span>
              <span className="block text-xs text-stone-500 truncate mt-0.5">{hit.content}</span>
            </Link>))}
          {liveSearch.data?.hits.length > 0 && (
            <Link className="block px-4 py-2.5 text-sm font-medium text-teal-800 hover:bg-stone-50"
              to={`/search?q=${encodeURIComponent(debouncedSearch)}`}>
              See all results →</Link>)}
        </div>)}
      </div>
    </header>
    {threads.isSuccess && !threads.data.items.length && !tasks.length && !decision && !calendarToday.length && (
      <div className="rounded-2xl border border-stone-200/80 bg-white/80 px-5 py-4 flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-stone-600 leading-relaxed">
          Photograph or say something you'd otherwise have to remember — or connect your calendar or mail and I will learn your days from what's already there. If you ask “Where did I put my passport?”, a later note can bring the answer back here automatically.
        </p>
        <span className="flex flex-wrap gap-x-5 gap-y-1 shrink-0">
          <Link to="/sources" className="text-sm font-medium text-teal-800 hover:underline">
            Connect your calendar or mail →
          </Link>
          <Link to="/life-map" className="text-sm font-medium text-teal-800 hover:underline">
            Your life, as I understand it so far →
          </Link>
        </span>
      </div>
    )}
    <CaptureComposer today hero />
    <RatificationCards mode="today" />
    <div className="grid gap-7 lg:grid-cols-[minmax(0,1fr)_300px] xl:grid-cols-[minmax(0,1fr)_340px] xl:gap-10">
      <div className="contents lg:block lg:min-w-0 lg:space-y-8">
        <ReturnPoints query={threads} />
        <section className="order-2 min-w-0">
          <div className="flex items-center justify-between mb-4">
            <h2 className="section-title">Today’s story</h2>
            <Link className="text-sm text-teal-800" to="/timeline">Full timeline →</Link>
          </div>
          <DayStory day={today} compact />
          <LifeStream day={today} compact />
        </section>
      </div>
      <aside className="contents lg:block lg:min-w-0 lg:space-y-7">
        <div className="order-1 min-w-0">{work}</div>
        {calendarToday.length > 0 && (
          <section className="order-1 min-w-0 space-y-3" aria-label="On your calendar today">
            <div className="flex items-center justify-between gap-2">
              <h2 className="section-title inline-flex items-center gap-2">
                <Calendar size={16} className="text-teal-700" />
                On your calendar today
              </h2>
              <Link className="text-sm text-teal-800" to="/timeline">Timeline →</Link>
            </div>
            <div className="rounded-2xl border border-stone-200 bg-white divide-y divide-stone-100">
              {calendarToday.map(event => (
                <div key={event.id} className="px-4 py-3 flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-stone-900 break-words">{event.title}</p>
                    {event.location && <p className="text-xs text-stone-500 mt-0.5 truncate">{event.location}</p>}
                  </div>
                  <span className="text-xs font-medium text-teal-800 shrink-0 tabular-nums">
                    {formatCalendarTime(event)}
                  </span>
                </div>
              ))}
            </div>
          </section>
        )}
      </aside>
    </div>
  </div>;
}
