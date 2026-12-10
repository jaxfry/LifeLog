import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import Timeline from './Timeline';
import { historyAPI, timelineAPI, chaptersAPI } from '../services/api';

vi.mock('../services/api', () => ({
  historyAPI: { list: vi.fn(), day: vi.fn().mockResolvedValue({ usage: { known_or_estimated_cad: 0, requests: 0, cost_complete: true }, coverage: {}, raw_batches_awaiting_normalization: 0 }) }, timelineAPI: { getTimeline: vi.fn() }, chaptersAPI: { getChapters: vi.fn() },
}));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it('shows timestamped records without requesting or waiting for semantic interpretation', async () => {
  historyAPI.day.mockResolvedValue({ usage: { known_or_estimated_cad: 0, requests: 0, cost_complete: true }, coverage: {} });
  historyAPI.list.mockResolvedValue({ items: [{ id: 'photo', source_type: 'event', event_type: 'photo_library',
    record_kind: 'observed', occurred_at: '2026-10-20T17:42:00', received_at: '2026-10-20T18:15:00', data: {} },
    { id: 'voice', source_type: 'capture', event_type: 'audio', record_kind: 'observed',
      occurred_at: '2026-10-21T00:45:00', received_at: '2026-10-21T00:46:00', data: { reading: { status: 'failed' } } }],
    next_cursor: 'older' });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><Timeline /></QueryClientProvider>);
  expect(await screen.findByText(/Metadata only/)).toBeTruthy();
  expect(screen.getByText('Open capture').getAttribute('href')).toBe('/captures/voice');
  expect(timelineAPI.getTimeline).not.toHaveBeenCalled();
  expect(chaptersAPI.getChapters).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('button', { name: 'Older records' }));
  expect(historyAPI.list.mock.lastCall[0].cursor).toBe('older');
});

it('keeps recorded history reachable when AI requests fail', async () => {
  historyAPI.day.mockResolvedValue({ usage: { known_or_estimated_cad: 0, requests: 0, cost_complete: true }, coverage: {} });
  historyAPI.list.mockResolvedValue({ items: [], next_cursor: null });
  timelineAPI.getTimeline.mockRejectedValue(new Error('AI unavailable'));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><Timeline /></QueryClientProvider>);
  await screen.findByText('No recorded evidence for this day.');
  await userEvent.click(screen.getByRole('button', { name: 'AI interpretations' }));
  await screen.findByText('AI unavailable');
  await userEvent.click(screen.getByRole('button', { name: 'Recorded history' }));
  await screen.findByText('No recorded evidence for this day.');
});
