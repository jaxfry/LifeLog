import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { Search } from 'lucide-react';
import { experienceAPI } from '../services/api';
import { formatDate } from '../utils/dateUtils';

export default function MemorySearch() {
  const [params, setParams] = useSearchParams();
  const q = params.get('q') || '';
  const area = params.get('area') || '';
  const navigate = useNavigate();
  const [draft, setDraft] = useState(q);
  const timer = useRef(null);
  // Search as he types; the URL follows (replace, so Back still
  // leaves the page instead of walking every keystroke).
  useEffect(() => { setDraft(q); }, [q]);
  const type = (value) => {
    setDraft(value);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      const next = value.trim();
      setParams(next ? { q: next, ...(area ? { area } : {}) }
        : (area ? { area } : {}), { replace: true });
    }, 300);
  };
  const search = useQuery({ queryKey: ['memory-search', q, area], queryFn: () => experienceAPI.search(q, area || null), enabled: !!q.trim() });
  return <div className="max-w-4xl mx-auto space-y-7">
    <header><p className="eyebrow">Across your life</p><h1 className="page-title mt-2">Find a memory</h1><p className="page-description">Search recorded moments, documents, conversations, and what LifeLog has learned from them.</p></header>
    <form className="flex flex-wrap gap-3" role="search" onSubmit={event => event.preventDefault()}>
      <div className="relative flex-1 min-w-48"><Search size={18} className="absolute left-4 top-3.5 text-stone-400" /><input className="input-field pl-11" aria-label="Search your life" name="q" value={draft} autoFocus={!q} onChange={event => type(event.target.value)} placeholder="A project, a phrase, a place, something you read…" /></div>
    </form>
    {q && <button className="quiet-button" onClick={() => navigate('/ai-insights?new=1', { state: { draft: `Help me find and make sense of what I remember about ${q}.`, areaId: area || null } })}>Explore “{q}” with LifeLog →</button>}
    {search.isFetching && <p role="status">Searching your memory…</p>}
    {search.isError && <p role="alert">Search couldn’t finish. <button className="underline" onClick={() => search.refetch()}>Try again</button></p>}
    {search.isSuccess && !search.data.hits.length && <p className="memory-card">No matching memories found. Try a name or phrase from the original.</p>}
    <div className="space-y-4">{search.data?.hits.map(hit => <article className="memory-card" key={`${hit.source_type}:${hit.source_id}`}>
      <p className="eyebrow">{hit.source_type.replaceAll('_', ' ')}{hit.occurred_at ? ` · ${formatDate(hit.occurred_at, 'MMM d, yyyy')}` : ''}</p>
      <h2 className="font-semibold text-lg mt-2">{hit.title || 'Memory'}</h2>
      <p className="text-stone-600 whitespace-pre-wrap break-words mt-3 line-clamp-6">{hit.content}</p>
      <div className="flex flex-wrap gap-4 mt-4 text-sm text-teal-800">
        {hit.source_type === 'memory_claim' && <Link className="underline" to={`/memory/claim:${hit.source_id}${area ? `?area=${area}` : ''}`}>Open subject & evidence</Link>}
        {hit.source_type === 'capture' && <Link className="underline" to={`/captures/${hit.source_id}${area ? `?area=${area}` : ''}`}>Open original</Link>}
        {hit.occurred_at && <Link className="underline" to={`/timeline?day=${formatDate(hit.occurred_at, 'yyyy-MM-dd')}`}>See this day</Link>}
        <button className="underline" onClick={() => navigate('/ai-insights?new=1', { state: { draft: `Tell me more about ${hit.title || q}. Find the original evidence and explain how it connects to ${q}.`, areaId: area || null,
          anchor: ['memory_claim', 'capture', 'timeline', 'event', 'artifact_chunk'].includes(hit.source_type)
            ? { type: hit.source_type, id: hit.source_id, title: hit.title || q } : null } })}>Ask about this</button>
      </div>
      <details className="text-sm mt-4"><summary className="cursor-pointer text-stone-500">Read the full search excerpt</summary><p className="mt-3 whitespace-pre-wrap break-words">{hit.content}</p></details>
    </article>)}</div>
    {search.data?.hits.length >= 40 && <p className="text-sm text-stone-500">Showing the 40 strongest matches. Add a more specific name or phrase to narrow your search.</p>}
  </div>;
}
