import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { speak } from '../utils/speak';
import {
  deleteWelcomeDraft, describeDraft, dismissWelcomeReceipt,
  ingestWelcomeDrafts, listWelcomeDrafts, saveWelcomeDraft,
} from '../services/welcomeDraft';


// Retiree / low-tech front door (AZ shape; CJ substance): large type,
// one thing at a time, spoken prompts and spoken answers, assisted
// setup with hard boundaries, and no login or secrets wall at minute
// zero. The first thing — typed, spoken, or photographed — is kept
// for real on this device (IndexedDB, photo bytes included) before
// any receipt is shown. It is NOT in LifeLog until sign-in; the copy
// says exactly that. Signing in sends it exactly once (stable
// idempotency key) and the signed-in receipt confirms it. Abandoning
// sign-in loses nothing: the draft is still here on return, and the
// only way it leaves unsaved is the person explicitly throwing it
// away. If this device cannot store it, we say so and keep it on
// screen — never a receipt for something we did not keep.

const STEPS = [
  {
    id: 'hello',
    heading: 'Hello. This remembers things for you.',
    body: 'You do not need an account to start. We will do one thing at a time, in big letters. You can listen instead of reading.',
  },
  {
    id: 'helper',
    heading: 'Is someone helping you set this up?',
    body: 'A helper can sit with you and tap or type what you tell them. That is all: helping does not give them your account, your password, or your memories, and nothing is sent to them. Only save when you say yes. You can cut them off any time by taking the device back or closing this page — they keep nothing. You can also do this on your own.',
  },
  {
    id: 'first-thing',
    heading: 'What is one thing you do not want to forget?',
    body: 'Say it, type it in big letters, or take a photo of a letter or calendar. One thing is plenty for today.',
  },
  { id: 'receipt', heading: '', body: '' }, // filled from the real draft state
];

