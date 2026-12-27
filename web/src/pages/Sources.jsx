import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Pause, Play, RefreshCw, Unplug } from 'lucide-react';
import { extensionsAPI, sourcesAPI } from '../services/api';
import { formatDate } from '../utils/dateUtils';
import QuarantineRepairPanel from '../components/QuarantineRepairPanel';

// Source connect (REAUDIT-c7 item 11): the OAuth broker, browser GET
// callback, and pollers already existed; the page still asked for a
// client ID, refresh token, client secret, and a cron string. Now the
// front door is one button per provider: create (or reuse) the
// connection, ask the broker for the authorize URL, and send the
// browser to the provider. Tokens land in encrypted secrets via the
// callback; scheduling comes from the adapter manifest. The only
// typed credential left is the bring-your-own OAuth client, behind a
// disclosure, for self-hosted deployments with no default client
// (the only viable Gmail/Spotify distribution mode) — and even then
// it is an app id/secret, never a refresh token or a cron schedule.

const PROVIDERS = [
  {
    extensionId: 'com.lifelog.calendar',
    label: 'Google Calendar',
    blurb: 'Your events, read-only, so LifeLog knows what your days hold.',
    secretRequired: true,
  },
  {
    extensionId: 'com.lifelog.gmail',
    label: 'Gmail',
    blurb: 'Your mail, read-only, so promises and deadlines in email are not lost.',
    secretRequired: true,
  },
  {
    extensionId: 'com.lifelog.classroom',
    label: 'Google Classroom',
    blurb: 'Your classes and coursework, read-only.',
    secretRequired: true,
  },
  {
    extensionId: 'com.lifelog.spotify',
    label: 'Spotify',
    blurb: 'What you listen to, read-only.',
    secretRequired: false,
  },
];

function errorText(error) {
  return error?.response?.data?.detail || error?.message || 'Something went wrong.';
}

// CC raw-boundary opt-in/status: deterministic local adapter for raw
// provider records; quarantine/drift counts visible, never silent.
function RawBoundaryPanel({ source }) {
  const client = useQueryClient();
  const [error, setError] = useState('');
  const [ctxDraft, setCtxDraft] = useState({});
  const boundary = useQuery({
    queryKey: ['raw-boundary', source.id],
    queryFn: () => sourcesAPI.rawBoundary(source.id),
  });
  const toggle = useMutation({
    mutationFn: ({ enabled, boundary_ctx }) => sourcesAPI.setRawBoundary(
      source.id, { enabled, ...(boundary_ctx ? { boundary_ctx } : {}) }),
    onSuccess: () => {
      setError('');
      client.invalidateQueries({ queryKey: ['raw-boundary', source.id] });
      client.invalidateQueries({ queryKey: ['sources'] });
    },
    onError: (e) => setError(errorText(e)),
  });
  // CQ quarantine repair: inspect/propose/ratify/replay + drift status.
  const quarantine = useQuery({
    queryKey: ['quarantine-repair', source.id],
    queryFn: () => sourcesAPI.quarantine(source.id),
    enabled: Boolean(boundary.data?.supported),
  });
  const repair = useMutation({
    mutationFn: (action) => action(),
    onSuccess: () => {
      setError('');
      client.invalidateQueries({ queryKey: ['quarantine-repair', source.id] });
      client.invalidateQueries({ queryKey: ['raw-boundary', source.id] });
      client.invalidateQueries({ queryKey: ['sources'] });
    },
    onError: (e) => setError(errorText(e)),
  });
  if (boundary.isLoading || !boundary.data?.supported) return null;
  const data = boundary.data;
  const state = data.state || {};
  const totals = state.totals || {};
  return (
    <div className="rounded-xl border border-gray-200 bg-gray-50 px-4 py-3 space-y-2">
      <p className="text-sm font-medium text-gray-700">
        Raw record boundary: {data.enabled ? 'on' : 'off'}
      </p>
      <p className="text-xs text-gray-600">{data.note}</p>
      {data.required_ctx?.length > 0 && !data.enabled && (
        <div className="space-y-2">
          <p className="text-xs text-gray-600">
            State these facts (never guessed) before enabling:
          </p>
          {data.required_ctx.includes('source_timezone') && (
            <label className="block text-xs text-gray-600">
              Source timezone
              <input className="input mt-1 w-full" placeholder="America/Vancouver"
                value={ctxDraft.source_timezone ?? data.boundary_ctx?.source_timezone ?? ''}
                onChange={(e) => setCtxDraft({ ...ctxDraft, source_timezone: e.target.value })} />
            </label>
          )}
          {data.required_ctx.includes('banking_date_format') && (
            <label className="block text-xs text-gray-600">
              Banking date format
              <select className="input mt-1 w-full"
                value={ctxDraft.banking_date_format ?? data.boundary_ctx?.banking_date_format ?? ''}
                onChange={(e) => setCtxDraft({ ...ctxDraft, banking_date_format: e.target.value })}>
                <option value="">Choose…</option>
                {['%Y-%m-%d', '%m/%d/%Y', '%d/%m/%Y', '%d.%m.%Y', '%Y/%m/%d'].map(
                  (f) => <option key={f} value={f}>{f}</option>)}
              </select>
            </label>
          )}
        </div>
      )}
      {data.enabled && (
        <p className="text-xs text-gray-600">
          Received {totals.received || 0} · events {totals.events || 0} ·
          duplicates {totals.duplicates || 0} · quarantined{' '}
          {state.quarantined || 0} · drift alarms {state.alarms || 0}
        </p>
      )}
      <button type="button" className="btn-secondary text-sm"
        disabled={toggle.isPending}
        onClick={() => toggle.mutate(data.enabled
          ? { enabled: false }
          : { enabled: true, boundary_ctx: {
              ...(data.boundary_ctx || {}), ...ctxDraft } })}>
        {data.enabled ? 'Turn raw boundary off' : 'Turn raw boundary on'}
      </button>
      <QuarantineRepairPanel
        data={quarantine.data}
        busy={repair.isPending}
        onPropose={(fingerprint, kind) => repair.mutate(
          () => sourcesAPI.proposeMapping(source.id, {
            shape_fingerprint: fingerprint, kind }))}
        onRatify={(proposalId) => repair.mutate(
          () => sourcesAPI.ratifyMapping(source.id, proposalId))}
        onReject={(proposalId) => repair.mutate(
          () => sourcesAPI.rejectMapping(source.id, proposalId))}
        onReplay={(fingerprint) => repair.mutate(
          () => sourcesAPI.replayQuarantine(source.id, fingerprint))}
        onDismiss={(fingerprint) => repair.mutate(
          () => sourcesAPI.dismissQuarantine(source.id, fingerprint))}
        onAckDrift={() => repair.mutate(
          () => sourcesAPI.ackDrift(source.id))}
      />
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
    </div>
  );
}

