import axios from 'axios';

const API_BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000/api/v1';

const api = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Add auth token and timezone info to requests
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('token');
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }

  // Add timezone headers
  try {
    const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const offset = -new Date().getTimezoneOffset();
    const sign = offset >= 0 ? '+' : '-';
    const pad = (num) => String(Math.floor(Math.abs(num))).padStart(2, '0');
    const offsetStr = `${sign}${pad(offset / 60)}${pad(offset % 60)}`; // e.g. +0530 or -0800

    config.headers['X-Client-Timezone'] = timezone;
    config.headers['X-Client-Offset'] = offsetStr;
  } catch (e) {
    console.warn('Failed to get timezone info', e);
  }

  return config;
});

let refreshPromise = null;

const tryRefreshToken = async () => {
  const refreshToken = localStorage.getItem('refresh_token');
  if (!refreshToken) return false;

  if (!refreshPromise) {
    refreshPromise = api
      .post('/token/refresh', { refresh_token: refreshToken })
      .then((response) => {
        localStorage.setItem('token', response.data.access_token);
        if (response.data.refresh_token) {
          localStorage.setItem('refresh_token', response.data.refresh_token);
        }
        return true;
      })
      .catch(() => {
        localStorage.removeItem('token');
        localStorage.removeItem('refresh_token');
        return false;
      })
      .finally(() => {
        refreshPromise = null;
      });
  }
  return refreshPromise;
};

// Handle auth errors
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    if (error.response?.status === 401) {
      const original = error.config;
      const isAuthEndpoint = ['/token', '/signup', '/recovery/reset']
        .some((path) => original?.url?.includes(path));
      if (original && !original._retried && !isAuthEndpoint) {
        original._retried = true;
        const refreshed = await tryRefreshToken();
        if (refreshed) {
          original.headers.Authorization = `Bearer ${localStorage.getItem('token')}`;
          return api(original);
        }
      }
      localStorage.removeItem('token');
      localStorage.removeItem('refresh_token');
      // Trigger a full page reload to /login to ensure clean state
      // This is acceptable for auth errors where we want to clear everything
      if (!window.location.pathname.includes('/login')) {
        window.location.href = '/login';
      }
    }
    return Promise.reject(error);
  }
);

// Auth API
export const authAPI = {
  login: async (username, password) => {
    const formData = new URLSearchParams();
    formData.append('username', username);
    formData.append('password', password);

    const response = await api.post('/token', formData, {
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
      },
    });

    if (response.data.access_token) {
      localStorage.setItem('token', response.data.access_token);
    }
    if (response.data.refresh_token) {
      localStorage.setItem('refresh_token', response.data.refresh_token);
    }

    return response.data;
  },

  // Self-serve account creation + recovery codes (CX). No email
  // reset exists -- LifeLog has no email provider -- so recovery
  // is a one-time code issued at signup, shown once.
  signupStatus: async () => {
    const response = await api.get('/signup/status');
    return response.data;
  },

  signup: async (username, password) => {
    const response = await api.post('/signup', { username, password });
    if (response.data.access_token) {
      localStorage.setItem('token', response.data.access_token);
    }
    if (response.data.refresh_token) {
      localStorage.setItem('refresh_token', response.data.refresh_token);
    }
    return response.data; // includes recovery_codes, shown once
  },

  recoveryReset: async (username, recoveryCode, newPassword) => {
    const response = await api.post('/recovery/reset', {
      username, recovery_code: recoveryCode, new_password: newPassword,
    });
    if (response.data.access_token) {
      localStorage.setItem('token', response.data.access_token);
    }
    if (response.data.refresh_token) {
      localStorage.setItem('refresh_token', response.data.refresh_token);
    }
    return response.data;
  },

  recoveryCodesStatus: async () => {
    const response = await api.get('/recovery/codes/status');
    return response.data;
  },

  regenerateRecoveryCodes: async (stepUpPassword) => {
    const response = await api.post('/recovery/codes/regenerate', null, {
      headers: { 'X-LifeLog-Step-Up-Password': stepUpPassword },
    });
    return response.data; // includes recovery_codes, shown once
  },

  logout: async () => {
    // Revoke this device's refresh token server-side (AI session
    // revocation) so a copied token dies with sign-out; other devices
    // stay signed in. Local clear happens whatever the network does.
    const refreshToken = localStorage.getItem('refresh_token');
    try {
      if (refreshToken) {
        await api.post('/token/revoke', { refresh_token: refreshToken });
      }
    } catch {
      // Offline sign-out still clears locally.
    } finally {
      localStorage.removeItem('token');
      localStorage.removeItem('refresh_token');
    }
  },
};

