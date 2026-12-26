import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { Activity, ArrowUpRight, Calendar, Search } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import WorkItems from '../components/WorkItems';
import CaptureComposer from '../components/CaptureComposer';
import LifeStream from '../components/LifeStream';
import DayStory from '../components/DayStory';
import ReturnPoints from '../components/ReturnPoints';
import { experienceAPI, historyAPI, personalAPI } from '../services/api';
import { dueLabel } from '../utils/commitmentDates';
import { formatDate } from '../utils/dateUtils';

const BAR_COLORS = ['bg-teal-600', 'bg-amber-500', 'bg-indigo-500', 'bg-emerald-500', 'bg-stone-400'];

function greetingForHour(hour) {
  if (hour < 12) return 'Good morning';
  if (hour < 17) return 'Good afternoon';
  return 'Good evening';
}

function formatDuration(seconds) {
  const total = Math.round(seconds || 0);
  if (total < 60) return total > 0 ? `${total}s` : '0m';
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  return hours > 0 ? `${hours}h ${minutes}m` : `${minutes}m`;
}

function isDueTodayOrOverdue(item, todayStr) {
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
  if (pulse.isError) return <p role="alert" className="text-sm text-stone-600">
    Couldn’t check app activity. <button className="underline" onClick={() => pulse.refetch()}>Try again</button>
  </p>;
  if (pulse.isLoading) return <p role="status" className="text-sm text-stone-500">Checking app activity…</p>;
  const data = pulse.data;
  const groups = (data?.groups || []).filter(group => group.seconds > 0 && group.label !== 'Unknown app');
  const top = groups.slice(0, 5);
  const sumTop = top.reduce((acc, item) => acc + item.seconds, 0) || 1;
  if (!data?.observation_count) return <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-stone-600">
    <span>No app activity recorded today.</span>
    <Link to="/sources" className="text-teal-800 underline">Check sources</Link>
  </div>;
  return <section className="rounded-2xl border border-stone-200 bg-white px-5 py-4 space-y-3" aria-label="Automatic activity today">
    <div className="flex items-center justify-between gap-3 flex-wrap">
      <div className="flex items-center gap-2.5">
        <Activity size={16} className="text-teal-700" />
        <p className="text-sm font-medium text-stone-800">
          {`${formatDuration(data.total_seconds)} tracked automatically today`}
        </p>
      </div>
      <div className="flex items-center gap-3 text-xs text-stone-500">
        <span>{data.observation_count} observations</span>
        <Link className="text-teal-800 font-medium hover:underline" to={`/timeline?day=${day}`}>Timeline →</Link>
      </div>
    </div>
    {top.length > 0 && <>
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
    </>}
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
  const threads = useQuery({ queryKey: ['threads', 'home'], queryFn: () => experienceAPI.threads({ highlights: true }), enabled: !workOnly, refetchInterval: 15000 });
  const conversations = useQuery({ queryKey: ['conversations', 'home'], queryFn: () => experienceAPI.conversations(0, true), enabled: !workOnly });
  const next = workload.data?.next_action;
  const tasks = workload.data?.items || [];
  const calendarToday = workload.data?.calendar_today || [];
  const decision = workload.data?.decisions?.[0];
  const recentChats = conversations.data?.items.filter(item => item.memory_mode === 'contribute'
    && !item.area_id && !item.memory_mode_changed_at).slice(0, 2);
  const today = formatDate(new Date(), 'yyyy-MM-dd');
  const suggested = next && tasks.find(item => item.id === next.commitment_id);
  const remainingTasks = tasks.filter(item => item !== suggested);
  const urgentTasks = remainingTasks.filter(item => isDueTodayOrOverdue(item, today));
  const laterTasks = remainingTasks.filter(item => !isDueTodayOrOverdue(item, today));
  const visibleTasks = workOnly
    ? tasks
    : urgentTasks.length >= 2
      ? urgentTasks
      : [...urgentTasks, ...laterTasks.slice(0, 2 - urgentTasks.length)];
  const hiddenTaskCount = workOnly ? 0 : Math.max(0, tasks.length - (suggested ? 1 : 0) - visibleTasks.length);
  const step = next?.step?.grounded ? next.step : null;
  const work = <section className="space-y-4">
    <div className="flex justify-between items-center gap-3"><h2 className="section-title">{workOnly ? 'Open commitments' : 'Up next'}</h2>{!workOnly && <Link className="text-sm text-teal-800" to="/work">All work →</Link>}</div>
    {workload.data?.missed_reminders > 0 && <Link to="/inbox" className="block rounded-xl border border-rose-200 bg-rose-50 p-4 break-words">
      <p className="text-xs font-medium text-rose-900">Missed reminder{workload.data.missed_reminders === 1 ? '' : 's'}</p>
      <p className="mt-1 font-medium text-stone-900">
        {workload.data.missed_reminders} reminder{workload.data.missed_reminders === 1 ? '' : 's'} never reached your phone, so {workload.data.missed_reminders === 1 ? 'it' : 'they'} did not fire. Review in your Inbox →
      </p>
    </Link>}
    {decision && <Link to={`/inbox?review=${decision.id}`} className="block rounded-xl border border-amber-200 bg-amber-50 p-4 break-words">
      <p className="text-xs font-medium text-amber-900">{
        decision.kind === 'missed_reminder' ? 'Missed reminder'
        : decision.kind === 'capture_processing_failure' ? 'Couldn’t read a capture'
        : 'Needs your input'}{workload.data?.pending_decisions > 1
          ? ` · ${workload.data.pending_decisions} waiting` : ''}</p>
      <p className="mt-1 font-medium text-stone-900">{decision.title}</p>
      {decision.summary && <p className="mt-1 text-sm text-stone-600 line-clamp-2">{decision.summary}</p>}
    </Link>}
    {workload.data?.availability_warning && <p className="text-sm text-stone-600">{workload.data.availability_warning}</p>}
    {next && <article className="rounded-2xl bg-teal-900 text-white p-6 break-words">
      <p className="text-xs font-medium text-teal-200 uppercase tracking-widest">{step ? `Suggested start · ${next.start_minutes} min` : "Next on your list"}</p>
      <h3 className="font-semibold text-xl mt-3">{step?.title || suggested?.title || next.title}</h3>
      {suggested && step?.title && step.title !== suggested.title && <p className="mt-2 text-sm font-medium">{suggested.title}</p>}
      {step?.evidence_quote && <blockquote className="mt-3 text-sm border-l-2 border-teal-400 pl-3 text-teal-50 line-clamp-3">“{step.evidence_quote}”</blockquote>}
      {next.reason && <p className="text-sm text-teal-100 mt-3">{next.reason}</p>}
      {suggested?.fulfillment_pending && <p className="text-sm text-teal-100 mt-2">Delivery or submission still needs confirmation.</p>}
      {(suggested?.due_at || suggested?.due_date || suggested?.data?.due_date) && <p className="text-sm text-teal-100 mt-1">{dueLabel(suggested)}</p>}
      <Link className="inline-flex items-center gap-2 mt-5 text-sm font-medium" to={`/work/${next.commitment_id}`}>Open task <ArrowUpRight size={16} /></Link>
    </article>}
    {workload.isLoading ? <p className="text-sm text-stone-500">Loading your work…</p> : workload.error ? <p role="alert" className="text-sm text-rose-700">Could not load your work. <button className="underline" onClick={() => workload.refetch()}>Try again</button></p> : <WorkItems items={visibleTasks} />}
    {hiddenTaskCount > 0 && <Link className="inline-block text-sm font-medium text-teal-800 hover:underline" to="/work">+ {hiddenTaskCount} more upcoming →</Link>}
    {workload.isSuccess && !tasks.length && !next && <p className="text-sm text-stone-500">No open tasks.</p>}
    {workload.data?.truncated && <p className="text-sm text-stone-500">Only part of your list is available here.</p>}
    {workload.data?.pending_decisions > 0 && <Link className="inline-block text-sm text-teal-800" to="/inbox">{workload.data.pending_decisions} decision{workload.data.pending_decisions === 1 ? '' : 's'} waiting in your Inbox →</Link>}
    {workload.isSuccess && workload.data?.pending_decisions === 0 && <p className="text-sm text-stone-500">Inbox clear — nothing waiting for a decision.</p>}
  </section>;
  if (workOnly) return <div className="max-w-4xl mx-auto space-y-8"><header><p className="eyebrow">Make room for what matters</p><h1 className="page-title mt-2">Things to do</h1><p className="page-description">Your recorded commitments, progress and possible next steps.</p></header>{work}</div>;
  return <div className="max-w-6xl mx-auto space-y-7">
    <header className="flex flex-wrap items-center justify-between gap-4">
      <div>
        <p className="eyebrow">{greetingForHour(new Date().getHours())} · {formatDate(new Date(), 'EEEE, MMMM d')}</p>
        <h1 className="page-title mt-1">Today</h1>
      </div>
      <form role="search" onSubmit={event => {
        event.preventDefault();
        if (search.trim()) navigate(`/search?q=${encodeURIComponent(search.trim())}`);
      }} className="flex w-full sm:w-80 lg:w-96 items-center gap-3 rounded-xl border border-stone-200 bg-white px-4 py-2 focus-within:ring-2 focus-within:ring-teal-600">
        <Search size={18} className="text-stone-500 shrink-0" />
        <input ref={searchInput} className="flex-1 min-w-0 py-1 outline-none bg-transparent" aria-label="Search your life"
          placeholder="Search your memories" value={search} onChange={event => setSearch(event.target.value)} />
        {search.trim() ? <button className="text-sm text-teal-800 font-medium">Search</button>
          : <kbd className="hidden sm:block rounded border border-stone-200 px-2 text-xs text-stone-500">/</kbd>}
      </form>
    </header>
    {threads.isSuccess && !threads.data.items.length && !tasks.length && !decision && !calendarToday.length && (
      <div className="rounded-2xl border border-stone-200/80 bg-white/80 px-5 py-4 flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-stone-600 leading-relaxed">
          Photograph or say something you'd otherwise have to remember. If you ask “Where did I put my passport?”, a later note can bring the answer back here automatically.
        </p>
        <Link to="/life-map" className="text-sm font-medium text-teal-800 hover:underline shrink-0">
          Your life, as I understand it so far →
        </Link>
      </div>
    )}
    <CaptureComposer today hero />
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
        <section className="order-3 min-w-0 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="section-title">Ask LifeLog</h2>
            <Link className="text-sm text-teal-800" to="/ai-insights?new=1">New chat →</Link>
          </div>
          <Link to="/ai-insights?new=1" state={{ draft: 'What changed since yesterday? Show me the evidence and flag anything still uncertain.' }}
            className="block rounded-xl bg-white border border-stone-200 p-4 text-sm text-teal-900 hover:border-teal-400">
            What changed since yesterday? ↗
          </Link>
          {recentChats?.map(item => <Link className="block text-sm text-stone-600 hover:text-teal-800 truncate"
            to={`/ai-insights?conversation=${item.id}`} key={item.id}>{item.title}</Link>)}
        </section>
        <div className="order-4"><LiveDayPulse day={today} /></div>
      </aside>
    </div>
  </div>;
}
