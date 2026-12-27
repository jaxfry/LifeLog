import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Mic, RotateCcw, Square } from 'lucide-react';
import { voiceAPI } from '../services/api';

// Web push-to-talk Ask (megaloop CU2, REAUDIT-c16 #2 / item 14): the
// compiled client finally gets the spoken Ask that only existed in
// uncompiled Swift (CH2). One big button, no pre-flight pickers —
// relevance is inferred server-side over the whole life. The reply's
// spoken_text is spoken verbatim, abstention included; the same words
// and their citations stay on screen. Typed fallback is always present,
// because recognition support and mic permission are not guaranteed.

const SOURCE_LABELS = {
  capture: 'Your note',
  evidence_span: 'Your saved evidence',
  memory_claim: 'Your memory',
  memory_reading: 'Your note',
  artifact_chunk: 'Your document',
  daily_summary: 'Your daily summary',
  timeline: 'Your timeline',
  event: 'Your calendar',
  entity: 'Your memory',
};

const RECOGNITION_ERRORS = {
  'not-allowed': 'The microphone is blocked for this site, so I could not listen. '
    + 'You can allow it in your browser’s site settings, or type your question below.',
  'service-not-allowed': 'Your browser would not let this site use speech recognition, '
    + 'so I could not listen. Type your question below instead.',
  'audio-capture': 'No microphone was found, so I could not listen. '
    + 'Type your question below instead.',
  'no-speech': 'I did not hear anything. Tap the button and try again, '
    + 'or type your question below.',
  network: 'Speech recognition could not reach its service, so nothing was heard. '
    + 'Type your question below instead.',
  aborted: 'Listening stopped before anything was heard.',
};

function citationLink(citation) {
  if (citation.source_type === 'capture' && citation.source_id) {
    return `/captures/${citation.source_id}`;
  }
  if (citation.source_type === 'memory_claim' && citation.source_id) {
    return `/memory/claim:${citation.source_id}`;
  }
  return null;
}

