import { useState } from 'react';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import { Search } from 'lucide-react';
import { experienceAPI, lifeAreasAPI } from '../services/api';
import { ThreadCard } from '../components/MemoryCards';

export default function Memory() {
  const [params, setParams] = useSearchParams();
  const query = params.get('q') || '';
  const area = params.get('area') || '';
  const [draft, setDraft] = useState(query);
  const areas = useQuery({ queryKey: ['life-areas'], queryFn: lifeAreasAPI.list });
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
    <header><p className="eyebrow">A life connected across time</p><h1 className="page-title mt-2">Ongoing subjects</h1><p className="page-description">Projects, people, ideas and questions. Pick up the thread wherever you left it.</p></header>
    <form className="flex flex-wrap gap-3" onSubmit={event => { event.preventDefault(); change(draft, area); }}>
      <div className="relative flex-1 min-w-48"><Search size={18} className="absolute left-4 top-3.5 text-stone-400" /><input className="input-field pl-11" value={draft} onChange={event => setDraft(event.target.value)} placeholder="Find a subject, including something from years ago…" aria-label="Find a subject" /></div>
      <select aria-label="Memory scope" className="input-field w-auto" value={area} onChange={event => change(query, event.target.value)}><option value="">Whole life</option>{areas.data?.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}</select>
      <button className="btn-primary">Find</button>
    </form>
    {threads.isLoading && <p role="status">Finding the threads in your memory…</p>}
    {threads.isError && <p role="alert">Could not load your subjects. <button className="underline" onClick={() => threads.refetch()}>Try again</button></p>}
    {threads.isSuccess && !items.length && <div className="memory-card py-12 text-center"><h2 className="text-xl font-semibold">{query ? 'No subjects matched yet' : 'Your subjects will take shape here'}</h2><p className="text-stone-600 mt-3">As LifeLog interprets your connected sources and captures, their people, projects and ideas become easier to return to.</p><div className="flex gap-5 justify-center mt-5"><Link className="text-teal-800 underline" to="/sources">Connect a source</Link><Link className="text-teal-800 underline" to="/captures">Add a memory</Link></div></div>}
    <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">{items.map(item => <ThreadCard key={item.thread_id} item={item} areaId={area} />)}</div>
    {threads.hasNextPage && <button className="btn-secondary" disabled={threads.isFetchingNextPage} onClick={() => threads.fetchNextPage()}>{threads.isFetchingNextPage ? 'Loading…' : 'Explore older subjects'}</button>}
    <p className="text-sm text-stone-500">Showing subjects from recent interpretations. Individual observations stay separate until their connection is established. <Link className="text-teal-800 underline" to={`/search${query ? `?q=${encodeURIComponent(query)}` : ''}`}>Search all your history →</Link></p>
  </div>;
}
