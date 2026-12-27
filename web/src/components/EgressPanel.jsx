// CN: owner-visible egress record (GET /account/egress + model status).
// Plain language, content-free: counts, purposes, providers, sizes and
// short packet hashes only. Detail keys are re-whitelisted here too, so
// even a future server field cannot render note text or a key.
const PURPOSE_LABEL = {
  nightly_inference: 'Nightly structure inference',
  obligation_extraction: 'Reading captures for obligations',
  stakes_gate: 'Nightly stakes check',
  stakes_tier: 'Nightly stakes check',
  brief_phrasing: 'Brief phrasing',
  ask_pipeline: 'Ask generation check',
  legacy_interpretation: 'Note/document interpretation',
  legacy_embedding: 'Search embeddings',
  legacy_transcription: 'Audio transcription',
  incremental_interpretation: 'Incremental interpretation',
  interactive_assistant: 'Assistant answers',
  longitudinal_synthesis: 'Memory synthesis',
};

const EXCLUDED_LABEL = {
  sealed_partition: 'sealed partition',
  sealed: 'sealed partition',
  unknown_lineage: 'unknown lineage (kept back)',
  out_of_scope_subject: 'another person’s partition',
  sensitive_title: 'sensitive title',
  sensitive_correction: 'sensitive correction',
  sensitive_merge_pair: 'sensitive merge pair',
  over_packet_cap: 'over the packet cap',
  over_pair_cap: 'over the pair cap',
};

function humanize(value) {
  return String(value || 'unknown').replaceAll('_', ' ');
}

function purposeLabel(value) {
  return PURPOSE_LABEL[value] || humanize(value);
}

