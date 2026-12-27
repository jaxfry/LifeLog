// CW (REAUDIT-c16 ranked #4/#5): the More drawer is a short plain-words
// list with grouped disclosures instead of 13–14 peer destinations, the
// developer checkbox lives only in Settings, and capture is one hero
// (say / photograph / type) with no Remember-vs-Talk fork up front.
// Every old route stays reachable; deep links land with their group open.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { AuthProvider } from '../contexts/AuthContext';
import Layout from './Layout';
import CaptureComposer from './CaptureComposer';
import Settings from '../pages/Settings';
import {
  attentionAPI, capturesAPI, clientGrantsAPI, experienceAPI,
  lifeAreasAPI, personalAPI, subjectsAPI,
} from '../services/api';

vi.mock('../services/api', () => ({
  personalAPI: {
    features: vi.fn(), actionPolicy: vi.fn(), reminderDefault: vi.fn(),
    saveReminderDefault: vi.fn(), saveActionPolicy: vi.fn(),
  },
  capturesAPI: { createNote: vi.fn(), createFiles: vi.fn(), get: vi.fn() },
  experienceAPI: { questionLinks: vi.fn(), understanding: vi.fn() },
  attentionAPI: { getPolicy: vi.fn(), savePolicy: vi.fn() },
  devicesAPI: { getDevices: vi.fn(), createDevice: vi.fn(), deleteDevice: vi.fn(), rotateKey: vi.fn() },
  configAPI: { getConfig: vi.fn() },
  healthAPI: { getHealth: vi.fn() },
  schedulerAPI: { getJobs: vi.fn() },
  accountAPI: { exportZip: vi.fn() },
  modelAPI: { status: vi.fn() },
  clientGrantsAPI: { list: vi.fn(), create: vi.fn(), revoke: vi.fn() },
  subjectsAPI: { list: vi.fn(), create: vi.fn(), recordConsent: vi.fn(), revokeConsent: vi.fn(), end: vi.fn(), exportZip: vi.fn(), erase: vi.fn() },
  lifeAreasAPI: { list: vi.fn() },
}));

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  window.localStorage.clear();
  window.matchMedia = () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() });
  personalAPI.features.mockResolvedValue({ school: true });
  personalAPI.actionPolicy.mockResolvedValue({ mode: 'automatic' });
  personalAPI.reminderDefault.mockResolvedValue({ preset_chosen: false, learned_applies: false, learned: null });
  attentionAPI.getPolicy.mockResolvedValue({ level: 'digest', digest_hour: 18, explicit_reminders: '' });
  clientGrantsAPI.list.mockResolvedValue([]);
  subjectsAPI.list.mockResolvedValue([]);
  lifeAreasAPI.list.mockResolvedValue([]);
  capturesAPI.get.mockResolvedValue({ processing: { understanding: 'ready' }, capture: {} });
  experienceAPI.questionLinks.mockResolvedValue({ items: [] });
  experienceAPI.understanding.mockResolvedValue({ available: true, items: [], work: [], reviews: [], has_more: false });
});

