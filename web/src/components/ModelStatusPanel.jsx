// CC: coherent model enablement/status surface (GET /model/status).
// Honest states only: off, on-but-no-key (not working), paused/stale,
// ready-but-unproven. Enabling is server-env + restart by design --
// this panel explains exactly that instead of faking a toggle.
const STATE_LABEL = {
  off: 'Off',
  on_no_key: 'On, but no key — not running',
  on_paused: 'On, paused (work queued)',
  on_stale: 'On, stale (no recent success)',
  on_ready: 'On, ready',
};

function when(value) {
  if (!value) return 'never';
  const date = new Date(
    /(Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`,
  );
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export default function ModelStatusPanel({ status, isLoading, error, onRatify, onSwitchLane, busy }) {
  if (isLoading) return <p className="text-sm text-stone-500">Loading model status…</p>;
  if (error || !status) {
    return (
      <p role="alert" className="text-sm text-rose-700">
        Couldn’t load model status. Deterministic LifeLog is unaffected.
      </p>
    );
  }
  const { provider, lanes = [], egress, guarantees = [], ratification, cost_caps: caps } = status;
  return (
    <div className="space-y-6 max-w-3xl">
      <div>
        <h2 className="text-xl font-semibold text-stone-900 mb-2">Model interpretation</h2>
        <p className="text-stone-700">{status.headline}</p>
        <p className="text-sm text-stone-600 mt-2">{status.next_step}</p>
        {onRatify && ratification ? (
          <div className="mt-4 flex items-center gap-3">
            <button type="button" className="btn-primary" disabled={busy}
              onClick={() => onRatify(!ratification.ratified)}>
              {ratification.ratified ? 'Turn model lanes off (revoke)' : 'Turn model lanes on'}
            </button>
            <span className="text-sm text-stone-600">
              {ratification.ratified
                ? `Ratified${ratification.ratified_at ? ` ${when(ratification.ratified_at)}` : ''} — lanes run on schedule${provider.key_configured ? '' : ' once a key is configured (abstaining until then)'}.`
                : 'Not ratified yet — deterministic LifeLog only, nothing leaves for these lanes.'}
            </span>
          </div>
        ) : null}
        {caps ? (
          <p className="text-sm text-stone-600 mt-2">
            Cost caps bind every lane run before anything leaves:
            background ${caps.background_daily_usd}/day
            {caps.monthly_ceiling_cad ? `, CAD ${caps.monthly_ceiling_cad}/month ceiling` : ''}
            {caps.interactive_reserve_fraction != null
              ? `, ${Math.round(caps.interactive_reserve_fraction * 100)}% reserved for interactive use` : ''}.
          </p>
        ) : null}
      </div>

      <div className="rounded-2xl border border-stone-200 bg-stone-50/70 p-5 space-y-1 text-sm text-stone-700">
        <p>
          Provider: <strong>{provider.name}</strong> ({provider.model}), remote
          {provider.egress_host ? <> — data would go to <strong>{provider.egress_host}</strong></> : null}
        </p>
        <p>
          Key ({provider.key_env}):{' '}
          <strong>{provider.key_configured ? 'configured (never shown)' : 'not configured'}</strong>
        </p>
        <p>
          Model calls in the last {egress.window_days} days: <strong>{egress.calls}</strong>
          {egress.last_egress_at ? <> · last {when(egress.last_egress_at)}</> : null}
        </p>
        <p className="text-stone-500">{egress.ledger}</p>
      </div>

      <ul className="space-y-4">
        {lanes.map((lane) => (
          <li key={lane.id} className="rounded-2xl border border-stone-200 p-5 space-y-1">
            <p className="font-medium text-stone-900">
              {lane.label}{' '}
              <span className="text-sm font-normal text-stone-600">
                — {STATE_LABEL[lane.state] || lane.state}
              </span>
            </p>
            <p className="text-sm text-stone-600">
              {lane.schedule}.
              {lane.env_override != null
                ? <> Held {lane.env_override ? 'on' : 'off'} by server-environment override <code>{lane.flag}</code>.</>
                : lane.source === 'switched_off'
                  ? ' Switched off by you.'
                  : lane.enabled
                    ? ' On by your ratification.'
                    : ' Off until you ratify above.'}
            </p>
            {onSwitchLane && lane.switchable && ratification?.ratified ? (
              <button type="button" className="btn-secondary text-sm" disabled={busy}
                onClick={() => onSwitchLane(lane.id, !lane.enabled)}>
                {lane.enabled ? 'Switch this lane off' : 'Switch this lane on'}
              </button>
            ) : null}
            <p className="text-sm text-stone-600">What leaves: {lane.egress}</p>
            <p className="text-sm text-stone-600">If off/down: {lane.fallback}</p>
            <p className="text-sm text-stone-500">
              Last completed run: {when(lane.last_success_at)}
              {lane.enabled && !lane.ever_succeeded ? ' (not yet proven)' : ''}
              {' · '}calls last 7 days: {lane.egress_calls_7d}
              {lane.pending ? ` · ${lane.pending} queued` : ''}
            </p>
          </li>
        ))}
      </ul>

      <div>
        <h3 className="text-sm font-medium text-stone-700 mb-2">Guarantees</h3>
        <ul className="list-disc pl-5 space-y-1 text-sm text-stone-600">
          {guarantees.map((line) => <li key={line}>{line}</li>)}
        </ul>
      </div>
    </div>
  );
}
