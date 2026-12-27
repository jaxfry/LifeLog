import { useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Inbox as InboxIcon, Loader2 } from 'lucide-react';
import { inboxAPI } from '../services/api';
import RatificationCards from '../components/RatificationCards';
import { useRatificationProposals } from '../components/useRatificationProposals';
import { dueLabel } from '../utils/commitmentDates';
import { confidenceWords } from '../utils/confidenceWords';
import { formatDate } from '../utils/dateUtils';

function Comparison({ earlier, proposed, before = 'Current', after = 'Proposed' }) {
  return <dl className="grid gap-3 sm:grid-cols-2 mt-4">
    {[[before, earlier], [after, proposed]].map(([label, content], index) => <div key={label}
      className={`min-w-0 p-4 rounded-xl ${index ? 'bg-teal-50' : 'bg-stone-50'}`}>
      <dt className="eyebrow">{label}</dt>
      <dd className="mt-1 text-sm whitespace-pre-wrap text-stone-800">{content}</dd>
    </div>)}
  </dl>;
}

const ACTION_BADGES = {
  create_commitment: 'New task',
  set_reminder: 'Reminder',
  reschedule_commitment: 'New date',
  save_user_context: 'Remember what you told me',
  cancel_commitment: 'Cancel task',
};

const CONTEXT_SECTION_NAMES = {
  background: 'My life right now',
  goal: 'Goals',
  instruction: 'How LifeLog should help',
  preference: 'Preferences',
  decision: 'Decisions',
};

function formatHour12(hour) {
  const h = Number(hour);
  if (Number.isNaN(h)) return `${hour}:00`;
  const suffix = h >= 12 ? 'PM' : 'AM';
  const h12 = h % 12 === 0 ? 12 : h % 12;
  return `${h12}:00 ${suffix}`;
}

function ProposedActionPreview({ action, proposedBy }) {
  if (!action || !action.type) return null;
  const label = ACTION_BADGES[action.type] || 'Suggested change';
  const due = action.due_at || action.due_date
    ? dueLabel({ due_at: action.due_at, due_date: action.due_date })
    : action.new_due_at || action.new_due_date
    ? dueLabel({ due_at: action.new_due_at, due_date: action.new_due_date })
    : null;
  const reminder = action.reminder_phrase
    || (action.reminder_at ? formatDate(action.reminder_at, 'MMM d, yyyy · p') : null)
    || (action.reminder_lead_days != null
      ? `${action.reminder_lead_days === 1 ? '1 day' : `${action.reminder_lead_days} days`} before${action.reminder_local_hour != null ? ` · ${formatHour12(action.reminder_local_hour)}` : ''}`
      : null)
    || (action.reminder_lead_minutes != null ? `${action.reminder_lead_minutes} minutes before` : null);
  const section = action.kind ? (CONTEXT_SECTION_NAMES[action.kind] || action.kind) : null;
  const topicLabel = action.key ? String(action.key).replace(/[_-]+/g, ' ') : null;
  return (
    <div className="mt-4 rounded-xl border border-teal-200 bg-teal-50/70 p-4 space-y-1.5 text-sm text-stone-800">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-teal-900">{label}</p>
        {proposedBy && (
          <span className="rounded-full bg-white/80 border border-teal-200 px-2 py-0.5 text-[11px] text-teal-900">
            Suggested by {proposedBy}
          </span>
        )}
      </div>
      {(action.title || action.commitment_title) && (
        <p className="font-medium text-stone-900">{action.title || action.commitment_title}</p>
      )}
      {due && <p className="text-stone-700">Due: {due}</p>}
      {reminder && <p className="text-stone-700">Reminder: {reminder}</p>}
      {action.type === 'save_user_context' && (
        <>
          {(section || topicLabel) && (
            <p className="text-xs text-stone-500">
              {section ? `Section: ${section}` : ''}{section && topicLabel ? ' · ' : ''}{topicLabel ? `Topic: ${topicLabel}` : ''}{action.visibility === 'private' ? ' · Private' : ''}
            </p>
          )}
          {action.content && <p className="whitespace-pre-wrap text-stone-800">“{action.content}”</p>}
        </>
      )}
      {action.description && <p className="text-xs text-stone-600 whitespace-pre-wrap">{action.description}</p>}
    </div>
  );
}

