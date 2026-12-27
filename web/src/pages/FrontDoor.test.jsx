import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, configure, render, screen, waitFor } from '@testing-library/react';

configure({ asyncUtilTimeout: 15000 });
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import Dashboard from './Dashboard';
import MemorySearch from './MemorySearch';
import Settings from './Settings';
import Sources from './Sources';
import Login from './Login';
import {
  attentionAPI, authAPI, configAPI, devicesAPI, experienceAPI,
  extensionsAPI, healthAPI, historyAPI, lifemapAPI, personalAPI, ratificationAPI,
  schedulerAPI, sourcesAPI, summariesAPI, timelineAPI,
} from '../services/api';

// REAUDIT-c11 front-door burns: system health is not user UI (24),
// suggested start acts in place (28), search as he types (29),
// source-connect leftovers gone (11), first-10-minutes door (27/17).

vi.mock('../contexts/useAuth', () => ({
  useAuth: () => ({ login: vi.fn() }),
}));

vi.mock('../services/api', () => ({
  authAPI: { signupStatus: vi.fn(), recoveryCodesStatus: vi.fn(), regenerateRecoveryCodes: vi.fn() },
  personalAPI: {
    workload: vi.fn(), features: vi.fn(), activeFocus: vi.fn(),
    startFocus: vi.fn(), progress: vi.fn(), outcome: vi.fn(),
    actionPolicy: vi.fn(), saveActionPolicy: vi.fn(),
    reminderDefault: vi.fn(), saveReminderDefault: vi.fn(),
    keepMemory: vi.fn(),
  },
  capturesAPI: { list: vi.fn(), createNote: vi.fn(), createFiles: vi.fn(), get: vi.fn() },
  experienceAPI: {
    questionLinks: vi.fn(), decideLink: vi.fn(), threads: vi.fn(),
    conversations: vi.fn(), understanding: vi.fn(), search: vi.fn(),
  },
  historyAPI: { list: vi.fn(), time: vi.fn() },
  timelineAPI: { getTimeline: vi.fn() },
  summariesAPI: { getSummaryByDate: vi.fn() },
  lifeAreasAPI: { list: vi.fn() },
  lifemapAPI: { get: vi.fn(), decide: vi.fn() },
  ratificationAPI: { list: vi.fn(), decide: vi.fn() },
  anylifeAPI: { surface: vi.fn(), proposeRoster: vi.fn() },
  sourcesAPI: {
    list: vi.fn(), create: vi.fn(), update: vi.fn(), sync: vi.fn(),
    disconnect: vi.fn(), oauthStart: vi.fn(), oauthStatus: vi.fn(),
    oauthRevoke: vi.fn(), setSecret: vi.fn(),
  },
  extensionsAPI: { getExtensions: vi.fn() },
  clientGrantsAPI: { list: vi.fn(), create: vi.fn(), revoke: vi.fn() },
  subjectsAPI: {
    list: vi.fn(), create: vi.fn(), recordConsent: vi.fn(),
    revokeConsent: vi.fn(), end: vi.fn(), exportZip: vi.fn(), erase: vi.fn(),
  },
  devicesAPI: {
    getDevices: vi.fn(), createDevice: vi.fn(),
    deleteDevice: vi.fn(), rotateKey: vi.fn(),
  },
  configAPI: { getConfig: vi.fn() },
  healthAPI: { getHealth: vi.fn() },
  schedulerAPI: { getJobs: vi.fn() },
  attentionAPI: { getPolicy: vi.fn(), savePolicy: vi.fn() },
  accountAPI: { exportZip: vi.fn() },
  modelAPI: { status: vi.fn(async () => ({})) },
}));

function mount(node, entry = '/') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes><Route path="*" element={node} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  window.localStorage.removeItem('lifelog:developer');
  authAPI.signupStatus.mockResolvedValue({ signup_open: true });
  authAPI.recoveryCodesStatus.mockResolvedValue({ recovery_codes_remaining: 8 });
  personalAPI.workload.mockResolvedValue({
    items: [], next_action: null, calendar_today: [],
  });
  experienceAPI.questionLinks.mockResolvedValue({ items: [] });
  experienceAPI.threads.mockResolvedValue({ items: [] });
  experienceAPI.conversations.mockResolvedValue({ items: [], next_offset: null });
  experienceAPI.search.mockResolvedValue({ hits: [] });
  historyAPI.list.mockResolvedValue({ items: [], next_cursor: null });
  historyAPI.time.mockResolvedValue({
    total_seconds: 0, observation_count: 0, groups: [],
  });
  timelineAPI.getTimeline.mockResolvedValue([]);
  summariesAPI.getSummaryByDate.mockResolvedValue(null);
  lifemapAPI.get.mockResolvedValue({ proposals: [] });
  ratificationAPI.list.mockResolvedValue({ proposals: [] });
  sourcesAPI.list.mockResolvedValue([]);
  extensionsAPI.getExtensions.mockResolvedValue([
    { id: 'com.lifelog.calendar', is_active: true },
    { id: 'com.lifelog.gmail', is_active: true },
    { id: 'com.lifelog.spotify', is_active: true },
    { id: 'com.lifelog.classroom', is_active: true },
  ]);
});

