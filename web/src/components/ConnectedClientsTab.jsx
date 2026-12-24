import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Copy, KeyRound, Plus, Shield, Trash2 } from 'lucide-react';
import { clientGrantsAPI, lifeAreasAPI } from '../services/api';

const CAPABILITY_OPTIONS = [
  { id: 'read', label: 'Read context & search', detail: 'Ambient brief, hybrid search, original evidence, open deadlines, and user context.' },
  { id: 'capture', label: 'Save notes (remember)', detail: 'Let the client append attributed notes into LifeLog.' },
  { id: 'propose', label: 'Stage actions (Inbox)', detail: 'Let the client propose reminders, tasks, or preferences for your confirmation.' },
];

export default function ConnectedClientsTab() {
  const queryClient = useQueryClient();
  const [name, setName] = useState('');
  const [scopeAll, setScopeAll] = useState(false);
  const [selectedAreas, setSelectedAreas] = useState([]);
  const [capabilities, setCapabilities] = useState(['read']);
  const [expiresInDays, setExpiresInDays] = useState('30');
  const [issued, setIssued] = useState(null);
  const [copiedKey, setCopiedKey] = useState('');

  const grantsQuery = useQuery({
    queryKey: ['client-grants'],
    queryFn: clientGrantsAPI.list,
  });
  const areasQuery = useQuery({
    queryKey: ['life-areas'],
    queryFn: lifeAreasAPI.list,
  });

  const createGrant = useMutation({
    mutationFn: (payload) => clientGrantsAPI.create(payload),
    onSuccess: (data) => {
      setIssued(data);
      setName('');
      queryClient.invalidateQueries({ queryKey: ['client-grants'] });
    },
  });

  const revokeGrant = useMutation({
    mutationFn: (id) => clientGrantsAPI.revoke(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['client-grants'] });
    },
  });

  const areas = areasQuery.data || [];
  const areaNames = Object.fromEntries(areas.map((a) => [a.id, a.name]));
  const grants = grantsQuery.data || [];

  const toggleItem = (list, setter, value) => {
    setter(list.includes(value) ? list.filter((item) => item !== value) : [...list, value]);
  };

  const copyText = async (label, value) => {
    try {
      await navigator.clipboard?.writeText(value);
      setCopiedKey(label);
      setTimeout(() => setCopiedKey(''), 2000);
    } catch {
      setCopiedKey('');
    }
  };

  const handleSubmit = (event) => {
    event.preventDefault();
    if (!name.trim()) return;
    if (!scopeAll && selectedAreas.length === 0) return;
    if (capabilities.length === 0) return;
    createGrant.mutate({
      name: name.trim(),
      client_type: 'mcp',
      scope_all_areas: scopeAll,
      area_ids: scopeAll ? [] : selectedAreas,
      capabilities,
      expires_in_days: expiresInDays === 'never' ? null : Number(expiresInDays),
    });
  };

  const httpConfig = issued
    ? JSON.stringify(
        {
          mcpServers: {
            lifelog: {
              url: issued.mcp_url,
              headers: { Authorization: `Bearer ${issued.token}` },
            },
          },
        },
        null,
        2,
      )
    : '';

  const stdioConfig = issued
    ? JSON.stringify(
        {
          mcpServers: {
            lifelog: {
              command: 'uv',
              args: ['run', '--project', '/path/to/LifeLog/server', 'python', '/path/to/LifeLog/server/scripts/lifelog_mcp.py'],
              env: {
                LIFELOG_URL: issued.mcp_url.replace(/\/api\/v1\/mcp$/, ''),
                LIFELOG_TOKEN: issued.token,
              },
            },
          },
        },
        null,
        2,
      )
    : '';

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 className="text-xl font-semibold text-gray-900">Connected AI &amp; MCP Clients</h2>
          <p className="text-sm text-gray-600 mt-1 max-w-2xl">
            Plug Claude, Cursor, Gemini, T3 Code, or custom devices into your LifeLog context over MCP.
            Every token enforces your Life Areas and private-memory policies and can be revoked instantly.
          </p>
        </div>
      </div>

      {issued && (
        <div className="rounded-xl border border-teal-200 bg-teal-50/70 p-5 space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wide text-teal-800">Token created — shown once</p>
              <p className="text-sm text-stone-700 mt-1">
                Save this token for <strong>{issued.grant.name}</strong> now. LifeLog stores only a cryptographic hash.
              </p>
            </div>
            <button
              type="button"
              onClick={() => setIssued(null)}
              className="text-xs text-stone-500 hover:text-stone-800 underline"
            >
              Dismiss
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2 bg-white border border-teal-200 rounded-lg px-3 py-2">
            <code className="text-xs font-mono text-stone-900 break-all flex-1">{issued.token}</code>
            <button
              type="button"
              onClick={() => copyText('token', issued.token)}
              className="inline-flex items-center gap-1.5 rounded-md bg-teal-800 text-white px-3 py-1.5 text-xs font-medium hover:bg-teal-900"
            >
              {copiedKey === 'token' ? <Check size={14} /> : <Copy size={14} />}
              {copiedKey === 'token' ? 'Copied' : 'Copy token'}
            </button>
          </div>

          <div className="grid md:grid-cols-2 gap-4">
            <div className="bg-white rounded-lg border border-stone-200 p-3 space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium text-stone-700">Streamable HTTP MCP config</span>
                <button
                  type="button"
                  onClick={() => copyText('http', httpConfig)}
                  className="text-xs text-teal-800 hover:underline inline-flex items-center gap-1"
                >
                  {copiedKey === 'http' ? <Check size={12} /> : <Copy size={12} />}
                  {copiedKey === 'http' ? 'Copied' : 'Copy JSON'}
                </button>
              </div>
              <pre className="text-[11px] bg-stone-50 rounded p-2 overflow-x-auto text-stone-800">{httpConfig}</pre>
            </div>

            <div className="bg-white rounded-lg border border-stone-200 p-3 space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium text-stone-700">Claude Desktop / stdio bridge config</span>
                <button
                  type="button"
                  onClick={() => copyText('stdio', stdioConfig)}
                  className="text-xs text-teal-800 hover:underline inline-flex items-center gap-1"
                >
                  {copiedKey === 'stdio' ? <Check size={12} /> : <Copy size={12} />}
                  {copiedKey === 'stdio' ? 'Copied' : 'Copy JSON'}
                </button>
              </div>
              <pre className="text-[11px] bg-stone-50 rounded p-2 overflow-x-auto text-stone-800">{stdioConfig}</pre>
            </div>
          </div>
        </div>
      )}

      <form onSubmit={handleSubmit} className="rounded-xl border border-gray-200 bg-gray-50/70 p-5 space-y-4">
        <h3 className="text-sm font-semibold text-gray-900 flex items-center gap-2">
          <Plus size={16} /> Issue new scoped access token
        </h3>

        <div className="grid md:grid-cols-2 gap-4">
          <div>
            <label className="block text-xs font-medium text-gray-700 mb-1" htmlFor="mcp-client-name">
              Client name
            </label>
            <input
              id="mcp-client-name"
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Claude Desktop, Cursor, Solace"
              className="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-gray-700 mb-1" htmlFor="mcp-client-expiry">
              Expires
            </label>
            <select
              id="mcp-client-expiry"
              value={expiresInDays}
              onChange={(e) => setExpiresInDays(e.target.value)}
              className="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm"
            >
              <option value="7">7 days</option>
              <option value="30">30 days</option>
              <option value="90">90 days</option>
              <option value="365">1 year</option>
              <option value="never">No expiration</option>
            </select>
          </div>
        </div>

        <div className="space-y-2">
          <p className="text-xs font-medium text-gray-700">Memory scope</p>
          <label className="flex items-center gap-2 text-sm text-gray-800">
            <input
              type="checkbox"
              checked={scopeAll}
              onChange={(e) => setScopeAll(e.target.checked)}
            />
            Whole authorized life (private &amp; excluded memories remain hidden)
          </label>
          {!scopeAll && (
            <div className="flex flex-wrap gap-2 pt-1">
              {areas.length === 0 ? (
                <p className="text-xs text-amber-800">
                  No Life Areas yet — enable Whole authorized life above or create a Life Area first.
                </p>
              ) : (
                areas.map((area) => (
                  <label
                    key={area.id}
                    className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs cursor-pointer ${
                      selectedAreas.includes(area.id)
                        ? 'border-teal-600 bg-teal-50 text-teal-900 font-medium'
                        : 'border-gray-300 bg-white text-gray-700'
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={selectedAreas.includes(area.id)}
                      onChange={() => toggleItem(selectedAreas, setSelectedAreas, area.id)}
                    />
                    {area.name}
                  </label>
                ))
              )}
            </div>
          )}
        </div>

        <div className="space-y-2">
          <p className="text-xs font-medium text-gray-700">Capabilities</p>
          <div className="grid md:grid-cols-3 gap-3">
            {CAPABILITY_OPTIONS.map((cap) => (
              <label
                key={cap.id}
                className={`rounded-lg border p-3 cursor-pointer text-xs space-y-1 ${
                  capabilities.includes(cap.id)
                    ? 'border-teal-600 bg-white text-gray-900'
                    : 'border-gray-200 bg-white/60 text-gray-600'
                }`}
              >
                <div className="flex items-center gap-2 font-medium">
                  <input
                    type="checkbox"
                    checked={capabilities.includes(cap.id)}
                    onChange={() => toggleItem(capabilities, setCapabilities, cap.id)}
                  />
                  <span>{cap.label}</span>
                </div>
                <p className="text-[11px] text-gray-500 pl-5">{cap.detail}</p>
              </label>
            ))}
          </div>
        </div>

        {createGrant.isError && (
          <p role="alert" className="text-xs text-rose-700">
            {createGrant.error?.response?.data?.detail || 'Could not create token.'}
          </p>
        )}

        <button
          type="submit"
          disabled={
            createGrant.isPending ||
            !name.trim() ||
            capabilities.length === 0 ||
            (!scopeAll && selectedAreas.length === 0)
          }
          className="inline-flex items-center gap-2 rounded-lg bg-teal-800 px-4 py-2 text-sm font-medium text-white hover:bg-teal-900 disabled:opacity-50"
        >
          <KeyRound size={16} />
          {createGrant.isPending ? 'Creating…' : 'Create MCP token'}
        </button>
      </form>

      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-gray-900 flex items-center gap-2">
          <Shield size={16} /> Issued tokens ({grants.length})
        </h3>
        {grantsQuery.isLoading ? (
          <p className="text-sm text-gray-500">Loading connected clients…</p>
        ) : grants.length === 0 ? (
          <p className="text-sm text-gray-500 rounded-lg border border-dashed border-gray-300 p-6 text-center">
            No external AI clients connected yet. Issue a scoped token above to connect Claude, Cursor, or any MCP client.
          </p>
        ) : (
          <div className="space-y-3">
            {grants.map((grant) => (
              <div
                key={grant.id}
                className={`rounded-xl border p-4 flex flex-wrap items-start justify-between gap-4 ${
                  grant.is_active ? 'border-gray-200 bg-white' : 'border-gray-200 bg-gray-50 opacity-70'
                }`}
              >
                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-gray-900">{grant.name}</span>
                    <code className="text-xs bg-gray-100 text-gray-700 px-2 py-0.5 rounded">{grant.token_prefix}…</code>
                    <span
                      className={`text-xs px-2 py-0.5 rounded-full font-medium ${
                        grant.is_active ? 'bg-emerald-50 text-emerald-800' : 'bg-stone-200 text-stone-600'
                      }`}
                    >
                      {grant.is_active ? 'Active' : 'Revoked'}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-1.5 text-xs">
                    <span className="rounded bg-teal-50 text-teal-900 px-2 py-0.5">
                      {grant.scope_all_areas
                        ? 'Whole authorized life'
                        : `Areas: ${(grant.area_ids || []).map((id) => areaNames[id] || id.slice(0, 8)).join(', ')}`}
                    </span>
                    {(grant.capabilities || []).map((cap) => (
                      <span key={cap} className="rounded bg-stone-100 text-stone-700 px-2 py-0.5">
                        {cap}
                      </span>
                    ))}
                  </div>
                  <p className="text-xs text-gray-500">
                    {grant.use_count || 0} calls
                    {grant.last_used_at ? ` · Last used ${new Date(grant.last_used_at).toLocaleString()}` : ' · Never used'}
                    {grant.expires_at ? ` · Expires ${new Date(grant.expires_at).toLocaleDateString()}` : ' · No expiration'}
                  </p>
                </div>

                {grant.is_active && (
                  <button
                    type="button"
                    disabled={revokeGrant.isPending}
                    onClick={() => revokeGrant.mutate(grant.id)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs font-medium text-rose-800 hover:bg-rose-100"
                  >
                    <Trash2 size={14} /> Revoke
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