// Timeline API
export const timelineAPI = {
  getTimeline: async (params = {}) => {
    const response = await api.get('/timeline', { params });
    return response.data;
  },
};

// Chapters API
export const chaptersAPI = {
  getChapters: async (params = {}) => {
    const response = await api.get('/chapters', { params });
    return response.data;
  },
};

// Sessions API
export const sessionsAPI = {
  getSessions: async (params = {}) => {
    const response = await api.get('/sessions', { params });
    return response.data;
  },
};

// Daily Summary API
export const dailySummaryAPI = {
  getSummary: async (date) => {
    const response = await api.get(`/summaries/${date}`);
    return response.data;
  },
  generateSummary: async (date) => {
    const response = await api.post(`/admin/generate-summary/${date}`);
    return response.data;
  },
};

// Logs API
export const logsAPI = {
  getLogs: async (params = {}) => {
    const response = await api.get('/logs', { params });
    return response.data;
  },
};

// Events API
export const eventsAPI = {
  getEvents: async (params = {}) => {
    const response = await api.get('/events', { params });
    return response.data;
  },
};

// Analytics API
export const analyticsAPI = {
  getStats: async () => {
    const response = await api.get('/analytics/stats');
    return response.data;
  },

  getActivityVolume: async (days = 7) => {
    const response = await api.get('/analytics/activity-volume', { params: { days } });
    return response.data;
  },

  getStatusDistribution: async () => {
    const response = await api.get('/analytics/status-distribution');
    return response.data;
  },

  getDashboardMetrics: async () => {
    const response = await api.get('/analytics/dashboard-metrics');
    return response.data;
  },

  getCollectorStats: async () => {
    const response = await api.get('/analytics/collector-stats');
    return response.data;
  },
};

// Devices API
export const devicesAPI = {
  getDevices: async () => {
    const response = await api.get('/devices');
    return response.data;
  },

  createDevice: async (device) => {
    const response = await api.post('/devices', device);
    return response.data;
  },

  deleteDevice: async (deviceId) => {
    await api.delete(`/devices/${deviceId}`);
  },

  rotateKey: async (deviceId) => {
    const response = await api.post(`/devices/${deviceId}/rotate-key`);
    return response.data;
  },
};

// Config API
export const configAPI = {
  getConfig: async () => {
    const response = await api.get('/config');
    return response.data;
  },

  updateConfig: async (key, value, description) => {
    const response = await api.put(`/config/${key}`, { value, description });
    return response.data;
  },
};

// Health API
export const healthAPI = {
  getHealth: async () => {
    const response = await api.get('/health');
    return response.data;
  },

  getReadiness: async () => {
    const response = await api.get('/ready');
    return response.data;
  },
};

// Daily Summaries API (GET)
export const summariesAPI = {
  getSummaries: async (params = {}) => {
    const response = await api.get('/summaries', { params });
    return response.data;
  },

  getSummaryByDate: async (date) => {
    const response = await api.get(`/summaries/${date}`);
    return response.data;
  },
};

// Extensions API
export const extensionsAPI = {
  getExtensions: async () => {
    const response = await api.get('/extensions');
    return response.data;
  },

  downloadExtension: async (extensionId) => {
    const response = await api.get(`/client/download/${extensionId}`, {
      responseType: 'blob'
    });
    return response.data;
  },

  uploadExtension: async (file) => {
    const formData = new FormData();
    formData.append('file', file);
    const response = await api.post('/extensions/upload', formData, {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    });
    return response.data;
  },
};