describe('first 10 minutes', () => {
  it('empty Today offers the calendar/mail connect gift, not homework', async () => {
    mount(<Dashboard />);
    const link = await screen.findByRole(
      'link', { name: /Connect your calendar or mail/ });
    expect(link.getAttribute('href')).toBe('/sources');
    expect(screen.getByText(/learn your days from what's already there/))
      .toBeTruthy();
  });

  it('login says what LifeLog is and lets password managers in', async () => {
    mount(<Login />, '/login');
    expect(screen.getByText(/Photograph or say the things/)).toBeTruthy();
    // CX: self-serve creation (server says open) + recovery doors,
    // no pre-made-account dead end.
    expect(await screen.findByRole('link', { name: /Create your own/ })).toBeTruthy();
    expect(screen.getByRole('link', { name: /Forgot your password/ })).toBeTruthy();
    expect(screen.getByLabelText('Username').getAttribute('autocomplete'))
      .toBe('username');
    expect(screen.getByLabelText('Password').getAttribute('autocomplete'))
      .toBe('current-password');
  });
});

describe('suggested start acts in place (item 28)', () => {
  it('Start now / Done work from the Today card, no task-page hop', async () => {
    personalAPI.workload.mockResolvedValue({
      items: [{ id: 't1', title: 'Physics problem set', status: 'planned' }],
      next_action: {
        commitment_id: 't1', title: 'Physics problem set',
        reason: 'Due Friday.',
        step: { grounded: true, title: 'Open the problem set' },
      },
      calendar_today: [],
    });
    personalAPI.startFocus.mockResolvedValue({ id: 'f1' });
    personalAPI.outcome.mockResolvedValue({});
    mount(<Dashboard />);
    await userEvent.click(await screen.findByRole(
      'button', { name: 'Start now' }));
    expect(personalAPI.startFocus).toHaveBeenCalledWith(
      { commitment_id: 't1', planned_minutes: null });
    await screen.findByText(/Started\. Finish whenever/);
    await userEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(personalAPI.outcome).toHaveBeenCalledWith('t1', 'finished');
  });
});

describe('search as he types (item 29)', () => {
  it('Today search shows live results without pressing Search', async () => {
    experienceAPI.search.mockResolvedValue({
      hits: [{
        source_type: 'capture', source_id: 'c1',
        title: 'Spare key', content: 'Spare key is in the tea tin.',
      }],
    });
    mount(<Dashboard />);
    await userEvent.type(
      await screen.findByLabelText('Search your life'), 'spare key');
    expect(await screen.findByText('Spare key')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Search' })).toBeNull();
  });

  it('Find a memory searches on typing, no submit button', async () => {
    experienceAPI.search.mockResolvedValue({
      hits: [{
        source_type: 'capture', source_id: 'c1',
        title: 'Passport', content: 'Passport in the desk drawer.',
      }],
    });
    mount(<MemorySearch />, '/search');
    await userEvent.type(screen.getByLabelText('Search your life'), 'passport');
    expect(await screen.findByText('Passport')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Search' })).toBeNull();
  });
});

describe('system health is not user UI (item 24)', () => {
  it('Settings has no System tab and fetches no ops data by default', async () => {
    devicesAPI.getDevices.mockResolvedValue([]);
    attentionAPI.getPolicy.mockResolvedValue({
      level: 'digest', digest_hour: 18, explicit_reminders: '',
    });
    personalAPI.actionPolicy.mockResolvedValue({ mode: 'automatic' });
    personalAPI.reminderDefault.mockResolvedValue({
      preset_chosen: false, learned_applies: false, learned: null,
    });
    mount(<Settings />, '/settings?tab=health');
    await screen.findByRole('button', { name: /Apps that can see this/ });
    expect(screen.queryByRole('button', { name: /^System$/ })).toBeNull();
    expect(document.body.textContent).not.toMatch(/System Health|Scheduler/);
    await waitFor(() => expect(healthAPI.getHealth).not.toHaveBeenCalled());
    expect(configAPI.getConfig).not.toHaveBeenCalled();
    expect(schedulerAPI.getJobs).not.toHaveBeenCalled();
  });
});

describe('source-connect leftovers (item 11)', () => {
  it('no own-app credential fields until self-hosting is chosen', async () => {
    mount(<Sources />, '/sources');
    await screen.findByRole('button', { name: 'Connect Gmail' });
    expect(screen.queryByLabelText(/app client ID/)).toBeNull();
    expect(screen.queryByLabelText(/app client secret/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/Your sources/);
  });

  it('a connected provider appears once, with its actions on the card', async () => {
    sourcesAPI.list.mockResolvedValue([{
      id: 'conn-1', extension_id: 'com.lifelog.gmail', name: 'Gmail',
      status: 'active', is_active: true, config: {},
      last_sync_completed_at: '2026-12-26T10:00:00Z',
    }]);
    sourcesAPI.oauthStatus.mockResolvedValue({
      connected: true, needs_reconnect: false,
    });
    mount(<Sources />, '/sources');
    await screen.findByText('Connected');
    expect(screen.getAllByRole('heading', { name: 'Gmail' })).toHaveLength(1);
    expect(screen.getByRole('button', { name: /Disconnect/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Pause/ })).toBeTruthy();
  });
});
