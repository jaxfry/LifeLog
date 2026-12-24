import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import { Search } from 'lucide-react';
import { experienceAPI, lifeAreasAPI } from '../services/api';
import { formatDate } from '../utils/dateUtils';
import { ThreadCard } from '../components/MemoryCards';

export default function Memory() {
  const [params, setParams] = useSearchParams();
  const query = params.get('q') || '';
  const area = params.get('area') || '';
  const areas = useQuery({ queryKey: ['life-areas'], queryFn: lifeAreasAPI.list });
  const answers = useQuery({
    queryKey: ['question-links', 'kept', area], enabled: !query, gcTime: 0, retry: false,
    queryFn: () => experienceAPI.questionLinks(null, area || null, true),
  });
  const kept = !query && answers.isSuccess ? answers.data.items : [];
  const threads = useInfiniteQuery({ queryKey: ['threads', query, area], initialPageParam: 0,
    queryFn: ({ pageParam }) => experienceAPI.threads({ q: query, area_id: area || null, offset: pageParam }),
    getNextPageParam: last => last.next_offset ?? undefined, refetchInterval: 15000 });
  const byId = new Map();
  for (const item of threads.data?.pages.flatMap(page => page.items) || []) {
    if (!byId.has(item.thread_id)) byId.set(item.thread_id, item);
  }
  const items = [...byId.values()];
  const change = (q, scope) => setParams({ ...(q ? { q } : {}), ...(scope ? { area: scope } : {}) });
  return <div className="max-w-6xl mx-auto space-y-8">
    <header><p className="eyebrow">People, projects and ideas</p><h1 className="page-title mt-2">Memories</h1><p className="page-description">Open a subject to see what changed, find the original, or leave an update.</p></header>
    <form className="flex flex-wrap gap-3" onSubmit={event => { event.preventDefault(); change(event.currentTarget.elements.q.value.trim(), area); }}>
      <div className="relative flex-1 min-w-48"><Search size={18} className="absolute left-4 top-3.5 text-stone-400" /><input className="input-field pl-11" key={query} name="q" defaultValue={query} placeholder="Find a subject, including something from years ago…" aria-label="Find a subject" /></div>
      <select aria-label="Memory scope" className="input-field w-auto" value={area} onChange={event => change(query, event.target.value)}><option value="">Whole life</option>{areas.data?.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}</select>
      <button className="btn-primary">Find</button>
    </form>
    {!!kept.length && <section aria-label="Answers you kept" className="space-y-3">
      <h2 className="section-title">Answers you kept</h2>
      <div className="rounded-2xl border border-[#d8dfec] bg-[#f1f4fb] divide-y divide-[#d8dfec]">
        {kept.map(item => <Link key={item.token} className="block p-4 group break-words" to={`/captures/${item.question_id}${area ? `?area=${area}` : ''}`}>
          <p className="font-medium text-[#233858] group-hover:underline">{item.question} →</p>
          <p className="mt-1 font-serif text-lg leading-snug line-clamp-2">“{item.quote}”</p>
          <p className="mt-1 text-xs text-stone-600">{item.kind === 'calendar' ? 'Scheduled · ' : ''}{formatDate(item.occurred_at, item.kind === 'calendar' ? 'MMM d, yyyy · p' : 'MMM d, yyyy')}</p>
        </Link>)}
      </div>
    </section>}
    {threads.isLoading && <p role="status">Finding the threads in your memory…</p>}
    {threads.isError && <p role="alert">Could not load your subjects. <button className="underline" onClick={() => threads.refetch()}>Try again</button></p>}
    {threads.isSuccess && !items.length && !kept.length && <div className="memory-card py-12 text-center"><h2 className="text-xl font-semibold">{query ? 'No subjects matched yet' : 'Your subjects will take shape here'}</h2><p className="text-stone-600 mt-3">As LifeLog interprets your connected sources and captures, their people, projects and ideas become easier to return to.</p><div className="flex gap-5 justify-center mt-5"><Link className="text-teal-800 underline" to="/sources">Connect a source</Link><Link className="text-teal-800 underline" to="/captures">Add a memory</Link></div></div>}
    <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">{items.map(item => <ThreadCard key={item.thread_id} item={item} areaId={area} />)}</div>
    {threads.hasNextPage && <button className="btn-secondary" disabled={threads.isFetchingNextPage} onClick={() => threads.fetchNextPage()}>{threads.isFetchingNextPage ? 'Loading…' : 'Explore older subjects'}</button>}
    <p className="text-sm text-stone-500">Sorted by when things happened. Similar names may belong to different subjects. <Link className="text-teal-800 underline" to={`/search${query ? `?q=${encodeURIComponent(query)}` : ''}`}>Search all your history →</Link></p>
  </div>;
}