export const sourcesAPI = {
  list: async () => (await api.get('/sources')).data,
  create: async (source) => (await api.post('/sources', source)).data,
  update: async (id, changes) => (await api.patch(`/sources/${id}`, changes)).data,
  sync: async (id) => (await api.post(`/sources/${id}/sync`)).data,
  disconnect: async (id) => api.delete(`/sources/${id}`),
  // OAuth broker (megaloop Q/AA): the browser is sent to the provider
  // and returns to the API's GET callback, which stores tokens as
  // secrets. No token, secret, or cron is ever typed into the web UI
  // on the normal path.
  oauthStart: async (id) => {
    const base = new URL(api.defaults.baseURL, window.location.origin);
    const redirectUri = new URL(
      `${base.pathname.replace(/\/$/, '')}/sources/${id}/oauth/callback`,
      base.origin,
    ).toString();
    return (await api.post(`/sources/${id}/oauth/start`, {
      redirect_uri: redirectUri,
    })).data;
  },
  oauthStatus: async (id) => (await api.get(`/sources/${id}/oauth/status`)).data,
  rawBoundary: async (id) => (await api.get(`/sources/${id}/raw-boundary`)).data,
  setRawBoundary: async (id, body) => (await api.put(`/sources/${id}/raw-boundary`, body)).data,
  // CQ quarantine repair: redacted-shape inspect, local mapping
  // proposal, owner ratification, exactly-once replay, drift status.
  quarantine: async (id) => (
    await api.get(`/sources/${id}/raw-boundary/quarantine`)).data,
  proposeMapping: async (id, body) => (
    await api.post(`/sources/${id}/raw-boundary/quarantine/propose`, body)).data,
  ratifyMapping: async (id, proposalId) => (await api.post(
    `/sources/${id}/raw-boundary/quarantine/proposals/${proposalId}/ratify`,
    { confirm: true })).data,
  rejectMapping: async (id, proposalId) => (await api.post(
    `/sources/${id}/raw-boundary/quarantine/proposals/${proposalId}/reject`,
    {})).data,
  replayQuarantine: async (id, shapeFingerprint) => (await api.post(
    `/sources/${id}/raw-boundary/quarantine/replay`,
    shapeFingerprint ? { shape_fingerprint: shapeFingerprint } : {})).data,
  dismissQuarantine: async (id, shapeFingerprint) => (await api.post(
    `/sources/${id}/raw-boundary/quarantine/dismiss`,
    { shape_fingerprint: shapeFingerprint })).data,
  ackDrift: async (id) => (
    await api.post(`/sources/${id}/raw-boundary/quarantine/drift/ack`, {})).data,
  oauthRevoke: async (id) => (await api.post(`/sources/${id}/oauth/revoke`)).data,
  // Bring-your-own OAuth client only (self-hosted Gmail/Spotify):
  // the id is public config, the secret goes to the secrets endpoint.
  setSecret: async (id, key, value) => {
    await api.put(`/sources/${id}/secrets/${key}`, { value });
  },
};

// Subject partitions (megaloop Y): people/clients whose records are
// walled off from the owner's own. Consent is recorded, never assumed.
export const subjectsAPI = {
  list: async () => (await api.get('/subjects')).data,
  create: async (subject) => (await api.post('/subjects', subject)).data,
  recordConsent: async (id, basis, note = null) => (
    await api.post(`/subjects/${id}/consent`, { basis, note })
  ).data,
  revokeConsent: async (id) => (await api.post(`/subjects/${id}/revoke-consent`)).data,
  end: async (id, reason = null) => (
    await api.post(`/subjects/${id}/end`, { reason })
  ).data,
  exportZip: async (id, stepUpPassword, exportPassphrase) => (await api.get(
    `/subjects/${id}/export`,
    {
      responseType: 'blob',
      headers: {
        'X-LifeLog-Step-Up-Password': stepUpPassword,
        ...(exportPassphrase ? { 'X-LifeLog-Export-Passphrase': exportPassphrase } : {}),
      },
    },
  )).data,
  erase: async (id, stepUpPassword) => (await api.delete(
    `/subjects/${id}/partition`,
    { headers: { 'X-LifeLog-Step-Up-Password': stepUpPassword } },
  )).data,
};