function ProviderCard({ provider, installed, source, onChanged, act }) {
  const [error, setError] = useState('');
  const [needsOwnApp, setNeedsOwnApp] = useState(false);
  const [showOwnApp, setShowOwnApp] = useState(false);
  const [ownApp, setOwnApp] = useState({ clientId: '', clientSecret: '' });
  const status = useQuery({
    queryKey: ['source-oauth-status', source?.id],
    queryFn: () => sourcesAPI.oauthStatus(source.id),
    enabled: Boolean(source),
  });
  const connected = Boolean(status.data?.connected) && !status.data?.needs_reconnect;

  const connect = useMutation({
    mutationFn: async () => {
      let connection = source;
      if (!connection) {
        connection = await sourcesAPI.create({
          extension_id: provider.extensionId,
          name: provider.label,
          config: ownApp.clientId.trim()
            ? { oauth_client_id: ownApp.clientId.trim() } : {},
          secrets: ownApp.clientSecret
            ? { oauth_client_secret: ownApp.clientSecret } : {},
        });
      } else if (ownApp.clientId.trim()) {
        await sourcesAPI.update(connection.id, {
          config: {
            ...(connection.config || {}),
            oauth_client_id: ownApp.clientId.trim(),
          },
        });
        if (ownApp.clientSecret) {
          await sourcesAPI.setSecret(
            connection.id, 'oauth_client_secret', ownApp.clientSecret);
        }
      }
      const started = await sourcesAPI.oauthStart(connection.id);
      return started;
    },
    onSuccess: (started) => {
      setError('');
      onChanged();
      // Hand the browser to the provider; it returns to LifeLog's
      // callback page, which stores the tokens and says so.
      window.location.assign(started.authorize_url);
    },
    onError: (e) => {
      const detail = errorText(e);
      if (/no OAuth client|needs its client secret/i.test(detail)) {
        setNeedsOwnApp(true);
        setError(
          'This LifeLog has no built-in sign-in app for '
          + `${provider.label} yet. Add your own app below, then connect.`);
      } else {
        setError(detail);
      }
      onChanged();
    },
  });

  return (
    <article className="bg-white border border-gray-200 rounded-xl p-5 space-y-3">
      <div className="flex justify-between gap-4">
        <div>
          <h3 className="font-semibold">{provider.label}</h3>
          <p className="text-sm text-gray-600 mt-1">{provider.blurb}</p>
        </div>
        {source && (
          <span className={`text-xs px-2.5 py-1 rounded-full h-fit ${
            connected
              ? 'bg-emerald-100 text-emerald-700'
              : 'bg-amber-100 text-amber-800'}`}>
            {connected ? 'Connected' : 'Needs sign-in'}
          </span>
        )}
      </div>
      {!installed ? (
        <p className="text-sm text-gray-500">
          The {provider.label} adapter is not installed on this LifeLog yet.
        </p>
      ) : connected ? (
        <p className="text-sm text-gray-600">
          Reading on its own schedule
          {source.last_sync_completed_at
            ? ` — last read ${formatDate(source.last_sync_completed_at, 'MMM d, yyyy · p')}`
            : ''}. Pausing or disconnecting below erases nothing you
          already saved; disconnecting erases its sign-in.
        </p>
      ) : (
        <>
          <button
            type="button"
            className="btn-primary"
            disabled={connect.isPending}
            onClick={() => connect.mutate()}
          >
            {connect.isPending
              ? 'Opening sign-in…'
              : source ? `Reconnect ${provider.label}` : `Connect ${provider.label}`}
          </button>
          <p className="text-xs text-gray-500">
            You sign in at {provider.label.split(' ')[0]} and approve
            read-only access. LifeLog never sees your password, and you
            can disconnect and erase this at any time.
          </p>
        </>
      )}
      {installed && !connected && !needsOwnApp && !showOwnApp && (
        <button type="button" className="text-xs text-gray-400 hover:text-gray-600 underline"
          onClick={() => setShowOwnApp(true)}>
          Self-hosting with your own sign-in app?
        </button>
      )}
      {installed && !connected && (needsOwnApp || showOwnApp) && (
        <div className="rounded-xl border border-gray-200 bg-gray-50 px-4 py-3">
          <p className="text-sm font-medium text-gray-700">
            Use your own sign-in app (self-hosting)
          </p>
          <div className="space-y-2 mt-3">
            <p className="text-xs text-gray-600">
              Only needed when this LifeLog has no built-in app for{' '}
              {provider.label}. Create an OAuth app with the provider,
              register this LifeLog’s callback address as its redirect
              URI, and paste the app id
              {provider.secretRequired ? ' and secret' : ''} here. This is
              your app’s identity, not your account password or token.
            </p>
            <input
              className="input-field w-full"
              placeholder={`${provider.label} app client ID`}
              aria-label={`${provider.label} app client ID`}
              value={ownApp.clientId}
              onChange={(e) => setOwnApp({ ...ownApp, clientId: e.target.value })}
            />
            <input
              className="input-field w-full"
              type="password"
              autoComplete="new-password"
              placeholder={provider.secretRequired
                ? 'App client secret (stored encrypted)'
                : 'App client secret, if your app has one (stored encrypted)'}
              aria-label={`${provider.label} app client secret`}
              value={ownApp.clientSecret}
              onChange={(e) => setOwnApp({ ...ownApp, clientSecret: e.target.value })}
            />
          </div>
        </div>
      )}
      {source && act && (
        <div className="flex flex-wrap gap-2 pt-1">
          <button type="button" className="btn-secondary flex items-center gap-2 text-sm"
            onClick={() => act(() => sourcesAPI.sync(source.id))}>
            <RefreshCw size={15} /> Read now
          </button>
          <button type="button" className="btn-secondary flex items-center gap-2 text-sm"
            onClick={() => act(() => sourcesAPI.update(
              source.id, { is_active: !source.is_active }))}>
            {source.is_active ? <Pause size={15} /> : <Play size={15} />}
            {source.is_active ? 'Pause' : 'Resume'}
          </button>
          <button type="button"
            className="px-3 py-2 text-sm text-red-600 hover:bg-red-50 rounded-lg flex items-center gap-2"
            onClick={() => act(async () => {
              // Revoke upstream where supported, then erase the
              // stored sign-in. Either step alone leaves the
              // other half alive.
              await sourcesAPI.oauthRevoke(source.id).catch(() => {});
              await sourcesAPI.disconnect(source.id);
            })}>
            <Unplug size={15} /> Disconnect
          </button>
        </div>
      )}
      {source && <RawBoundaryPanel source={source} />}
      {source?.last_sync_error && (
        <p className="text-sm text-amber-800">
          The last read did not finish. LifeLog will try again on its
          own; reconnect above if it keeps happening.
        </p>
      )}
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
    </article>
  );
}

