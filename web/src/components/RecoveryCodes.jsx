import { useState } from 'react';

/**
 * The one-time recovery codes screen (CX), shared by signup and
 * Settings regeneration. Codes exist in plaintext only here, once:
 * the server stores hashes and cannot show them again. Copy and
 * download are offered, but the honest default is paper somewhere
 * safe -- and a helper must not keep a copy.
 */
const RecoveryCodes = ({ codes, username, onContinue, continueLabel }) => {
  const [saved, setSaved] = useState(false);
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(codes.join('\n'));
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };

  const download = () => {
    const text = [
      'LifeLog recovery codes',
      username ? `Username: ${username}` : null,
      '',
      'Each code works once, with your username, to set a new',
      'password if you forget it. Anyone who has a code and your',
      'username can do that, so keep this somewhere safe and',
      'private. LifeLog cannot email you a reset link, and these',
      'codes cannot be shown again.',
      '',
      ...codes,
      '',
    ].filter((line) => line !== null).join('\n');
    const url = URL.createObjectURL(
      new Blob([text], { type: 'text/plain' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'lifelog-recovery-codes.txt';
    link.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-5 text-left">
      <h2 className="text-3xl font-bold text-stone-900">
        Save these recovery codes
      </h2>
      <p className="text-xl leading-relaxed text-stone-700">
        If you forget your password, one of these codes — with your
        username — lets you set a new one. LifeLog cannot email you a
        reset link, and <strong>these codes are shown only this
        once</strong>. Write them on paper and keep them somewhere
        safe and private, like with your important documents.
      </p>
      <p className="text-xl leading-relaxed text-stone-700">
        Anyone who has a code and your username can reset your
        password, so do not share them — a helper should look away
        now and never keep a copy.
      </p>
      <ul
        aria-label="Your recovery codes"
        className="grid grid-cols-1 gap-2 rounded-2xl border-2 border-stone-300 bg-stone-50 p-5 font-mono text-2xl tracking-wider text-stone-900 sm:grid-cols-2"
      >
        {codes.map((code) => <li key={code}>{code}</li>)}
      </ul>
      <div className="flex flex-wrap gap-3">
        <button
          type="button"
          onClick={copy}
          className="rounded-2xl border-2 border-teal-700 bg-white px-5 py-3 text-xl font-semibold text-teal-800"
        >
          {copied ? 'Copied' : 'Copy codes'}
        </button>
        <button
          type="button"
          onClick={download}
          className="rounded-2xl border-2 border-teal-700 bg-white px-5 py-3 text-xl font-semibold text-teal-800"
        >
          Download codes
        </button>
      </div>
      <label className="flex items-start gap-3 text-xl leading-relaxed text-stone-800">
        <input
          type="checkbox"
          checked={saved}
          onChange={(e) => setSaved(e.target.checked)}
          className="mt-1.5 h-6 w-6 shrink-0"
        />
        I have saved these codes somewhere safe. I understand they
        will not be shown again.
      </label>
      <button
        type="button"
        disabled={!saved}
        onClick={onContinue}
        className="w-full rounded-2xl bg-teal-700 px-5 py-4 text-2xl font-semibold text-white disabled:opacity-40"
      >
        {continueLabel}
      </button>
    </div>
  );
};

export default RecoveryCodes;
