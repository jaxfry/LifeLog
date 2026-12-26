import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { capturesAPI, filesAPI, lifeAreasAPI } from '../services/api';
import CaptureUnderstanding from '../components/CaptureUnderstanding';
import { formatDate } from '../utils/dateUtils';
import { confidenceWord } from '../utils/confidenceWords';

export default function CaptureDetail() {
  const { id } = useParams();
  const [params, setParams] = useSearchParams();
  const area = params.get('area') || null;
  const [error, setError] = useState('');
  const client = useQueryClient();
  const detail = useQuery({ queryKey: ['capture-status', id], queryFn: () => capturesAPI.get(id), refetchInterval: 5000 });
  const areas = useQuery({ queryKey: ['life-areas'], queryFn: lifeAreasAPI.list });
  const retry = useMutation({ mutationFn: () => capturesAPI.retry(id), onSuccess: () => {
    client.invalidateQueries({ queryKey: ['capture-status', id] });
    client.invalidateQueries({ queryKey: ['capture-understanding', id] });
  } });
  const attribution = useMutation({
    mutationFn: (value) => capturesAPI.correctAttribution(id, value),
    onSuccess: () => client.invalidateQueries({ queryKey: ['capture-status', id] }),
  });
  const briefVisibility = useMutation({
    mutationFn: (suppress) => capturesAPI.setBriefVisibility(id, suppress),
    onSuccess: () => client.invalidateQueries({ queryKey: ['capture-status', id] }),
  });
  const download = async file => {
    try {
      setError('');
      const blob = await filesAPI.download(file.id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a'); link.href = url; link.download = file.filename; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch { setError('Could not download this original. Please try again.'); }
  };
  if (detail.isLoading) return <p role="status">Opening your memory…</p>;
  if (detail.isError) return <p role="alert">This memory could not be opened. <Link to="/captures" className="underline">Return to captures</Link></p>;
  const capture = detail.data.capture;
  const mutedFromBrief = Boolean(capture.privacy?.suppress_from_brief);
  const safeSourceUrl = typeof capture.context_hints?.source_url === 'string'
    && /^https?:\/\//i.test(capture.context_hints.source_url)
    ? capture.context_hints.source_url
    : null;
  return <div className="max-w-4xl mx-auto space-y-7">
    <Link className="text-sm text-teal-800" to="/timeline">← Your timeline</Link>
    <header className="flex flex-wrap items-start justify-between gap-4">
      <div>
        <p className="eyebrow">{capture.kind} · {formatDate(capture.captured_at, 'MMM d, yyyy · p')}{capture.context_hints?.source_app ? ` · ${capture.context_hints.source_app}` : ''}</p>
        <h1 className="page-title mt-2">{capture.intent || 'A moment you kept'}</h1>
        {safeSourceUrl && <a className="text-xs text-teal-800 underline break-all" href={safeSourceUrl} target="_blank" rel="noreferrer">{safeSourceUrl}</a>}
      </div>
      <button
        type="button"
        disabled={briefVisibility.isPending}
        onClick={() => briefVisibility.mutate(!mutedFromBrief)}
        className={`rounded-lg border px-3 py-1.5 text-xs font-medium ${mutedFromBrief ? 'border-amber-300 bg-amber-50 text-amber-900' : 'border-stone-300 bg-white text-stone-700 hover:bg-stone-50'}`}
      >
        {mutedFromBrief ? 'Hidden from summaries (Show again)' : 'Hide from summaries & apps'}
      </button>
    </header>
    <section className="memory-card"><h2 className="section-title mb-4">The original</h2>{capture.text_content && <p className="whitespace-pre-wrap break-words text-stone-700">{capture.text_content}</p>}
      {typeof capture.context_hints?.context === 'string' && <p className="whitespace-pre-wrap break-words text-stone-700">{capture.context_hints.context}</p>}
      {detail.data.artifacts.map(file => <div key={file.id} className="py-3"><div className="flex gap-4 justify-between items-center"><p className="break-all">{file.filename}</p><button className="quiet-button shrink-0" onClick={() => download(file)}>Download original</button></div><MediaPreview file={file} /></div>)}
      {error && <p role="alert" className="text-rose-700">{error}</p>}
    </section>

    <section className="memory-card" aria-label="Who this is from and about">
      <h2 className="section-title mb-2">Who is this from, and about?</h2>
      <p className="text-sm text-stone-600">
        From {capture.actor_label || capture.actor_kind || 'you'}, about{' '}
        {capture.subject_label || capture.subject_kind || 'you'}
        {confidenceWord(capture.attribution_confidence)
          ? ` · ${confidenceWord(capture.attribution_confidence)}` : ''}
        {capture.attribution_source ? ` · ${capture.attribution_source}` : ''}.
        {capture.actor_kind && capture.actor_kind !== 'owner'
          ? ' While it is attributed to someone else it stays out of your brief.'
          : ''}
      </p>
      <div className="flex flex-wrap gap-2 mt-3">
        <button type="button" className="btn-secondary" disabled={attribution.isPending}
          onClick={() => attribution.mutate({ actor_kind: 'owner', subject_kind: 'self' })}>
          Mine, about me</button>
        <button type="button" className="btn-secondary" disabled={attribution.isPending}
          onClick={() => attribution.mutate({ actor_kind: 'other' })}>
          Someone else’s</button>
        <button type="button" className="quiet-button" disabled={attribution.isPending}
          onClick={() => attribution.mutate({ actor_kind: 'unknown', subject_kind: 'unknown' })}>
          Not sure — keep it out of my brief</button>
      </div>
      {attribution.isSuccess && <p role="status" className="text-sm text-stone-600 mt-2">
        Correction saved; it sticks and outranks inference.</p>}
      {attribution.isError && <p role="alert" className="text-sm text-rose-700 mt-2">
        Correction didn’t save.</p>}
    </section>
    <label className="block text-sm text-stone-600">View understanding in <select className="input-field w-auto ml-3" value={area || ''} onChange={event => setParams(event.target.value ? { area: event.target.value } : {})}><option value="">Whole life</option>{areas.data?.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
    <CaptureUnderstanding id={id} areaId={area} />
    {(() => {
      const jobs = detail.data.jobs || [];
      const failed = jobs.some(job => ['failed', 'incomplete'].includes(job.status));
      const running = jobs.some(job => ['pending', 'running', 'deferred'].includes(job.status));
      if (!failed && !running && !retry.isSuccess) return null;
      return <section className="memory-card text-sm" aria-label="Reading this capture">
        <p>{failed
          ? 'LifeLog could not finish reading this one. The original above is safe.'
          : retry.isSuccess ? 'Reading it again now.'
            : 'Still reading this — the original above is safe either way.'}</p>
        {failed && <button className="btn-secondary mt-3" disabled={retry.isPending} onClick={() => retry.mutate()}>{retry.isPending ? 'Trying again…' : 'Try reading it again'}</button>}
        {retry.isError && <p role="alert" className="mt-2">{retry.error.response?.data?.detail || 'Could not retry. Please try again.'}</p>}
      </section>;
    })()}
  </div>;
}

function MediaPreview({ file }) {
  const [url, setUrl] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  const type = file.mime_type || '';
  if (!type.startsWith('image/') && !type.startsWith('audio/') && !type.startsWith('video/')) return null;
  const preview = async () => {
    setLoading(true); setError(false);
    try { setUrl(URL.createObjectURL(await filesAPI.download(file.id))); }
    catch { setError(true); }
    finally { setLoading(false); }
  };
  return <div className="mt-3">{url ? type.startsWith('image/') ? <img src={url} alt={file.filename} className="max-h-[600px] object-contain rounded-xl" /> : type.startsWith('audio/') ? <audio src={url} controls className="w-full" /> : <video src={url} controls className="max-h-[600px] w-full rounded-xl"><track kind="captions" /></video> : <button className="quiet-button" disabled={loading} onClick={preview}>{loading ? 'Loading original…' : 'Preview original'}</button>}{error && <p className="text-sm text-rose-700">Preview could not be loaded. You can retry or download the original.</p>}</div>;
}
