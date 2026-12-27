import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import ConnectedClientsTab from '../components/ConnectedClientsTab';
import LifeMap from './LifeMap';
import AIInsights from './AIInsights';
import CaptureDetail from './CaptureDetail';
import Inbox from './Inbox';
import {
  aiChatAPI,
  capturesAPI,
  clientGrantsAPI,
  subjectsAPI,
  experienceAPI,
  inboxAPI,
  lifeAreasAPI,
  lifemapAPI,
  userContextAPI,
} from '../services/api';

vi.mock('../services/api', () => ({
  clientGrantsAPI: { list: vi.fn(), create: vi.fn(), revoke: vi.fn() },
  subjectsAPI: {
    list: vi.fn(), create: vi.fn(), recordConsent: vi.fn(),
    revokeConsent: vi.fn(), end: vi.fn(), exportZip: vi.fn(), erase: vi.fn(),
  },
  userContextAPI: { list: vi.fn(), markdown: vi.fn(), save: vi.fn(), remove: vi.fn() },
  lifeAreasAPI: { list: vi.fn() },
  lifemapAPI: { get: vi.fn(), decide: vi.fn() },
  inboxAPI: { list: vi.fn(), decide: vi.fn() },
  capturesAPI: { get: vi.fn(), retry: vi.fn(), setBriefVisibility: vi.fn() },
  filesAPI: { download: vi.fn() },
  experienceAPI: {
    conversations: vi.fn(),
    conversation: vi.fn(),
    selection: vi.fn(),
    thread: vi.fn(),
    understanding: vi.fn(),
    questionLinks: vi.fn(),
  },
  aiChatAPI: { checkHealth: vi.fn(), sendMessage: vi.fn(), setMemoryMode: vi.fn() },
}));

function mount(node, initialEntries = ['/']) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={initialEntries}>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(cleanup);

beforeEach(() => {
  vi.clearAllMocks();
  lifeAreasAPI.list.mockResolvedValue([{ id: 'area-1', name: 'Family' }]);
  subjectsAPI.list.mockResolvedValue([]);
});

describe('Connected Apps permissions UI', () => {
  it('grants scoped app access in plain English, tucks MCP config behind disclosure, and revokes', async () => {
    clientGrantsAPI.list
      .mockResolvedValueOnce([])
      .mockResolvedValue([
        {
          id: 'grant-1',
          name: 'Solace',
          client_type: 'mcp',
          token_prefix: 'llg_abcdef12',
          scope_all_areas: false,
          area_ids: ['area-1'],
          capabilities: ['read', 'propose'],
          is_active: true,
          expires_at: null,
          revoked_at: null,
          last_used_at: null,
          use_count: 0,
          created_at: '2026-12-24T08:00:00',
        },
      ]);
    clientGrantsAPI.create.mockResolvedValue({
      grant: { id: 'grant-1', name: 'Solace' },
      token: 'llg_abcdef12secretvalue',
      mcp_url: 'http://127.0.0.1:8000/api/v1/mcp',
    });
    clientGrantsAPI.revoke.mockResolvedValue(undefined);

    mount(<ConnectedClientsTab />);
    await screen.findByText(/No external apps connected yet/i);

    await userEvent.type(screen.getByLabelText('App or device name'), 'Solace');
    await userEvent.click(screen.getByLabelText(/Part of my life/));
    await userEvent.click(screen.getByLabelText('Family'));
    await userEvent.click(screen.getByLabelText(/Suggest tasks & reminders/i));
    await userEvent.click(screen.getByRole('button', { name: /Allow access/i }));

    // Token + JSON are advanced-only: behind a closed disclosure.
    await userEvent.click(await screen.findByText(/Advanced: access key/i));
    await screen.findByText('llg_abcdef12secretvalue');
    expect(screen.queryByLabelText(/Access duration/i)).toBeNull();
    expect(clientGrantsAPI.create).toHaveBeenCalledWith({
      name: 'Solace',
      client_type: 'mcp',
      scope_all_areas: false,
      area_ids: ['area-1'],
      subject_ids: [],
      scope_all_subjects: false,
      capabilities: ['read', 'propose'],
      expires_in_days: 30,
    });

    await userEvent.click(await screen.findByRole('button', { name: /Revoke access/i }));
    expect(clientGrantsAPI.revoke).toHaveBeenCalledWith('grant-1');
  });
});

describe('Draft life map page', () => {
  it('shows the system-written draft and ratifies in one tap, no authored form', async () => {
    lifemapAPI.get.mockResolvedValue({
      draft: true, thin: false,
      claims: [{
        structure_id: 's1', sentence: 'Solace — a project in your life.',
        kind: 'project', label: 'Solace', state: 'proposed',
        confidence_words: 'guess', evidence_summary: 'forming: based on 4 days',
        ratified: false,
      }],
      proposals: [{
        structure_id: 's1', sentence: 'Solace — a project in your life.',
        kind: 'project', label: 'Solace', state: 'proposed',
        confidence_words: 'guess', evidence_summary: 'forming: based on 4 days',
        ratified: false,
      }],
      proposal_budget: { max_asks: 3, shown: 1, note: "That's all I'll ask today. Ignoring is fine." },
      clusters: [{ kind: 'project', label: 'project', members: [{ structure_id: 's1', label: 'Solace', state: 'proposed', confidence_words: 'guess' }] }],
      manual_areas: [],
      you_told_me: [],
      coverage: { sentence: "I can see: 3 captures. I can't see: any connected calendar or email yet." },
    });
    lifemapAPI.decide.mockResolvedValue({});
    mount(<LifeMap />);
    await screen.findByText('Your life, as I understand it so far');
    expect(screen.getByText(/I can see: 3 captures/)).toBeTruthy();
    expect(screen.queryByText(/Tell LifeLog about yourself/)).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /Right/ }));
    expect(lifemapAPI.decide).toHaveBeenCalledWith('s1', 'ratify');
  });
});
