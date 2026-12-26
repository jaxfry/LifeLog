import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Check, Copy, KeyRound, Plus, Shield, Trash2 } from 'lucide-react';
import { clientGrantsAPI, lifeAreasAPI, subjectsAPI } from '../services/api';
import SubjectsPanel from './SubjectsPanel';
import { formatDate } from '../utils/dateUtils';

const PERMISSION_OPTIONS = [
  {
    id: 'read',
    label: 'See what I share',
    detail: 'Read memories, upcoming deadlines, and your life map within the scope you choose below.',
  },
  {
    id: 'capture',
    label: 'Save memories for me',
    detail: 'Let this app add notes and updates to your LifeLog.',
  },
  {
    id: 'propose',
    label: 'Suggest tasks & reminders',
    detail: 'Stage reminders or tasks in your Inbox—nothing changes until you confirm.',
  },
  {
    id: 'ratify',
    label: 'Ask me one question (voice)',
    detail: 'Let a clock or voice device ask one yes/no question at wake and record your answer. Reversible decisions only.',
  },
];

const PERMISSION_BADGES = {
  read: 'Can read',
  capture: 'Can save notes',
  propose: 'Can suggest actions',
  ratify: 'Can ask & record answers',
};

export default function ConnectedClientsTab() {
  const queryClient = useQueryClient();
  const [name, setName] = useState('');
  // Proposed scope, not a blank form: just me, read-only (below),
  // expiring. Widening to a person, an area, or everyone is a choice
  // the owner makes against that proposal (REAUDIT-c7 item 20).
  const [scopeMode, setScopeMode] = useState('self');
  const [selectedAreas, setSelectedAreas] = useState([]);
  const [selectedSubjects, setSelectedSubjects] = useState([]);
  const [capabilities, setCapabilities] = useState(['read']);
  const [expiresInDays, setExpiresInDays] = useState('30');
  const [stepUpPassword, setStepUpPassword] = useState('');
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
  const subjectsQuery = useQuery({
    queryKey: ['subjects'],
    queryFn: subjectsAPI.list,
  });

  const createGrant = useMutation({
    mutationFn: (payload) => clientGrantsAPI.create(payload),
    onSuccess: (data) => {
      setIssued(data);
      setName('');
      setStepUpPassword('');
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
  const subjects = (subjectsQuery.data || []).filter((s) => s.kind !== 'self');
  const openSubjects = subjects.filter(
    (s) => s.consent_status === 'granted' && !s.ended_at);
  const subjectNames = Object.fromEntries(
    subjects.map((s) => [s.id, s.display_name]));
  const grants = grantsQuery.data || [];
  const needsStepUp = scopeMode === 'self' || scopeMode === 'whole';
  const scopeReady = scopeMode === 'subjects'
    ? selectedSubjects.length > 0
    : scopeMode === 'areas' ? selectedAreas.length > 0 : true;

  const toggleItem = (list, setter, value) => {
    setter(list.includes(value) ? list.filter((item) => item !== value) : [...list, value]);
  };

  const copyText = async (label, value) => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(value);
      } else {
        const helper = document.createElement('textarea');
        helper.value = value;
        helper.setAttribute('readonly', '');
        helper.style.position = 'fixed';
        helper.style.opacity = '0';
        document.body.appendChild(helper);
        helper.select();
        document.execCommand('copy');
        document.body.removeChild(helper);
      }
      setCopiedKey(label);
      setTimeout(() => setCopiedKey(''), 2000);
    } catch {
      setCopiedKey('error');
      setTimeout(() => setCopiedKey(''), 2500);
    }
  };

  const handleSubmit = (event) => {
    event.preventDefault();
    if (!name.trim() || capabilities.length === 0 || !scopeReady) return;
    if (needsStepUp && !stepUpPassword) return;
    // Subject scope is the wall; areas are only a lens inside your own
    // records. A person-scoped grant needs no Life Area at all.
    const scope = {
      self: { scope_all_areas: true, area_ids: [], subject_ids: [], scope_all_subjects: false },
      subjects: { scope_all_areas: false, area_ids: [], subject_ids: selectedSubjects, scope_all_subjects: false },
      areas: { scope_all_areas: false, area_ids: selectedAreas, subject_ids: [], scope_all_subjects: false },
      whole: { scope_all_areas: true, area_ids: [], subject_ids: [], scope_all_subjects: true },
    }[scopeMode];
    createGrant.mutate({
      name: name.trim(),
      client_type: 'mcp',
      ...scope,
      capabilities,
      expires_in_days: Number(expiresInDays),
      ...(needsStepUp ? { stepUpPassword } : {}),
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
              args: [
                'run',
                '--project',
                '/path/to/LifeLog/server',
                'python',
                '/path/to/LifeLog/server/scripts/lifelog_mcp.py',
              ],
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
      <div>
        <h2 className="text-xl font-semibold text-stone-900">Connected Apps &amp; Devices</h2>
        <p className="text-sm text-stone-600 mt-1 max-w-2xl">
          Share only the parts of your life you choose with apps, assistants, or devices like Solace,
          Claude, or Cursor. Revoke access anytime and they immediately lose access while your memories stay yours.
        </p>
      </div>

      <SubjectsPanel />

      {issued && (
        <div className="rounded-2xl border border-teal-200 bg-teal-50/70 p-5 space-y-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wide text-teal-800">
                Access key created — shown once
              </p>
              <p className="text-sm text-stone-700 mt-1">
                Copy this key for <strong>{issued.grant.name}</strong> now. For your security, LifeLog cannot display it again.
              </p>
            </div>
            <button
              type="button"
              onClick={() => setIssued(null)}
              className="text-xs text-stone-500 hover:text-stone-800 underline"
            >
              Done
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2 bg-white border border-teal-200 rounded-xl px-3 py-2.5">
            <code className="text-xs font-mono text-stone-900 break-all flex-1">{issued.token}</code>
            <button
              type="button"
              onClick={() => copyText('token', issued.token)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-teal-800 text-white px-3 py-1.5 text-xs font-medium hover:bg-teal-900"
            >
              {copiedKey === 'token' ? <Check size={14} /> : <Copy size={14} />}
              {copiedKey === 'token' ? 'Copied' : 'Copy key'}
            </button>
          </div>

          <details className="rounded-xl border border-teal-200/80 bg-white px-4 py-3 text-xs text-stone-700">
            <summary className="cursor-pointer font-medium text-teal-900">
              Developer &amp; MCP setup details
            </summary>
            <div className="grid md:grid-cols-2 gap-4 mt-3">
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-stone-700">Direct HTTP (Cursor, T3 Code)</span>
                  <button
                    type="button"
                    onClick={() => copyText('http', httpConfig)}
                    className="text-teal-800 hover:underline inline-flex items-center gap-1"
                  >
                    {copiedKey === 'http' ? <Check size={12} /> : <Copy size={12} />}
                    {copiedKey === 'http' ? 'Copied' : 'Copy'}
                  </button>
                </div>
                <pre className="text-[11px] bg-stone-50 rounded-lg p-2.5 overflow-x-auto text-stone-800">{httpConfig}</pre>
              </div>
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-stone-700">Desktop bridge (Claude Desktop)</span>
                  <button
                    type="button"
                    onClick={() => copyText('stdio', stdioConfig)}
                    className="text-teal-800 hover:underline inline-flex items-center gap-1"
                  >
                    {copiedKey === 'stdio' ? <Check size={12} /> : <Copy size={12} />}
                    {copiedKey === 'stdio' ? 'Copied' : 'Copy'}
                  </button>
                </div>
                <pre className="text-[11px] bg-stone-50 rounded-lg p-2.5 overflow-x-auto text-stone-800">{stdioConfig}</pre>
              </div>
            </div>
          </details>
        </div>
      )}

      <form onSubmit={handleSubmit} className="rounded-2xl border border-stone-200 bg-stone-50/70 p-5 space-y-4">
        <h3 className="text-sm font-semibold text-stone-900 flex items-center gap-2">
          <Plus size={16} /> Connect a new app or device
        </h3>

        <div className="grid md:grid-cols-2 gap-4">
          <div>
            <label className="block text-xs font-medium text-stone-700 mb-1" htmlFor="mcp-client-name">
              App or device name
            </label>
            <input
              id="mcp-client-name"
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Solace, Claude, Cursor"
              className="w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-stone-700 mb-1" htmlFor="mcp-client-expiry">
              Access duration
            </label>
            <select
              id="mcp-client-expiry"
              value={expiresInDays}
              onChange={(e) => setExpiresInDays(e.target.value)}
              className="w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm"
            >
              <option value="7">7 days</option>
              <option value="30">30 days</option>
              <option value="90">90 days (maximum)</option>
            </select>
          </div>
        </div>

        <fieldset className="space-y-2">
          <legend className="text-xs font-medium text-stone-700">What it can see</legend>
          <p className="text-[11px] text-stone-500">
            Proposed: just you, read-only, expiring. Widen it only if this
            app genuinely needs more.
          </p>
          {[
            { id: 'self', label: 'Just me', detail: 'Your own records. Other people’s walled-off records stay hidden.' },
            { id: 'subjects', label: 'One person I keep records for', detail: 'Only that person’s partition — not yours, not anyone else’s. No folder or Life Area needed.' },
            { id: 'areas', label: 'Part of my life', detail: 'Only the areas you pick, and only your own records inside them.' },
            { id: 'whole', label: 'Everyone and everything', detail: 'Your records and every person’s partition. Anything marked private still stays hidden.' },
          ].map((option) => (
            <label key={option.id} className={`flex gap-2 rounded-xl border p-3 cursor-pointer text-xs ${
              scopeMode === option.id
                ? 'border-teal-600 bg-white text-stone-900'
                : 'border-stone-200 bg-white/60 text-stone-600'}`}>
              <input type="radio" name="grant-scope" value={option.id}
                checked={scopeMode === option.id}
                onChange={() => setScopeMode(option.id)} />
              <span>
                <span className="font-medium">{option.label}</span>
                <span className="block text-[11px] text-stone-500 mt-0.5">{option.detail}</span>
              </span>
            </label>
          ))}
          {scopeMode === 'subjects' && (
            <div className="flex flex-wrap gap-2 pt-1">
              {openSubjects.length === 0 ? (
                <p className="text-xs text-stone-600">
                  Nobody is open for sharing yet. Add a person above and
                  record their permission first — an app can never be
                  scoped to someone whose permission is not recorded.
                </p>
              ) : openSubjects.map((subject) => (
                <label key={subject.id} className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs cursor-pointer ${
                  selectedSubjects.includes(subject.id)
                    ? 'border-teal-600 bg-teal-50 text-teal-900 font-medium'
                    : 'border-stone-300 bg-white text-stone-700'}`}>
                  <input type="checkbox"
                    checked={selectedSubjects.includes(subject.id)}
                    onChange={() => toggleItem(selectedSubjects, setSelectedSubjects, subject.id)} />
                  {subject.display_name}
                </label>
              ))}
            </div>
          )}
          {scopeMode === 'areas' && (
            <div className="flex flex-wrap gap-2 pt-1">
              {areas.length === 0 ? (
                <p className="text-xs text-stone-600">
                  No areas have formed yet, so there is nothing to pick.
                  “Just me” above covers your own records; areas appear on
                  their own as LifeLog learns the shape of your life.
                </p>
              ) : areas.map((area) => (
                <label key={area.id} className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs cursor-pointer ${
                  selectedAreas.includes(area.id)
                    ? 'border-teal-600 bg-teal-50 text-teal-900 font-medium'
                    : 'border-stone-300 bg-white text-stone-700'}`}>
                  <input type="checkbox"
                    checked={selectedAreas.includes(area.id)}
                    onChange={() => toggleItem(selectedAreas, setSelectedAreas, area.id)} />
                  {area.name}
                </label>
              ))}
            </div>
          )}
        </fieldset>

        <div className="space-y-2">
          <p className="text-xs font-medium text-stone-700">Permissions</p>
          <div className="grid md:grid-cols-3 gap-3">
            {PERMISSION_OPTIONS.map((cap) => (
              <label
                key={cap.id}
                className={`rounded-xl border p-3 cursor-pointer text-xs space-y-1 ${
                  capabilities.includes(cap.id)
                    ? 'border-teal-600 bg-white text-stone-900'
                    : 'border-stone-200 bg-white/60 text-stone-600'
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
                <p className="text-[11px] text-stone-500 pl-5">{cap.detail}</p>
              </label>
            ))}
          </div>
        </div>

        {needsStepUp && (
          <div>
            <label className="block text-xs font-medium text-stone-700 mb-1" htmlFor="mcp-step-up-password">
              Confirm your password for {scopeMode === 'whole' ? 'everyone-and-everything' : 'whole-life'} access
            </label>
            <input
              id="mcp-step-up-password"
              type="password"
              autoComplete="current-password"
              value={stepUpPassword}
              onChange={(e) => setStepUpPassword(e.target.value)}
              className="w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm"
            />
            <p className="text-[11px] text-stone-500 mt-1">
              This scope reaches across your whole life, so LifeLog asks for your password again. Access always expires within 90 days.
            </p>
          </div>
        )}

        {createGrant.isError && (
          <p role="alert" className="text-xs text-rose-700">
            {createGrant.error?.response?.data?.detail || 'Could not create access right now.'}
          </p>
        )}

        <button
          type="submit"
          disabled={
            createGrant.isPending ||
            !name.trim() ||
            capabilities.length === 0 ||
            !scopeReady ||
            (needsStepUp && !stepUpPassword)
          }
          className="inline-flex items-center gap-2 rounded-xl bg-teal-800 px-4 py-2 text-sm font-medium text-white hover:bg-teal-900 disabled:opacity-50"
        >
          <KeyRound size={16} />
          {createGrant.isPending ? 'Creating…' : 'Allow access'}
        </button>
      </form>

      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-stone-900 flex items-center gap-2">
          <Shield size={16} /> Apps with access ({grants.length})
        </h3>
        {grantsQuery.isLoading ? (
          <p className="text-sm text-stone-500">Loading connected apps…</p>
        ) : grants.length === 0 ? (
          <p className="text-sm text-stone-500 rounded-xl border border-dashed border-stone-300 p-6 text-center">
            No external apps connected yet. When you connect an app or device above, you can pause or revoke its access here anytime.
          </p>
        ) : (
          <div className="space-y-3">
            {grants.map((grant) => (
              <div
                key={grant.id}
                className={`rounded-2xl border p-4 flex flex-wrap items-start justify-between gap-4 ${
                  grant.is_active ? 'border-stone-200 bg-white' : 'border-stone-200 bg-stone-50 opacity-70'
                }`}
              >
                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-stone-900">{grant.name}</span>
                    <span
                      className={`text-xs px-2 py-0.5 rounded-full font-medium ${
                        grant.is_active ? 'bg-emerald-50 text-emerald-800' : 'bg-stone-200 text-stone-600'
                      }`}
                    >
                      {grant.is_active ? 'Connected' : 'Revoked'}
                    </span>
                  </div>
                  <div className="flex flex-wrap gap-1.5 text-xs">
                    <span className="rounded-full bg-teal-50 text-teal-900 px-2.5 py-0.5">
                      {grant.scope_all_subjects
                        ? 'Everyone and everything'
                        : (grant.subject_ids || []).length > 0
                          ? `Only: ${(grant.subject_ids || []).map((id) => subjectNames[id] || 'one person').join(', ')}`
                          : grant.scope_all_areas
                            ? 'Just me'
                            : (grant.area_ids || []).map((id) => areaNames[id] || 'Scoped area').join(', ')}
                    </span>
                    {(grant.capabilities || []).map((cap) => (
                      <span key={cap} className="rounded-full bg-stone-100 text-stone-700 px-2.5 py-0.5">
                        {PERMISSION_BADGES[cap] || cap}
                      </span>
                    ))}
                  </div>
                  <p className="text-xs text-stone-500">
                    {grant.last_used_at
                      ? `Last accessed ${formatDate(grant.last_used_at, 'MMM d, yyyy · p')} (${grant.use_count || 0} times)`
                      : 'Not used yet'}
                    {grant.expires_at ? ` · Expires ${formatDate(grant.expires_at, 'MMM d, yyyy')}` : ''}
                  </p>
                </div>

                {grant.is_active && (
                  <button
                    type="button"
                    disabled={revokeGrant.isPending}
                    onClick={() => revokeGrant.mutate(grant.id)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs font-medium text-rose-800 hover:bg-rose-100"
                  >
                    <Trash2 size={14} /> Revoke access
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