export const lifeAreasAPI = {
  list: async () => (await api.get('/life-areas')).data,
  templates: async () => (await api.get('/life-area-templates')).data,
  create: async (area) => (await api.post('/life-areas', area)).data,
  update: async (id, changes) => (await api.patch(`/life-areas/${id}`, changes)).data,
  memories: async (id) => (await api.get(`/life-areas/${id}/memories`)).data,
};

export const inboxAPI = {
  list: async (status = 'pending') => (await api.get('/inbox', { params: { status } })).data,
  decide: async (id, decision, value = {}) => (
    await api.post(`/inbox/${id}/decision`, { decision, value })
  ).data,
  bulkAccept: async (body = {}) => (await api.post('/inbox/bulk-accept', body)).data,
};

export const capturesAPI = {
  list: async () => (await api.get('/captures')).data,
  get: async (id) => (await api.get(`/captures/${id}`)).data,
  createNote: async (note) => (await api.post('/captures/notes', note)).data,
  clip: async (payload) => (await api.post('/captures/clip', payload)).data,
  setBriefVisibility: async (id, suppressFromBrief) => (
    await api.patch(`/captures/${id}/brief-visibility`, { suppress_from_brief: suppressFromBrief })
  ).data,
  createFiles: async ({ files, kind, intent, caption, contextHints, lifeAreaIds = [], privacy = {}, idempotencyKey, capturedAt }) => {
    const form = new FormData();
    form.append('kind', kind);
    form.append('timezone', Intl.DateTimeFormat().resolvedOptions().timeZone);
    if (caption?.trim()) form.append('caption', caption);
    if (idempotencyKey) form.append('idempotency_key', idempotencyKey);
    form.append('captured_at', capturedAt || new Date().toISOString());
    if (intent) form.append('intent', intent);
    if (contextHints) form.append('context_hints', JSON.stringify(contextHints));
    form.append('life_area_ids', JSON.stringify(lifeAreaIds));
    form.append('privacy', JSON.stringify(privacy));
    files.forEach((file) => form.append('files', file));
    return (await api.post('/captures', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })).data;
  },
  retry: async (id) => (await api.post(`/captures/${id}/retry`)).data,
  updatePrivacy: async (id, value) => (await api.patch(`/captures/${id}/privacy`, value)).data,
  delete: async (id) => api.delete(`/captures/${id}`),
  export: async (id) => (await api.get(`/captures/${id}/export`, { responseType: 'blob' })).data,
  correctAttribution: async (id, value) => (
    await api.patch(`/captures/${id}/attribution`, value)
  ).data,
  confirmClassification: async (id, label) => (
    await api.post(`/captures/${id}/classification`, { label })
  ).data,
};

