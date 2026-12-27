import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import Sources from './Sources';
import Settings from './Settings';
import ConnectedClientsTab from '../components/ConnectedClientsTab';
import {
  attentionAPI, clientGrantsAPI, configAPI, devicesAPI,
  extensionsAPI, healthAPI, lifeAreasAPI, personalAPI, schedulerAPI,
  sourcesAPI, subjectsAPI,
} from '../services/api';

// REAUDIT-c7 ranked 2/3/4: connect on the OAuth backend with no
// secrets/cron form, subject/grant UI with no Life-Area trap, and the
// reminder maze deleted in favour of learned timing.

vi.mock('../services/api', () => ({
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
  lifeAreasAPI: { list: vi.fn() },
  devicesAPI: { getDevices: vi.fn(), createDevice: vi.fn(), deleteDevice: vi.fn(), rotateKey: vi.fn() },
  configAPI: { getConfig: vi.fn() },
  healthAPI: { getHealth: vi.fn() },
  schedulerAPI: { getJobs: vi.fn() },
  attentionAPI: { getPolicy: vi.fn(), savePolicy: vi.fn() },
  personalAPI: {
    actionPolicy: vi.fn(), saveActionPolicy: vi.fn(),
    reminderDefault: vi.fn(), saveReminderDefault: vi.fn(),
  },
  accountAPI: { exportZip: vi.fn() },
  modelAPI: { status: vi.fn(async () => ({})) },
}));

function mount(node, entry = '/') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  sourcesAPI.list.mockResolvedValue([]);
  extensionsAPI.getExtensions.mockResolvedValue([
    { id: 'com.lifelog.calendar', is_active: true, config: { name: 'Calendar' } },
    { id: 'com.lifelog.gmail', is_active: true, config: { name: 'Gmail' } },
    { id: 'com.lifelog.spotify', is_active: true, config: { name: 'Spotify' } },
    { id: 'com.lifelog.classroom', is_active: true, config: { name: 'Google Classroom' } },
  ]);
  clientGrantsAPI.list.mockResolvedValue([]);
  lifeAreasAPI.list.mockResolvedValue([]);
  subjectsAPI.list.mockResolvedValue([]);
});

describe('source connect on the OAuth backend', () => {
  it('offers one Connect button per provider and no secrets or cron form', async () => {
    const assign = vi.fn();
    Object.defineProperty(window, 'location', {
      value: { ...window.location, assign }, writable: true,
    });
    sourcesAPI.create.mockResolvedValue({ id: 'conn-1' });
    sourcesAPI.oauthStart.mockResolvedValue({
      authorize_url: 'https://accounts.google.com/o/oauth2/v2/auth?x=1',
    });
    mount(<Sources />);
    const button = await screen.findByRole(
      'button', { name: 'Connect Google Calendar' });
    expect(screen.getByRole('button', { name: 'Connect Gmail' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Connect Spotify' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Connect Google Classroom' })).toBeTruthy();
    // The old form is gone: no refresh token, no cron, no area picker.
    expect(screen.queryByPlaceholderText(/refresh token/i)).toBeNull();
    expect(screen.queryByPlaceholderText(/cron/i)).toBeNull();
    expect(document.body.textContent).not.toMatch(/\*\/15/);

    await userEvent.click(button);
    expect(sourcesAPI.create).toHaveBeenCalledWith({
      extension_id: 'com.lifelog.calendar',
      name: 'Google Calendar',
      config: {},
      secrets: {},
    });
    expect(sourcesAPI.oauthStart).toHaveBeenCalledWith('conn-1');
    expect(assign).toHaveBeenCalledWith(
      'https://accounts.google.com/o/oauth2/v2/auth?x=1');
  });

  it('reveals the bring-your-own app only when the server has no client', async () => {
    sourcesAPI.list.mockResolvedValue([{
      id: 'conn-2', extension_id: 'com.lifelog.gmail', name: 'Gmail',
      status: 'active', is_active: true, config: {},
    }]);
    sourcesAPI.oauthStatus.mockResolvedValue({
      connected: false, needs_reconnect: true,
    });
    sourcesAPI.oauthStart
      .mockRejectedValueOnce({
        response: { data: { detail: 'no OAuth client for google_gmail' } },
      })
      .mockResolvedValue({ authorize_url: 'https://example.test/auth' });
    sourcesAPI.update.mockResolvedValue({});
    sourcesAPI.setSecret.mockResolvedValue(undefined);
    Object.defineProperty(window, 'location', {
      value: { ...window.location, assign: vi.fn() }, writable: true,
    });
    mount(<Sources />);
    await userEvent.click(await screen.findByRole(
      'button', { name: 'Reconnect Gmail' }));
    await screen.findByText(/no built-in sign-in app for Gmail/);
    await userEvent.type(
      screen.getByLabelText('Gmail app client ID'), 'my-app-id');
    await userEvent.type(
      screen.getByLabelText('Gmail app client secret'), 'my-app-secret');
    await userEvent.click(screen.getByRole(
      'button', { name: 'Reconnect Gmail' }));
    // Existing connection reused; id to public config, secret to the
    // secrets endpoint — never a refresh token typed by the owner.
    expect(sourcesAPI.create).not.toHaveBeenCalled();
    expect(sourcesAPI.update).toHaveBeenCalledWith('conn-2', {
      config: { oauth_client_id: 'my-app-id' },
    });
    expect(sourcesAPI.setSecret).toHaveBeenCalledWith(
      'conn-2', 'oauth_client_secret', 'my-app-secret');
    expect(sourcesAPI.oauthStart).toHaveBeenCalledTimes(2);
  });
});

