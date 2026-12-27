import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  DRAFT_CHANGED_EVENT, deleteWelcomeDraft, describeDraft,
  dismissWelcomeReceipt, ingestWelcomeDrafts, listWelcomeDrafts,
} from '../services/welcomeDraft';
import { speak } from '../utils/speak';

// Signed-in surface for Welcome drafts (CJ): on arrival (just signed
// in, or returning with a token) any waiting draft is sent exactly
// once and this banner is the receipt — big type, readable aloud.
// A draft that could not be sent stays visible here with a retry;
// it is never dropped quietly. The only way a waiting draft leaves
// without being saved is the person explicitly throwing it away.
export default function WelcomeDraftBanner() {
  const [drafts, setDrafts] = useState([]);
  const [sending, setSending] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(null);
  const triedRef = useRef(false);

  const refresh = useCallback(async () => {
    try { setDrafts(await listWelcomeDrafts()); } catch { setDrafts([]); }
  }, []);

  const send = useCallback(async () => {
    setSending(true);
    try { await ingestWelcomeDrafts(); } catch { /* draft stays waiting */ }
    setSending(false);
    await refresh();
  }, [refresh]);

  useEffect(() => {
    // Load drafts on arrival; setState happens after the async read.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    refresh();
    const onChange = () => refresh();
    window.addEventListener(DRAFT_CHANGED_EVENT, onChange);
    if (!triedRef.current) {
      triedRef.current = true;
      // Signed in and a draft is waiting: send it now. ingest is
      // single-flight + idempotent, so overlapping triggers are safe.
      listWelcomeDrafts()
        .then((all) => { if (all.some((d) => d.state !== 'saved')) return send(); })
        .catch(() => {});
    }
    return () => window.removeEventListener(DRAFT_CHANGED_EVENT, onChange);
  }, [refresh, send]);

  if (!drafts.length) return null;
  const bigButton = 'min-h-16 rounded-2xl px-6 py-4 text-2xl font-semibold '
    + 'focus:outline-none focus:ring-4 focus:ring-teal-500';

  return (
    <section aria-label="Your saved first thing" className="mb-6 space-y-4">
      {drafts.map((draft) => (
        <div key={draft.id} className="rounded-2xl border-2 border-teal-700 bg-white p-6">
          {draft.state === 'saved' ? (
            <>
              <h2 className="text-3xl font-bold leading-tight">
                {draft.erased
                  ? 'That saved thing had been erased, so it was not added again.'
                  : 'Saved in your LifeLog. You can put it out of your mind.'}
              </h2>
              <p className="mt-3 text-2xl leading-relaxed text-stone-700">
                {draft.erased
                  ? 'Nothing was sent again, and the copy on this device is gone.'
                  : `The thing you saved before signing in is now in your LifeLog, `
                    + 'added once. The copy on this device has been removed.'}
              </p>
              <div className="mt-4 flex flex-wrap gap-3">
                <button type="button" className={`${bigButton} border-2 border-teal-700 text-teal-800`}
                  onClick={() => speak('Saved in your LifeLog. You can put it out of your mind.')}>
                  Read this aloud
                </button>
                {draft.captureId && (
                  <Link to={`/captures/${draft.captureId}`}
                    className={`${bigButton} bg-teal-700 text-white`}>
                    See it
                  </Link>
                )}
                <button type="button" className={`${bigButton} border-2 border-stone-400`}
                  onClick={async () => { await dismissWelcomeReceipt(draft.id); refresh(); }}>
                  Done
                </button>
              </div>
            </>
          ) : (
            <>
              <h2 className="text-3xl font-bold leading-tight">
                {sending ? 'Adding your saved thing…' : 'Your saved thing is not in LifeLog yet.'}
              </h2>
              <p className="mt-3 text-2xl leading-relaxed text-stone-700">
                {describeDraft(draft)[0].toUpperCase() + describeDraft(draft).slice(1)}
                {' '}from before you signed in {draft.lastError
                  ? `could not be added yet. ${draft.lastError}`
                  : 'is kept on this device and will be added once.'}
                {' '}It will not be thrown away.
              </p>
              <div className="mt-4 flex flex-wrap gap-3">
                <button type="button" disabled={sending}
                  className={`${bigButton} bg-teal-700 text-white disabled:opacity-50`}
                  onClick={send}>
                  {sending ? 'Adding…' : 'Try adding it now'}
                </button>
                <button type="button" className={`${bigButton} border-2 border-teal-700 text-teal-800`}
                  onClick={() => speak('Your saved thing is not in LifeLog yet. It is kept on this device and will not be thrown away.')}>
                  Read this aloud
                </button>
                {confirmDelete === draft.id ? (
                  <button type="button" className={`${bigButton} border-2 border-red-700 text-red-800`}
                    onClick={async () => { await deleteWelcomeDraft(draft.id); setConfirmDelete(null); refresh(); }}>
                    Yes, throw it away for good
                  </button>
                ) : (
                  <button type="button" className={`${bigButton} border-2 border-stone-400`}
                    onClick={() => setConfirmDelete(draft.id)}>
                    Throw it away
                  </button>
                )}
              </div>
            </>
          )}
        </div>
      ))}
    </section>
  );
}