function view(node, entry = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={[entry]}>
          <Routes><Route path="*" element={node} /></Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

describe('More drawer diet', () => {
  it('is a short plain-words list; every old destination keeps its route', async () => {
    const user = userEvent.setup();
    view(<Layout><p>page</p></Layout>);
    // Four primary doors unchanged.
    for (const name of ['Today', 'Capture', 'Ask LifeLog', 'Things to do']) {
      expect(screen.getByRole('link', { name })).toBeTruthy();
    }
    // No ontology labels, no developer checkbox for everyone.
    expect(screen.queryByText(/Your day & loops|Life Areas|Connected Apps|Your Data|Sources/)).toBeNull();
    expect(screen.queryByLabelText(/Developer tools/)).toBeNull();
    expect(screen.queryByRole('link', { name: 'Analytics' })).toBeNull();

    await user.click(screen.getByText('More'));
    await screen.findByRole('link', { name: 'School' });
    // Peer rows inside More: 4 direct + 2 groups + Settings = 7, not 14.
    const more = screen.getByText('More').closest('details');
    const peerRows = [...more.children].filter(el => el.tagName !== 'SUMMARY');
    expect(peerRows.length).toBe(7);
    for (const name of ['Memories', 'Inbox', 'Your day', 'School', 'Settings']) {
      expect(screen.getByRole('link', { name })).toBeTruthy();
    }

    await user.click(screen.getByText('Look back'));
    await user.click(screen.getByText('Your data & connections'));
    const expected = {
      'Find a memory': '/search',
      'Your timeline': '/timeline',
      'Your life, so far': '/life-map',
      'Where this comes from': '/sources',
      'Apps that can see this': '/settings?tab=clients',
      'Your files': '/files',
      'Phones & devices': '/devices',
      'Parts of your life': '/life-areas',
      'Download your data': '/settings?tab=ownership',
      'Your day': '/any-life',
      Memories: '/memory',
      Inbox: '/inbox',
      School: '/school',
      Settings: '/settings',
    };
    for (const [name, href] of Object.entries(expected)) {
      expect(screen.getByRole('link', { name }).getAttribute('href')).toBe(href);
    }
  });

  it('a deep link lands with More and its group open, page marked current', async () => {
    view(<Layout><p>files page</p></Layout>, '/files');
    const link = await screen.findByRole('link', { name: 'Your files' });
    expect(link.getAttribute('aria-current')).toBe('page');
    expect(screen.getByText('More').closest('details').open).toBe(true);
    expect(screen.getByText('Your data & connections').closest('details').open).toBe(true);
    expect(screen.getByText('Look back').closest('details').open).toBe(false);
  });

  it('developer tools appear in the drawer only once switched on in Settings', async () => {
    const user = userEvent.setup();
    view(<Layout><Settings /></Layout>, '/settings');
    const toggle = await screen.findByLabelText(/Developer tools/);
    expect(toggle.checked).toBe(false);
    expect(screen.queryByRole('button', { name: /^System$/ })).toBeNull();
    await user.click(toggle);
    expect(window.localStorage.getItem('lifelog:developer')).toBe('1');
    // Same-tab sync: System tab and drawer group appear without reload.
    expect(await screen.findByRole('button', { name: /^System$/ })).toBeTruthy();
    expect(screen.getByText('Developer tools', { selector: 'summary' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Analytics' })).toBeTruthy();
    await user.click(toggle);
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Analytics' })).toBeNull());
    expect(window.localStorage.getItem('lifelog:developer')).toBe('0');
  });
});

describe('one hero capture, no fork', () => {
  it('offers say / photograph / type in one card with a single save', async () => {
    const user = userEvent.setup();
    capturesAPI.createNote.mockResolvedValue({ capture: { id: 'n1' } });
    view(<CaptureComposer today hero />);
    expect(screen.getByText(/say it, photograph it, or type it below/)).toBeTruthy();
    expect(screen.getByRole('button', { name: /Photograph it/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Say it/ })).toBeTruthy();
    const box = screen.getByLabelText('Add something to your life log');
    await user.type(box, 'Dentist moved to Thursday');
    // Typing never summons a fork or an explanation paragraph.
    expect(screen.queryByText(/Talk it through opens/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Talk it through' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Talk it through' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByText('Saved to your life log');
    // Talk is a receipt action now, carrying the saved words.
    const talk = screen.getByRole('link', { name: 'Talk it through' });
    expect(talk.getAttribute('href')).toBe('/ai-insights?new=1');
  });

  it('photographing with typed words keeps them as the caption instead of dropping them', async () => {
    const user = userEvent.setup();
    capturesAPI.createFiles.mockResolvedValue({ capture: { id: 'p1' } });
    const { container } = view(<CaptureComposer today hero />);
    await user.type(screen.getByLabelText('Add something to your life log'), 'Fridge door rota');
    const photo = new File(['jpg'], 'rota.jpg', { type: 'image/jpeg' });
    await user.upload(container.querySelector('input[capture="environment"]'), photo);
    // Staged, not silently saved without the words.
    expect(capturesAPI.createFiles).not.toHaveBeenCalled();
    expect(await screen.findByText('rota.jpg')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Remember' }));
    await waitFor(() => expect(capturesAPI.createFiles).toHaveBeenCalledTimes(1));
    expect(capturesAPI.createFiles.mock.calls[0][0]).toMatchObject({
      kind: 'photo', files: [photo], caption: 'Fridge door rota',
    });
  });
});
