import { Check, X } from 'lucide-react';

// The ONE ratification card (REAUDIT-c15 ranked #1). Every proposal that
// already exists — school activation, timetable, roster, shared-device
// attribution, life-map/model structures — renders through this shape:
// evidence in plain words, what Right/Wrong will do, and three big taps.
// Silence is a valid answer and never ratifies; "Not now" snoozes the
// ask server-side without applying anything. Large type and min-h-14
// targets so the retiree/nurse/student doors are the same door.
export default function RatificationCard({ proposal, onDecide, pending, error }) {
  const decide = (decision, value = {}) => onDecide(proposal, decision, value);
  const headingId = `ratify-${proposal.kind}-${proposal.proposal_id}`;
  const buttonClass = 'min-h-14 rounded-xl px-5 py-3 text-lg font-semibold '
    + 'inline-flex items-center justify-center gap-2 disabled:opacity-60 '
    + 'focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-teal-600/50';
  return (
    <section aria-labelledby={headingId}
      className="rounded-2xl border border-teal-200 bg-teal-50/40 p-5 sm:p-6 space-y-3">
      <p className="text-sm font-medium uppercase tracking-wider text-teal-800">
        Worth a quick check
        {proposal.confidence_words ? ` · ${proposal.confidence_words}` : ''}
      </p>
      <h2 id={headingId} className="text-xl sm:text-2xl font-semibold text-stone-900">
        {proposal.sentence}
      </h2>
      {(proposal.evidence || []).map(line => (
        <p key={line} className="text-base sm:text-lg text-stone-700">{line}</p>
      ))}
      {(proposal.details || []).length > 0 && (
        <ul className="rounded-xl bg-white/70 border border-teal-100 px-4 py-3 space-y-1">
          {proposal.details.map(line => (
            <li key={line} className="text-base sm:text-lg text-stone-800 break-words">{line}</li>
          ))}
        </ul>
      )}
      {proposal.right_means && (
        <p className="text-base text-stone-600">
          <strong className="text-stone-800">Right:</strong> {proposal.right_means}
        </p>
      )}
      {proposal.wrong_means && (
        <p className="text-base text-stone-600">
          <strong className="text-stone-800">Wrong:</strong> {proposal.wrong_means}
        </p>
      )}
      <div className="flex flex-wrap gap-3 pt-1" role="group"
        aria-label="Answer this check">
        {(proposal.extra_choices || []).filter(c => c.id === 'right').map(choice => (
          <button key={choice.label} type="button" disabled={pending}
            aria-label={choice.means ? `${choice.label}. ${choice.means}` : choice.label}
            onClick={() => decide('right', choice.value || {})}
            className={`${buttonClass} bg-teal-800 text-white hover:bg-teal-900`}>
            <Check size={20} aria-hidden /> {choice.label}
          </button>
        ))}
        {!(proposal.extra_choices || []).some(c => c.id === 'right') && (
          <button type="button" disabled={pending}
            aria-label={proposal.right_means ? `Right. ${proposal.right_means}` : 'Right'}
            onClick={() => decide('right')}
            className={`${buttonClass} bg-teal-800 text-white hover:bg-teal-900`}>
            <Check size={20} aria-hidden /> Right
          </button>
        )}
        <button type="button" disabled={pending}
          aria-label={proposal.wrong_means ? `Wrong. ${proposal.wrong_means}` : 'Wrong'}
          onClick={() => decide('wrong')}
          className={`${buttonClass} border border-stone-300 bg-white text-stone-900 hover:bg-stone-50`}>
          <X size={20} aria-hidden /> Wrong
        </button>
        {(proposal.extra_choices || []).filter(c => c.id !== 'right').map(choice => (
          <button key={choice.id} type="button" disabled={pending}
            aria-label={choice.means ? `${choice.label}. ${choice.means}` : choice.label}
            onClick={() => decide(choice.id, choice.value || {})}
            className={`${buttonClass} border border-stone-300 bg-white text-stone-900 hover:bg-stone-50`}>
            {choice.label}
          </button>
        ))}
        <button type="button" disabled={pending}
          aria-label="Not now. Nothing changes; LifeLog will ask again later."
          onClick={() => decide('not_now')}
          className={`${buttonClass} text-teal-900 underline underline-offset-4 hover:bg-teal-100/60`}>
          Not now
        </button>
      </div>
      <p className="text-sm text-stone-500">
        {proposal.silence_means || 'Nothing changes if you ignore this.'}
      </p>
      {error && (
        <p role="alert" className="text-base text-rose-700">
          That answer didn&apos;t save. Nothing changed — try again.
        </p>
      )}
    </section>
  );
}
