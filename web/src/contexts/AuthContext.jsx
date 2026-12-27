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

  // Self-serve signup (CX): same session + welcome-draft contract
  // as login, except the caller shows the one-time recovery codes
  // first and calls completeWelcomeDrafts() on Continue, so the
  // draft is ingested exactly once and never held hostage by -- or
  // lost behind -- the codes screen.
  const register = async (username, password) => {
    const data = await authAPI.signup(username, password);
    queryClient.clear();
    setUser({ token: data.access_token });
    return data;
  };

  // Recovery-code reset (CX): proves possession of a code, gets a
  // fresh session; a waiting welcome draft ingests like sign-in.
  const recover = async (username, recoveryCode, newPassword) => {
    const data = await authAPI.recoveryReset(username, recoveryCode, newPassword);
    queryClient.clear();
    setUser({ token: data.access_token });
    sendWelcomeDrafts();
    return data;
  };

  const completeWelcomeDrafts = () => sendWelcomeDrafts();

  const logout = async () => {
    await authAPI.logout();
    queryClient.clear();
    setUser(null);
  };

  const value = {
    user,
    login,
    register,
    recover,
    completeWelcomeDrafts,
    logout,
    isAuthenticated: !!user,
    loading: false,
  };

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
};