const DATE_FLAG_LABELS = {
  ambiguous: 'Date is ambiguous — check the day below before tracking',
  ambiguous_numeric: 'Numeric date could be month/day or day/month',
  unresolved: 'Couldn’t read a date from this — set the day below before tracking',
  past: 'This date is already past',
  past_due: 'This date was already past when captured',
  low_confidence: 'Low confidence reading',
  conflict: 'The date contradicts itself — pick the right day below',
  weekday_conflict: 'Weekday and month/day disagree',
  date_conflict: 'Two different dates in one phrase',
  model_normalized: 'Date reading was expanded by the model — check it',
  needs_review: 'Date needs your review',
  moved_deadline: 'This moves an existing deadline — see below',
  possible_duplicate: 'Possible duplicate of something already tracked — check before tracking',
  ambiguous_match: 'Matches more than one tracked item — check before tracking',
};

function MovedDeadlineLine({ moved }) {
  if (!moved) return null;
  const from = moved.from_due_date ? formatDate(moved.from_due_date, 'MMM d, yyyy') : null;
  const to = moved.to_due_date ? formatDate(moved.to_due_date, 'MMM d, yyyy') : null;
  if (moved.match === 'confident') {
    return <p className="text-teal-900">
      {moved.date_changed && from && to
        ? <>Deadline moved: {from} → {to}. Accepting updates “{moved.title}” — no duplicate is created.</>
        : <>Already tracked as “{moved.title}”{to ? ` (due ${to})` : ''}. Accepting updates it — no duplicate is created.</>}
    </p>;
  }
  return <p className="text-amber-800">
    Possible duplicate of “{moved.title}”{from ? ` (currently due ${from})` : ''}.
    Accepting creates a separate item, so check first — this is never bulk-accepted.
  </p>;
}

// A capture LifeLog couldn't read is not a generic decision: the original is
// safe, nothing from it is tracked yet, and the way out is retry, typing the
// obligation in by hand, or dismissing. The form feeds the manual_entry
// choice, which the server rejects without at least a title.
function CaptureFailurePanel({ item, manual, onManualChange }) {
  const payload = item.payload || {};
  return <div className="mt-4 rounded-xl border border-rose-200 bg-rose-50/70 p-4 space-y-3 text-sm text-stone-800">
    <p className="font-medium text-rose-900">
      Nothing from this {payload.filename ? `(${payload.filename}) ` : ''}is being tracked yet.
    </p>
    {payload.attempts > 1 && <p className="text-stone-600">Reading was tried {payload.attempts} times.</p>}
    <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_180px]">
      <label className="block text-stone-700">
        Type it in myself — what is due?
        <input className="input-field mt-1" aria-label="Manual obligation title"
          placeholder="e.g. Physics problem set 7"
          value={manual.title}
          onChange={event => onManualChange({ ...manual, title: event.target.value })} />
      </label>
      <label className="block text-stone-700">
        Due date
        <input type="date" className="input-field mt-1" aria-label="Manual obligation due date"
          value={manual.dueDate}
          onChange={event => onManualChange({ ...manual, dueDate: event.target.value })} />
      </label>
    </div>
    <p className="text-xs text-stone-500">
      “Type it in myself” tracks exactly what you enter here, linked to the original.
      Retry re-reads the original; dismiss leaves it saved but untracked.
    </p>
  </div>;
}

