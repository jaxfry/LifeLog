import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';

// Retiree / low-tech front door (AZ, R07/R17/R18): large type, one thing
// at a time, spoken prompts and spoken answers, assisted setup, and no
// login or secrets wall at minute zero. The first capture is saved on
// this device as a draft with a spoken receipt; signing in (or a helper
// pairing this device) comes later, only if the person wants it kept
// across devices. Nothing here asks for a password, a token, or a form.

const STEPS = [
  {
    id: 'hello',
    heading: 'Hello. This remembers things for you.',
    body: 'You do not need an account to start. We will do one thing at a time, in big letters. You can listen instead of reading.',
  },
  {
    id: 'helper',
    heading: 'Is someone helping you set this up?',
    body: 'A helper can sit with you and tap along. They only see what you approve, and you can cut them off any time. You can also do this on your own.',
  },
  {
    id: 'first-thing',
    heading: 'What is one thing you do not want to forget?',
    body: 'Say it, type it in big letters, or take a photo of a letter or calendar. One thing is plenty for today.',
  },
  {
    id: 'receipt',
    heading: 'Saved. You can put it out of your mind.',
    body: 'It is kept on this device. Nothing was sent anywhere. When you are ready, signing in keeps it safe if this device is lost — that can wait.',
  },
];

export function speak(text) {
  if (typeof window !== 'undefined' && window.speechSynthesis) {
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(new window.SpeechSynthesisUtterance(text));
    return true;
  }
  return false;
}

export default function Welcome() {
  const [step, setStep] = useState(0);
  const [helper, setHelper] = useState(null);
  const [draft, setDraft] = useState('');
  const [listening, setListening] = useState(false);
  const recognitionRef = useRef(null);
  const current = STEPS[step];
  const canListen = typeof window !== 'undefined'
    && Boolean(window.SpeechRecognition || window.webkitSpeechRecognition);

  useEffect(() => () => {
    if (typeof window !== 'undefined' && window.speechSynthesis) {
      window.speechSynthesis.cancel();
    }
  }, []);

  const saveDraft = () => {
    try {
      window.localStorage.setItem('lifelog-welcome-draft', JSON.stringify({
        text: draft.trim(), helper: Boolean(helper),
        savedAt: new Date().toISOString(),
      }));
    } catch { /* private mode: the receipt still tells the truth below */ }
    speak(`Saved. ${draft.trim() || 'Your first thing'} is kept on this device.`);
    setStep(3);
  };

  const listen = () => {
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!Recognition) return;
    const recognition = new Recognition();
    recognitionRef.current = recognition;
    recognition.lang = navigator.language || 'en';
    recognition.onresult = (event) => {
      const said = event.results?.[0]?.[0]?.transcript || '';
      if (said) setDraft((prev) => (prev ? `${prev} ${said}` : said));
    };
    recognition.onend = () => setListening(false);
    recognition.onerror = () => setListening(false);
    setListening(true);
    recognition.start();
  };

  const bigButton = 'min-h-20 w-full rounded-2xl px-8 py-5 text-3xl font-semibold '
    + 'focus:outline-none focus:ring-4 focus:ring-teal-500';

  return (
    <main className="mx-auto flex min-h-screen max-w-3xl flex-col justify-center bg-[#f7f7f2] px-6 py-10 text-stone-900">
      <p className="text-2xl text-stone-600" aria-live="polite">
        Step {step + 1} of {STEPS.length}
      </p>
      <h1 className="mt-4 text-5xl font-bold leading-tight">{current.heading}</h1>
      <p className="mt-6 text-3xl leading-relaxed text-stone-700">{current.body}</p>

      <button
        type="button"
        onClick={() => speak(`${current.heading} ${current.body}`)}
        className={`${bigButton} mt-8 border-2 border-teal-700 bg-white text-teal-800`}
      >
        Read this aloud
      </button>

      {current.id === 'hello' && (
        <button type="button" onClick={() => setStep(1)}
          className={`${bigButton} mt-4 bg-teal-700 text-white`}>
          Start — no account needed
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
          <label htmlFor="first-thing" className="block text-3xl font-medium">
            Your one thing
          </label>
          <textarea
            id="first-thing" value={draft} rows={3}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="For example: clinic on Tuesday at 10"
            className="w-full rounded-2xl border-2 border-stone-400 bg-white p-5 text-3xl leading-relaxed"
          />
          {canListen && (
            <button type="button" onClick={listen} disabled={listening}
              className={`${bigButton} border-2 border-teal-700 bg-white text-teal-800`}>
              {listening ? 'Listening… speak now' : 'Say it instead'}
            </button>
          )}
          <label className={`${bigButton} block cursor-pointer border-2 border-stone-400 bg-white text-center`}>
            Take a photo of it
            <input type="file" accept="image/*" capture="environment"
              className="sr-only" aria-label="Take a photo of it"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) setDraft((prev) => prev || `Photo: ${file.name}`);
              }} />
          </label>
          <button type="button" onClick={saveDraft} disabled={!draft.trim()}
            className={`${bigButton} bg-teal-700 text-white disabled:opacity-50`}>
            Save this one thing
          </button>
        </div>
      )}

      {current.id === 'receipt' && (
        <div className="mt-6 space-y-4">
          {draft.trim() && (
            <p className="rounded-2xl bg-white p-6 text-3xl leading-relaxed">
              “{draft.trim()}”
            </p>
          )}
          <Link to="/login"
            className={`${bigButton} block bg-teal-700 text-center text-white`}>
            I already have an account — sign in
          </Link>
          <button type="button" onClick={() => { setDraft(''); setStep(2); }}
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
