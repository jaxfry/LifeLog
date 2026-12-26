import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { ArrowUpRight, Check, CornerDownRight, Undo2 } from 'lucide-react';
import { experienceAPI } from '../services/api';
import { formatDate } from '../utils/dateUtils';

function origin(item) {
  if (item.kind === 'calendar') return 'Scheduled';
  if (item.kind === 'event') return 'Recorded';
  if (item.page != null) return `Document · p. ${item.page}`;
  if (item.seconds != null) return `Recording · ${Math.floor(item.seconds / 60)}:${String(Math.floor(item.seconds % 60)).padStart(2, '0')}`;
  return item.kind === 'file' ? 'File' : 'Note';
}

export default function QuestionLinks({ captureId = null, areaId = null }) {
  const client = useQueryClient();
  const [undo, setUndo] = useState(null);
  const query = useQuery({
    queryKey: ['question-links', captureId, areaId],
    queryFn: () => experienceAPI.questionLinks(captureId, areaId),
    refetchInterval: 120000,
    gcTime: 0,
    retry: false,
  });
  const decision = useMutation({
    mutationFn: ({ item, choice }) => experienceAPI.decideLink(item, choice, areaId),
    onSuccess: async (_, { item, choice }) => {
      setUndo(choice === 'dismiss' || (choice === 'keep' && !captureId) ? { item, choice } : null);
      await client.invalidateQueries({ queryKey: ['question-links'] });
    },
    onError: error => {
      if (error.response?.status === 404) {
        setUndo(null);
        client.invalidateQueries({ queryKey: ['question-links'] });
      }
    },
  });
  const items = query.isError ? [] : query.data?.items || [];
  const moreQuestionsCount = query.isError ? 0 : query.data?.more_questions_count || 0;
  const first = items[0];
  const previous = query.data?.previous;
  const sourcePath = item => ['calendar', 'event'].includes(item.kind)
    ? `/timeline?event=${item.source_id}${areaId ? `&area=${areaId}` : ''}`
    : path(item.capture_id);
  const path = id => `/captures/${id}${areaId ? `?area=${areaId}` : ''}`;
  const decide = (item, choice) => decision.mutate({ item, choice });
  if (!first && !undo && !decision.isError) {
    if (!query.data?.open_question || query.isError) return null;
    return <div className="mt-3 text-sm text-teal-950" role="status">
      <p className="font-medium break-words">{query.data.open_question}</p>
      <p className="mt-1 text-stone-600">No answer linked yet. If something you save helps answer this, you’ll see the source here.</p>
    </div>;
  }
  return <section aria-label="Connections to your questions" className="min-w-0 space-y-3 mt-4">
    {undo && <div role="status" className="flex flex-wrap gap-2 items-center justify-between text-sm px-4 py-2 bg-white rounded-xl border border-stone-200">
      {undo.choice === 'keep' ? <Link className="underline" to={path(undo.item.question_id)}>Kept with your question</Link> : 'Match hidden'}
      <button type="button" aria-label={first?.choice === 'keep' ? 'Undo dismissal' : 'Undo'} disabled={decision.isPending} className="quiet-button" onClick={() => decide(undo.item, 'undo')}><Undo2 size={15} />Undo</button>
    </div>}
    {first && <article className="min-w-0 rounded-2xl border border-[#d8dfec] bg-[#f1f4fb] p-4 sm:p-5 text-[#233858] break-words">
      <div className="flex flex-wrap gap-x-3 gap-y-1 justify-between items-baseline">
        <h3 className="text-xs font-semibold uppercase tracking-widest text-[#415b84]">
          {previous ? 'A possible update' : first.choice === 'keep' ? 'Kept with your question' : items.length > 1 ? 'Two possible answers' : 'A possible answer'}
        </h3>
        <Link className="text-xs inline-flex gap-1 items-center underline-offset-4 hover:underline py-1" to={path(first.question_id)}>
          You asked {formatDate(first.asked_at, 'MMM d, yyyy')} <ArrowUpRight size={14} />
        </Link>
      </div>
      <p className="mt-1 text-lg font-medium tracking-tight">{first.question}</p>
      {previous && <div className="mt-3 sm:ml-7 border-l-2 border-[#acbcd4] pl-3 text-[#445673]">
        <Link className="text-xs hover:underline" to={sourcePath(previous)}>
          You kept · {formatDate(previous.occurred_at, 'MMM d, yyyy')} ↗
        </Link>
        <blockquote className="mt-1 text-sm">“{previous.quote}”</blockquote>
      </div>}
      {items.map(item => <div className="mt-3 flex items-start gap-2" key={item.token}>
        <CornerDownRight className="hidden sm:block shrink-0 mt-3 text-[#61799e]" size={20} />
        <div className="rounded-xl bg-white/90 p-3 sm:p-4 flex-1 min-w-0">
          <blockquote className="text-lg leading-snug font-serif text-stone-900">“{item.quote}”</blockquote>
          <Link className="inline-flex gap-1 mt-1 py-1 items-center text-xs font-medium underline-offset-4 hover:underline"
            to={sourcePath(item)}>
            {origin(item)} · {formatDate(item.occurred_at, ['calendar', 'event'].includes(item.kind) ? 'EEE, MMM d, yyyy · p' : 'MMM d, yyyy')} <ArrowUpRight size={14} />
          </Link>
          <div className="mt-2 flex gap-1.5 flex-wrap items-center text-sm [&_button]:min-h-10 [&_button]:rounded-lg [&_button]:px-3 [&_button]:font-medium">
            {item.choice === 'keep' ? <button disabled={decision.isPending} onClick={() => decide(item, 'undo')} className="inline-flex items-center gap-2 hover:bg-indigo-50"><Undo2 size={15} />Undo</button> : <>
              <button className="bg-[#344f77] text-white inline-flex gap-2 items-center hover:bg-[#233858] disabled:opacity-60" disabled={decision.isPending} onClick={() => decide(item, 'keep')}><Check size={15} />{previous ? 'Use this instead' : 'That’s it'}</button>
              <button className="hover:bg-indigo-50" disabled={decision.isPending} onClick={() => decide(item, 'dismiss')}>{previous ? 'Keep previous' : 'Not related'}</button>
            </>}
            <Link className="sm:ml-auto px-1.5 py-2 underline-offset-4 hover:underline" to="/ai-insights?new=1"
              state={{ areaId, draft: item.question, anchor: { type: { calendar: 'event', event: 'event', file: 'evidence_span', note: 'capture' }[item.kind], id: item.source_id } }}>
              Talk it through →
            </Link>
          </div>
        </div>
      </div>)}
      {!captureId && moreQuestionsCount > 0 && (
        <p className="mt-3 text-xs text-[#445673]">
          + {moreQuestionsCount} more {moreQuestionsCount === 1 ? 'question' : 'questions'} with possible answers
        </p>
      )}
    </article>}
    {decision.isError && <p role="alert" className="text-sm text-amber-900">{decision.error.response?.status === 404
      ? 'These originals are no longer available together.' : 'Couldn’t save your choice. Try again.'}</p>}
  </section>;
}