export default function VoiceAsk({ ask = voiceAPI.ask }) {
  const [phase, setPhase] = useState('idle'); // idle | listening | asking
  const [heard, setHeard] = useState('');
  const [typed, setTyped] = useState('');
  const [reply, setReply] = useState(null);
  const [error, setError] = useState('');
  const [speaking, setSpeaking] = useState(false);
  const [speechNote, setSpeechNote] = useState('');
  const recognitionRef = useRef(null);
  const heardRef = useRef('');
  const sequenceRef = useRef(0);
  // Stop pressed while the answer is still coming: show it, don't say it.
  const mutedRef = useRef(false);

  const canListen = typeof window !== 'undefined'
    && Boolean(window.SpeechRecognition || window.webkitSpeechRecognition);
  const canSpeak = typeof window !== 'undefined' && Boolean(window.speechSynthesis);

  const stopSpeaking = () => {
    mutedRef.current = true;
    if (canSpeak) window.speechSynthesis.cancel();
    setSpeaking(false);
  };

  const sayVerbatim = (text) => {
    if (!canSpeak) {
      setSpeechNote('This browser cannot read aloud, so the answer is only on screen.');
      return;
    }
    setSpeechNote('');
    setSpeaking(true);
    const utterance = new window.SpeechSynthesisUtterance(text);
    utterance.onend = () => setSpeaking(false);
    utterance.onerror = () => setSpeaking(false);
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utterance);
  };

  const askQuestion = async (rawQuestion) => {
    const question = (rawQuestion || '').trim();
    if (!question) return;
    const sequence = ++sequenceRef.current;
    mutedRef.current = false;
    setPhase('asking');
    setError('');
    setReply(null);
    setHeard(question);
    try {
      const result = await ask(question);
      if (sequence !== sequenceRef.current) return; // superseded
      setReply(result);
      setPhase('idle');
      // spoken_text verbatim — including the abstention. Never paraphrase,
      // never soften, never add words the evidence did not earn.
      if (!mutedRef.current && result?.spoken_text) sayVerbatim(result.spoken_text);
    } catch (err) {
      if (sequence !== sequenceRef.current) return;
      setPhase('idle');
      setTyped(question); // keep the words; retry must not mean re-typing
      setError(err?.response?.data?.detail
        || 'LifeLog could not answer just now. Your question is still below — try again.');
    }
  };

  const stopListening = () => {
    recognitionRef.current?.stop?.();
  };

  const startListening = () => {
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!Recognition) return;
    stopSpeaking();
    setError('');
    setReply(null);
    heardRef.current = '';
    setHeard('');
    const recognition = new Recognition();
    recognitionRef.current = recognition;
    recognition.lang = navigator.language || 'en';
    recognition.interimResults = true;
    recognition.continuous = false;
    let failed = false;
    recognition.onresult = (event) => {
      let transcript = '';
      for (const result of event.results || []) {
        transcript += result?.[0]?.transcript || '';
      }
      heardRef.current = transcript.trim();
      setHeard(heardRef.current);
    };
    recognition.onerror = (event) => {
      failed = true;
      setPhase('idle');
      setError(RECOGNITION_ERRORS[event?.error]
        || 'Listening failed before anything was heard. Type your question below instead.');
    };
    recognition.onend = () => {
      recognitionRef.current = null;
      if (failed) return;
      if (heardRef.current) {
        askQuestion(heardRef.current);
      } else {
        setPhase('idle');
        setError(RECOGNITION_ERRORS['no-speech']);
      }
    };
    setPhase('listening');
    try {
      recognition.start();
    } catch {
      setPhase('idle');
      setError('Listening could not start. Type your question below instead.');
    }
  };

  useEffect(() => () => {
    sequenceRef.current += 1;
    recognitionRef.current?.abort?.();
    if (typeof window !== 'undefined' && window.speechSynthesis) {
      window.speechSynthesis.cancel();
    }
  }, []);

  const bigButton = 'min-h-16 rounded-2xl px-6 py-4 text-xl font-semibold '
    + 'focus:outline-none focus:ring-4 focus:ring-teal-500 disabled:opacity-50';

  return (
    <section aria-label="Ask out loud" className="rounded-2xl border border-stone-200 bg-white p-5 sm:p-7 space-y-4">
      <div>
        <h2 className="text-2xl font-semibold">Ask out loud</h2>
        <p className="text-base text-stone-600 mt-1">
          Tap the button, ask one question, and hear the answer with its source.
          If nothing you saved matches, it will say so plainly.
        </p>
      </div>

      {canListen ? (
        <button
          type="button"
          onClick={phase === 'listening' ? stopListening : startListening}
          disabled={phase === 'asking'}
          aria-pressed={phase === 'listening'}
          className={`${bigButton} w-full flex items-center justify-center gap-3 ${
            phase === 'listening'
              ? 'bg-rose-700 text-white hover:bg-rose-800'
              : 'bg-teal-800 text-white hover:bg-teal-900'}`}
        >
          {phase === 'listening' ? <Square size={26} /> : <Mic size={26} />}
          {phase === 'listening' ? 'Listening… tap when you are done'
            : phase === 'asking' ? 'Looking through what you saved…'
              : 'Tap and ask'}
        </button>
      ) : (
        <p role="status" className="text-lg text-stone-700">
          This browser cannot listen, so voice asking is not available here.
          Type your question below and the answer will still be read aloud
          {canSpeak ? '.' : ' if this browser can speak — it cannot, so it will only be shown.'}
        </p>
      )}

      {phase === 'listening' && (
        <p aria-live="polite" className="text-lg text-stone-700">
          {heard ? <>Heard so far: “{heard}”</> : 'Listening…'}
        </p>
      )}
      {phase === 'asking' && heard && (
        <p aria-live="polite" className="text-lg text-stone-700">You asked: “{heard}”</p>
      )}

      {error && <p role="alert" className="text-lg text-rose-700">{error}</p>}

      {reply && (
        <div className="rounded-2xl border-2 border-teal-700 bg-teal-50/60 p-5 space-y-4">
          <p className="text-sm font-semibold uppercase tracking-wide text-teal-900">
            {reply.abstained ? 'No matching record' : 'From what you saved'}
          </p>
          <p aria-live="polite" className="text-2xl leading-relaxed text-stone-900">
            {reply.display_text || reply.spoken_text}
          </p>
          {!!reply.citations?.length && (
            <ul className="space-y-3">
              {reply.citations.map((citation, index) => {
                const link = citationLink(citation);
                const label = SOURCE_LABELS[citation.source_type] || 'Your records';
                return (
                  <li key={`${citation.source_type}-${citation.source_id || index}`}
                    className="rounded-xl border border-stone-200 bg-white p-4">
                    <p className="text-base font-medium text-stone-900">
                      {label}{citation.title ? ` · ${citation.title}` : ''}
                      {citation.occurred_at
                        ? ` · ${new Date(citation.occurred_at).toLocaleDateString()}`
                        : ''}
                    </p>
                    {citation.quote && (
                      <blockquote className="mt-1 text-base text-stone-700 whitespace-pre-wrap break-words">
                        “{citation.quote}”
                      </blockquote>
                    )}
                    {link && (
                      <Link className="mt-2 inline-block min-h-11 py-2 text-base font-medium text-teal-800 underline" to={link}>
                        Open the original →
                      </Link>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          <div className="flex flex-wrap gap-3">
            <button
              type="button"
              onClick={() => { mutedRef.current = false; sayVerbatim(reply.spoken_text); }}
              className={`${bigButton} inline-flex items-center gap-2 border-2 border-teal-800 bg-white text-teal-900 hover:bg-teal-50`}
            >
              <RotateCcw size={22} /> Hear it again
            </button>
            <button
              type="button"
              onClick={stopSpeaking}
              disabled={!speaking && phase !== 'asking'}
              className={`${bigButton} inline-flex items-center gap-2 border-2 border-stone-300 bg-white text-stone-800 hover:bg-stone-100`}
            >
              <Square size={22} /> Stop speaking
            </button>
          </div>
          {speechNote && <p role="status" className="text-base text-stone-600">{speechNote}</p>}
        </div>
      )}

      <form
        onSubmit={(event) => { event.preventDefault(); askQuestion(typed); }}
        className="flex flex-col sm:flex-row gap-3"
      >
        <label className="sr-only" htmlFor="voice-ask-typed">Or type your question</label>
        <input
          id="voice-ask-typed"
          value={typed}
          maxLength={1000}
          onChange={(event) => setTyped(event.target.value)}
          placeholder="Or type your question…"
          className="flex-1 min-h-16 rounded-2xl border border-stone-300 px-5 py-4 text-lg outline-none focus:ring-4 focus:ring-teal-500"
        />
        <button
          type="submit"
          disabled={!typed.trim() || phase === 'asking' || phase === 'listening'}
          className={`${bigButton} bg-teal-800 text-white hover:bg-teal-900`}
        >
          Ask
        </button>
      </form>

      <p className="text-base text-stone-600">
        Privacy: your browser turns your speech into text — some browsers send
        the audio to their maker to do that, so it is not always on this device.
        Only the text of your question goes to your LifeLog server. The answer
        is read aloud here, so anyone nearby can hear it.
      </p>
    </section>
  );
}
