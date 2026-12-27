import { useEffect, useState } from 'react';
import { authAPI } from '../services/api';
import RecoveryCodes from './RecoveryCodes';

/**
 * Recovery codes in Settings → Your Data (CX): how many unused
 * codes remain, and step-up-gated regeneration. Regenerating
 * burns every unused code from earlier batches, so the paper
 * copy must be replaced -- that consequence is stated before
 * the password prompt, not discovered after.
 */
const RecoveryCodesPanel = () => {
  const [remaining, setRemaining] = useState(null);
  const [freshCodes, setFreshCodes] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  const refresh = () => {
    authAPI.recoveryCodesStatus()
      .then((data) => setRemaining(data.recovery_codes_remaining))
      .catch(() => setRemaining(null));
  };
  useEffect(refresh, []);

  const regenerate = async () => {
    setError('');
    const password = window.prompt(
      'Confirm your password to make a fresh set of recovery codes. '
      + 'Your old unused codes will stop working.');
    if (!password) return;
    setBusy(true);
    try {
      const data = await authAPI.regenerateRecoveryCodes(password);
      setFreshCodes(data.recovery_codes);
      setRemaining(data.recovery_codes_remaining);
    } catch (err) {
      setError(
        err.response?.data?.detail
        || 'New codes could not be made. Your old codes still work.');
    } finally {
      setBusy(false);
    }
  };

  if (freshCodes) {
    return (
      <div className="rounded-2xl border border-stone-200 bg-stone-50/70 p-6">
        <RecoveryCodes
          codes={freshCodes}
          onContinue={() => setFreshCodes(null)}
          continueLabel="Done — back to Settings"
        />
      </div>
    );
  }

  return (
    <div className="rounded-2xl border border-stone-200 bg-stone-50/70 p-6 space-y-4">
      <h3 className="text-base font-semibold text-stone-900">Recovery codes</h3>
      <p className="text-sm text-stone-600">
        LifeLog cannot email you a password reset link. If you forget
        your password, one recovery code with your username sets a
        new one. Each code works once.
        {remaining !== null && (
          <> You have <strong>{remaining} unused
          {' '}{remaining === 1 ? 'code' : 'codes'}</strong> left.</>
        )}
        {remaining === 0 && (
          <> Make a fresh set now, while you still know your password.</>
        )}
      </p>
      {error && <p role="alert" className="text-xs text-rose-700">{error}</p>}
      <button
        type="button"
        disabled={busy}
        onClick={regenerate}
        className="inline-flex items-center gap-2 rounded-xl border border-stone-300 bg-white px-4 py-2.5 text-sm font-medium text-stone-700 hover:bg-stone-50 disabled:opacity-50"
      >
        {busy ? 'Making new codes…' : 'Make a fresh set of recovery codes'}
      </button>
      <p className="text-xs text-stone-500">
        Making a fresh set stops your old unused codes from working,
        so replace your saved copy. Codes are shown once and cannot
        be shown again.
      </p>
    </div>
  );
};

export default RecoveryCodesPanel;
