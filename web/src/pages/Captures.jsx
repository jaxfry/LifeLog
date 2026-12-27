import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Download, EyeOff, Loader2, RefreshCw, Trash2 } from 'lucide-react';
import { capturesAPI } from '../services/api';
import CaptureComposer from '../components/CaptureComposer';
import { formatDate } from '../utils/dateUtils';

const statusStyle = {
  ready: 'bg-emerald-100 text-emerald-700',
  awaiting_review: 'bg-amber-100 text-amber-800',
  failed: 'bg-red-100 text-red-700',
  partially_ready: 'bg-teal-100 text-teal-700',
  processing: 'bg-violet-100 text-violet-700',
  preserved: 'bg-gray-100 text-gray-700',
};

export default function Captures() {
  const [error, setError] = useState('');
  const client = useQueryClient();
  const { data: captures = [], isLoading } = useQuery({
    queryKey: ['captures'], queryFn: capturesAPI.list, refetchInterval: 10000,
  });
  const refresh = () => ['question-links', 'captures', 'threads', 'current-work', 'life-stream', 'inbox', 'capture-understanding']
    .forEach(key => client.invalidateQueries({ queryKey: [key] }));
  const retryMutation = useMutation({ mutationFn: capturesAPI.retry, onSuccess: refresh,
    onError: (e) => setError(e.response?.data?.detail || e.message) });
  const privacyMutation = useMutation({
    mutationFn: ({ id, value }) => capturesAPI.updatePrivacy(id, value),
    onSuccess: refresh,
    onError: (e) => setError(e.response?.data?.detail || e.message),
  });
  const deleteMutation = useMutation({
    mutationFn: capturesAPI.delete,
    onSuccess: refresh,
    onError: (e) => setError(e.response?.data?.detail || e.message),
  });
  const exportCapture = async (capture) => {
    try {
      const blob = await capturesAPI.export(capture.id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `lifelog-capture-${capture.id}.zip`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (cause) { setError(cause.response?.data?.detail || cause.message); }
  };

  return (
    <div className="max-w-6xl mx-auto space-y-7">
      <div>
        <p className="text-sm font-semibold uppercase tracking-wider text-teal-600">Remember something</p>
        <h1 className="text-3xl font-bold text-gray-900">Capture</h1>
        <p className="text-gray-600 mt-1">Save it now. LifeLog can organize and understand it afterward.</p>
      </div>

      {/* The same one hero capture as Today (CW): say it, photograph
          it, or type it — one save, no mode/area/privacy picker, and
          no second note-vs-files fork on this page. */}
      <CaptureComposer hero />
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}

      <section>
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-xl font-semibold">Recent captures</h2>
          <button onClick={refresh} aria-label="Refresh recent captures" className="min-h-11 min-w-11 inline-flex items-center justify-center rounded-lg text-gray-500 hover:text-teal-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"><RefreshCw size={18} aria-hidden="true" /></button>
        </div>
        {isLoading ? <Loader2 className="animate-spin" /> : captures.length === 0 ? (
          <div className="card text-center text-gray-500">Your captures will appear here.</div>
        ) : <div className="space-y-3">{captures.map((capture) => {
          const needsReview = Boolean(capture.processing?.action_result?.review_required) || capture.status === 'awaiting_review';
          const stillReading = capture.status === 'processing' || capture.processing?.understanding === 'running';
          const readFailed = ['failed', 'incomplete'].includes(capture.processing?.understanding) || capture.processing?.actions === 'failed';
          return (
          <div key={capture.id} className="bg-white border border-stone-200 rounded-xl p-4 flex flex-col sm:flex-row sm:items-start sm:justify-between gap-4">
            <div>
              <Link to={`/captures/${capture.id}`} className="font-medium text-teal-800 hover:underline">{capture.intent || capture.classification?.label || capture.kind}</Link>
              <p className="text-sm text-stone-500 mt-1">{formatDate(capture.captured_at, 'MMM d, yyyy · p')} · {capture.kind}{capture.context_hints?.source_app ? ` · ${capture.context_hints.source_app}` : ''}</p>
              {needsReview && <p className="text-xs text-amber-800 mt-1.5">Waiting for your decision in <Link className="underline" to="/inbox">Inbox</Link></p>}
              {stillReading && !needsReview && <p className="text-xs text-stone-500 mt-1.5">Still reading your memory…</p>}
              {readFailed && <p className="text-sm text-amber-800 mt-2">Your original is safe. LifeLog could not finish reading it. You can retry anytime.</p>}
              {capture.text_content && <p className="text-sm text-stone-700 mt-2 line-clamp-2">{capture.text_content}</p>}
            </div>
            <div className="flex flex-wrap items-center gap-2"><span className={`px-2.5 py-1 rounded-full text-xs font-medium whitespace-nowrap ${statusStyle[capture.status] || 'bg-stone-100 text-stone-700'}`}>{capture.status === 'ready' ? 'Saved' : capture.status === 'awaiting_review' ? 'Needs review' : capture.status.replaceAll('_', ' ')}</span>{readFailed ? <button className="btn-secondary text-xs" disabled={retryMutation.isPending} onClick={() => retryMutation.mutate(capture.id)}>Retry</button> : null}<button className="p-2 min-h-11 min-w-11 inline-flex items-center justify-center rounded-lg hover:bg-stone-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600" aria-label="Export original and evidence" title="Export original and evidence" onClick={() => exportCapture(capture)}><Download size={16} /></button>{!capture.privacy?.excluded && <button className="p-2 min-h-11 min-w-11 inline-flex items-center justify-center rounded-lg hover:bg-stone-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600" aria-label="Hide from recall and connected apps" title="Hide from recall and connected apps" onClick={() => privacyMutation.mutate({ id: capture.id, value: { excluded: true, process: false, keep_local: true } })}><EyeOff size={16} /></button>}<button className="p-2 min-h-11 min-w-11 inline-flex items-center justify-center rounded-lg text-rose-600 hover:bg-rose-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600" aria-label="Delete memory" title="Delete memory" onClick={() => { if (window.confirm('Permanently delete this memory and its original files? Accepted commitments from it are kept. This cannot be undone.')) deleteMutation.mutate(capture.id); }}><Trash2 size={16} /></button></div>
          </div>
          );
        })}</div>}
      </section>
    </div>
  );
}