export default function Welcome() {
  const [step, setStep] = useState(0);
  const [helper, setHelper] = useState(null);
  const [draft, setDraft] = useState('');
  const [source, setSource] = useState('typed');
  const [photo, setPhoto] = useState(null);
  const [photoUrl, setPhotoUrl] = useState(null);
  const [listening, setListening] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [savedDraft, setSavedDraft] = useState(null);
  const [existing, setExisting] = useState([]);
  const [confirmDelete, setConfirmDelete] = useState(null);
  const [showWords, setShowWords] = useState(null);
  const recognitionRef = useRef(null);
  // A token's mere presence is not sign-in: an expired one would 401
  // and yank this public page to /login. Check expiry before treating
  // the draft as sendable now.
  const signedIn = (() => {
    try {
      const token = window.localStorage.getItem('token');
      if (!token) return false;
      const payload = JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')));
      return !payload.exp || payload.exp * 1000 > Date.now();
    } catch { return false; }
  })();
  const canListen = typeof window !== 'undefined'
    && Boolean(window.SpeechRecognition || window.webkitSpeechRecognition);

  const refreshExisting = useCallback(async () => {
    try { setExisting(await listWelcomeDrafts()); } catch { setExisting([]); }
  }, []);

  useEffect(() => { refreshExisting(); }, [refreshExisting]);
  useEffect(() => () => {
    if (typeof window !== 'undefined' && window.speechSynthesis) {
      window.speechSynthesis.cancel();
    }
  }, []);
  useEffect(() => () => { if (photoUrl) URL.revokeObjectURL(photoUrl); }, [photoUrl]);

  const choosePhoto = (file) => {
    if (!file) return;
    setPhoto(file);
    setSaveError('');
    try { setPhotoUrl(URL.createObjectURL(file)); } catch { setPhotoUrl(null); }
  };

  const removePhoto = () => {
    setPhoto(null);
    if (photoUrl) URL.revokeObjectURL(photoUrl);
    setPhotoUrl(null);
  };

  const saveDraft = async () => {
    setSaving(true);
    setSaveError('');
    try {
      let record = await saveWelcomeDraft({
        text: draft, source, helper: Boolean(helper), photoFile: photo,
      });
      if (signedIn) {
        await ingestWelcomeDrafts();
        record = (await listWelcomeDrafts()).find((d) => d.id === record.id) || record;
      }
      setSavedDraft(record);
      await refreshExisting();
      speak(record.state === 'saved'
        ? 'Saved in your LifeLog. You can put it out of your mind.'
        : `Kept on this device. ${describeDraft(record)} is not sent yet. `
          + 'When you sign in, it will be added to your LifeLog once. '
          + 'If you stop now, it will still be here when you come back.');
      setStep(3);
    } catch {
      // No false receipt: the words/photo stay on this screen.
      setSaveError('This device could not keep it, so it is NOT saved yet. '
        + 'It is still on this screen. Please sign in and save it there, '
        + 'or try again — do not close this page yet.');
      speak('This device could not keep it, so it is not saved yet. It is still on this screen.');
    } finally {
      setSaving(false);
    }
  };

  const listen = () => {
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!Recognition) return;
    const recognition = new Recognition();
    recognitionRef.current = recognition;
    recognition.lang = navigator.language || 'en';
    recognition.onresult = (event) => {
      const said = event.results?.[0]?.[0]?.transcript || '';
      if (said) {
        setSource('voice');
        setDraft((prev) => (prev ? `${prev} ${said}` : said));
      }
    };
    recognition.onend = () => setListening(false);
    recognition.onerror = () => setListening(false);
    setListening(true);
    recognition.start();
  };

  const discard = async (id) => {
    await deleteWelcomeDraft(id);
    setConfirmDelete(null);
    await refreshExisting();
  };

  const waiting = existing.filter((d) => d.state !== 'saved');
  const receipts = existing.filter((d) => d.state === 'saved');
  const current = STEPS[step];
  const receiptSaved = savedDraft?.state === 'saved';
  const heading = current.id === 'receipt'
    ? (receiptSaved
      ? 'Saved in your LifeLog. You can put it out of your mind.'
      : 'Kept on this device. Not sent yet.')
    : current.heading;
  const body = current.id === 'receipt'
    ? (receiptSaved
      ? 'It is in your LifeLog now, added once. The copy on this device has been removed.'
      : signedIn
        ? 'It could not be added just now, so it is kept on this device and '
          + 'has not been thrown away. Open Today and use “Try adding it now”, '
          + 'or come back here — it will still be waiting.'
        : 'It is kept only on this device — nothing was sent, and it is not in '
        + 'your LifeLog yet. When you sign in on this device, it will be added '
        + 'once and you will see a receipt. If you stop now or close this page, '
        + 'it will still be here when you come back. But if this device is lost '
        + 'before you sign in, it is lost with it — signing in is what keeps it safe.')
    : current.body;

  const bigButton = 'min-h-20 w-full rounded-2xl px-8 py-5 text-3xl font-semibold '
    + 'focus:outline-none focus:ring-4 focus:ring-teal-500';

  const draftCard = (record) => (
    <div key={record.id} className="rounded-2xl border-2 border-teal-700 bg-white p-6">
      <p className="text-3xl font-semibold leading-relaxed">
        {record.state === 'saved'
          ? 'Your saved thing is in your LifeLog.'
          : 'You already saved something on this device.'}
      </p>
      <p className="mt-3 text-2xl leading-relaxed text-stone-700">
        {record.state === 'saved'
          ? 'It was added once, and the copy on this device was removed.'
          : `${describeDraft(record)[0].toUpperCase()}${describeDraft(record).slice(1)} `
            + 'is kept here and has not been sent yet. Signing in on this device '
            + 'adds it to your LifeLog once. It will not be thrown away.'}
      </p>
      {record.legacyPhotoNameOnly && record.state !== 'saved' && (
        <p className="mt-3 text-2xl leading-relaxed text-stone-700">
          Honest note: an older version of this page kept only these words,
          not the photo itself. The photo cannot be recovered from here —
          if you still have the letter, you can photograph it again below.
        </p>
      )}
      {record.text && record.state !== 'saved' && (
        showWords === record.id ? (
          <p className="mt-3 rounded-2xl bg-[#f7f7f2] p-5 text-3xl leading-relaxed">
            “{record.text}”
          </p>
        ) : (
          // Not quoted to whoever opens this device next (helper
          // included); one big tap shows the owner their own words.
          <button type="button" onClick={() => setShowWords(record.id)}
            className={`${bigButton} mt-3 border-2 border-stone-400 bg-white`}>
            Show my saved words
          </button>
        )
      )}
      <div className="mt-4 space-y-4">
        {record.state === 'saved' ? (
          <>
            {record.captureId && (
              <Link to={`/captures/${record.captureId}`}
                className={`${bigButton} block bg-teal-700 text-center text-white`}>
                See it in LifeLog
              </Link>
            )}
            <button type="button"
              onClick={async () => { await dismissWelcomeReceipt(record.id); refreshExisting(); }}
              className={`${bigButton} border-2 border-stone-400 bg-white`}>
              Done
            </button>
          </>
        ) : (
          <>
            <Link to="/login" className={`${bigButton} block bg-teal-700 text-center text-white`}>
              Sign in to add it to my LifeLog
            </Link>
            {confirmDelete === record.id ? (
              <button type="button" onClick={() => discard(record.id)}
                className={`${bigButton} border-2 border-red-700 bg-white text-red-800`}>
                Yes, throw it away for good
              </button>
            ) : (
              <button type="button" onClick={() => setConfirmDelete(record.id)}
                className={`${bigButton} border-2 border-stone-400 bg-white`}>
                Throw it away
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );

  return (
    <main className="mx-auto flex min-h-screen max-w-3xl flex-col justify-center bg-[#f7f7f2] px-6 py-10 text-stone-900">
      <p className="text-2xl text-stone-600" aria-live="polite">
        Step {step + 1} of {STEPS.length}
      </p>
      <h1 className="mt-4 text-5xl font-bold leading-tight">{heading}</h1>
      <p className="mt-6 text-3xl leading-relaxed text-stone-700">{body}</p>

      <button
        type="button"
        onClick={() => speak(`${heading} ${body}`)}
        className={`${bigButton} mt-8 border-2 border-teal-700 bg-white text-teal-800`}
      >
        Read this aloud
      </button>

      {current.id === 'hello' && (waiting.length > 0 || receipts.length > 0) && (
        <div className="mt-6 space-y-4">
          {[...waiting, ...receipts].map(draftCard)}
        </div>
      )}

      {current.id === 'hello' && (
        <button type="button" onClick={() => setStep(1)}
          className={`${bigButton} mt-4 bg-teal-700 text-white`}>
          {waiting.length ? 'Save something new — no account needed' : 'Start — no account needed'}
        </button>
      )}

      {current.id === 'helper' && (
        <div className="mt-4 space-y-4">
          <button type="button"
            onClick={() => { setHelper(true); setStep(2); }}
            className={`${bigButton} bg-teal-700 text-white`}>
            Yes, someone is helping me
          </button>
          <button type="button"
            onClick={() => { setHelper(false); setStep(2); }}
            className={`${bigButton} border-2 border-stone-400 bg-white`}>
            No, just me
          </button>
        </div>
      )}

      {current.id === 'first-thing' && (
        <div className="mt-6 space-y-4">
          {helper && (
            <p className="rounded-2xl bg-white p-5 text-2xl leading-relaxed">
              Helper: type or tap only what they tell you, and only save
              when they say yes. This gives you no account and no access
              to their memories.
            </p>
          )}
          <label htmlFor="first-thing" className="block text-3xl font-medium">
            Your one thing
          </label>
          <textarea
            id="first-thing" value={draft} rows={3}
            onChange={(e) => { setDraft(e.target.value); if (source !== 'voice') setSource('typed'); }}
            placeholder="For example: clinic on Tuesday at 10"
            className="w-full rounded-2xl border-2 border-stone-400 bg-white p-5 text-3xl leading-relaxed"
          />
          {canListen && (
            <>
              <button type="button" onClick={listen} disabled={listening}
                className={`${bigButton} border-2 border-teal-700 bg-white text-teal-800`}>
                {listening ? 'Listening… speak now' : 'Say it instead'}
              </button>
              <p className="text-2xl text-stone-600">
                Your words are written down above. No recording is kept.
              </p>
            </>
          )}
          <label className={`${bigButton} block cursor-pointer border-2 border-stone-400 bg-white text-center`}>
            {photo ? 'Take a different photo' : 'Take a photo of it'}
            <input type="file" accept="image/*" capture="environment"
              className="sr-only" aria-label="Take a photo of it"
              onChange={(e) => choosePhoto(e.target.files?.[0])} />
          </label>
          {photo && (
            <div className="rounded-2xl bg-white p-5">
              {photoUrl && (
                <img src={photoUrl} alt="The photo you just took"
                  className="max-h-96 w-full rounded-2xl object-contain" />
              )}
              <p className="mt-3 text-2xl leading-relaxed">
                This photo itself will be kept on this device when you save
                — not just its name. It is sent to your LifeLog only when
                you sign in.
              </p>
              <button type="button" onClick={removePhoto}
                className={`${bigButton} mt-4 border-2 border-stone-400 bg-white`}>
                Remove this photo
              </button>
            </div>
          )}
          {saveError && (
            <p role="alert" className="rounded-2xl border-2 border-red-700 bg-white p-5 text-3xl leading-relaxed text-red-800">
              {saveError}
            </p>
          )}
          <button type="button" onClick={saveDraft}
            disabled={saving || (!draft.trim() && !photo)}
            className={`${bigButton} bg-teal-700 text-white disabled:opacity-50`}>
            {saving ? 'Keeping it safe…' : 'Save this one thing'}
          </button>
        </div>
      )}

      {current.id === 'receipt' && (
        <div className="mt-6 space-y-4">
          {savedDraft?.text && (
            <p className="rounded-2xl bg-white p-6 text-3xl leading-relaxed">
              “{savedDraft.text}”
            </p>
          )}
          {savedDraft?.photoFile && !receiptSaved && (
            <p className="rounded-2xl bg-white p-6 text-3xl leading-relaxed">
              Your photo is kept on this device, ready to be added when you sign in.
            </p>
          )}
          {helper && !receiptSaved && (
            <p className="rounded-2xl bg-white p-6 text-2xl leading-relaxed">
              Signing in is for you alone: a helper should look away and
              never type or keep your password or your recovery codes.
              You can create your own account next — nobody else needs
              to make one for you.
            </p>
          )}
          {receiptSaved && savedDraft?.captureId ? (
            <Link to={`/captures/${savedDraft.captureId}`}
              className={`${bigButton} block bg-teal-700 text-center text-white`}>
              See it in LifeLog
            </Link>
          ) : (
            <>
              <Link to="/create-account"
                className={`${bigButton} block bg-teal-700 text-center text-white`}>
                Create my account and add this
              </Link>
              <Link to="/login"
                className={`${bigButton} block border-2 border-teal-700 bg-white text-center text-teal-800`}>
                I already have an account — sign in
              </Link>
            </>
          )}
          <button type="button"
            onClick={() => {
              setDraft(''); setSource('typed'); removePhoto();
              setSavedDraft(null); setStep(2);
            }}
            className={`${bigButton} border-2 border-stone-400 bg-white`}>
            Add one more thing
          </button>
        </div>
      )}

      {step > 0 && current.id !== 'receipt' && (
        <button type="button" onClick={() => setStep(step - 1)}
          className="mt-8 min-h-16 text-2xl text-stone-600 underline">
          Go back
        </button>
      )}
    </main>
  );
}
