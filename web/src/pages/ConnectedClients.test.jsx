import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import ConnectedClientsTab from '../components/ConnectedClientsTab';
import AboutMe from './AboutMe';
import AIInsights from './AIInsights';
import CaptureDetail from './CaptureDetail';
import Inbox from './Inbox';
import {
  aiChatAPI,
  capturesAPI,
  clientGrantsAPI,
  experienceAPI,
  inboxAPI,
  lifeAreasAPI,
  userContextAPI,
} from '../services/api';

vi.mock('../services/api', () => ({
  clientGrantsAPI: { list: vi.fn(), create: vi.fn(), revoke: vi.fn() },
  userContextAPI: { list: vi.fn(), markdown: vi.fn(), save: vi.fn(), remove: vi.fn() },
  lifeAreasAPI: { list: vi.fn() },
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
    await userEvent.click(screen.getByLabelText('Family'));
    await userEvent.click(screen.getByLabelText(/Suggest tasks & reminders/i));
    await userEvent.click(screen.getByRole('button', { name: /Allow access/i }));

    await screen.findByText('llg_abcdef12secretvalue');
    expect(screen.getByText(/Developer & MCP setup details/i)).toBeTruthy();
    expect(clientGrantsAPI.create).toHaveBeenCalledWith({
      name: 'Solace',
      client_type: 'mcp',
      scope_all_areas: false,
      area_ids: ['area-1'],
      capabilities: ['read', 'propose'],
      expires_in_days: 30,
    });

    await userEvent.click(await screen.findByRole('button', { name: /Revoke access/i }));
    expect(clientGrantsAPI.revoke).toHaveBeenCalledWith('grant-1');
  });
});

describe('About Me human context page', () => {
  it('lets a user add and edit personal context in plain English without jargon', async () => {
    userContextAPI.list
      .mockResolvedValueOnce([])
      .mockResolvedValue([
        {
          id: 'ctx-1',
          kind: 'background',
          key: 'my_classes_routine',
          content: 'Taking Chemistry and AP Physics.',
          area_id: null,
          visibility: 'global',
        },
      ]);
    userContextAPI.save.mockResolvedValue({ id: 'ctx-1' });

    mount(<AboutMe />);
    await screen.findByText(/Nothing added yet/i);

    await userEvent.click(screen.getByRole('button', { name: /\+ My classes & routine/i }));
    await userEvent.type(screen.getByLabelText('Details'), 'Taking Chemistry and AP Physics.');
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));

    await screen.findByText('Taking Chemistry and AP Physics.');
    expect(userContextAPI.save).toHaveBeenCalledWith({
      kind: 'background',
      key: 'my_classes_routine',
      content: 'Taking Chemistry and AP Physics.',
      area_id: null,
      visibility: 'global',
    });
  });
});

describe('Inline confirmable action cards in Talk with LifeLog', () => {
  it('lets the user confirm a staged reminder directly in chat', async () => {
    aiChatAPI.checkHealth.mockResolvedValue({ configured: true });
    experienceAPI.conversations.mockResolvedValue({
      items: [{ id: 'conv-1', title: 'Recorder reminder', updated_at: '2026-12-24T08:00:00', memory_mode: 'contribute' }],
      next_offset: null,
    });
    experienceAPI.conversation.mockResolvedValue({
      conversation: { id: 'conv-1', area_id: null, memory_mode: 'contribute' },
      turns: [
        { id: 't1', role: 'user', content: 'Remind me the day before Rae’s recorder is due.' },
        {
          id: 't2',
          role: 'assistant',
          content: 'I staged a reminder for the day before [T1].',
          result: {
            citations: [{ id: 'T1', tool: 'propose_action' }],
            proposed_actions: [
              {
                review_item_id: 'rev-1',
                title: 'Remind me the day before Rae’s recorder is due',
                action_type: 'set_reminder',
                action: { reminder_phrase: 'the day before' },
                status: 'pending',
              },
            ],
          },
        },
      ],
      next_before: null,
    });
    inboxAPI.list.mockResolvedValue([{ id: 'rev-1', status: 'pending' }]);
    inboxAPI.decide.mockResolvedValue({ id: 'rev-1', status: 'accepted' });

    mount(<AIInsights />, ['/ai-insights?conversation=conv-1']);
    await screen.findByText('Set reminder');

    await userEvent.click(screen.getByRole('button', { name: /Confirm/i }));
    expect(inboxAPI.decide).toHaveBeenCalledWith('rev-1', 'accept');
    await screen.findByText('accepted');
  });
});

describe('Inbox plain-English proposed actions', () => {
  it('renders readable details for About Me proposals and confirms cleanly', async () => {
    inboxAPI.list.mockResolvedValue([
      {
        id: 'rev-ctx-1',
        kind: 'proposed_action',
        source_type: 'proposed_action',
        title: 'Remember your borrowed-gear reminder rule',
        summary: 'Suggested by Solace. Nothing changes until you confirm it.',
        payload: {
          proposed_by: 'Solace',
          action: {
            type: 'save_user_context',
            kind: 'instruction',
            key: 'borrowed_gear',
            content: 'Remind me the day before borrowed gear is due.',
          },
        },
        choices: [
          { id: 'accept', label: 'Confirm' },
          { id: 'reject', label: 'Decline' },
        ],
      },
    ]);
    inboxAPI.decide.mockResolvedValue({ id: 'rev-ctx-1', status: 'accepted' });

    mount(<Inbox />, ['/inbox']);
    await screen.findByText('Save to About Me');
    expect(screen.getByText('Suggested by Solace')).toBeTruthy();
    expect(screen.getByText(/How LifeLog should help/i)).toBeTruthy();
    expect(screen.getByText(/Remind me the day before borrowed gear is due/i)).toBeTruthy();

    await userEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(inboxAPI.decide).toHaveBeenCalledWith('rev-ctx-1', 'accept', {});
  });
});

describe('Capture detail brief muting & safe attribution links', () => {
  it('toggles brief muting and refuses non-http links', async () => {
    capturesAPI.get.mockResolvedValue({
      capture: {
        id: 'cap-1',
        kind: 'note',
        captured_at: '2026-12-24T08:00:00',
        intent: 'Clipped Teams note',
        text_content: 'Buy lemons at the store.',
        context_hints: { source_app: 'Microsoft Teams', source_url: 'javascript:alert(1)' },
        privacy: { suppress_from_brief: false },
      },
      artifacts: [],
      jobs: [],
      processing: { understanding: 'completed' },
    });
    experienceAPI.understanding.mockResolvedValue({ available: false, items: [], work: [], reviews: [] });
    capturesAPI.setBriefVisibility.mockResolvedValue({});

    mount(
      <Routes>
        <Route path="/captures/:id" element={<CaptureDetail />} />
      </Routes>,
      ['/captures/cap-1'],
    );
    await screen.findByText('Clipped Teams note');
    expect(screen.queryByRole('link', { name: /javascript:/i })).toBeNull();

    await userEvent.click(screen.getByRole('button', { name: /Hide from summaries & apps/i }));
    expect(capturesAPI.setBriefVisibility).toHaveBeenCalledWith('cap-1', true);
  });
});
