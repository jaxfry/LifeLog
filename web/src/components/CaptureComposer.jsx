import { requestId } from '../utils/requestId';
import { useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ArrowUp, Paperclip, Sparkles } from 'lucide-react';
import { capturesAPI } from '../services/api';
import PendingFiles from './PendingFiles';
import QuestionLinks from './QuestionLinks';
import CaptureUnderstanding from './CaptureUnderstanding';

export default function CaptureComposer({ subject = null, areaId = null, today = false }) {
  const [text, setText] = useState('');
  const [savedId, setSavedId] = useState(null);
  const [process, setProcess] = useState(true);
  const [dragging, setDragging] = useState(false);
  const [files, setFiles] = useState([]);
  const input = useRef(null);
  const request = useRef(null);
  const client = useQueryClient();
  const navigate = useNavigate();
  const privacy = { process, visibility: areaId ? 'selected_areas' : 'global', allowed_area_ids: areaId ? [areaId] : [] };
  const save = useMutation({
    mutationFn: payload => payload.files ? capturesAPI.createFiles(payload) : capturesAPI.createNote(payload),
    onSuccess: value => {
      request.current = null;
      setText('');
      setFiles([]);
      setSavedId(value.capture.id);
      ['question-links', 'inbox', 'captures', 'threads', 'life-stream', 'current-work', 'day-story'].forEach(key => client.invalidateQueries({ queryKey: [key] }));
    },
  });
  const { isPending: pending, error } = save;
  const stageFiles = fileList => {
    if (!fileList?.length || pending) return;
    const additions = Array.from(fileList);
    setFiles(current => [...current, ...additions]);
    save.reset();
    setSavedId(null);
  };
  const submit = event => {
    event.preventDefault();
    if ((!text.trim() && !files.length) || pending) return;
    const context = subject ? { subject_claim_id: subject.observations[0].claim_id } : {};
    const fingerprint = JSON.stringify({ text, privacy, context });
    if (request.current?.fingerprint !== fingerprint || request.current?.files !== files) {
      request.current = { fingerprint, files, id: requestId() };
    }
    const lifeAreaIds = areaId ? [areaId] : [];
    if (files.length) {
      save.mutate({
        files,
        kind: files.every(file => file.type.startsWith('image/')) ? 'photo' : files.every(file => file.type.startsWith('audio/')) ? 'audio' : 'file',
        intent: null,
        caption: text, contextHints: context,
        lifeAreaIds, privacy, idempotencyKey: request.current.id,
      });
      return;
    }
    save.mutate({ text, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      privacy, life_area_ids: lifeAreaIds, context_hints: context, idempotency_key: request.current.id });
  };
  const onPaste = event => {
    const pasted = event.clipboardData?.files;
    if (pasted?.length) {
      event.preventDefault();
      stageFiles(pasted);
    }
  };
  const onDrop = event => {
    event.preventDefault();
    setDragging(false);
    stageFiles(event.dataTransfer?.files);
  };
  return <section className="space-y-4">
    <form
      onSubmit={submit}
      onDragOver={event => { event.preventDefault(); if (!dragging) setDragging(true); }}
      onDragLeave={event => { if (event.currentTarget === event.target) setDragging(false); }}
      onDrop={onDrop}
      className={`rounded-2xl border bg-white shadow-sm focus-within:border-teal-600 overflow-hidden transition-colors ${dragging ? 'border-teal-500 ring-2 ring-teal-500/20' : 'border-stone-200'}`}
    >
      <label htmlFor="life-capture" className="block px-5 pt-5 font-medium text-stone-800">{subject ? `What changed with ${subject.title}?` : 'Add something to your life log'}</label>
      <textarea
        id="life-capture"
        value={text}
        disabled={pending}
        onChange={event => { setText(event.target.value); setSavedId(null); save.reset(); }}
        onPaste={onPaste}
        onKeyDown={event => {
          if ((event.metaKey || event.ctrlKey) && event.key === 'Enter' && !event.nativeEvent.isComposing) {
            event.preventDefault();
            submit(event);
          }
        }}
        rows={subject ? 3 : 2}
        className="w-full px-5 py-3 resize-y outline-none bg-transparent placeholder:text-stone-500"
        placeholder={subject ? 'An update, a correction, a decision, or something you discovered…' : 'A thought, a question, a change of plan…'}
      />
      {!!files.length && <div className="px-5 pb-3"><PendingFiles files={files} onChange={setFiles} pending={pending} /></div>}
      {!subject && !files.length && !!text.trim() && <p className="text-sm text-teal-800 px-5 pb-3">{process ? 'Remember saves now and looks for connections in the background. Talk it through opens a chat draft.' : 'Remember saves only the original. Talk it through opens a draft in chat.'}</p>}
      {subject && process && <p className="px-5 text-xs text-stone-500">Your original will also appear with this subject.</p>}
      <div className="px-2 sm:px-3 pb-3 flex items-center gap-1 flex-wrap text-sm [&_.quiet-button]:px-2">
        <input type="file" multiple ref={input} className="hidden" aria-label="Attach photos, documents or recordings" onChange={event => {
          stageFiles(event.target.files);
          event.target.value = '';
        }} />
        <button type="button" disabled={pending} onClick={() => input.current.click()} aria-label="Attach" className="quiet-button"><Paperclip size={18} /><span className="hidden sm:block">Attach</span></button>
        {!files.length && <button type="button" disabled={!text.trim() || pending} className="quiet-button" onClick={() => navigate('/ai-insights?new=1', { state: { draft: text, areaId, anchor: subject ? { id: subject.observations[0].claim_id, title: subject.title } : null } })}><Sparkles size={16} /> Talk it through</button>}
        <button disabled={(!text.trim() && !files.length) || pending} className="ml-auto btn-primary flex items-center gap-2 text-sm px-3 sm:px-4">{pending ? 'Saving…' : 'Remember'}<ArrowUp className="hidden sm:block" size={16} /></button>
      </div>
      <details className="border-t border-stone-100 px-5 py-3 text-xs text-stone-600">
        <summary className="cursor-pointer">{areaId ? 'Only in this Life Area' : 'Whole-life memory'} · {process ? 'AI processing on' : 'Preserve only'}</summary>
        <label className="flex items-center gap-2 mt-3"><input type="checkbox" checked={process} disabled={pending} onChange={event => setProcess(event.target.checked)} /> Let the configured AI provider process this capture.</label>
        <a href="/captures" target="_blank" rel="noopener noreferrer" className="inline-block mt-2 underline">More capture and privacy options (new tab)</a>
      </details>
    </form>
    {error && <p role="alert" className="text-sm text-rose-700">{error.response?.data?.detail || 'Could not save. Your draft is still here. Please try again.'}</p>}
    {today && !savedId && <QuestionLinks />}
    {savedId && <CaptureUnderstanding key={savedId} id={savedId} areaId={areaId} compact />}
  </section>;
}
