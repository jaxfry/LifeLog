import { useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ArrowUp, Paperclip, Sparkles } from 'lucide-react';
import { capturesAPI } from '../services/api';
import CaptureUnderstanding from './CaptureUnderstanding';

export default function CaptureComposer({ subject = null, areaId = null }) {
  const [text, setText] = useState('');
  const [savedId, setSavedId] = useState(null);
  const [process, setProcess] = useState(true);
  const [dragging, setDragging] = useState(false);
  const input = useRef(null);
  const pendingNote = useRef(null);
  const client = useQueryClient();
  const navigate = useNavigate();
  const privacy = { process, visibility: areaId ? 'selected_areas' : 'global', allowed_area_ids: areaId ? [areaId] : [] };
  const refresh = value => {
    setSavedId(value.capture?.id || value[0]?.capture?.id || null);
    ['captures', 'threads', 'life-stream', 'current-work', 'day-story'].forEach(key => client.invalidateQueries({ queryKey: [key] }));
  };
  const save = useMutation({ mutationFn: capturesAPI.createNote, onSuccess: value => { pendingNote.current = null; setText(''); refresh(value); } });
  const upload = useMutation({ mutationFn: capturesAPI.createFiles, onSuccess: refresh });
  const pending = save.isPending || upload.isPending;
  const error = save.error || upload.error;
  const fullText = subject ? `About ${subject.title}${subject.context ? ` (${subject.context})` : ''}:\n\n${text}` : text;
  const uploadFiles = fileList => {
    const files = Array.from(fileList || []).filter(Boolean);
    if (!files.length || pending) return;
    upload.mutate({
      files,
      kind: files.every(file => file.type.startsWith('image/')) ? 'photo' : files.every(file => file.type.startsWith('audio/')) ? 'audio' : 'file',
      intent: subject ? `About ${subject.title}` : null,
      contextHints: subject ? { subject: subject.title } : {},
      lifeAreaIds: areaId ? [areaId] : [],
      privacy,
    });
  };
  const submit = event => {
    event.preventDefault();
    if (!text.trim() || pending) return;
    const fingerprint = JSON.stringify({ text: fullText, privacy, areaId });
    if (pendingNote.current?.fingerprint !== fingerprint) pendingNote.current = { fingerprint, id: crypto.randomUUID() };
    save.mutate({ text: fullText, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      privacy, life_area_ids: areaId ? [areaId] : [], context_hints: subject ? { subject: subject.title, thread_id: subject.thread_id } : {},
      idempotency_key: pendingNote.current.id });
  };
  const onPaste = event => {
    const files = Array.from(event.clipboardData?.files || []);
    if (files.length) {
      event.preventDefault();
      uploadFiles(files);
    }
  };
  const onDrop = event => {
    event.preventDefault();
    setDragging(false);
    uploadFiles(event.dataTransfer?.files);
  };
  return <section className="space-y-4">
    <form
      onSubmit={submit}
      onDragOver={event => { event.preventDefault(); if (!dragging) setDragging(true); }}
      onDragLeave={event => { if (event.currentTarget === event.target) setDragging(false); }}
      onDrop={onDrop}
      className={`rounded-2xl border bg-white shadow-sm overflow-hidden transition-colors ${dragging ? 'border-teal-500 ring-2 ring-teal-500/20' : 'border-stone-200'}`}
    >
      <label htmlFor="life-capture" className="block px-5 pt-5 font-medium text-stone-800">{subject ? `What changed with ${subject.title}?` : 'Add something to your life log'}</label>
      <textarea
        id="life-capture"
        value={text}
        disabled={pending}
        onChange={event => { setText(event.target.value); save.reset(); }}
        onPaste={onPaste}
        onKeyDown={event => {
          if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
            event.preventDefault();
            submit(event);
          }
        }}
        rows={subject ? 4 : 3}
        className="w-full px-5 py-3 resize-y outline-none bg-transparent placeholder:text-stone-400"
        placeholder={subject ? 'An update, a correction, a decision, or something you discovered…' : 'A moment, a Teams assignment, an idea — or paste/drop a screenshot…'}
      />
      {subject && <p className="px-5 text-xs text-stone-500">Saved with “About {subject.title}” so LifeLog can connect the update to its history.</p>}
      <div className="px-4 pb-4 flex items-center gap-2 flex-wrap">
        <input type="file" multiple ref={input} className="hidden" aria-label="Attach photos, documents or recordings" onChange={event => {
          uploadFiles(event.target.files);
          event.target.value = '';
        }} />
        <button type="button" disabled={pending} onClick={() => input.current.click()} className="quiet-button"><Paperclip size={16} /> Attach</button>
        <button type="button" disabled={!text.trim() || pending} className="quiet-button" onClick={() => navigate('/ai-insights?new=1', { state: { draft: fullText, areaId } })}><Sparkles size={16} /> Talk it through</button>
        <span className="hidden sm:inline text-xs text-stone-400 ml-1">⌘↵ to save · paste or drop files</span>
        <button disabled={!text.trim() || pending} className="ml-auto btn-primary flex items-center gap-2">{pending ? 'Saving…' : 'Remember'}<ArrowUp size={16} /></button>
      </div>
      <details className="border-t border-stone-100 px-5 py-3 text-xs text-stone-500">
        <summary className="cursor-pointer">{areaId ? 'Only in this Life Area' : 'Whole-life memory'} · {process ? 'AI processing on' : 'Preserve only'}</summary>
        <label className="flex items-center gap-2 mt-3"><input type="checkbox" checked={process} disabled={pending} onChange={event => setProcess(event.target.checked)} /> Let the configured AI provider process this capture.</label>
        <a href="/captures" className="inline-block mt-2 underline">More capture and privacy options</a>
      </details>
    </form>
    {error && <p role="alert" className="text-sm text-rose-700">{error.response?.data?.detail || 'Could not save. Your text is still here; please try again.'}</p>}
    {savedId && <CaptureUnderstanding key={savedId} id={savedId} areaId={areaId} compact />}
  </section>;
}