export default function Sources() {
  const client = useQueryClient();
  const [error, setError] = useState('');
  const { data: sources = [] } = useQuery({
    queryKey: ['sources'], queryFn: sourcesAPI.list,
  });
  const { data: extensions = [] } = useQuery({
    queryKey: ['extensions'], queryFn: extensionsAPI.getExtensions,
  });
  const installedIds = new Set(
    extensions.filter((item) => item.is_active).map((item) => item.id));
  const refresh = () => {
    client.invalidateQueries({ queryKey: ['sources'] });
    client.invalidateQueries({ queryKey: ['source-oauth-status'] });
  };
  const act = async (fn) => {
    try { await fn(); setError(''); refresh(); }
    catch (e) { setError(errorText(e)); }
  };
  const providerIds = new Set(PROVIDERS.map((p) => p.extensionId));
  const otherSources = sources.filter((s) => !providerIds.has(s.extension_id));

  return (
    <div className="max-w-6xl mx-auto space-y-7">
      <div>
        <p className="eyebrow">Connected memory</p>
        <h1 className="page-title mt-1">Where this comes from</h1>
        <p className="page-description">
          Connect places where your life data already exists. One sign-in
          each — no tokens to paste, no schedules to write.
        </p>
      </div>

      <section aria-label="Connect a source" className="grid md:grid-cols-2 gap-4">
        {PROVIDERS.map((provider) => (
          <ProviderCard
            key={provider.extensionId}
            provider={provider}
            installed={installedIds.has(provider.extensionId)}
            source={sources.find((s) => s.extension_id === provider.extensionId)}
            onChanged={refresh}
            act={act}
          />
        ))}
      </section>
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}

      {otherSources.length > 0 && (
      <section>
        <h2 className="text-xl font-semibold mb-3">Also feeding LifeLog</h2>
        <p className="text-sm text-gray-500 mb-3">
          These are managed by the device or app that feeds them; pause
          or disconnect them here anytime.
        </p>
        <div className="grid md:grid-cols-2 gap-4">
          {otherSources.map((source) => (
            <article key={source.id} className="bg-white border border-gray-200 rounded-xl p-5">
              <div className="flex justify-between gap-4">
                <h3 className="font-semibold">{source.name}</h3>
                <span className={`text-xs px-2.5 py-1 rounded-full h-fit ${
                  source.status === 'error'
                    ? 'bg-amber-100 text-amber-800'
                    : source.is_active
                      ? 'bg-emerald-100 text-emerald-700'
                      : 'bg-gray-100 text-gray-700'}`}>
                  {source.status === 'error' ? 'Last read failed'
                    : source.is_active ? 'Reading' : 'Paused'}
                </span>
              </div>
              <p className="text-sm text-gray-600 mt-4">
                Last read: {source.last_sync_completed_at
                  ? formatDate(source.last_sync_completed_at, 'MMM d, yyyy · p')
                  : 'Not yet'}
              </p>
              <div className="flex flex-wrap gap-2 mt-4">
                <button type="button" className="btn-secondary flex items-center gap-2 text-sm"
                  onClick={() => act(() => sourcesAPI.sync(source.id))}>
                  <RefreshCw size={15} /> Read now
                </button>
                <button type="button" className="btn-secondary flex items-center gap-2 text-sm"
                  onClick={() => act(() => sourcesAPI.update(
                    source.id, { is_active: !source.is_active }))}>
                  {source.is_active ? <Pause size={15} /> : <Play size={15} />}
                  {source.is_active ? 'Pause' : 'Resume'}
                </button>
                <button type="button"
                  className="px-3 py-2 text-sm text-red-600 hover:bg-red-50 rounded-lg flex items-center gap-2"
                  onClick={() => act(() => sourcesAPI.disconnect(source.id))}>
                  <Unplug size={15} /> Disconnect
                </button>
              </div>
              <div className="mt-4"><RawBoundaryPanel source={source} /></div>
            </article>
          ))}
        </div>
      </section>
      )}
    </div>
  );
}