export const schoolAPI = {
  dashboard: async () => (await api.get('/school/today')).data,
  readiness: async () => (await api.get('/school/readiness')).data,
  terms: async () => (await api.get('/school/terms')).data,
  setup: async (term) => (await api.post('/school/setup', term)).data,
  courses: async (termId = null) => (
    await api.get('/school/courses', { params: termId ? { term_id: termId } : {} })
  ).data,
  courseDetail: async (id) => (await api.get(`/school/courses/${id}`)).data,
  createCourse: async (course) => (await api.post('/school/courses', course)).data,
  createMeetingPattern: async (courseId, pattern) => (
    await api.post(`/school/courses/${courseId}/meeting-patterns`, pattern)
  ).data,
  meetings: async (params = {}) => (await api.get('/school/meetings', { params })).data,
  meetingDetail: async (id) => (await api.get(`/school/meetings/${id}`)).data,
  downloadFile: async (id) => (await api.get(`/files/${id}/download`, { responseType: 'blob' })).data,
  createMeeting: async (meeting) => (await api.post('/school/meetings', meeting)).data,
  work: async (params = {}) => (await api.get('/school/work', { params })).data,
  workDetail: async (id) => (await api.get(`/school/work/${id}`)).data,
  createWork: async (work) => (await api.post('/school/work', work)).data,
  workload: async (areaId = null) => (await api.get('/workload', { params: areaId ? { area_id: areaId } : {} })).data,
  outcome: async (workId, value) => (await api.post(`/school/work/${workId}/outcome`, value)).data,
  submissionState: async (workId, state) => (
    await api.post(`/school/work/${workId}/submission-state`, state)
  ).data,
  updateCommitment: async (commitmentId, changes) => (
    await api.patch(`/commitments/${commitmentId}`, changes)
  ).data,
  startFocus: async (value) => (await api.post('/focus/start', value)).data,
  finishFocus: async (id, value = { status: 'completed' }) => (
    await api.post(`/focus/${id}/finish`, value)
  ).data,
  plan: async (params = {}) => (await api.get('/plan', { params })).data,
  generatePlan: async (value) => (await api.post('/plan/generate', value)).data,
  updatePlanBlock: async (id, status) => (await api.patch(`/plan/${id}`, { status })).data,
  planningProfile: async () => (await api.get('/planning/profile')).data,
  savePlanningProfile: async (value) => (await api.put('/planning/profile', value)).data,
  breakdown: async (commitmentId) => (
    await api.get(`/commitments/${commitmentId}/breakdown`)
  ).data,
  addBreakdown: async (commitmentId, value) => (
    await api.post(`/commitments/${commitmentId}/breakdown`, value)
  ).data,
};

// Attention policy API
export const attentionAPI = {
  getPolicy: async () => (await api.get('/attention/policy')).data,
  savePolicy: async (value) => (await api.put('/attention/policy', value)).data,
};

// AI Chat API
export const aiChatAPI = {
  sendMessage: async ({
    message,
    history = [],
    lifeAreaId = null,
    timezone = 'UTC',
    conversationId = null,
    memoryMode = 'contribute',
    anchorId = null,
    anchorType = "memory_claim",
    requestId = null,
  }) => {
    const response = await api.post('/ai/chat', {
      message,
      life_area_id: lifeAreaId,
      history,
      timezone,
      conversation_id: conversationId,
      memory_mode: memoryMode,
      anchor_id: anchorId,
      anchor_type: anchorType,
      request_id: requestId,
    });
    return response.data;
  },

  setMemoryMode: async (conversationId, mode) => {
    const response = await api.patch(`/assistant/conversations/${conversationId}/memory`, {
      mode,
    });
    return response.data;
  },

  checkHealth: async () => {
    const response = await api.get('/ai/chat/health');
    return response.data;
  },
};

// Voice Ask API (CU2): push-to-talk transcript -> spoken cited answer.
// No life-area picker: whole-life ask, relevance inferred server-side.
export const voiceAPI = {
  ask: async (question) => (await api.post('/voice/ask', { question })).data,
};

// Scheduler API
export const schedulerAPI = {
  getJobs: async () => {
    const response = await api.get('/scheduler/jobs');
    return response.data;
  },
};

// Files API
export const filesAPI = {
  download: async (id) => (await api.get(`/files/${id}/download`, { responseType: 'blob' })).data,
  uploadFile: async (file, metadata = {}) => {
    const formData = new FormData();
    formData.append('file', file);
    if (metadata.category) formData.append('category', metadata.category);
    if (metadata.tags) formData.append('tags', metadata.tags);
    if (metadata.description) formData.append('description', metadata.description);
    
    const response = await api.post('/files/upload', formData, {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    });
    return response.data;
  },

  listFiles: async (params = {}) => {
    const response = await api.get('/files', { params });
    return response.data;
  },
  
  getFile: async (fileId) => {
    const response = await api.get(`/files/${fileId}`);
    return response.data;
  },
};

export default api;

