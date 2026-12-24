import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { ArrowLeft, MessageCircle } from 'lucide-react';
import { experienceAPI } from '../services/api';
import { EvidenceDetails } from '../components/MemoryCards';
import CaptureComposer from '../components/CaptureComposer';
import { dueLabel } from '../utils/commitmentDates';
import { formatDate } from '../utils/dateUtils';

function SeparateObservation({ id, area }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const action = useMutation({
    mutationFn: () => experienceAPI.separate(id, area),
    onSuccess: result => {
      ['threads', 'capture-understanding'].forEach(key => client.invalidateQueries({ queryKey: [key] }));
      navigate(`/memory/${result.thread_id}${area ? `?area=${area}` : ''}`, { replace: true });
    },
  });
  return <details className="mt-3 text-sm">
    <summary className="cursor-pointer text-stone-600">Wrong connection?</summary>
    <p className="mt-2 text-stone-600">Move this observation to its own subject. Both originals will stay in your history.</p>
    <button className="btn-secondary mt-3" disabled={action.isPending} onClick={() => action.mutate()}>Separate this observation</button>
    {action.isError && <p role="alert">Couldn’t separate this observation. Refresh the history and try again.</p>}
  </details>;
}

export default function MemoryDetail() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const area = params.get('area') || null;
  const navigate = useNavigate();
  const query = useQuery({ queryKey: ['threads', 'detail', id, area], queryFn: () => experienceAPI.thread(id, area), refetchInterval: 15000 });
  if (query.isLoading) return <p role="status">Gathering this subject’s history…</p>;
  if (query.isError) return <div className="memory-card"><h1 className="text-xl font-semibold">This subject couldn’t be opened</h1><p className="mt-2 text-stone-600">It may have changed, been withdrawn, or belong to another Life Area.</p><button className="btn-secondary mt-4" onClick={() => query.refetch()}>Try again</button><Link className="ml-4 underline" to="/memory">Back to your subjects</Link></div>;
  const item = query.data;
  const ask = question => navigate('/ai-insights?new=1', { state: { draft: question, areaId: area, anchor: { id: item.observations[0].claim_id, title: item.title } } });
  const subject = `${item.title}${item.context ? ` (${item.context})` : ''}`;
  const states = Object.entries(item.subjects?.[0]?.current_state || {});
  const gaps = item.information_gaps || [];
  return <div className="max-w-5xl mx-auto space-y-8">
    <Link className="quiet-button w-fit" to={`/memory${area ? `?area=${area}` : ''}`}><ArrowLeft size={16} /> Your subjects</Link>
    <header><p className="eyebrow">{item.subject_type || 'Memory'}{item.context ? ` · ${item.context}` : ''}</p><h1 className="page-title mt-2 break-words">{item.title}</h1><p className="page-description">{item.identity_established ? 'Connected observations, with their history and evidence.' : 'An observation worth keeping. Its connection to other subjects is still open.'}</p>
      <button className="btn-primary mt-5 inline-flex items-center gap-2" onClick={() => ask(`Help me pick up where I left off with ${subject}. Look at its history, what changed, and what remains uncertain before suggesting what would help.`)}><MessageCircle size={17} /> Talk this through</button>
    </header>
    {!!states.length && <section className="rounded-2xl bg-[#eaf1eb] p-5 space-y-3">
      <h2 className="section-title">Last reported</h2>
      {states.map(([name, state]) => <div key={name} className="flex gap-3 items-baseline flex-wrap">
        <span className="capitalize text-stone-600">{name.replaceAll('_', ' ')}</span>
        <strong className="font-medium">{state.status === 'conflicting' ? 'Accounts disagree' : String(state.value).replaceAll('_', ' ')}</strong>
        <a className="text-sm text-teal-800 underline" href={`#claim-${state.claim_ids[0]}`}>{formatDate(state.observed_at, 'MMM d, yyyy')}</a>
      </div>)}
    </section>}
    {!!item.updates?.length && <section className="memory-card">
      <h2 className="section-title">Updates you added here</h2>
      <div className="divide-y divide-stone-100">{item.updates.map(update =>
        <Link className="block py-3 text-stone-800 hover:text-teal-800" key={update.id}
          to={`/captures/${update.id}${area ? `?area=${area}` : ''}`}>
          <span className="text-xs text-teal-800">{formatDate(update.captured_at, 'MMM d, yyyy · p')} · {update.kind} →</span>
          <p className="mt-1 line-clamp-3 whitespace-pre-wrap break-words">{update.text || 'Open original'}</p>
        </Link>)}</div>
    </section>}
    {!!item.understanding?.length && <section className="memory-card space-y-4"><div><h2 className="section-title">What’s taking shape</h2><p className="text-xs text-stone-500 mt-1">A revisable reading of the evidence, including what remains uncertain.</p></div>{item.understanding.map((insight, index) => <article key={index} className="border-t border-stone-100 pt-4"><p className="text-xs text-teal-800 uppercase tracking-wide">{insight.kind === 'hypothesis' ? 'Tentative pattern' : insight.kind}</p><p className="text-stone-700 mt-2">{insight.text}</p><details className="text-sm mt-3"><summary className="cursor-pointer text-stone-500">Supporting evidence</summary>{insight.support.map((support, sourceIndex) => <blockquote className="border-l-2 border-teal-100 pl-3 text-stone-600 mt-3" key={sourceIndex}>{support.quote}</blockquote>)}</details><button className="text-sm text-teal-800 underline mt-3" onClick={() => ask(`Let's examine this interpretation about ${subject}: "${insight.text}". Inspect its supporting claims: ${insight.support.map(support => support.claim_id).join(', ')}. Explain its uncertainty and help me correct it if needed.`)}>Examine this interpretation →</button></article>)}</section>}
    <CaptureComposer key={item.thread_id} subject={item} areaId={area} />
    <div className="grid lg:grid-cols-[minmax(0,1fr)_300px] gap-8">
      <section className="space-y-5"><h2 className="section-title">The story so far</h2>
        {item.observations.map(observation => <article className="memory-card scroll-mt-24" id={`claim-${observation.claim_id}`} key={observation.claim_id}>
          <div className="flex flex-wrap gap-2 text-xs text-stone-500 mb-3"><time>{formatDate(observation.observed_at || observation.valid_from || observation.learned_at, 'MMM d, yyyy · p')}</time><span>· {observation.modality?.replaceAll('_', ' ')}</span>{observation.attribution && <span>· {observation.attribution}</span>}{['conflicting', 'review', 'pending'].includes(observation.status) && <span className="text-amber-800">· {observation.status === 'conflicting' ? 'Accounts disagree' : 'Interpretation awaiting confirmation'}</span>}</div>
          <p className="text-stone-800 whitespace-pre-wrap">{typeof observation.statement === 'string' ? observation.statement : JSON.stringify(observation.statement)}</p>
          {observation.continuity?.statement && <p className="text-sm text-stone-500 mt-3">Connected to: {observation.continuity.statement}</p>}
          <EvidenceDetails evidence={observation.evidence} />
          {observation.continuity?.status === 'linked' && <SeparateObservation id={observation.claim_id} area={area} />}
        </article>)}
        {item.coverage?.at_limit && <p className="text-sm text-stone-500">Showing the latest 100 available observations. Use archive search to explore further back.</p>}
      </section>
      <aside className="space-y-6">
        {!!item.work?.length && <section className="memory-card"><h2 className="section-title">Related work</h2><div className="divide-y divide-stone-100">{item.work.map(work => <Link to={`/work/${work.id}`} className="block py-3" key={work.id}><p className="font-medium text-teal-900">{work.title}</p><p className="text-xs text-stone-500 mt-1">{work.status.replaceAll('_', ' ')}{work.due_at || work.due_date ? ` · ${dueLabel(work)}` : ''}</p></Link>)}</div></section>}
        {!!gaps.length && <section className="memory-card"><h2 className="section-title">Questions in the history</h2><div className="space-y-5 mt-4">{gaps.map(gap => <div key={gap.claim_id}><p className="text-sm font-medium">{gap.question}</p><p className="text-xs text-stone-500 mt-2">{gap.status === 'resolved' ? `Answer found: ${gap.date}` : gap.status === 'evidence_found' ? 'Source passages found · interpretation needed' : gap.status === 'conflicting' ? 'Available answers disagree' : gap.resolution_mode === 'user_decision' ? 'A choice for you to make' : gap.resolution_mode === 'await_event' ? 'Waiting for something to happen' : 'No confirmed answer attached yet'}</p>{gap.status !== 'resolved' && <button className="text-sm text-teal-800 underline mt-2" onClick={() => ask(`Regarding ${subject}: ${gap.question} Check whether my later memories already answer this.${gap.resolution_mode === 'authorized_records' ? ' If needed, investigate using sources I have authorized. Tell me if no suitable source is connected.' : ' Help me think through what is still open.'}`)}>{gap.resolution_mode === 'user_decision' ? 'Explore the options' : 'Look into this'} →</button>}</div>)}</div></section>}
        {!!item.related?.length && <section className="memory-card">
          <h2 className="section-title">Mentioned together</h2>
          <div className="divide-y divide-stone-100">{item.related.map(other =>
            <Link className="block text-sm text-teal-900 py-3 hover:underline" key={other.thread_id}
              to={`/memory/${other.thread_id}${area ? `?area=${area}` : ''}`}>{other.information_gap?.question || other.title} →</Link>)}</div>
        </section>}
        <Link className="quiet-button" to={`/search?q=${encodeURIComponent(subject)}${area ? `&area=${area}` : ''}`}>Find related memories →</Link>
      </aside>
    </div>
  </div>;
}
