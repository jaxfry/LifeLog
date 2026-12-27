import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Check, Heart, Loader2, Trash2, X } from 'lucide-react';
import { lifemapAPI, userContextAPI } from '../services/api';
import InterpretationBanner from '../components/InterpretationBanner';

// The draft life map replaces About Me. LifeLog writes this draft from
// what it has seen; the user only ratifies or corrects, in one tap.
// Manual authoring survives only as an escape hatch at the bottom.
export default function LifeMap() {
  const client = useQueryClient();
  const [note, setNote] = useState('');
  const [answered, setAnswered] = useState({});
  const map = useQuery({ queryKey: ['lifemap'], queryFn: lifemapAPI.get });
  const invalidate = () => {
    client.invalidateQueries({ queryKey: ['lifemap'] });
    client.invalidateQueries({ queryKey: ['user-context'] });
  };
  const decide = useMutation({
    mutationFn: ({ id, decision }) => lifemapAPI.decide(id, decision),
    onSuccess: (_data, { id, decision }) => {
      setAnswered(current => ({ ...current, [id]: decision }));
      invalidate();
    },
  });
  const saveNote = useMutation({
    mutationFn: content => userContextAPI.save({
      kind: 'background',
      key: `note_${Date.now().toString(36)}`,
      content,
      area_id: null,
      visibility: 'global',
    }),
    onSuccess: () => { setNote(''); invalidate(); },
  });
  const removeNote = useMutation({
    mutationFn: id => userContextAPI.remove(id),
    onSuccess: invalidate,
  });

  if (map.isLoading) return <p role="status" className="flex items-center gap-2 text-stone-500"><Loader2 className="animate-spin" size={18} /> Drafting your life map…</p>;
  if (map.isError) return <p role="alert" className="text-rose-700">Could not load your life map. <button className="underline" onClick={() => map.refetch()}>Try again</button></p>;
  const data = map.data;
  const proposals = (data.proposals || []).filter(item => !answered[item.structure_id]);

  return <div className="max-w-4xl mx-auto space-y-8">
    <header className="space-y-2">
      <p className="eyebrow">Draft, written by LifeLog</p>
      <h1 className="page-title flex items-center gap-3">
        <Heart className="text-teal-700" size={26} />
        Your life, as I understand it so far
      </h1>
      <p className="page-description">
        You never have to fill this in. I infer it from what arrives, show my
        evidence, and you correct what's wrong in one tap. Silence is fine —
        unconfirmed things stay tentative.
      </p>
      <p className="text-sm text-stone-600">{data.coverage?.sentence}</p>
    </header>

    <InterpretationBanner interpretation={data.interpretation} />

    {data.thin && <section className="rounded-2xl border border-stone-200 bg-white p-6 space-y-3">
      <p className="font-medium text-stone-900">So far I don't know enough to draft anything. That's fine.</p>
      <p className="text-sm text-stone-600">
        One photo of a timetable, board, roster, or letter — or connecting a
        calendar — would teach me your week. No form either way.
      </p>
      <div className="flex gap-4 text-sm">
        <Link className="text-teal-800 underline" to="/captures">Photograph something</Link>
        <Link className="text-teal-800 underline" to="/sources">Connect a source</Link>
      </div>
    </section>}

    {proposals.length > 0 && <section aria-label="Things to confirm" className="space-y-3">
      <h2 className="section-title">Worth a quick check</h2>
      {proposals.map(item => <article key={item.structure_id}
        className="rounded-2xl border border-teal-200 bg-teal-50/40 p-5 space-y-2">
        <p className="text-xs font-medium uppercase tracking-wider text-teal-800">{item.confidence_words}</p>
        <p className="font-medium text-stone-900">{item.sentence}</p>
        <p className="text-sm text-stone-600">{item.evidence_summary}</p>
        <div className="flex flex-wrap gap-2 pt-1">
          <button type="button" disabled={decide.isPending}
            onClick={() => decide.mutate({ id: item.structure_id, decision: 'ratify' })}
            className="btn-primary text-sm inline-flex items-center gap-1"><Check size={15} /> Right</button>
          <button type="button" disabled={decide.isPending}
            onClick={() => decide.mutate({ id: item.structure_id, decision: 'reject' })}
            className="btn-secondary text-sm inline-flex items-center gap-1"><X size={15} /> Wrong</button>
          <button type="button" disabled={decide.isPending}
            onClick={() => decide.mutate({ id: item.structure_id, decision: 'defer' })}
            className="quiet-button text-sm">Not now</button>
        </div>
      </article>)}
      <p className="text-xs text-stone-500">{data.proposal_budget?.note}</p>
      {decide.isError && <p role="alert" className="text-sm text-rose-700">That answer didn't save. Try again.</p>}
    </section>}

    {data.claims?.length > 0 && <section aria-label="Draft life map" className="space-y-3">
      <h2 className="section-title">The draft</h2>
      <div className="rounded-2xl border border-stone-200 bg-white divide-y divide-stone-100">
        {data.claims.map(item => <article key={item.structure_id} className="px-5 py-4">
          <p className="text-stone-900">
            <span className="font-medium capitalize">{item.confidence_words}:</span> {item.sentence}
            {item.ratified && <span className="ml-2 text-xs text-teal-800 font-medium">confirmed by you</span>}
          </p>
          <p className="text-sm text-stone-500 mt-1">{item.evidence_summary}</p>
        </article>)}
      </div>
    </section>}

    {data.clusters?.length > 0 && <section aria-label="Inferred life areas" className="space-y-3">
      <h2 className="section-title">Parts of your life I've noticed</h2>
      <p className="text-sm text-stone-600">
        These inferred clusters are what connected apps can be scoped to —
        you don't have to invent areas first. <Link className="text-teal-800 underline" to="/life-areas">See them as areas →</Link>
      </p>
      <div className="flex flex-wrap gap-2">
        {data.clusters.map(cluster => <span key={cluster.kind}
          className="rounded-full border border-stone-200 bg-white px-3 py-1.5 text-sm text-stone-700">
          <span className="font-medium capitalize">{cluster.label}</span>
          <span className="text-stone-500"> · {cluster.members.map(member => member.label).join(', ')}</span>
        </span>)}
      </div>
    </section>}

    {data.you_told_me?.length > 0 && <section aria-label="Things you told LifeLog" className="space-y-3">
      <h2 className="section-title">Things you told me yourself</h2>
      <div className="rounded-2xl border border-stone-200 bg-white divide-y divide-stone-100">
        {data.you_told_me.map(item => <article key={item.id} className="px-5 py-4 flex items-start justify-between gap-3">
          <p className="text-stone-800 whitespace-pre-wrap break-words">{item.content}</p>
          <button type="button" aria-label="Forget this note" disabled={removeNote.isPending}
            onClick={() => removeNote.mutate(item.id)}
            className="p-2 rounded-lg text-rose-600 hover:bg-rose-50 shrink-0"><Trash2 size={16} /></button>
        </article>)}
      </div>
    </section>}

    <details className="rounded-2xl border border-stone-200 bg-white px-5 py-4">
      <summary className="cursor-pointer text-sm font-medium text-stone-700">
        Tell me something directly (escape hatch — capture usually covers this)
      </summary>
      <form className="mt-4 space-y-3" onSubmit={event => {
        event.preventDefault();
        if (note.trim()) saveNote.mutate(note.trim());
      }}>
        <label className="block text-sm font-medium text-stone-700">In your own words
          <textarea className="input-field mt-1 min-h-24" value={note}
            onChange={event => setNote(event.target.value)}
            placeholder="e.g. Remind me the day before whenever I borrow something." />
        </label>
        <button className="btn-primary text-sm" disabled={!note.trim() || saveNote.isPending}>Remember this</button>
        {saveNote.isError && <p role="alert" className="text-sm text-rose-700">That didn't save. Try again.</p>}
      </form>
    </details>
  </div>;
}