// Shared personal workflows; no Life Area setup is required.
export const personalAPI = {
  activeFocus: async () => (await api.get('/focus/active')).data,
  startFocus: async (value) => (await api.post('/focus/start', value)).data,
  finishFocus: async (id, value) => (await api.post(`/focus/${id}/finish`, value)).data,

  keepMemory: async (id) => (await api.post(`/commitments/${id}/keep-memory`)).data,
  commitment: async (id) => (await api.get(`/commitments/${id}`)).data,
  breakdown: async (id) => (await api.get(`/commitments/${id}/breakdown`)).data,
  addBreakdown: async (id, value) => (await api.post(`/commitments/${id}/breakdown`, value)).data,
  progress: async (id, value) => (await api.post(`/commitments/${id}/progress`, value)).data,
  outcome: async (id, state) => (await api.post(`/commitments/${id}/outcome`, { state })).data,
  setReminder: async (id, payload) => (await api.patch(`/commitments/${id}/reminder`, payload)).data,
  // One tap on the reminder itself: too early / too late / never.
  // The server moves this reminder one step and learns from the tap.
  reminderFeedback: async (id, label) => (
    await api.post(`/commitments/${id}/reminder-feedback`, { label })
  ).data,
  reminderDefault: async () => (await api.get('/commitments/reminder-default')).data,
  saveReminderDefault: async (preset) => (await api.put('/commitments/reminder-default', {
    preset, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  })).data,
  actionPolicy: async () => (await api.get('/commitments/action-policy')).data,
  saveActionPolicy: async (mode) => (await api.put('/commitments/action-policy', { mode, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone })).data,

  features: async () => (await api.get('/features')).data,
  workload: async () => (await api.get('/workload')).data,
};

export const historyAPI = {
  list: async (params) => (await api.get('/history', { params })).data,
  time: async (params) => (await api.get('/history/time', { params })).data,
  day: async (params) => (await api.get('/intelligence/day', { params })).data,
};

export const clientGrantsAPI = {
  list: async () => (await api.get('/clients/grants')).data,
  // Whole-life grants require step-up password confirmation; it travels
  // in a header, never in the grant payload.
  create: async ({ stepUpPassword, ...payload }) => (await api.post(
    '/clients/grants',
    payload,
    stepUpPassword
      ? { headers: { 'X-LifeLog-Step-Up-Password': stepUpPassword } }
      : undefined,
  )).data,
  revoke: async (id) => {
    await api.delete(`/clients/grants/${id}`);
  },
};

export const lifemapAPI = {
  get: async () => (await api.get('/lifemap')).data,
  decide: async (structureId, decision, value = {}) => (
    await api.post(`/inference/structures/${structureId}/decision`, { decision, value })
  ).data,
};

export const pairingAPI = {
  create: async (payload) => (await api.post('/pairing/sessions', payload)).data,
  status: async (id) => (await api.get(`/pairing/sessions/${id}`)).data,
  approve: async (id, sas) => (await api.post(`/pairing/sessions/${id}/approve`, { sas })).data,
};

export const userContextAPI = {
  list: async (params = {}) => (await api.get('/assistant/context', { params })).data,
  markdown: async (areaId = null) => (
    await api.get('/assistant/context/markdown', {
      params: areaId ? { area_id: areaId } : {},
      responseType: 'text',
    })
  ).data,
  save: async (payload) => (await api.post('/assistant/context', payload)).data,
  remove: async (id) => {
    await api.delete(`/assistant/context/${id}`);
  },
};

export const accountAPI = {
  // Full export: step-up password + encrypted by default (CE).
  // The export passphrase encrypts the archive; it is never stored.
  exportZip: async (stepUpPassword, exportPassphrase) => (await api.get('/account/export', {
    responseType: 'blob',
    headers: {
      ...(stepUpPassword ? { 'X-LifeLog-Step-Up-Password': stepUpPassword } : {}),
      ...(exportPassphrase ? { 'X-LifeLog-Export-Passphrase': exportPassphrase } : {}),
    },
  })).data,
  egress: async () => (await api.get('/account/egress')).data,
};

