import { requestId } from '../utils/requestId';
import { useEffect, useId, useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { ArrowUp, Camera, Mic, Paperclip, Square } from 'lucide-react';
import { capturesAPI } from '../services/api';
import PendingFiles from './PendingFiles';
import QuestionLinks from './QuestionLinks';
import CaptureUnderstanding from './CaptureUnderstanding';

export default function CaptureComposer({ subject = null, areaId = null, today = false, hero = false }) {
  const [text, setText] = useState('');
  const [savedId, setSavedId] = useState(null);
  const [process, setProcess] = useState(true);
  const [dragging, setDragging] = useState(false);
  const [files, setFiles] = useState([]);
  const [recording, setRecording] = useState(false);
  const [recordSeconds, setRecordSeconds] = useState(0);
  const [recordError, setRecordError] = useState('');
  const input = useRef(null);
  const request = useRef(null);
  const recorderRef = useRef(null);
  const streamRef = useRef(null);
  const timerRef = useRef(null);
  const mountedRef = useRef(true);
  const client = useQueryClient();
  const textId = useId();
  // Words as saved, so the receipt can offer "Talk it through" with
  // the exact draft after saving (CW: no intent fork up front).
  const [savedText, setSavedText] = useState('');
  const canRecord = typeof window !== 'undefined'
    && typeof navigator !== 'undefined'
    && Boolean(navigator.mediaDevices?.getUserMedia)
    && typeof MediaRecorder !== 'undefined';

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timerRef.current) clearInterval(timerRef.current);
      if (recorderRef.current) {
        recorderRef.current.onstop = null;
        if (recorderRef.current.state !== 'inactive') {
          try { recorderRef.current.stop(); } catch { /* ignore */ }
        }
      }
      streamRef.current?.getTracks?.().forEach((track) => track.stop());
      streamRef.current = null;
    };
  }, []);
  const privacy = { process, visibility: areaId ? 'selected_areas' : 'global', allowed_area_ids: areaId ? [areaId] : [] };
  const save = useMutation({
    mutationFn: payload => payload.files ? capturesAPI.createFiles(payload) : capturesAPI.createNote(payload),
    onSuccess: value => {
      request.current = null;
      setText('');
      setFiles([]);
      setSavedId(value.capture.id);
      ['question-links', 'inbox', 'captures', 'threads', 'life-stream', 'current-work', 'day-story', 'ratification-proposals'].forEach(key => client.invalidateQueries({ queryKey: [key] }));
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
  // Hero capture: photograph it, put the phone away. Zero fields, the
  // photo saves immediately and the receipt is the ratification card.
  const heroPhoto = useRef(null);
  const saveHeroFiles = fileList => {
    const additions = Array.from(fileList || []);
    if (!additions.length || pending) return;
    // Typed words or staged files ride along as the caption instead of
    // being dropped by an immediate hero save.
    if (text.trim() || files.length) { stageFiles(additions); return; }
    setSavedText('');
    const id = requestId();
    request.current = { fingerprint: 'hero', files: additions, id };
    save.mutate({
      files: additions,
      kind: additions.every(file => file.type.startsWith('image/')) ? 'photo'
        : additions.every(file => file.type.startsWith('audio/')) ? 'audio' : 'file',
      intent: null, caption: '', contextHints: {},
      lifeAreaIds: [], privacy: { process: true, visibility: 'global', allowed_area_ids: [] },
      idempotencyKey: id,
    });
  };
  const submit = event => {
    event.preventDefault();
    if ((!text.trim() && !files.length) || pending) return;
    const context = subject ? { subject_claim_id: subject.observations[0].claim_id } : {};
    const fingerprint = JSON.stringify({ text, privacy, context });
    if (request.current?.fingerprint !== fingerprint || request.current?.files !== files) {
      request.current = { fingerprint, files, id: requestId() };
    }
    setSavedText(text);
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
  const toggleVoiceRecording = async () => {
    setRecordError('');
    if (recording) {
      recorderRef.current?.stop();
      if (timerRef.current) clearInterval(timerRef.current);
      setRecording(false);
      return;
    }
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!mountedRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      streamRef.current = stream;
      const mimeType = MediaRecorder.isTypeSupported?.('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : MediaRecorder.isTypeSupported?.('audio/mp4')
          ? 'audio/mp4'
          : '';
      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      const chunks = [];
      recorder.ondataavailable = (ev) => {
        if (ev.data?.size) chunks.push(ev.data);
      };
      recorder.onstop = () => {
        stream.getTracks().forEach((track) => track.stop());
        streamRef.current = null;
        if (!mountedRef.current) return;
        const type = recorder.mimeType || 'audio/webm';
        const ext = type.includes('mp4') ? 'm4a' : 'webm';
        const stamp = new Date().toISOString().slice(0, 16).replace(/[:T]/g, '-');
        const blob = new Blob(chunks, { type });
        if (blob.size > 0) {
          const voiceFile = new File([blob], `voice-note-${stamp}.${ext}`, { type });
          if (hero) saveHeroFiles([voiceFile]); else stageFiles([voiceFile]);
        }
        setRecordSeconds(0);
      };
      recorderRef.current = recorder;
      recorder.start();
      setRecording(true);
      setRecordSeconds(0);
      timerRef.current = setInterval(() => setRecordSeconds((s) => s + 1), 1000);
    } catch {
      stream?.getTracks?.().forEach((track) => track.stop());
      streamRef.current = null;
      if (mountedRef.current) {
        setRecordError('Microphone access was unavailable. Check browser permissions or attach an audio file.');
      }
    }
  };
  const formattedTimer = `${Math.floor(recordSeconds / 60)}:${String(recordSeconds % 60).padStart(2, '0')}`;
  const showHero = hero && !subject;
  // One hero capture, three ways in — say it, photograph it, type it —
  // and one outcome: saved (REAUDIT-c16 ranked #5). There is no
  // Remember-vs-Talk choice before saving; talking it through is an
  // action on the receipt, once the original is safe.
  return <section className="space-y-4" aria-label={subject ? `Update ${subject.title}` : 'Remember something'}>
    <form
      onSubmit={submit}
      onDragOver={event => { event.preventDefault(); if (!dragging) setDragging(true); }}
      onDragLeave={event => { if (event.currentTarget === event.target) setDragging(false); }}
      onDrop={onDrop}
      className={`rounded-2xl border bg-white shadow-sm focus-within:border-teal-600 overflow-hidden transition-colors ${dragging ? 'border-teal-500 ring-2 ring-teal-500/20' : 'border-stone-200'}`}
    >
      {showHero && <div className="p-4 sm:p-5 pb-0">
        <p className="font-medium text-stone-800 mb-3">Remember something — say it, photograph it, or type it below.</p>
        <input type="file" ref={heroPhoto} className="hidden" accept="image/*" capture="environment"
          aria-label="Photograph something to remember"
          onChange={event => { saveHeroFiles(event.target.files); event.target.value = ''; }} />
        <div className="grid grid-cols-1 min-[420px]:grid-cols-2 gap-3">
          <button type="button" disabled={pending || recording} onClick={() => heroPhoto.current?.click()}
            className="rounded-2xl bg-teal-800 text-white px-5 py-5 sm:py-6 min-h-14 text-left hover:bg-teal-900 disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 focus-visible:ring-offset-2">
            <Camera size={28} aria-hidden="true" />
            <span className="block text-xl font-semibold mt-2">Photograph it</span>
            <span className="block text-sm text-teal-100 mt-1">A board, a letter, a roster, a fridge door — anything you'd otherwise have to remember.</span>
          </button>
          <button type="button" disabled={pending || !canRecord} onClick={toggleVoiceRecording}
            aria-pressed={recording}
            className={`rounded-2xl border px-5 py-5 sm:py-6 min-h-14 text-left disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 focus-visible:ring-offset-2 ${recording ? 'border-rose-300 bg-rose-50 text-rose-900' : 'border-stone-200 bg-white text-stone-900 hover:border-teal-500'}`}>
            {recording ? <Square size={28} aria-hidden="true" className="fill-current" /> : <Mic size={28} aria-hidden="true" className="text-teal-700" />}
            <span className="block text-xl font-semibold mt-2">{recording ? `Stop · ${formattedTimer}` : 'Say it'}</span>
            <span className="block text-sm text-stone-500 mt-1">{canRecord ? 'Ramble for a minute. I will sort out what to hold.' : 'Voice needs microphone access in this browser.'}</span>
          </button>
        </div>
        {pending && <p role="status" className="text-sm text-teal-800 mt-3">Saving…</p>}
        {recording && <p role="status" className="text-sm text-rose-800 mt-3">Recording {formattedTimer} — tap Stop when you're done.</p>}
      </div>}
      <label htmlFor={textId} className="block px-5 pt-5 font-medium text-stone-800">{subject ? `What changed with ${subject.title}?` : 'Add something to your life log'}</label>
      <textarea
        id={textId}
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
        className="w-full px-5 py-3 resize-y outline-none bg-transparent placeholder:text-stone-500 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-teal-600"
        placeholder={subject ? 'An update, a correction, a decision, or something you discovered…' : 'A thought, a question, a change of plan…'}
      />
      {!!files.length && <div className="px-5 pb-3"><PendingFiles files={files} onChange={setFiles} pending={pending} /></div>}
      {subject && process && <p className="px-5 text-xs text-stone-500">Your original will also appear with this subject.</p>}
      <div className="px-2 sm:px-3 pb-3 flex items-center gap-1 flex-wrap text-sm [&_.quiet-button]:px-2 [&_.quiet-button]:min-h-11">
        <input type="file" multiple ref={input} className="hidden" aria-label="Attach photos, documents or recordings" onChange={event => {
          stageFiles(event.target.files);
          event.target.value = '';
        }} />
        <button type="button" disabled={pending || recording} onClick={() => input.current.click()} aria-label="Attach" className="quiet-button focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600"><Paperclip size={18} aria-hidden="true" /><span className="hidden sm:block">Attach</span></button>
        {!showHero && canRecord && (
          <button
            type="button"
            disabled={pending}
            onClick={toggleVoiceRecording}
            aria-pressed={recording}
            aria-label={recording ? 'Stop recording' : 'Record voice note'}
            className={`quiet-button focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 ${recording ? '!text-rose-700 !bg-rose-50 font-medium' : ''}`}
          >
            {recording ? <Square size={15} aria-hidden="true" className="fill-current" /> : <Mic size={18} aria-hidden="true" />}
            <span>{recording ? `Stop · ${formattedTimer}` : 'Voice'}</span>
          </button>
        )}
        <button disabled={(!text.trim() && !files.length) || pending || recording} className="ml-auto btn-primary flex items-center gap-2 text-sm px-3 sm:px-4 min-h-11 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600 focus-visible:ring-offset-2">{pending ? 'Saving…' : 'Remember'}<ArrowUp className="hidden sm:block" size={16} aria-hidden="true" /></button>
      </div>
      {recordError && <p role="alert" className="px-5 pb-3 text-xs text-rose-700">{recordError}</p>}
      <details className="border-t border-stone-100 px-5 py-3 text-xs text-stone-600">
        <summary className="cursor-pointer min-h-11 flex items-center rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-600">Options</summary>
        <label className="flex items-center gap-2 mt-3 min-h-11"><input type="checkbox" className="h-5 w-5 shrink-0" checked={process} disabled={pending} onChange={event => setProcess(event.target.checked)} /> Automatically find dates, tasks, and connections in this capture.</label>
        <p className="mt-2">No area or privacy choice needed here — relevance is inferred, and you can hide anything afterward from the capture itself.</p>
      </details>
    </form>
    {error && <p role="alert" className="text-sm text-rose-700">{error.response?.data?.detail || 'Could not save. Your draft is still here. Please try again.'}</p>}
    {today && !savedId && <QuestionLinks />}
    {savedId && <CaptureUnderstanding key={savedId} id={savedId} areaId={areaId} compact
      talkDraft={savedText.trim() || null}
      talkAnchor={subject ? { id: subject.observations[0].claim_id, title: subject.title } : null} />}
  </section>;
}
