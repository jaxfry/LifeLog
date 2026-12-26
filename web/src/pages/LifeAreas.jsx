import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Layers3, Loader2, Plus } from 'lucide-react';
import { lifeAreasAPI, lifemapAPI } from '../services/api';

// Life Areas are inferred clusters first (megaloop K): the system notices
// recurring parts of a life and proposes them on the life map. Authoring
// an area by hand is demoted to a legacy escape hatch, and no capture,
// ask, or search flow asks for an area up front anymore.
export default function LifeAreas() {
  const client = useQueryClient();
  const [form, setForm] = useState({ name: '', description: '', color: '#2563eb' });
  const [selected, setSelected] = useState(null);
  const [error, setError] = useState('');
  const map = useQuery({ queryKey: ['lifemap'], queryFn: lifemapAPI.get });
  const { data: areas = [], isLoading } = useQuery({ queryKey: ['life-areas'], queryFn: lifeAreasAPI.list });
  const { data: memories = [], isLoading: memoriesLoading } = useQuery({
    queryKey: ['life-area-memories', selected],
    queryFn: () => lifeAreasAPI.memories(selected),
    enabled: Boolean(selected),
  });
  const create = useMutation({
    mutationFn: lifeAreasAPI.create,
    onSuccess: (area) => {
      setForm({ name: '', description: '', color: '#2563eb' });
      setSelected(area.id);
      setError('');
      client.invalidateQueries({ queryKey: ['life-areas'] });
    },
    onError: (e) => setError(e.response?.data?.detail || e.message),
  });
  const clusters = map.data?.clusters || [];

  return <div className="max-w-6xl mx-auto space-y-7">
    <div>
      <p className="text-sm font-semibold uppercase tracking-wider text-teal-600">Inferred, not authored</p>
      <h1 className="text-3xl font-bold text-gray-900">Life Areas</h1>
      <p className="text-gray-600 mt-1">
        Parts of your life LifeLog has noticed from your captures and sources.
        Confirm or correct them on <Link className="text-teal-800 underline" to="/life-map">your life map</Link> —
        you never have to create one before capturing, asking, or searching.
      </p>
    </div>

    {map.isLoading ? <Loader2 className="animate-spin" /> : clusters.length === 0 ? (
      <div className="card text-center text-gray-500">
        <Layers3 className="mx-auto mb-3" />
        Nothing inferred yet. Photograph a board, roster, or letter, or connect a
        calendar, and clusters will appear here on their own.
      </div>
    ) : (
      <section aria-label="Inferred clusters" className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">
        {clusters.map(cluster => <article key={cluster.kind} className="card border border-stone-200">
          <h2 className="font-semibold capitalize">{cluster.label}</h2>
          <ul className="mt-2 space-y-1.5 text-sm text-stone-600">
            {cluster.members.map(member => <li key={member.structure_id} className="flex justify-between gap-2">
              <span>{member.label}</span>
              <span className="text-xs text-stone-400">{member.state === 'ratified' ? 'confirmed' : member.confidence_words}</span>
            </li>)}
          </ul>
        </article>)}
      </section>
    )}

    <details className="rounded-2xl border border-stone-200 bg-white px-5 py-4">
      <summary className="cursor-pointer text-sm font-medium text-stone-700">
        Manual areas (legacy — {areas.length} existing)
      </summary>
      <p className="text-sm text-stone-500 mt-3">
        Areas you or a source created by hand still work for scoping connected
        apps. Nothing new needs one.
      </p>
      <form className="grid md:grid-cols-[1fr_2fr_auto_auto] gap-3 items-end mt-4" onSubmit={(event) => { event.preventDefault(); create.mutate(form); }}>
        <label className="text-sm font-medium">Name<input className="input-field mt-1" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="School" required /></label>
        <label className="text-sm font-medium">Purpose<input className="input-field mt-1" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} placeholder="Classes, assignments, studying, and learning" /></label>
        <label className="text-sm font-medium">Color<input type="color" className="block h-11 w-16 mt-1" value={form.color} onChange={(e) => setForm({ ...form, color: e.target.value })} /></label>
        <button className="btn-secondary flex items-center gap-2" disabled={create.isPending}><Plus size={17} /> Add area</button>
        {error && <p className="text-sm text-red-600 md:col-span-4">{error}</p>}
      </form>
      {isLoading ? <Loader2 className="animate-spin mt-4" /> : areas.length > 0 && (
        <div className="grid lg:grid-cols-[320px_1fr] gap-5 mt-5">
          <div className="space-y-2">{areas.map((area) => <button key={area.id} onClick={() => setSelected(area.id)} className={`w-full text-left bg-white border rounded-xl p-4 ${selected === area.id ? 'border-teal-500 ring-2 ring-teal-100' : 'border-gray-200'}`}>
            <div className="flex items-center gap-3"><span className="w-3 h-3 rounded-full" style={{ backgroundColor: area.color || '#6b7280' }} /><span className="font-semibold">{area.name}</span></div>
            {area.description && <p className="text-sm text-gray-600 mt-2">{area.description}</p>}
          </button>)}</div>
          <div className="card border border-gray-200">
            {!selected ? <p className="text-gray-500">Choose an area to see its memories.</p> : memoriesLoading ? <Loader2 className="animate-spin" /> : memories.length === 0 ? <p className="text-gray-500">No relevant memories yet. Recognition connects future memories on its own.</p> : <div className="space-y-3">{memories.map((memory) => <article key={memory.id} className="border-b border-gray-100 pb-3 last:border-0"><p className="font-medium">{memory.title || memory.source_type.replaceAll('_', ' ')}</p><p className="text-sm text-gray-600 mt-1 line-clamp-3">{memory.content}</p></article>)}</div>}
          </div>
        </div>
      )}
    </details>
  </div>;
}
