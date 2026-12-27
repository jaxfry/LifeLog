import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { anylifeAPI, capturesAPI, ratificationAPI } from '../services/api';
import RatificationCard from './RatificationCard';
import { useRatificationProposals } from './useRatificationProposals';

// Container for the one ratification card (CI). Today shows at most one
// ask (the one-card budget); Inbox shows them all, with attribution
// capped server-side so it can't bury roster/timetable/school (CV).
// A roster photographed like anything else auto-proposes a card; the
// door below is the manual fallback, compact on Today so it surfaces
// without becoming a second ask. Answers go to the
// owning lane server-side, so Right/Wrong stick exactly as that lane
// already guarantees, and Not now snoozes without applying anything.
// Today with no ask still shows the compact door (one line, not a
// form); Inbox offers the full door under the cards.
function RosterDoor({ onProposed }) {
  const [text, setText] = useState('');
  const [captureId, setCaptureId] = useState('');
  const captures = useQuery({
    queryKey: ['captures', 'roster-picker'],
    queryFn: () => capturesAPI.list(),
    retry: false,
  });
  const propose = useMutation({
    mutationFn: () => anylifeAPI.proposeRoster(
      captureId ? { capture_id: captureId } : { text: text.trim() }),
    onSuccess: () => { setText(''); setCaptureId(''); onProposed(); },
  });
  const readable = (captures.data || []).filter(c => (c.text_content || '').trim());
  return (
    <section aria-label="Work roster"
      className="rounded-2xl border border-stone-200 bg-white p-5 sm:p-6 space-y-3">
      <h2 className="text-xl sm:text-2xl font-semibold text-stone-900">
        Got a work roster?
      </h2>
      <p className="text-base sm:text-lg text-stone-700">
        Photograph it like anything else and LifeLog will ask here once
        it has read it. Or paste it, or pick a roster photo you already
        saved. Either way it asks before adding any shifts — times it
        can&apos;t read are never invented.
      </p>
      <label className="block text-base font-medium text-stone-800">
        Paste roster text
        <textarea value={text} onChange={event => setText(event.target.value)}
          rows={5} placeholder={'N = 19:00-07:00\n2027-01-04 N\n2027-01-05 OFF'}
          className="input-field mt-2 w-full text-base" />
      </label>
      {readable.length > 0 && (
        <label className="block text-base font-medium text-stone-800">
          Or a saved photo/note LifeLog has read
          <select value={captureId}
            onChange={event => setCaptureId(event.target.value)}
            className="input-field mt-2 w-full min-h-14 text-base">
            <option value="">Choose one…</option>
            {readable.slice(0, 20).map(capture => (
              <option key={capture.id} value={capture.id}>
                {String(capture.captured_at || capture.created_at || '').slice(0, 10)}
                {' — '}
                {(capture.text_content || '').replace(/\s+/g, ' ').slice(0, 60)}
              </option>
            ))}
          </select>
        </label>
      )}
      <button type="button"
        disabled={propose.isPending || (!captureId && !text.trim())}
        onClick={() => propose.mutate()}
        className="min-h-14 rounded-xl bg-teal-800 px-5 py-3 text-lg font-semibold text-white hover:bg-teal-900 disabled:opacity-60 focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-teal-600/50">
        Read my roster
      </button>
      {propose.isError && (
        <p role="alert" className="text-base text-rose-700">
          {propose.error?.response?.data?.detail
            || 'Couldn’t read that roster. Nothing was added.'}
        </p>
      )}
      {propose.isSuccess && (
        <p role="status" className="text-base text-teal-800">
          {propose.data?.sentence || 'Read it — check the card above before anything is added.'}
        </p>
      )}
    </section>
  );
}

function CompactRosterDoor({ onProposed }) {
  const [open, setOpen] = useState(false);
  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)}
        className="min-h-14 w-full rounded-2xl border border-stone-200 bg-white px-5 py-3 text-left text-base sm:text-lg font-medium text-stone-800 hover:bg-stone-50 focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-teal-600/50">
        Got a work roster? Photograph it, or tap to paste it — LifeLog
        asks before adding any shifts.
      </button>
    );
  }
  return <RosterDoor onProposed={onProposed} />;
}

export default function RatificationCards({ mode = 'today' }) {
  const client = useQueryClient();
  const [answered, setAnswered] = useState({});
  const [note, setNote] = useState('');
  const query = useRatificationProposals();
  const decide = useMutation({
    mutationFn: ({ proposal, decision, value }) => ratificationAPI.decide({
      kind: proposal.kind,
      proposal_id: proposal.proposal_id,
      decision,
      value,
    }),
    onSuccess: (result, { proposal }) => {
      setAnswered(current => ({
        ...current,
        [`${proposal.kind}:${proposal.proposal_id}`]: true,
      }));
      setNote(result?.message || 'Saved.');
      // A Right can turn School on (nav), add shifts/class times, or
      // un-quarantine work — refresh every surface that shows those.
      ['ratification-proposals', 'lifemap', 'user-context', 'features',
        'current-work', 'inbox', 'anylife-surface', 'school-workload',
      ].forEach(key => client.invalidateQueries({ queryKey: [key] }));
    },
  });
  const proposals = (query.data?.proposals || [])
    .filter(p => !answered[`${p.kind}:${p.proposal_id}`]);
  const visible = mode === 'today' ? proposals.slice(0, 1) : proposals;
  const attributionWaiting = query.data?.attribution_waiting || 0;
  const attributionShown = query.data?.attribution_shown || 0;
  const rosterCardVisible = visible.some(p => p.kind === 'roster');
  const refresh = () => client.invalidateQueries(
    { queryKey: ['ratification-proposals'] });
  return (
    <div className="space-y-4">
      {visible.map(proposal => (
        <RatificationCard key={`${proposal.kind}:${proposal.proposal_id}`}
          proposal={proposal}
          pending={decide.isPending}
          error={decide.isError
            && decide.variables?.proposal?.proposal_id === proposal.proposal_id}
          onDecide={(p, decision, value) => decide.mutate(
            { proposal: p, decision, value })} />
      ))}
      {note && <p role="status" className="text-base text-teal-800">{note}</p>}
      {mode === 'inbox' && attributionWaiting > attributionShown && (
        <p className="text-base text-stone-600">
          {attributionWaiting - attributionShown} more
          {' '}whose-is-this question{attributionWaiting - attributionShown === 1 ? '' : 's'}
          {' '}waiting — they surface a few at a time as you answer,
          so they never bury the cards above.
        </p>
      )}
      {mode === 'inbox' && <RosterDoor onProposed={refresh} />}
      {mode === 'today' && !query.isPending && !rosterCardVisible && (
        <CompactRosterDoor onProposed={refresh} />
      )}
    </div>
  );
}
