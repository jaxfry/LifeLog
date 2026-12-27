import { useState } from 'react';

// CQ quarantine repair surface: when a provider changes its record
// shape, drifted records quarantine loudly instead of corrupting
// memory. This panel is the repair path: inspect the redacted shape,
// propose a field mapping (generated locally, no model call, nothing
// leaves the device; banking is headers/types only), ratify it into
// a deterministic adapter, then replay the quarantined records
// exactly once. Presentational: Sources owns queries/mutations.

function pct(rate) {
  return rate == null ? 'not established yet' : `${Math.round(rate * 100)}%`;
}

export default function QuarantineRepairPanel({
  data, busy, onPropose, onRatify, onReject, onReplay, onDismiss, onAckDrift,
}) {
  const [kindByShape, setKindByShape] = useState({});
  if (!data) return null;
  const drift = data.drift || {};
  const groups = data.groups || [];
  const proposals = (data.proposals || []).filter((p) => p.status === 'proposed');
  const adapters = (data.adapters || []).filter((a) => a.active);
  if (!groups.length && !proposals.length && !adapters.length
      && drift.status === 'ok') {
    return null;
  }
  return (
    <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 space-y-3">
      <p className="text-sm font-medium text-gray-800">
        Quarantine repair
      </p>
      <p role="status" className="text-xs text-gray-700">{drift.headline}</p>
      <p className="text-xs text-gray-600">
        Drift status: {drift.status} · pending {drift.pending || 0} ·
        baseline quarantine rate {pct(drift.baseline_rate)} ·
        drift alarms {drift.alarm_count || 0}
        {drift.last_alarm?.message ? ` · last: ${drift.last_alarm.message}` : ''}
      </p>
      {drift.unacknowledged_alarm && (
        <button type="button" className="btn-secondary text-sm" disabled={busy}
          onClick={() => onAckDrift?.()}>
          Acknowledge drift alarm
        </button>
      )}
      <p className="text-xs text-gray-600">{data.egress?.note}</p>

      {groups.map((group) => {
        const kind = kindByShape[group.shape_fingerprint]
          || group.suggested_kind || data.mappable_kinds?.[0] || '';
        return (
          <div key={group.shape_fingerprint}
            className="rounded-lg border border-gray-200 bg-white px-3 py-2 space-y-2">
            <p className="text-sm text-gray-800">
              {group.count} quarantined record{group.count === 1 ? '' : 's'}
              {' '}({Object.entries(group.codes || {})
                .map(([code, n]) => `${code} ×${n}`).join(', ')})
            </p>
            <p className="text-xs text-gray-600">
              Shape: {(group.shape_paths || []).join(', ')}
            </p>
            {(group.reasons || []).map((reason) => (
              <p key={reason} className="text-xs text-gray-600">{reason}</p>
            ))}
            {group.sample ? (
              <details>
                <summary className="text-xs text-gray-600 cursor-pointer">
                  Redacted sample{group.sample.headers_only
                    ? ' (banking: headers and types only, no values)' : ''}
                </summary>
                <pre className="text-xs overflow-x-auto bg-gray-50 rounded p-2">
                  {JSON.stringify(group.sample.records, null, 2)}
                </pre>
              </details>
            ) : (
              <p className="text-xs text-gray-600">
                Redacted sample withheld: it failed the safety scan.
              </p>
            )}
            {group.unreplayable_count > 0 && (
              <p className="text-xs text-gray-600">
                {group.unreplayable_count} record(s) predate the local
                replay vault and cannot be replayed; re-poll or
                re-import to recapture them, or dismiss this shape.
              </p>
            )}
            <div className="flex flex-wrap items-end gap-2">
              <label className="text-xs text-gray-600">
                Record kind
                <select className="input mt-1 block" value={kind}
                  onChange={(e) => setKindByShape({
                    ...kindByShape,
                    [group.shape_fingerprint]: e.target.value })}>
                  {(data.mappable_kinds || []).map((k) => (
                    <option key={k} value={k}>{k}</option>
                  ))}
                </select>
              </label>
              <button type="button" className="btn-secondary text-sm"
                disabled={busy || !kind || group.replayable_count === 0}
                onClick={() => onPropose?.(group.shape_fingerprint, kind)}>
                Propose mapping locally
              </button>
              <button type="button" className="btn-secondary text-sm"
                disabled={busy || group.replayable_count === 0}
                onClick={() => onReplay?.(group.shape_fingerprint)}>
                Replay quarantined
              </button>
              <button type="button"
                className="text-xs text-gray-400 hover:text-gray-600 underline"
                disabled={busy}
                onClick={() => onDismiss?.(group.shape_fingerprint)}>
                Dismiss shape
              </button>
            </div>
          </div>
        );
      })}

      {proposals.map((proposal) => (
        <div key={proposal.id}
          className="rounded-lg border border-gray-200 bg-white px-3 py-2 space-y-2">
          <p className="text-sm text-gray-800">
            Proposed {proposal.kind} mapping
            {' '}(held-out check: {proposal.holdout?.passed || 0}/
            {proposal.holdout?.records || 0} passed)
          </p>
          <ul className="text-xs text-gray-700 space-y-1">
            {Object.entries(proposal.field_map || {}).map(([target, path]) => (
              <li key={target}>
                {target} ← {path}
                {proposal.transforms?.[target]
                  && proposal.transforms[target] !== 'identity'
                  ? ` (${proposal.transforms[target]})` : ''}
              </li>
            ))}
          </ul>
          {(proposal.holdout?.failures || []).map((failure) => (
            <p key={failure} className="text-xs text-red-600">{failure}</p>
          ))}
          <p className="text-xs text-gray-600">
            Ratifying installs this as a deterministic local adapter
            for exactly this shape. No model parses records.
          </p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-secondary text-sm"
              disabled={busy || !proposal.holdout?.pass}
              onClick={() => onRatify?.(proposal.id)}>
              Ratify adapter
            </button>
            <button type="button"
              className="text-xs text-gray-400 hover:text-gray-600 underline"
              disabled={busy}
              onClick={() => onReject?.(proposal.id)}>
              Reject proposal
            </button>
          </div>
        </div>
      ))}

      {adapters.map((adapter) => (
        <p key={adapter.id} className="text-xs text-gray-700">
          Active ratified {adapter.kind} adapter (validated on{' '}
          {adapter.validated_on} held-out record(s)); future records
          with this shape repair automatically, then replay lands
          the quarantined ones exactly once.
        </p>
      ))}
      {groups.length > 0 && (
        <button type="button" className="btn-secondary text-sm" disabled={busy}
          onClick={() => onReplay?.(null)}>
          Replay all quarantined
        </button>
      )}
    </div>
  );
}