function ObligationPreview({ obligation }) {
  if (!obligation) return null;
  const due = obligation.due_date || obligation.due_at
    ? dueLabel({ due_at: obligation.due_at, due_date: obligation.due_date })
    : null;
  return <div className="mt-4 rounded-xl border border-teal-200 bg-teal-50/70 p-4 space-y-1.5 text-sm text-stone-800">
    <p className="font-medium text-stone-900">
      {obligation.context ? `${obligation.context} — ` : ''}{obligation.title}
      {due ? ` · ${due}` : ''}
    </p>
    {obligation.due_phrase && <p className="text-stone-700">From “{obligation.due_phrase}”</p>}
    {obligation.quote && obligation.quote !== obligation.due_phrase &&
      <blockquote className="border-l-2 border-teal-300 pl-3 text-stone-600">“{obligation.quote}”</blockquote>}
    <MovedDeadlineLine moved={obligation.moved_deadline} />
    {(obligation.flags || []).map(flag => DATE_FLAG_LABELS[flag] &&
      <p key={flag} className="text-amber-800">{DATE_FLAG_LABELS[flag]}</p>)}
    {(obligation.date_candidates || []).length > 1 &&
      <p className="text-amber-800">Could be: {obligation.date_candidates.join(' or ')}</p>}
    {confidenceWords(obligation.confidence) &&
      <p className="text-xs text-stone-500">{confidenceWords(obligation.confidence)}.</p>}
  </div>;
}

function DecisionContext({ item }) {
  const data = item.payload || {};
  if (data.current_quote && data.prior_quote) return <Comparison before="Earlier" after="Later"
    earlier={data.prior_quote} proposed={data.current_quote} />;
  if (item.kind === 'proposed_action' && data.action && item.source_type !== 'quick_intake') {
    return <ProposedActionPreview action={data.action} proposedBy={data.proposed_by} />;
  }
  const revision = ['commitment_update', 'commitment_revision'].includes(item.kind);
  const quick = item.source_type === 'quick_intake';
  if (!revision && !quick) return null;
  const changes = data.changes || data;
  const proposed = changes.status === 'cancelled' ? 'Task cancelled by source'
    : dueLabel({ due_at: changes.due_at ?? data.new_due_at, due_date: changes.due_date });
  if (quick && !data.existing_commitment_id) return <p className="mt-3 font-medium text-sm">{proposed}</p>;
  const available = value => value ? formatDate(value, 'MMM d, yyyy · p') : 'No start time';
  return <>
    <Comparison earlier={dueLabel({ due_at: data.previous_due_at, due_date: data.previous_due_date })} proposed={proposed} />
    {data.previous_title && data.previous_title !== changes.title && <Comparison earlier={data.previous_title} proposed={changes.title} />}
    {'previous_not_before' in data && data.previous_not_before !== changes.not_before &&
      <Comparison before="Available from" after="New start" earlier={available(data.previous_not_before)} proposed={available(changes.not_before)} />}
    {'previous_description' in data && data.previous_description !== changes.description &&
      <Comparison before="Instructions" after="New instructions" earlier={data.previous_description || 'None'} proposed={changes.description || 'None'} />}
  </>;
}

