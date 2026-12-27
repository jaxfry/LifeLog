// BU: model-down queue / stale banner (interpretation_status payload
// from the life-map and workload surfaces). A paused model lane must
// be visible, never silent staleness; T0 records stay usable, and the
// banner says so. Renders nothing when no lane is pending.
export default function InterpretationBanner({ interpretation }) {
  if (!interpretation?.banner) return null;
  // last_success_at is naive UTC from SQLite, offset-aware from PG;
  // only append Z when no zone is stated (else Invalid Date).
  const lastSuccess = interpretation.last_success_at
    ? new Date(
        /(Z|[+-]\d{2}:?\d{2})$/.test(interpretation.last_success_at)
          ? interpretation.last_success_at
          : `${interpretation.last_success_at}Z`,
      )
    : null;
  const paused = Object.entries(interpretation.by_purpose || {})
    .filter(([, lane]) => lane.pending > 0)
    .map(([name, lane]) => `${name.replaceAll('_', ' ')} (${lane.pending})`);
  return (
    <section
      role="status"
      aria-label="Interpretation status"
      className="rounded-2xl border border-amber-200 bg-amber-50 px-5 py-4 space-y-1"
    >
      <p className="font-medium text-amber-900">{interpretation.banner}</p>
      <p className="text-sm text-amber-800">
        {paused.length > 0 && <>Paused: {paused.join(', ')}. </>}
        Your saved records and reminders still work; new interpretation
        will catch up when the model is back.
        {lastSuccess && !Number.isNaN(lastSuccess.getTime()) && (
          <> Last completed {lastSuccess.toLocaleString()}.</>
        )}
      </p>
    </section>
  );
}
