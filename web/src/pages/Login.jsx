import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../contexts/useAuth';
import { LogIn } from 'lucide-react';
import { describeDraft, waitingWelcomeDrafts } from '../services/welcomeDraft';
import { authAPI } from '../services/api';

const Login = () => {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [waitingDrafts, setWaitingDrafts] = useState([]);
  const [signupOpen, setSignupOpen] = useState(false);
  const { login } = useAuth();
  useEffect(() => {
    waitingWelcomeDrafts().then(setWaitingDrafts).catch(() => setWaitingDrafts([]));
    // Fail-closed: only offer account creation when the server
    // says it is open (first run, or operator-enabled).
    authAPI.signupStatus()
      .then((data) => setSignupOpen(Boolean(data.signup_open)))
      .catch(() => setSignupOpen(false));
  }, []);
  const navigate = useNavigate();

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    setLoading(true);

    try {
      await login(username, password);
      navigate('/');
    } catch (err) {
      setError(err.response?.data?.detail || 'Login failed. Please check your credentials.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-[#f7f7f2] px-4">
      <div className="bg-white p-8 rounded-2xl border border-stone-200 shadow-sm w-full max-w-md">
        <div className="text-center mb-8">
          <div className="inline-flex items-center justify-center w-16 h-16 bg-teal-100 rounded-full mb-4">
            <LogIn className="text-teal-600" size={32} />
          </div>
          <h1 className="text-3xl font-bold text-stone-900 mb-2">Welcome to LifeLog</h1>
          <p className="text-stone-600">
            Photograph or say the things you'd otherwise have to
            remember. LifeLog holds them, and brings them back when
            they matter.
          </p>
        </div>

        {waitingDrafts.length > 0 && (
          <div className="mb-4 rounded-2xl border-2 border-teal-700 bg-teal-50 p-5 text-left">
            <p className="text-2xl font-semibold text-stone-900">
              Your saved thing is waiting on this device.
            </p>
            <p className="mt-2 text-xl leading-relaxed text-stone-700">
              Signing in adds {waitingDrafts.map(describeDraft).join(' and ')} to
              your LifeLog, once, and you will see a receipt. If you do not
              sign in, it stays kept on this device — it is not sent and
              not thrown away.
            </p>
            <p className="mt-3">
              <Link to="/welcome" className="text-xl font-semibold text-teal-700 underline">
                See it first, without signing in
              </Link>
            </p>
          </div>
        )}

        {error && (
          <div className="mb-4 p-4 bg-red-50 border border-red-200 text-red-700 rounded-lg">
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor="username" className="block text-sm font-medium text-stone-700 mb-2">
              Username
            </label>
            <input
              id="username"
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="input-field"
              placeholder="Enter your username"
              autoComplete="username"
              autoFocus
              required
              disabled={loading}
            />
          </div>

          <div>
            <label htmlFor="password" className="block text-sm font-medium text-stone-700 mb-2">
              Password
            </label>
            <input
              id="password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="input-field"
              placeholder="Enter your password"
              autoComplete="current-password"
              required
              disabled={loading}
            />
          </div>

          <button
            type="submit"
            className="w-full btn-primary py-3 text-lg"
            disabled={loading}
          >
            {loading ? 'Signing in...' : 'Sign In'}
          </button>
        </form>

        <div className="mt-6 text-center text-sm text-stone-600">
          {signupOpen ? (
            <p>
              <Link to="/create-account" className="text-xl font-semibold text-teal-700 underline">
                No account yet? Create your own
              </Link>
            </p>
          ) : (
            <p>
              First time here? Sign in with the username and password
              for this LifeLog, and Today will walk you in. Nothing
              else to configure.
            </p>
          )}
          <p className="mt-4">
            <Link to="/recover" className="text-xl font-semibold text-teal-700 underline">
              Forgot your password?
            </Link>
          </p>
          <p className="mt-4">
            <Link to="/welcome" className="text-xl font-semibold text-teal-700 underline">
              New here? Start in big letters, no account needed
            </Link>
          </p>
        </div>
      </div>
    </div>
  );
};

export default Login;
