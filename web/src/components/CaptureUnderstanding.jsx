import { useEffect, useRef } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Check, Loader2 } from 'lucide-react';
import { capturesAPI, experienceAPI } from '../services/api';
import { EvidenceDetails } from './MemoryCards';

const waiting = new Set(['pending', 'running', 'queued', 'processing']);

export default function CaptureUnderstanding({ id, areaId = null, compact = false }) {
  const client = useQueryClient();
  const detail = useQuery({ queryKey: ['capture-status', id], queryFn: () => capturesAPI.get(id),
    enabled: !!id, refetchInterval: query => waiting.has(query.state.data?.processing?.understanding) ? 1500 : false });
  const state = detail.data?.processing?.understanding;
  const understanding = useQuery({ queryKey: ['capture-understanding', id, areaId, state],
    queryFn: () => experienceAPI.understanding(id, areaId), enabled: !!id,
    refetchInterval: waiting.has(state) ? 1500 : false });
  const wasWaiting = useRef(false);
  useEffect(() => {
    if (waiting.has(state)) {
      wasWaiting.current = true;
    } else if (wasWaiting.current && state) {
      wasWaiting.current = false;
      ['current-work', 'threads', 'life-stream', 'day-story', 'captures'].forEach(key => {
        client.invalidateQueries({ queryKey: [key] });
      });
    }
  }, [client, state]);
  const items = understanding.data?.items || [];
  const shown = compact ? items.slice(0, 4) : items;
  const active = waiting.has(state);
  const incomplete = ['incomplete', 'completed_partially', 'failed', 'unavailable', 'deferred'].includes(state);
  return <section className="rounded-2xl border border-teal-200 bg-teal-50/40 p-5" aria-label="What LifeLog understood">
    <div className="flex gap-3 items-center">
      {active ? <Loader2 size={18} className="animate-spin text-teal-700" /> : <Check size={18} className="text-teal-700" />}
      <h3 className="font-semibold">{items.length ? 'What LifeLog understood' : 'Saved to your life log'}</h3>
    </div>
    {active && <p className="text-sm text-stone-600 mt-2">Connecting this with your memory. You can leave this page; it will keep processing.</p>}
    {incomplete && <p className="text-sm text-amber-800 mt-2">{items.length ? 'This is a partial reading.' : 'The original is saved, but understanding is not ready.'} Open the original to inspect or retry processing.</p>}
    {state === 'disabled' && <p className="text-sm text-stone-600 mt-2">Stored without AI processing.</p>}
    {understanding.isError || detail.isError ? <p className="mt-2 text-sm text-amber-800">The saved record’s understanding could not be loaded. <button className="underline" onClick={() => { detail.refetch(); understanding.refetch(); }}>Try again</button></p> : null}
    {understanding.data?.available === false && <p className="text-sm mt-2 text-stone-600">Understanding is restricted by this capture’s privacy settings. Open it in the appropriate Life Area.</p>}
    {!active && !incomplete && state !== 'disabled' && understanding.isSuccess && understanding.data.available && !items.length && <p className="mt-2 text-sm text-stone-600">No separate observations are available yet. The original remains in your archive.</p>}
    <div className="divide-y divide-teal-100">
      {shown.map(item => <article key={item.claim_id} className="py-4">
        <div className="flex flex-wrap gap-2 text-xs text-teal-800 mb-1">
          <span>{item.kind?.replaceAll('_', ' ')}</span>
          {item.status === 'conflicting' && <span>· Conflicting accounts</span>}
          {item.modality === 'inferred' && <span>· Inferred</span>}
          {item.attribution && <span>· {item.attribution}</span>}
        </div>
        <p className="text-stone-800">{item.statement}</p>
        {item.information_gap && <p className="text-sm text-stone-600 mt-1">Question: {item.information_gap.question}</p>}
        <EvidenceDetails quote={item.quote} />
        <Link className="text-sm text-teal-800 inline-block mt-2 underline" to={`/memory/${item.thread_id}${areaId ? `?area=${areaId}` : ''}`}>Follow this subject →</Link>
      </article>)}
    </div>
    {understanding.data?.has_more && <p className="text-xs text-stone-500">Showing the first 100 available observations. Explore the subjects or archive for more.</p>}
    <Link to={`/captures/${id}${areaId ? `?area=${areaId}` : ''}`} className="text-sm text-teal-800 font-medium inline-block mt-3">{compact && items.length > 4 ? `See all ${items.length} observations and original` : 'Open original & processing'} →</Link>
  </section>;
}