function when(value) {
  if (!value) return 'never';
  const date = new Date(
    /(Z|[+-]\d{2}:?\d{2})$/.test(value) ? value : `${value}Z`,
  );
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function size(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function counts(map, labelFn) {
  return Object.entries(map || {})
    .sort((a, b) => b[1] - a[1])
    .map(([key, value]) => ({ key, label: labelFn(key), value }));
}

export default function EgressPanel({ egress, modelStatus, isLoading, error }) {
  if (isLoading) return <p className="text-sm text-stone-500">Loading the egress record…</p>;
  if (error || !egress) {
    return (
      <p role="alert" className="text-sm text-rose-700">
        Couldn’t load the egress record. That says nothing about whether
        anything left — check again before trusting it either way.
      </p>
    );
  }

  const remote = egress.remote_calls || 0;
  const local = egress.local_calls || 0;
  const usageOnly = egress.usage_accounted?.calls || 0;
  const lanes = modelStatus?.lanes || [];
  const lanesOn = lanes.filter((lane) => lane.enabled).length;

  // The verdict, honestly scoped: ledger rows prove what left; their
  // absence proves nothing about usage-only rows or out-of-scope
  // traffic, and lanes being off never covers the legacy paths.
  let verdict;
  if (remote > 0) {
    verdict = `${remote} model call${remote === 1 ? '' : 's'} left this machine`
      + ` (${size(egress.remote_payload_bytes)} sent, last ${when(egress.last_remote_egress_at)}).`
      + (local > 0 ? ` ${local} more stayed local.` : '');
  } else if ((egress.ledger_calls || 0) > 0) {
    verdict = `No recorded model call left this machine. All ${local} `
      + 'ledgered call(s) stayed local.';
  } else if (usageOnly > 0) {
    verdict = 'No packet-ledgered model calls are recorded, but '
      + `${usageOnly} older usage-only call(s) are — those have no `
      + 'pre-send record, so this page cannot prove nothing left.';
  } else {
    verdict = 'No model calls are recorded for your account. '
      + 'Nothing in this ledger has left this machine.';
  }

  const recent = (egress.recent || []).slice(0, 20);

  return (
    <div className="space-y-6 max-w-3xl">
      <div>
        <h2 className="text-xl font-semibold text-stone-900 mb-2">
          What left this machine
        </h2>
        <p className="text-stone-700">{verdict}</p>
        <p className="text-sm text-stone-600 mt-2">
          Every model call writes a record here <em>before</em> anything is
          sent: why, to which provider and model, how much, and a
          fingerprint (hash) of the exact packet. The record never contains
          your notes or any key.
        </p>
        {modelStatus && (
          <p className="text-sm text-stone-600 mt-2">
            Model lanes above: {lanesOn} of {lanes.length} on
            {modelStatus.provider?.egress_host
              ? <> · lane provider host <strong>{modelStatus.provider.egress_host}</strong></>
              : null}
            {' '}· key {modelStatus.provider?.key_configured
              ? 'configured (never shown)' : 'not configured'}.
            {lanesOn === 0 && remote > 0
              ? ' Lanes being off does not cover note reading, embeddings, or the assistant — the calls above came from those paths.'
              : ''}
          </p>
        )}
      </div>

      <div className="rounded-2xl border border-stone-200 bg-stone-50/70 p-5 space-y-1 text-sm text-stone-700">
        <p>
          Sent out: <strong>{remote} call(s)</strong>, {size(egress.remote_payload_bytes)}
          {' · '}stayed local: <strong>{local} call(s)</strong>
          {' · '}{egress.evidence_items || 0} item(s) included in packets
        </p>
        <p>
          Kept back before sending: <strong>{egress.withheld_calls || 0}</strong>
          {' · '}queued (model down): <strong>{egress.queued_calls || 0}</strong>
          {' · '}last call: {when(egress.last_egress_at)}
        </p>
        {usageOnly > 0 && (
          <p>
            Older usage-only records: <strong>{usageOnly} call(s)</strong>
            {' '}({egress.usage_accounted.input_tokens || 0} input tokens) —
            counted after the fact, with no pre-send fingerprint.
          </p>
        )}
      </div>

      {counts(egress.by_purpose, purposeLabel).length > 0 && (
        <div>
          <h3 className="text-sm font-medium text-stone-700 mb-2">Why calls were made</h3>
          <ul className="space-y-1 text-sm text-stone-600">
            {counts(egress.by_purpose, purposeLabel).map((row) => (
              <li key={row.key}>{row.label}: <strong>{row.value}</strong></li>
            ))}
          </ul>
        </div>
      )}

      {counts(egress.by_provider_model, (key) => key).length > 0 && (
        <div>
          <h3 className="text-sm font-medium text-stone-700 mb-2">Where they went</h3>
          <ul className="space-y-1 text-sm text-stone-600">
            {counts(egress.by_provider_model, (key) => key).map((row) => (
              <li key={row.key}>{row.label}: <strong>{row.value}</strong></li>
            ))}
          </ul>
        </div>
      )}

      {counts(egress.excluded_before_egress,
        (key) => EXCLUDED_LABEL[key] || humanize(key)).length > 0 && (
        <div>
          <h3 className="text-sm font-medium text-stone-700 mb-2">
            Kept out of packets before sending
          </h3>
          <ul className="space-y-1 text-sm text-stone-600">
            {counts(egress.excluded_before_egress,
              (key) => EXCLUDED_LABEL[key] || humanize(key)).map((row) => (
                <li key={row.key}>{row.label}: <strong>{row.value}</strong></li>
              ))}
          </ul>
        </div>
      )}

      {recent.length > 0 && (
        <div>
          <h3 className="text-sm font-medium text-stone-700 mb-2">Most recent records</h3>
          <ul className="space-y-2 text-sm text-stone-600">
            {recent.map((row, index) => {
              // Whitelist again on render: purpose/provider/model/
              // remote/size/items/hash only, whatever else arrived.
              const detail = row.detail || {};
              const hash = typeof detail.packet_hash === 'string'
                ? detail.packet_hash.slice(0, 12) : null;
              return (
                <li key={`${row.created_at}-${index}`}
                  className="rounded-xl border border-stone-200 p-3">
                  <p>
                    {when(row.created_at)} ·{' '}
                    {row.action === 'model_egress'
                      ? (detail.remote ? 'sent out' : 'stayed local')
                      : row.action === 'model_withheld' ? 'kept back' : 'queued'}
                    {' · '}{purposeLabel(detail.purpose)}
                    {detail.operation && detail.operation !== detail.purpose
                      ? ` (${humanize(detail.operation)})` : ''}
                  </p>
                  <p className="text-stone-500">
                    {detail.provider || 'unknown'} / {detail.model || 'unknown'}
                    {detail.payload_bytes != null
                      ? ` · ${size(detail.payload_bytes)}` : ''}
                    {detail.evidence_items != null
                      ? ` · ${detail.evidence_items} item(s)` : ''}
                    {hash ? <> · packet <code>{hash}…</code></> : ''}
                  </p>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {egress.coverage && (
        <div>
          <h3 className="text-sm font-medium text-stone-700 mb-2">
            What this record does and doesn’t cover
          </h3>
          <ul className="list-disc pl-5 space-y-1 text-sm text-stone-600">
            <li>
              Recorded before sending:{' '}
              {(egress.coverage.packet_ledgered || []).map(purposeLabel).join(', ')}.
            </li>
            {egress.coverage.usage_accounted_only && (
              <li>Counted only after the fact: {egress.coverage.usage_accounted_only}</li>
            )}
            {egress.coverage.not_covered && (
              <li>Not in this record: {egress.coverage.not_covered}</li>
            )}
          </ul>
        </div>
      )}
    </div>
  );
}
