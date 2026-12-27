import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../contexts/useAuth';

/**
 * Password recovery without an email provider (CX): username +
 * one unused recovery code sets a new password. There is no
 * email reset and this page says so, with the honest boundary:
 * lost password AND lost codes means only whoever runs the
 * server can help, out of band. A helper may read the page aloud
 * but must not type or keep the code or the new password.
 */
const RecoverAccount = () => {
  const [username, setUsername] = useState('');
  const [code, setCode] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [done, setDone] = useState(null);
  const { recover } = useAuth();
  const navigate = useNavigate();

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    if (password !== confirm) {
      setError('Those passwords do not match. Type the same one twice.');
      return;
    }
    setLoading(true);
    try {
      const data = await recover(username.trim(), code.trim(), password);
      setDone(data);
    } catch (err) {
      setError(
        err.response?.data?.detail
        || 'That did not work. Nothing was changed — please try again.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-[#f7f7f2] px-4 py-8">
      <div className="bg-white p-8 rounded-2xl border border-stone-200 shadow-sm w-full max-w-xl">
        {done ? (
          <div className="space-y-5">
            <h1 className="text-3xl font-bold text-stone-900">
              Your new password is set
            </h1>
            <p className="text-xl leading-relaxed text-stone-700">
              That recovery code has been used and cannot be used
              again. You have {done.recovery_codes_remaining} recovery
              {' '}{done.recovery_codes_remaining === 1 ? 'code' : 'codes'} left.
              {done.recovery_codes_remaining <= 2
                && ' Make a fresh set soon in Settings, under Your Data.'}
            </p>
            <p className="text-xl leading-relaxed text-stone-700">
              Every other device has been signed out, so only this
              one is in your LifeLog now.
            </p>
            <button
              type="button"
              onClick={() => navigate('/')}
              className="w-full rounded-2xl bg-teal-700 px-5 py-4 text-2xl font-semibold text-white"
            >
              Continue to my LifeLog
            </button>
          </div>
        ) : (
          <>
            <h1 className="text-3xl font-bold text-stone-900 mb-3">
              Forgot your password?
            </h1>
            <p className="text-xl leading-relaxed text-stone-700 mb-5">
              LifeLog cannot email you a reset link. Instead, use one
              of the recovery codes you saved when you created your
              account. Each code works once. A helper can read this
              page with you, but they should look away while you type
              the code and your new password, and never keep a copy.
            </p>

            {error && (
              <div role="alert" className="mb-4 p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg text-lg">
                {error}
              </div>
            )}

            <form onSubmit={handleSubmit} className="space-y-5">
              <div>
                <label htmlFor="username" className="block text-xl font-medium text-stone-800 mb-2">
                  Username
                </label>
                <input
                  id="username"
                  type="text"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  className="input-field text-xl"
                  autoComplete="username"
                  autoFocus
                  required
                  disabled={loading}
                />
              </div>
              <div>
                <label htmlFor="recovery-code" className="block text-xl font-medium text-stone-800 mb-2">
                  One recovery code
                </label>
                <input
                  id="recovery-code"
                  type="text"
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  className="input-field text-xl font-mono tracking-wider"
                  placeholder="XXXX-XXXX-XXXX"
                  autoComplete="off"
                  autoCapitalize="characters"
                  required
                  disabled={loading}
                />
                <p className="mt-1 text-base text-stone-600">
                  Capital or small letters both work, with or without
                  the dashes.
                </p>
              </div>
              <div>
                <label htmlFor="password" className="block text-xl font-medium text-stone-800 mb-2">
                  New password
                </label>
                <input
                  id="password"
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="input-field text-xl"
                  autoComplete="new-password"
                  required
                  disabled={loading}
                />
                <p className="mt-1 text-base text-stone-600">
                  At least 12 characters. A short sentence you can
                  remember works better than symbols.
                </p>
              </div>
              <div>
                <label htmlFor="confirm" className="block text-xl font-medium text-stone-800 mb-2">
                  Type the new password again
                </label>
                <input
                  id="confirm"
                  type="password"
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value)}
                  className="input-field text-xl"
                  autoComplete="new-password"
                  required
                  disabled={loading}
                />
              </div>
              <button
                type="submit"
                className="w-full btn-primary py-4 text-2xl"
                disabled={loading}
              >
                {loading ? 'Setting your new password…' : 'Set my new password'}
              </button>
            </form>

            <div className="mt-6 rounded-2xl border-2 border-stone-300 bg-stone-50 p-5">
              <p className="text-lg leading-relaxed text-stone-700">
                Lost your codes too? Then there is no self-serve way
                back in, and nobody can read your memories to check
                who you are. Only the person who runs this LifeLog
                server can reset your account, in person or however
                you normally reach them. Anything saved on this
                device before sign-in stays kept here meanwhile.
              </p>
            </div>
            <p className="mt-6 text-center">
              <Link to="/login" className="text-xl font-semibold text-teal-700 underline">
                Back to sign in
              </Link>
            </p>
          </>
        )}
      </div>
    </div>
  );
};

export default RecoverAccount;