export const experienceAPI = {
  questionLinks: async (captureId, areaId, kept = false) => (
    await api.get('/experience/question-links', { params: { capture_id: captureId, area_id: areaId, kept } })
  ).data,
  decideLink: async ({ question_id, kind, source_id, token }, choice, areaId) => (
    await api.post(`/experience/question-links/${question_id}`, { kind, source_id, token, choice }, { params: { area_id: areaId } })
  ).data,
  threads: async (params = {}) => (await api.get('/experience/threads', { params })).data,
  thread: async (id, areaId = null) => (await api.get(`/experience/threads/${id}`, { params: { area_id: areaId } })).data,
  selection: async (kind, id, areaId) => (
    await api.get(`/experience/selection/${kind}/${id}`, { params: { area_id: areaId } })
  ).data,
  separate: async (id, areaId) => (
    await api.post(`/experience/observations/${id}/separate`, null, { params: { area_id: areaId } })
  ).data,
  understanding: async (id, areaId = null) => (
    await api.get(`/experience/captures/${id}/understanding`, { params: { area_id: areaId } })
  ).data,
  conversations: async (offset = 0, home = false) => (await api.get('/experience/conversations', { params: { offset, home } })).data,
  conversation: async (id, before = null) => (
    await api.get(`/experience/conversations/${id}`, { params: { before } })
  ).data,
  search: async (query, areaId = null) => (
    await api.get('/search', { params: { q: query, life_area_id: areaId, include_graph: false, limit: 40 } })
  ).data,
};

// Any-life surface (cycle 4 impl V): personal day, shapes, open loops,
// attribution, subject walls, voice-ratify status. Mutations go to the
// original endpoints; this client only names them in one place.
// One ratification card over existing proposals (CI): school, timetable,
// roster, attribution, structures. Decisions route server-side to the
// owning lane; silence never ratifies.
export const ratificationAPI = {
  list: async () => (await api.get('/ratification/proposals')).data,
  decide: async (body) => (
    await api.post('/ratification/proposals/decision', body)
  ).data,
};

export const anylifeAPI = {
  surface: async () => (await api.get('/anylife/surface')).data,
  // Read a roster (pasted text or a saved photo's OCR) into a proposal;
  // applies nothing until the ratification card is answered Right.
  proposeRoster: async (body) => (
    await api.post('/anylife/roster/propose', body)
  ).data,
  scanShapeProposals: async (captureId = null) => (
    await api.post('/anylife/shape-proposals/scan',
      captureId ? { capture_id: captureId } : {})
  ).data,
  acceptShapeProposal: async (captureId, proposalKey) => (
    await api.post('/anylife/shape-proposals/accept',
      { capture_id: captureId, proposal_key: proposalKey })
  ).data,
};

export const personalDayAPI = {
  get: async () => (await api.get('/planning/personal-day')).data,
  // Ask LifeLog to infer an anchor. Proposing changes nothing.
  propose: async () => (await api.post('/planning/personal-day/propose')).data,
  // Empty body ratifies the stored proposal; a boundary_time corrects it.
  ratify: async (body = {}) => (await api.put('/planning/personal-day', {
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    ...body,
  })).data,
  clear: async () => (await api.delete('/planning/personal-day')).data,
};

export const openLoopsAPI = {
  list: async () => (await api.get('/open-loops')).data,
  ratify: async (id) => (await api.post(`/open-loops/${id}/ratify`)).data,
  drop: async (id, label = 'not_a_loop') => (
    await api.post(`/open-loops/${id}/drop`, { label })
  ).data,
  done: async (id, label = 'done') => (
    await api.post(`/open-loops/${id}/done`, { label })
  ).data,
  snooze: async (id, until) => (
    await api.post(`/open-loops/${id}/snooze`, { until })
  ).data,
  draft: async (id) => (await api.post(`/open-loops/${id}/draft`)).data,
  // Approve never sends; it returns the text for the owner to send.
  approveDraft: async (id) => (await api.post(`/open-loops/${id}/draft/approve`)).data,
};

// CC+DI model lanes: status plus owner ratification / per-lane switch.
// Env flags are operator overrides only; the owner decision lives here.
export const modelAPI = {
  status: async () => (await api.get('/model/status')).data,
  ratify: async (ratified) => (await api.post('/model/ratification', { ratified })).data,
  switchLane: async (lane, enabled) => (await api.post(`/model/lanes/${lane}/switch`, { enabled })).data,
};