export default function Inbox() {
  const client = useQueryClient();
  const [params] = useSearchParams();
  const [labels, setLabels] = useState({});
  const [dueDates, setDueDates] = useState({});
  const [manualEntries, setManualEntries] = useState({});
  const selected = params.get('review');
  const query = useQuery({ queryKey: ['inbox', 'pending'], queryFn: () => inboxAPI.list('pending'), refetchInterval: 15000 });
  const ratification = useRatificationProposals();
  const proposalCount = ratification.data?.proposals?.length || 0;
  const items = [...(query.data || [])].sort((a, b) => Number(b.id === selected) - Number(a.id === selected));
  const confidentCount = items.filter(item => item.obligation?.confident).length;
  const invalidate = () => Promise.all(['inbox', 'captures', 'capture-understanding', 'current-work', 'commitment', 'threads',
    'user-context', 'school-workload', 'school-work', 'school-today'].map(key => client.invalidateQueries({ queryKey: [key] })));
  const decide = useMutation({
    mutationFn: ({ item, decision }) => {
      let value = {};
      if (item.kind === 'classification') {
        value = { label: labels[item.id] || item.payload?.suggested_label };
      } else if (item.kind === 'source_obligation' && decision === 'accept') {
        const corrected = dueDates[item.id];
        if (corrected && corrected !== item.obligation?.due_date) value = { due_date: corrected };
      } else if (item.kind === 'capture_processing_failure' && decision === 'manual_entry') {
        const manual = manualEntries[item.id] || {};
        value = { obligations: [{
          title: (manual.title || '').trim(),
          ...(manual.dueDate ? { due_date: manual.dueDate } : {}),
        }] };
      }
      return inboxAPI.decide(item.id, decision, value);
    },
    onSuccess: invalidate,
    onError: () => query.refetch(),
  });
  const bulkAccept = useMutation({
    mutationFn: () => inboxAPI.bulkAccept({}),
    onSuccess: invalidate,
    onError: () => query.refetch(),
  });
  return <div className="max-w-3xl mx-auto space-y-6">
    <header><p className="eyebrow">Only when it matters</p><h1 className="page-title mt-2">Inbox</h1>
      <p className="page-description">Only things where getting it wrong would change what LifeLog does — a missed reminder, a moved deadline, something it couldn't read. Everything else stays tentative without you, and nothing here is counting down.</p>
    </header>
    <RatificationCards mode="inbox" />
    {decide.isError && <p role="alert" className="text-rose-700">{decide.error.response?.data?.detail || 'Couldn’t save your decision. Try again.'}</p>}
    {decide.isSuccess && <p role="status" className="text-teal-800">Decision saved.</p>}
    {bulkAccept.isError && <p role="alert" className="text-rose-700">Couldn’t bulk-accept. Try again.</p>}
    {bulkAccept.isSuccess && <p role="status" className="text-teal-800">
      Tracked the clear ones.
      {bulkAccept.data.skipped.length ? ' The rest still need a look below.' : ''}
    </p>}
    {confidentCount > 1 && <button className="btn-primary" disabled={bulkAccept.isPending}
      onClick={() => bulkAccept.mutate()}>Track the clear ones</button>}
    {query.isLoading ? <Loader2 aria-label="Loading decisions" className="animate-spin" /> : query.isError ?
      <p role="alert" className="memory-card">Couldn’t check for decisions. <button className="underline" onClick={() => query.refetch()}>Try again</button></p>
      : !items.length ? (proposalCount ? null : <div className="memory-card text-center text-stone-600">
        <InboxIcon className="mx-auto mb-3" /><p>Nothing here needs you.</p><Link className="text-teal-800 inline-block mt-4" to="/">Back to today →</Link>
      </div>) : items.map(item => <article key={item.id} className={`memory-card break-words ${item.id === selected ? 'ring-2 ring-teal-700' : ''}`}>
        <h2 className="section-title">{item.title}</h2>
        {item.summary && <p className="text-stone-600 mt-2 whitespace-pre-wrap">{item.summary}</p>}
        <DecisionContext item={item} />
        {item.kind === 'source_obligation' && <ObligationPreview obligation={item.obligation} />}
        {item.kind === 'capture_processing_failure' && <CaptureFailurePanel item={item}
          manual={manualEntries[item.id] || { title: '', dueDate: '' }}
          onManualChange={manual => setManualEntries({ ...manualEntries, [item.id]: manual })} />}
        {item.capture_id && <Link className="text-sm text-teal-800 underline mt-4 inline-block" to={`/captures/${item.capture_id}`}>Read original</Link>}
        {item.kind === 'classification' && <input className="input-field mt-4" value={labels[item.id] ?? item.payload?.suggested_label ?? ''}
          onChange={event => setLabels({ ...labels, [item.id]: event.target.value })} aria-label="Classification label" />}
        {item.kind === 'source_obligation' && <label className="block mt-4 text-sm text-stone-700">
          Due date (correct it here if the reading is wrong)
          <input type="date" className="input-field mt-1" aria-label="Due date"
            value={dueDates[item.id] ?? item.obligation?.due_date ?? ''}
            onChange={event => setDueDates({ ...dueDates, [item.id]: event.target.value })} />
        </label>}
        <div className="flex flex-wrap gap-2 mt-5">{(item.choices?.length ? item.choices : [{ id: 'accept', label: 'Accept' }, { id: 'reject', label: 'Reject' }]).map(choice =>
          <button key={choice.id} className={choice.id === 'accept' || choice.id === 'retry' ? 'btn-primary' : 'btn-secondary'}
            disabled={decide.isPending
              || (choice.id === 'manual_entry' && !(manualEntries[item.id]?.title || '').trim())}
            onClick={() => decide.mutate({ item, decision: choice.id })}>{choice.label || choice.id}</button>)}</div>
      </article>)}
  </div>;
}
