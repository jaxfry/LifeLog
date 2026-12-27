import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../contexts/useAuth';
import { authAPI } from '../services/api';
import { describeDraft, waitingWelcomeDrafts } from '../services/welcomeDraft';
import RecoveryCodes from '../components/RecoveryCodes';

/**
 * Self-serve account creation (CX), reachable from Welcome and
 * sign-in. Fail-closed server-side: this page asks whether signup
 * is open and says so plainly when it is not, instead of offering
 * a form that can only fail. A waiting welcome draft is named,
 * never quoted, and ingested exactly once after the recovery
 * codes are saved (CJ contract preserved).
 */
const CreateAccount = () => {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [signupOpen, setSignupOpen] = useState(null); // null = asking
  const [waitingDrafts, setWaitingDrafts] = useState([]);
  const [created, setCreated] = useState(null); // {username, recovery_codes}
  const { register, completeWelcomeDrafts } = useAuth();
  const navigate = useNavigate();

  useEffect(() => {
    authAPI.signupStatus()
      .then((data) => setSignupOpen(Boolean(data.signup_open)))
      .catch(() => setSignupOpen(false));
    waitingWelcomeDrafts().then(setWaitingDrafts).catch(() => setWaitingDrafts([]));
  }, []);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    if (password !== confirm) {
      setError('Those passwords do not match. Type the same one twice.');
      return;
    }
    setLoading(true);
    try {
      const data = await register(username.trim(), password);
      setCreated(data);
    } catch (err) {
      setError(
        err.response?.data?.detail
        || 'Your account could not be created. Nothing was saved — '
          + 'please try again.');
    } finally {
      setLoading(false);
    }
  };

  const finish = () => {
    completeWelcomeDrafts();
    navigate('/');
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-[#f7f7f2] px-4 py-8">
      <div className="bg-white p-8 rounded-2xl border border-stone-200 shadow-sm w-full max-w-xl">
        {created ? (
          <>
            <p className="mb-5 text-2xl font-semibold text-stone-900">
              Your account is ready, {created.username}.
              {waitingDrafts.length > 0
                && ' Your saved thing will be added to your LifeLog next, once.'}
            </p>
            <RecoveryCodes
              codes={created.recovery_codes}
              username={created.username}
              onContinue={finish}
              continueLabel="Continue to my LifeLog"
            />
          </>
        ) : (
          <>
            <h1 className="text-3xl font-bold text-stone-900 mb-3">
              Create your account
            </h1>
            <p className="text-xl leading-relaxed text-stone-700 mb-5">
              Pick a username and a password only you know. A helper
              can read this page with you, but they should look away
              while you type your password and never keep a copy —
              helping does not give them your account.
            </p>

            {waitingDrafts.length > 0 && (
              <div className="mb-5 rounded-2xl border-2 border-teal-700 bg-teal-50 p-5">
                <p className="text-xl leading-relaxed text-stone-800">
                  Your saved thing is waiting on this device. Creating
                  your account adds {waitingDrafts.map(describeDraft).join(' and ')} to
                  your LifeLog, once. Until then it stays kept on this
                  device — not sent, not thrown away.
                </p>
              </div>
            )}

            {signupOpen === false && (
              <div className="mb-5 rounded-2xl border-2 border-stone-300 bg-stone-50 p-5">
                <p className="text-xl leading-relaxed text-stone-800">
                  Account creation is not open on this LifeLog. Ask the
                  person who runs it to create your account or turn on
                  self-serve signup. Anything you saved on this device
                  stays kept here meanwhile.
                </p>
                <p className="mt-3">
                  <Link to="/login" className="text-xl font-semibold text-teal-700 underline">
                    I already have an account — sign in
                  </Link>
                </p>
              </div>
            )}

            {error && (
              <div role="alert" className="mb-4 p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg text-lg">
                {error}
              </div>
            )}

            {signupOpen && (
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
                    placeholder="For example, margaret"
                    autoComplete="username"
                    autoFocus
                    required
                    disabled={loading}
                  />
                  <p className="mt-1 text-base text-stone-600">
                    Letters, numbers, dots, dashes or underscores.
                    You will use this to sign in.
                  </p>
                </div>
                <div>
                  <label htmlFor="password" className="block text-xl font-medium text-stone-800 mb-2">
                    Password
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
                    Type the password again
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
                  {loading ? 'Creating your account…' : 'Create my account'}
                </button>
                <p className="text-lg leading-relaxed text-stone-600">
                  Next you will get recovery codes to save on paper.
                  They are how you get back in if you forget your
                  password — LifeLog cannot email you a reset link.
                </p>
              </form>
            )}

            {signupOpen !== false && (
              <p className="mt-6 text-center">
                <Link to="/login" className="text-xl font-semibold text-teal-700 underline">
                  I already have an account — sign in
                </Link>
              </p>
            )}
          </>
        )}
      </div>
    </div>
  );
};

export default CreateAccount;
