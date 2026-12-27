import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Laptop, Loader2, Pause, Play, Plug, RefreshCw, Smartphone, Unplug } from 'lucide-react';
import { Link } from 'react-router-dom';
import { extensionsAPI, lifeAreasAPI, sourcesAPI } from '../services/api';
import { formatDate } from '../utils/dateUtils';

const emptyForm = {
  extension_id: '', name: '', base_url: '', feed_url: '', token: '', schedule_cron: '',
  life_area_ids: [], client_id: '', client_secret: '', refresh_token: '',
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
};

function isClientCollector(item) {
  const caps = item?.config?.capabilities || [];
  if (caps.includes('client_collector') || item?.config?.collection_mode === 'client_push') {
    return true;
  }
  return Boolean(item?.config?.client) && item?.config?.collection_mode !== 'server_poll';
}

function isServerPoller(item) {
  const caps = item?.config?.capabilities || [];
  return Boolean(item?.is_active) && caps.includes('collector') && !isClientCollector(item);
}

export default function Sources() {
  const client = useQueryClient();
  const [form, setForm] = useState(emptyForm);
  const [error, setError] = useState('');
  const { data: sources = [], isLoading } = useQuery({ queryKey: ['sources'], queryFn: sourcesAPI.list });
  const { data: extensions = [] } = useQuery({ queryKey: ['extensions'], queryFn: extensionsAPI.getExtensions });
  const { data: lifeAreas = [] } = useQuery({ queryKey: ['life-areas'], queryFn: lifeAreasAPI.list });
  const serverPollers = extensions.filter(isServerPoller);
  const deviceCollectors = extensions.filter((item) => item.is_active && isClientCollector(item));
  const refresh = () => client.invalidateQueries({ queryKey: ['sources'] });
  const create = useMutation({
    mutationFn: sourcesAPI.create,
    onSuccess: () => { setForm(emptyForm); setError(''); refresh(); },
    onError: (e) => setError(e.response?.data?.detail || e.message),
  });
  const submit = (event) => {
    event.preventDefault();
    const isClassroom = form.extension_id === 'com.lifelog.classroom';
    const isIcs = form.extension_id === 'com.lifelog.ics';
    const config = isClassroom
      ? { client_id: form.client_id, timezone: form.timezone }
      : isIcs
        ? { timezone: form.timezone }
        : form.base_url ? { base_url: form.base_url } : {};
    const secrets = isClassroom
      ? form.token
        ? { access_token: form.token }
        : { refresh_token: form.refresh_token, client_secret: form.client_secret }
      : isIcs
        ? form.feed_url ? { feed_url: form.feed_url } : {}
        : form.token ? { access_token: form.token } : {};
    create.mutate({
      extension_id: form.extension_id, name: form.name,
      config,
      schedule_cron: form.schedule_cron || null,
      secrets,
      life_area_ids: form.life_area_ids,
    });
  };
  const act = async (fn) => { try { await fn(); setError(''); refresh(); } catch (e) { setError(e.response?.data?.detail || e.message); } };

  return (
    <div className="max-w-6xl mx-auto space-y-7">
      <div>
        <p className="eyebrow">Connected memory</p>
        <h1 className="page-title mt-1">Sources</h1>
        <p className="page-description">Connect places where your life data already exists.</p>
      </div>
      <form onSubmit={submit} className="card border border-gray-200 shadow-sm">
        <h2 className="font-semibold text-lg mb-4">Add a source</h2>
        {serverPollers.length === 0 ? <p className="text-sm text-amber-700 bg-amber-50 p-3 rounded-lg">Install a server-polled connector extension before adding a source.</p> : (
          <div className="grid md:grid-cols-2 gap-4">
            <select aria-label="Source type" className="input-field" value={form.extension_id} onChange={(e) => setForm({ ...form, extension_id: e.target.value })} required>
              <option value="">Choose a source type…</option>
              {serverPollers.map((item) => <option key={item.id} value={item.id}>{item.config?.name || item.id}</option>)}
            </select>
            <input className="input-field" placeholder="Connection name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required />
            {form.extension_id === 'com.lifelog.classroom' ? <>
              <input className="input-field" placeholder="Google OAuth client ID" value={form.client_id} onChange={(e) => setForm({ ...form, client_id: e.target.value })} required={!form.token} />
              <input className="input-field" placeholder="School timezone, e.g. America/Vancouver" value={form.timezone} onChange={(e) => setForm({ ...form, timezone: e.target.value })} required />
              <input className="input-field" type="password" autoComplete="new-password" placeholder="OAuth refresh token (stored encrypted)" value={form.refresh_token} onChange={(e) => setForm({ ...form, refresh_token: e.target.value })} required={!form.token} />
              <input className="input-field" type="password" autoComplete="new-password" placeholder="OAuth client secret (stored encrypted)" value={form.client_secret} onChange={(e) => setForm({ ...form, client_secret: e.target.value })} required={!form.token} />
              <label className="md:col-span-2 text-sm text-gray-600">For a temporary test you may use a short-lived access token instead.<input className="input-field mt-2 w-full" type="password" autoComplete="new-password" placeholder="Temporary access token" value={form.token} onChange={(e) => setForm({ ...form, token: e.target.value })} /></label>
            </> : form.extension_id === 'com.lifelog.ics' ? <>
              <input className="input-field" type="password" autoComplete="new-password" placeholder="Private iCalendar feed URL (.ics or webcal://, stored encrypted)" value={form.feed_url} onChange={(e) => setForm({ ...form, feed_url: e.target.value })} required />
              <input className="input-field" placeholder="Default timezone, e.g. America/Vancouver" value={form.timezone} onChange={(e) => setForm({ ...form, timezone: e.target.value })} />
            </> : <>
              <input className="input-field" placeholder="Service URL (Canvas requires this)" value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} />
              <input className="input-field" type="password" autoComplete="new-password" placeholder="Access token (stored encrypted)" value={form.token} onChange={(e) => setForm({ ...form, token: e.target.value })} />
            </>}
            <input className="input-field" placeholder="Cron schedule, e.g. */15 * * * *" value={form.schedule_cron} onChange={(e) => setForm({ ...form, schedule_cron: e.target.value })} />
            <select multiple className="input-field min-h-20" value={form.life_area_ids} onChange={(e) => setForm({ ...form, life_area_ids: Array.from(e.target.selectedOptions, (option) => option.value) })}>
              {lifeAreas.map((area) => <option key={area.id} value={area.id}>{area.name}</option>)}
            </select>
            <button className="btn-primary" disabled={create.isPending}>{create.isPending ? 'Connecting…' : 'Connect source'}</button>
          </div>
        )}
        {error && <p className="text-sm text-red-600 mt-4">{error}</p>}
      </form>

      <section>
        <h2 className="text-xl font-semibold mb-3">Your sources</h2>
        {isLoading ? <Loader2 className="animate-spin" /> : sources.length === 0 ? (
          <div className="card text-center"><Plug className="mx-auto text-gray-400 mb-3" /><p className="text-gray-600">No sources connected yet.</p></div>
        ) : <div className="grid md:grid-cols-2 gap-4">{sources.map((source) => (
          <article key={source.id} className="bg-white border border-gray-200 rounded-xl p-5">
            <div className="flex justify-between gap-4">
              <div><h3 className="font-semibold">{source.name}</h3><p className="text-sm text-gray-500">{source.extension_id}</p></div>
              <span className={`text-xs px-2.5 py-1 rounded-full h-fit ${source.status === 'error' ? 'bg-red-100 text-red-700' : source.is_active ? 'bg-emerald-100 text-emerald-700' : 'bg-gray-100 text-gray-700'}`}>{source.status}</span>
            </div>
            <p className="text-sm text-gray-600 mt-4">Last sync: {source.last_sync_completed_at ? formatDate(source.last_sync_completed_at, 'MMM d, yyyy · p') : 'Never'}</p>
            {source.last_sync_error && <p className="text-sm text-red-600 mt-2 line-clamp-2">{source.last_sync_error}</p>}
            <div className="flex flex-wrap gap-2 mt-4">
              <button className="btn-secondary flex items-center gap-2 text-sm" onClick={() => act(() => sourcesAPI.sync(source.id))}><RefreshCw size={15} /> Sync now</button>
              <button className="btn-secondary flex items-center gap-2 text-sm" onClick={() => act(() => sourcesAPI.update(source.id, { is_active: !source.is_active }))}>{source.is_active ? <Pause size={15} /> : <Play size={15} />} {source.is_active ? 'Pause' : 'Resume'}</button>
              <button className="px-3 py-2 text-sm text-red-600 hover:bg-red-50 rounded-lg flex items-center gap-2" onClick={() => act(() => sourcesAPI.disconnect(source.id))}><Unplug size={15} /> Disconnect</button>
            </div>
          </article>
        ))}</div>}
      </section>

      {deviceCollectors.length > 0 && (
        <section>
          <div className="flex items-baseline justify-between gap-4 mb-3">
            <div>
              <h2 className="text-xl font-semibold">Device collectors</h2>
              <p className="text-sm text-gray-600">These collectors push activity and sensor observations directly from paired devices instead of polling on the server.</p>
            </div>
            <Link to="/devices" className="text-sm font-medium text-indigo-600 hover:underline whitespace-nowrap">Manage devices</Link>
          </div>
          <div className="grid md:grid-cols-3 gap-4">
            {deviceCollectors.map((item) => {
              const isMobile = item.id.includes('ios');
              const Icon = isMobile ? Smartphone : Laptop;
              return (
                <article key={item.id} className="bg-white border border-gray-200 rounded-xl p-5">
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-center gap-2.5">
                      <Icon size={18} className="text-gray-500 shrink-0" />
                      <div>
                        <h3 className="font-semibold">{item.config?.name || item.id}</h3>
                        <p className="text-xs text-gray-500">{item.id}</p>
                      </div>
                    </div>
                    <span className="text-xs px-2.5 py-1 rounded-full bg-slate-100 text-slate-700 whitespace-nowrap">Device push</span>
                  </div>
                  <p className="text-xs text-gray-600 mt-3">
                    Sends observations via paired device API keys rather than server-side polling.
                  </p>
                </article>
              );
            })}
          </div>
        </section>
      )}
    </div>
  );
}
