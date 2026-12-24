import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import ConnectedClientsTab from '../components/ConnectedClientsTab';
import AIInsights from './AIInsights';
import { aiChatAPI, clientGrantsAPI, experienceAPI, inboxAPI, lifeAreasAPI } from '../services/api';

vi.mock('../services/api', () => ({
  clientGrantsAPI: { list: vi.fn(), create: vi.fn(), revoke: vi.fn() },
  lifeAreasAPI: { list: vi.fn() },
  inboxAPI: { list: vi.fn(), decide: vi.fn() },
  experienceAPI: { conversations: vi.fn(), conversation: vi.fn(), selection: vi.fn(), thread: vi.fn() },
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

beforeEach(() => {
  vi.clearAllMocks();
  lifeAreasAPI.list.mockResolvedValue([{ id: 'area-1', name: 'Family' }]);
});

describe('Connected AI (MCP) grants management', () => {
  it('issues a scoped MCP token, shows copyable config, and revokes active tokens', async () => {
    clientGrantsAPI.list
      .mockResolvedValueOnce([])
      .mockResolvedValue([
        {
          id: 'grant-1',
          name: 'Claude Desktop',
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
      grant: { id: 'grant-1', name: 'Claude Desktop' },
      token: 'llg_abcdef12secretvalue',
      mcp_url: 'http://127.0.0.1:8000/api/v1/mcp',
    });
    clientGrantsAPI.revoke.mockResolvedValue(undefined);

    mount(<ConnectedClientsTab />);
    await screen.findByText(/No external AI clients connected yet/i);

    await userEvent.type(screen.getByLabelText('Client name'), 'Claude Desktop');
    await userEvent.click(screen.getByLabelText('Family'));
    await userEvent.click(screen.getByLabelText(/Stage actions/i));
    await userEvent.click(screen.getByRole('button', { name: /Create MCP token/i }));

    await screen.findByText('llg_abcdef12secretvalue');
    expect(screen.getByText(/Streamable HTTP MCP config/i)).toBeTruthy();
    expect(clientGrantsAPI.create).toHaveBeenCalledWith({
      name: 'Claude Desktop',
      client_type: 'mcp',
      scope_all_areas: false,
      area_ids: ['area-1'],
      capabilities: ['read', 'propose'],
      expires_in_days: 30,
    });

    await userEvent.click(await screen.findByRole('button', { name: /Revoke/i }));
    expect(clientGrantsAPI.revoke).toHaveBeenCalledWith('grant-1');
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
    inboxAPI.decide.mockResolvedValue({ id: 'rev-1', status: 'accepted' });

    mount(<AIInsights />, ['/ai-insights?conversation=conv-1']);
    await screen.findByText('Set reminder');

    await userEvent.click(screen.getByRole('button', { name: /Confirm/i }));
    expect(inboxAPI.decide).toHaveBeenCalledWith('rev-1', 'accept');
    await screen.findByText('accepted');
  });
});
