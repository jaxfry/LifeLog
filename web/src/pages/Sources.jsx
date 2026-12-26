import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2, Pause, Play, Plug, RefreshCw, Unplug } from 'lucide-react';
import { extensionsAPI, sourcesAPI } from '../services/api';
import { formatDate } from '../utils/dateUtils';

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

function ProviderCard({ provider, installed, source, onChanged }) {
  const [error, setError] = useState('');
  const [needsOwnApp, setNeedsOwnApp] = useState(false);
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
          Reading on its own schedule. Disconnect or pause it below anytime;
          disconnecting erases its sign-in.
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
      {installed && !connected && (
        <details
          open={needsOwnApp}
          className="rounded-xl border border-gray-200 bg-gray-50 px-4 py-3"
        >
          <summary className="cursor-pointer text-sm font-medium text-gray-700">
            Use your own sign-in app (self-hosting)
          </summary>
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
        </details>
      )}
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
    </article>
  );
}

export default function Sources() {
  const client = useQueryClient();
  const [error, setError] = useState('');
  const { data: sources = [], isLoading } = useQuery({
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
        <h1 className="page-title mt-1">Sources</h1>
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
          />
        ))}
      </section>
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}

      <section>
        <h2 className="text-xl font-semibold mb-3">Your sources</h2>
        {isLoading ? <Loader2 className="animate-spin" /> : sources.length === 0 ? (
          <div className="card text-center">
            <Plug className="mx-auto text-gray-400 mb-3" />
            <p className="text-gray-600">
              Nothing connected yet. Connect one above and LifeLog starts
              reading only what that connection is scoped to.
            </p>
          </div>
        ) : (
          <div className="grid md:grid-cols-2 gap-4">
            {sources.map((source) => (
              <article key={source.id} className="bg-white border border-gray-200 rounded-xl p-5">
                <div className="flex justify-between gap-4">
                  <div>
                    <h3 className="font-semibold">{source.name}</h3>
                    <p className="text-sm text-gray-500">
                      {PROVIDERS.find((p) => p.extensionId === source.extension_id)?.label
                        || 'Connected source'}
                    </p>
                  </div>
                  <span className={`text-xs px-2.5 py-1 rounded-full h-fit ${
                    source.status === 'error'
                      ? 'bg-red-100 text-red-700'
                      : source.is_active
                        ? 'bg-emerald-100 text-emerald-700'
                        : 'bg-gray-100 text-gray-700'}`}>
                    {source.status}
                  </span>
                </div>
                <p className="text-sm text-gray-600 mt-4">
                  Last read: {source.last_sync_completed_at
                    ? formatDate(source.last_sync_completed_at, 'MMM d, yyyy · p')
                    : 'Not yet'}
                </p>
                {source.last_sync_error && (
                  <p className="text-sm text-red-600 mt-2 line-clamp-2">
                    {source.last_sync_error}
                  </p>
                )}
                <div className="flex flex-wrap gap-2 mt-4">
                  <button
                    type="button"
                    className="btn-secondary flex items-center gap-2 text-sm"
                    onClick={() => act(() => sourcesAPI.sync(source.id))}
                  >
                    <RefreshCw size={15} /> Read now
                  </button>
                  <button
                    type="button"
                    className="btn-secondary flex items-center gap-2 text-sm"
                    onClick={() => act(() => sourcesAPI.update(
                      source.id, { is_active: !source.is_active }))}
                  >
                    {source.is_active ? <Pause size={15} /> : <Play size={15} />}
                    {source.is_active ? 'Pause' : 'Resume'}
                  </button>
                  <button
                    type="button"
                    className="px-3 py-2 text-sm text-red-600 hover:bg-red-50 rounded-lg flex items-center gap-2"
                    onClick={() => act(async () => {
                      // Revoke upstream where supported, then erase the
                      // stored sign-in. Either step alone leaves the
                      // other half alive.
                      if (providerIds.has(source.extension_id)) {
                        await sourcesAPI.oauthRevoke(source.id).catch(() => {});
                      }
                      await sourcesAPI.disconnect(source.id);
                    })}
                  >
                    <Unplug size={15} /> Disconnect
                  </button>
                </div>
              </article>
            ))}
          </div>
        )}
        {otherSources.length > 0 && (
          <p className="text-xs text-gray-500 mt-3">
            Sources without a sign-in button are managed by the device or
            app that feeds them; pause or disconnect them here anytime.
          </p>
        )}
      </section>
    </div>
  );
}
