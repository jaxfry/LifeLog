import { Link } from 'react-router-dom';
import { ArrowUpRight, MessageCircle } from 'lucide-react';
import { formatDate } from '../utils/dateUtils';

function Snapshot({ item, earlier = false }) {
  return <div className="min-w-0">
    <div className="flex gap-2 flex-wrap items-center text-xs text-stone-600">
      <time>{formatDate(item.observed_at, 'MMM d, yyyy')}</time>
      {item.status === 'conflicting' && <span className="font-medium text-amber-800">Accounts disagree</span>}
      {item.modality === 'possible' && <span>Possible</span>}
      {item.modality === 'inferred' && <span>Inferred</span>}
      {item.attribution && <span>· {item.attribution}</span>}
    </div>
    <p className={`mt-1 break-words whitespace-pre-wrap line-clamp-3 ${earlier ? 'text-stone-600' : 'text-stone-900'}`}>
      {item.quote ? `“${item.quote}”` : item.statement}
    </p>
  </div>;
}

export default function ReturnPoints({ query }) {
  if (query.isError) return <p role="alert" className="text-sm text-stone-600">Recent memories couldn’t be loaded. <button className="underline" onClick={() => query.refetch()}>Try again</button></p>;
  if (!query.data?.items.length) return null;
  const [lead, ...rest] = query.data.items;
  const draft = 'Where did I leave off? What changed, and what still needs an answer?';
  return <section className="min-w-0 space-y-4" aria-label="Pick up where you left off">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="section-title">Pick up where you left off</h2>
      <Link className="text-sm text-teal-800" to="/memory">All memories →</Link>
    </div>
    <article className="rounded-2xl border border-teal-900/15 bg-[#eaf1eb] px-5 py-5 sm:p-6">
      <Link className="flex items-start justify-between gap-3 group" to={`/memory/${lead.thread_id}`}>
        <div className="min-w-0">
          {lead.context && <p className="text-sm text-teal-800 break-words">{lead.context}</p>}
          <h3 className="text-2xl font-semibold tracking-tight text-teal-950 break-words group-hover:underline">{lead.title}</h3>
        </div>
        <ArrowUpRight size={20} className="shrink-0 text-teal-900 mt-1" />
      </Link>
      {lead.change && <p className="mt-4 text-sm text-teal-900 break-words">
        <span className="capitalize">{lead.change.property.replaceAll('_', ' ')}</span> · {lead.change.before.replaceAll('_', ' ')} → <strong>{lead.change.after.replaceAll('_', ' ')}</strong>
      </p>}
      <div className="relative mt-5 space-y-4 border-l border-teal-900/25 pl-5 ml-1">
        {lead.previous && <div className="relative">
          <span className="absolute -left-[25px] top-1 h-2 w-2 bg-[#eaf1eb] border border-teal-700 rounded-full" />
          <Snapshot item={lead.previous} earlier />
        </div>}
        <div className="relative">
          <span className="absolute -left-[25px] top-1 h-2 w-2 bg-teal-800 rounded-full" />
          <Snapshot item={lead} />
        </div>
      </div>
      {lead.information_gap?.question && <p className="text-sm mt-4 text-stone-700">Question at the time · {lead.information_gap.question}</p>}
      <div className="flex items-center flex-wrap gap-3 mt-5 text-sm">
        <Link className="rounded-lg px-4 py-2 bg-white border border-teal-900/15 font-medium text-teal-900 hover:bg-teal-50"
          to={`/memory/${lead.thread_id}`}>See the story</Link>
        <Link className="inline-flex items-center gap-2 text-teal-900 px-2 py-2 hover:underline" to="/ai-insights?new=1"
          state={{ draft, anchor: { id: lead.claim_id, title: lead.title } }}><MessageCircle size={16} /> Ask about this</Link>
      </div>
    </article>
    {!!rest.length && <div className="divide-y divide-stone-200">
      {rest.slice(0, 2).map(item => <Link key={item.thread_id} to={`/memory/${item.thread_id}`}
        className="flex justify-between items-center gap-3 py-3 hover:text-teal-800 group">
        <div className="min-w-0">
          <p className="font-medium truncate">{item.title}{item.context && <span className="font-normal text-sm text-stone-500"> · {item.context}</span>}</p>
          {item.title !== item.statement && <p className="text-sm truncate text-stone-600 mt-1">{item.statement}</p>}
        </div>
        <time className="text-xs text-stone-500 shrink-0">{formatDate(item.observed_at, 'MMM d')}</time>
      </Link>)}
    </div>}
    {rest.length > 2 && (
      <Link className="inline-block text-sm text-teal-800 hover:underline" to="/memory">
        + {rest.length - 2} more active {rest.length - 2 === 1 ? 'memory' : 'memories'} →
      </Link>
    )}
  </section>;
}
