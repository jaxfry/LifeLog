import { Link } from 'react-router-dom';
import { ArrowUpRight, Quote } from 'lucide-react';
import { formatDate } from '../utils/dateUtils';

export function ThreadCard({ item, areaId = '' }) {
  return <Link to={`/memory/${item.thread_id}${areaId ? `?area=${areaId}` : ''}`} className="memory-card group">
    <div className="flex items-start justify-between gap-3">
      <p className="eyebrow">{item.subject_type || item.kind || 'Memory'}{item.context ? ` · ${item.context}` : ''}</p>
      <ArrowUpRight size={17} className="text-stone-400 shrink-0 group-hover:text-teal-700" />
    </div>
    <h3 className="font-semibold text-lg text-stone-900 mt-3 break-words">{item.title}</h3>
    {item.statement !== item.title && <p className="text-sm text-stone-600 mt-2 line-clamp-3">{item.statement}</p>}
    <div className="flex flex-wrap gap-2 mt-5 text-xs text-stone-500">
      <span>{formatDate(item.observed_at, 'MMM d, yyyy')}</span>
      {item.modality === 'possible' && <span>· A possibility</span>}
      {item.status === 'conflicting' && <span className="text-amber-700">· Conflicting accounts</span>}
      {!item.identity_established && <span>· Individual observation</span>}
    </div>
  </Link>;
}

export function EvidenceDetails({ evidence = [], quote }) {
  if (!evidence.length && !quote) return null;
  return <details className="mt-4 text-sm group">
    <summary className="cursor-pointer text-teal-800 font-medium w-fit">Why LifeLog thinks this</summary>
    <div className="space-y-3 mt-3">
      {(evidence.length ? evidence : [{ quote }]).map((source, index) => <div key={source.span_id || index} className="border-l-2 border-teal-200 pl-4">
        <Quote size={14} className="text-teal-600 mb-2" />
        <blockquote className="text-stone-600 whitespace-pre-wrap break-words">{source.quote}</blockquote>
        <div className="flex gap-3 mt-2 text-xs text-stone-500">
          {source.kind && <span>{source.kind}</span>}
          {source.page != null && <span>Page {source.page}</span>}
          {source.start_seconds != null && <span>At {Math.floor(source.start_seconds / 60)}:{String(Math.floor(source.start_seconds % 60)).padStart(2, '0')}</span>}
          {source.capture_id && <Link className="text-teal-800 underline" to={`/captures/${source.capture_id}`}>Open original</Link>}
        </div>
      </div>)}
    </div>
  </details>;
}