describe('subject and grant UI', () => {
  it('creates a person with recorded permission and grants by person, no Life Area', async () => {
    const baby = {
      id: 'subj-1', slug: 'baby', display_name: 'Baby', kind: 'household',
      consent_status: 'granted', consent_basis: 'guardian', ended_at: null,
      counts: { captures: 3 },
    };
    subjectsAPI.list
      .mockResolvedValueOnce([])
      .mockResolvedValue([baby]);
    subjectsAPI.create.mockResolvedValue(baby);
    clientGrantsAPI.create.mockResolvedValue({
      grant: { id: 'g1', name: 'Baby app' }, token: 'llg_x',
      mcp_url: 'http://127.0.0.1:8000/api/v1/mcp',
    });
    mount(<ConnectedClientsTab />);
    await screen.findByText(/Only you so far/);
    // No create-a-Life-Area trap anywhere on the consent surface.
    expect(document.body.textContent).not.toMatch(/create a Life Area/i);

    await userEvent.click(screen.getByText(/Someone missing\? Add them yourself/));
    await userEvent.type(screen.getByLabelText(/Their name/), 'Baby');
    await userEvent.selectOptions(
      screen.getByLabelText(/Why LifeLog may keep/),
      'guardian');
    await userEvent.click(screen.getByRole('button', { name: 'Add person' }));
    expect(subjectsAPI.create).toHaveBeenCalledWith({
      display_name: 'Baby', kind: 'household',
      consent_basis: 'guardian', consent_note: null,
    });
    await screen.findByText(/Permission recorded/);

    await userEvent.type(screen.getByLabelText('App or device name'), 'Baby app');
    await userEvent.click(screen.getByLabelText(/One person I keep records for/));
    await userEvent.click(await screen.findByLabelText('Baby'));
    await userEvent.click(screen.getByRole('button', { name: /Allow access/i }));
    expect(clientGrantsAPI.create).toHaveBeenCalledWith({
      name: 'Baby app',
      client_type: 'mcp',
      scope_all_areas: false,
      area_ids: [],
      subject_ids: ['subj-1'],
      scope_all_subjects: false,
      capabilities: ['read'],
      expires_in_days: 30,
    });
  });

  it('ends a partition through the bereavement path and keeps export available', async () => {
    const client = {
      id: 'subj-2', slug: 'client-a', display_name: 'Client A', kind: 'client',
      consent_status: 'granted', consent_basis: 'contract', ended_at: null,
      counts: {},
    };
    subjectsAPI.list.mockResolvedValue([client]);
    subjectsAPI.end.mockResolvedValue({ subject: client });
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    mount(<ConnectedClientsTab />);
    await userEvent.click(await screen.findByRole(
      'button', { name: 'This has ended' }));
    expect(subjectsAPI.end).toHaveBeenCalledWith('subj-2', null);
    await screen.findByText(/sealed\. Export or erase it whenever/);
    expect(screen.getByRole('button', { name: 'Export their records' })).toBeTruthy();
  });
});

describe('reminder maze deleted', () => {
  it('Settings explains learned timing with no preset list or prose DSL', async () => {
    devicesAPI.getDevices.mockResolvedValue([]);
    configAPI.getConfig.mockResolvedValue([]);
    healthAPI.getHealth.mockResolvedValue({ status: 'ok' });
    schedulerAPI.getJobs.mockResolvedValue([]);
    attentionAPI.getPolicy.mockResolvedValue({
      level: 'digest', digest_hour: 18,
      explicit_reminders: 'Explicit reminders keep their timing.',
    });
    personalAPI.actionPolicy.mockResolvedValue({ mode: 'automatic' });
    personalAPI.reminderDefault.mockResolvedValue({
      preset: 'standard', preset_chosen: false, learned_applies: true,
      learned: { lead_days: 1, local_time: '19:00', sample_count: 6 },
    });
    mount(<Settings />, '/settings?tab=attention');
    await screen.findByText(/From your habits,/);
    expect(screen.getByText(/nothing to configure here/)).toBeTruthy();
    expect(document.body.textContent).not.toMatch(/Follow matching instructions/);
    expect(screen.queryByLabelText(/Remind me about new deadlines/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/Whenever I borrow something/);
    // Policy/attention are plain sentences now, corrections one tap
    // inside a disclosure — no selects to define behaviour with.
    expect(document.querySelectorAll('select')).toHaveLength(0);
    expect(screen.getByText(/appears in Things to do on its own/)).toBeTruthy();
    expect(screen.getByText(/one calm daily summary/)).toBeTruthy();
  });

  it('a chosen fixed timing can be handed back to learning', async () => {
    devicesAPI.getDevices.mockResolvedValue([]);
    configAPI.getConfig.mockResolvedValue([]);
    healthAPI.getHealth.mockResolvedValue({ status: 'ok' });
    schedulerAPI.getJobs.mockResolvedValue([]);
    attentionAPI.getPolicy.mockResolvedValue({
      level: 'digest', digest_hour: 18, explicit_reminders: '',
    });
    personalAPI.actionPolicy.mockResolvedValue({ mode: 'automatic' });
    personalAPI.reminderDefault.mockResolvedValue({
      preset: 'previous_evening', preset_chosen: true,
      learned: null, learned_applies: false,
    });
    personalAPI.saveReminderDefault.mockResolvedValue({
      preset: 'standard', preset_chosen: false,
      learned: null, learned_applies: false,
    });
    mount(<Settings />, '/settings?tab=attention');
    await userEvent.click(await screen.findByRole(
      'button', { name: 'Learn from my habits instead' }));
    expect(personalAPI.saveReminderDefault).toHaveBeenCalledWith('learned');
  });
});
