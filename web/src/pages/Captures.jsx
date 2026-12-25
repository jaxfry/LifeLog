import { requestId } from '../utils/requestId';
import { createElement, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Camera, Download, EyeOff, FileUp, Loader2, Mic, NotebookPen, RefreshCw, Trash2 } from 'lucide-react';
import { capturesAPI, lifeAreasAPI } from '../services/api';
import PendingFiles from '../components/PendingFiles';
import CaptureUnderstanding from '../components/CaptureUnderstanding';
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
  const [mode, setMode] = useState('note');
  const [note, setNote] = useState('');
  const [intent, setIntent] = useState('');
  const [context, setContext] = useState('');
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(null);
  const [lifeAreaIds, setLifeAreaIds] = useState([]);
  const [visibility, setVisibility] = useState('global');
  const [files, setFiles] = useState([]);
  const noteRequest = useRef(null);
  const uploadRequest = useRef(null);
  const inputRef = useRef(null);
  const client = useQueryClient();
  const { data: captures = [], isLoading } = useQuery({
    queryKey: ['captures'], queryFn: capturesAPI.list, refetchInterval: 10000,
  });
  const { data: lifeAreas = [] } = useQuery({ queryKey: ['life-areas'], queryFn: lifeAreasAPI.list });
  const privacy = () => ({
    visibility,
    allowed_area_ids: visibility === 'selected_areas' ? lifeAreaIds : [],
  });
  const refresh = () => ['question-links', 'captures', 'threads', 'current-work', 'life-stream', 'inbox', 'capture-understanding']
    .forEach(key => client.invalidateQueries({ queryKey: [key] }));
  const noteMutation = useMutation({
    mutationFn: capturesAPI.createNote,
    onSuccess: value => { noteRequest.current = null; setSaved({ id: value.capture.id, area: lifeAreaIds[0] || null }); setNote(''); setError(''); refresh(); },
    onError: (e) => setError(e.response?.data?.detail || e.message),
  });
  const fileMutation = useMutation({
    mutationFn: capturesAPI.createFiles,
    onSuccess: value => { uploadRequest.current = null; setFiles([]); setContext(''); setSaved({ id: value.capture.id, area: lifeAreaIds[0] || null }); setError(''); refresh(); },
    onError: (e) => setError(e.response?.data?.detail || e.message),
  });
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

  const submitNote = (event) => {
    event.preventDefault();
    const options = {
      text: note, intent: intent || null,
      context_hints: context ? { context } : {},
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      life_area_ids: lifeAreaIds,
      privacy: privacy(),
    };
    const fingerprint = JSON.stringify(options);
    if (noteRequest.current?.fingerprint !== fingerprint) noteRequest.current = { fingerprint, id: requestId() };
    noteMutation.mutate({ ...options, idempotency_key: noteRequest.current.id });
  };
  const upload = () => {
    const options = { kind: mode, intent, caption: context, lifeAreaIds, privacy: privacy() };
    const fingerprint = JSON.stringify(options);
    if (uploadRequest.current?.files !== files || uploadRequest.current?.fingerprint !== fingerprint) {
      uploadRequest.current = { files, fingerprint, id: requestId() };
    }
    fileMutation.mutate({ ...options, files, idempotencyKey: uploadRequest.current.id });
  };

  return (
    <div className="max-w-6xl mx-auto space-y-7">
      <div>
        <p className="text-sm font-semibold uppercase tracking-wider text-teal-600">Remember something</p>
        <h1 className="text-3xl font-bold text-gray-900">Capture</h1>
        <p className="text-gray-600 mt-1">Save it now. LifeLog can organize and understand it afterward.</p>
      </div>

      <fieldset disabled={fileMutation.isPending || noteMutation.isPending} className="card min-w-0 border border-stone-200 shadow-sm">
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
          {[
            ['note', NotebookPen, 'Write note'], ['photo', Camera, 'Add photos'],
            ['audio', Mic, 'Add recording'], ['file', FileUp, 'Add files'],
          ].map(([value, Icon, label]) => (
            <button key={value} disabled={!!files.length && mode !== value} onClick={() => setMode(value)}
              className={`p-4 rounded-xl border text-left transition ${mode === value ? 'border-teal-500 bg-teal-50' : 'border-gray-200 hover:border-gray-300'}`}>
              {createElement(Icon, { size: 22, className: mode === value ? 'text-teal-600' : 'text-gray-500' })}
              <span className="block font-medium mt-2">{label}</span>
            </button>
          ))}
        </div>
        <div className="grid md:grid-cols-2 gap-4 mb-4">
          <input className="input-field" value={intent} onChange={(e) => setIntent(e.target.value)} placeholder="What is this? (optional)" />
          <input className="input-field" value={context} onChange={(e) => setContext(e.target.value)} aria-label={mode === 'note' ? 'Context' : 'Caption'} placeholder={mode === 'note' ? 'Context (optional)' : 'Add your own words to the files (optional)'} />
        </div>
        <div className="grid md:grid-cols-2 gap-4 mb-4">
          <div>
            <p className="text-sm font-medium text-stone-700">Life Areas <span className="font-normal text-stone-400">(optional)</span></p>
            {lifeAreas.length === 0 ? (
              <p className="text-xs text-stone-500 mt-2">Everything saves to your whole life by default.</p>
            ) : (
              <div className="flex flex-wrap gap-2 mt-2">
                {lifeAreas.map((area) => {
                  const active = lifeAreaIds.includes(area.id);
                  return (
                    <button
                      key={area.id}
                      type="button"
                      onClick={() => setLifeAreaIds((prev) => active ? prev.filter((item) => item !== area.id) : [...prev, area.id])}
                      className={`rounded-full border px-3 py-1 text-xs transition-colors ${active ? 'border-teal-600 bg-teal-50 text-teal-900 font-medium' : 'border-stone-300 bg-white text-stone-700 hover:border-stone-400'}`}
                    >
                      {area.name}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
          <label className="text-sm font-medium text-stone-700">Privacy
            <select className="input-field mt-1" value={visibility} onChange={(e) => setVisibility(e.target.value)}>
              <option value="global">Visible across LifeLog</option>
              <option value="selected_areas">Only in the selected Life Areas</option>
              <option value="private">Keep completely private (never shared with apps or search)</option>
            </select>
          </label>
        </div>
        {mode === 'note' ? (
          <form onSubmit={submitNote}>
            <textarea className="input-field min-h-36" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Write anything you want LifeLog to remember…" required />
            <button className="btn-primary mt-4" disabled={noteMutation.isPending}>Save note</button>
          </form>
        ) : (
          <div className="border-2 border-dashed border-gray-300 rounded-xl p-9 text-center">
            <input ref={inputRef} type="file" multiple className="hidden" accept={mode === 'photo' ? 'image/*' : mode === 'audio' ? 'audio/*,video/*' : undefined} onChange={event => {
              setFiles([...files, ...event.target.files]);
              setSaved(null);
              setError('');
              event.target.value = '';
            }} />
            <FileUp className="mx-auto text-teal-600" />
            <p className="font-medium mt-3">Choose {mode === 'photo' ? 'photos' : mode === 'audio' ? 'recordings' : 'files'}</p>
            <p className="text-sm text-gray-500 mt-1">Choose files, review visibility, then save.</p>
            <PendingFiles files={files} onChange={setFiles} pending={fileMutation.isPending} />
            <div className="mt-4 flex flex-wrap justify-center gap-3">
              <button className="btn-secondary" onClick={() => inputRef.current?.click()}>Choose files</button>
              {!!files.length && <button className="btn-primary" onClick={upload}>{fileMutation.isPending ? 'Saving…' : 'Save files'}</button>}
            </div>
          </div>
        )}
        {error && <p role="alert" className="mt-4 text-sm text-red-600">{error}</p>}
      </fieldset>

      {saved && <CaptureUnderstanding id={saved.id} areaId={saved.area} compact />}
      <section>
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-xl font-semibold">Recent captures</h2>
          <button onClick={refresh} className="text-gray-500 hover:text-teal-600"><RefreshCw size={18} /></button>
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
            <div className="flex flex-wrap items-center gap-2"><span className={`px-2.5 py-1 rounded-full text-xs font-medium whitespace-nowrap ${statusStyle[capture.status] || 'bg-stone-100 text-stone-700'}`}>{capture.status === 'ready' ? 'Saved' : capture.status === 'awaiting_review' ? 'Needs review' : capture.status.replaceAll('_', ' ')}</span>{readFailed ? <button className="btn-secondary text-xs" disabled={retryMutation.isPending} onClick={() => retryMutation.mutate(capture.id)}>Retry</button> : null}<button className="p-2 rounded-lg hover:bg-stone-100" title="Export original and evidence" onClick={() => exportCapture(capture)}><Download size={16} /></button>{!capture.privacy?.excluded && <button className="p-2 rounded-lg hover:bg-stone-100" title="Hide from recall and connected apps" onClick={() => privacyMutation.mutate({ id: capture.id, value: { excluded: true, process: false, keep_local: true } })}><EyeOff size={16} /></button>}<button className="p-2 rounded-lg text-rose-600 hover:bg-rose-50" title="Delete memory" onClick={() => { if (window.confirm('Permanently delete this memory and its original files? Accepted commitments from it are kept. This cannot be undone.')) deleteMutation.mutate(capture.id); }}><Trash2 size={16} /></button></div>
          </div>
          );
        })}</div>}
      </section>
    </div>
  );
}
