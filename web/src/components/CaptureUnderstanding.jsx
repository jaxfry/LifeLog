import { useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Check, Loader2 } from 'lucide-react';
import { capturesAPI, experienceAPI } from '../services/api';
import { dueLabel } from '../utils/commitmentDates';
import { formatDate } from '../utils/dateUtils';
import QuestionLinks from './QuestionLinks';
import MemoryCorrection from './MemoryCorrection';
import { EvidenceDetails } from './MemoryCards';

const waiting = new Set(['pending', 'running', 'queued', 'processing']);

export default function CaptureUnderstanding({ id, areaId = null, compact = false, talkDraft = null, talkAnchor = null }) {
  const [verdict, setVerdict] = useState(null);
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
      ['question-links', 'current-work', 'inbox', 'threads', 'life-stream', 'day-story', 'captures'].forEach(key => {
        client.invalidateQueries({ queryKey: [key] });
      });
    }
  }, [client, state]);
  const items = understanding.data?.items || [];
  const work = understanding.data?.work || [];
  const reviews = understanding.data?.reviews || [];
  const shown = compact ? items.slice(0, 4) : items;
  const active = waiting.has(state);
  const incomplete = ['incomplete', 'completed_partially', 'failed', 'unavailable', 'deferred'].includes(state);
  return <section className="rounded-2xl border border-teal-200 bg-teal-50/40 p-5" aria-label="What LifeLog understood">
    <div className="flex gap-3 items-center">
      {active ? <Loader2 size={18} className="animate-spin text-teal-700" /> : <Check size={18} className="text-teal-700" />}
      <h3 className="font-semibold">{items.length ? 'What LifeLog understood' : 'Saved to your life log'}</h3>
    </div>
    {understanding.data?.available && state !== 'disabled' &&
      <QuestionLinks key={`${id}:${areaId}`} captureId={id} areaId={areaId} />}
    {work.map(task => <div key={task.id} className="mt-4 p-4 rounded-xl bg-white border border-teal-900/10 space-y-2">
      {task.kept_as_memory ? <p role="status" className="text-sm">Kept as a memory. Task and pending reminders removed.</p> : <>
        <p className="text-xs text-teal-800 font-medium">{({ planned: 'On your list', in_progress: 'In progress', suggested: 'Suggested task', completed: 'Completed', cancelled: 'Cancelled' })[task.status]}</p>
        <Link className="font-semibold block text-stone-900 hover:underline break-words" to={`/work/${task.id}`}>{task.title} →</Link>
        {!['completed', 'cancelled'].includes(task.status) && <p className="text-sm text-stone-600">{dueLabel(task)}<br />
          {task.reminder_at ? `Reminder set for ${formatDate(task.reminder_at, 'MMM d, p')}` : 'No reminder scheduled'}
          {task.reminder_message && task.reminder_state !== 'none' ? <><br />{task.reminder_message}</> : null}</p>}
        {task.can_keep_as_memory && <MemoryCorrection id={task.id} />}
      </>}
    </div>)}
    {!!reviews.length && <Link to={`/inbox?review=${reviews[0]}`} className="inline-block mt-3 text-sm font-medium text-teal-900 underline">Review {reviews.length === 1 ? 'a question' : `${reviews.length} questions`} about this →</Link>}
    {!active && (work.length > 0 || items.length > 0) && (
      verdict === 'right'
        ? <p role="status" className="mt-4 text-sm text-teal-900">Going with this. You can change anything later from the item itself.</p>
        : <div className="mt-4 flex flex-wrap items-center gap-2">
            <button type="button" className="btn-primary text-sm" onClick={() => setVerdict('right')}>Looks right</button>
            {reviews.length
              ? <Link className="btn-secondary text-sm" to={`/inbox?review=${reviews[0]}`}>Something's wrong</Link>
              : <Link className="btn-secondary text-sm" to={`/captures/${id}${areaId ? `?area=${areaId}` : ''}`}>Something's wrong</Link>}
            <span className="text-xs text-stone-500">Or just close this — I'll go with it, and reminders will say where they came from.</span>
          </div>
    )}
    {understanding.data?.completion_unmatched && <p className="mt-3 text-sm">I couldn’t tell which task you finished. <Link className="underline" to="/work">Choose it from your list</Link></p>}
    {active && <p className="text-sm text-stone-600 mt-2">Connecting this with your memory. This will continue in the background.</p>}
    {incomplete && <p role="status" className="text-sm text-amber-800 mt-2">
      {detail.data?.processing?.understanding_reason === 'provider_billing'
        ? 'Your original is saved. The AI provider declined this reading for billing reasons. Check the provider’s credits before retrying processing.'
        : <>{items.length ? 'This is a partial reading.' : 'The original is saved, but understanding is not ready.'} Open the original to inspect or retry processing.</>}
    </p>}
    {state === 'disabled' && <p className="text-sm text-stone-600 mt-2">Stored without AI processing.</p>}
    {understanding.isError || detail.isError ? <p className="mt-2 text-sm text-amber-800">The saved record’s understanding could not be loaded. <button className="underline" onClick={() => { detail.refetch(); understanding.refetch(); }}>Try again</button></p> : null}
    {understanding.data?.available === false && <p className="text-sm mt-2 text-stone-600">Understanding is restricted by this capture’s privacy settings. Open it in the appropriate Life Area.</p>}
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
    {/* Talk it through lives on the receipt, after saving — never as
        a pre-save fork against Remember (CW). The draft is the exact
        words just saved when there are any; nothing is sent until the
        person sends it in chat. */}
    {understanding.data?.available && state !== 'disabled' &&
      <Link className="inline-flex items-center min-h-11 mt-2 text-sm font-medium text-teal-800 underline rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600" to="/ai-insights?new=1"
        state={{ areaId, draft: talkDraft || 'What should I remember about this? What else does it connect to?', anchor: talkAnchor || { type: 'capture', id } }}>Talk it through</Link>}
    <Link to={`/captures/${id}${areaId ? `?area=${areaId}` : ''}`} className="text-sm text-teal-800 font-medium inline-block mt-3">{compact && items.length > 4 ? `See all ${items.length} observations and original` : 'Open original & processing'} →</Link>
  </section>;
}
