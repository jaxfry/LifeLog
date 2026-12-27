import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { authAPI } from '../services/api';
import { ingestWelcomeDrafts, waitingWelcomeDrafts } from '../services/welcomeDraft';
import { AuthContext } from './AuthContextValue';

export const AuthProvider = ({ children }) => {
  const queryClient = useQueryClient();
  const [user, setUser] = useState(() => {
    const token = localStorage.getItem('token');
    return token ? { token } : null;
  });

  // Welcome drafts saved before sign-in are added exactly once now
  // that there is an account to add them to. Never block or fail
  // sign-in on it: a failed send keeps the draft on this device and
  // the signed-in banner shows the retry (CJ).
  const sendWelcomeDrafts = () => {
    waitingWelcomeDrafts()
      .then((waiting) => (waiting.length ? ingestWelcomeDrafts() : null))
      .catch(() => {});
  };

  // (No mount-time send: a stale token on the public /welcome page
  // must not trigger a 401 redirect. Login + the signed-in banner
  // cover every real arrival.)

  const login = async (username, password) => {
    const data = await authAPI.login(username, password);
    queryClient.clear();
    setUser({ token: data.access_token });
    sendWelcomeDrafts();
    return data;
  };

  const logout = async () => {
    await authAPI.logout();
    queryClient.clear();
    setUser(null);
  };

  const value = {
    user,
    login,
    logout,
    isAuthenticated: !!user,
    loading: false,
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};
