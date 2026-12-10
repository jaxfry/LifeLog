import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import Timeline from './Timeline';
import { historyAPI, summariesAPI, timelineAPI } from '../services/api';

vi.mock('../services/api', () => ({
  historyAPI: { list: vi.fn(), day: vi.fn() },
  timelineAPI: { getTimeline: vi.fn() },
  summariesAPI: { getSummaryByDate: vi.fn() },
}));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

function renderTimeline(initialEntry = '/timeline?day=2026-10-20') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <Timeline />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it('shows timestamped records without waiting for semantic interpretation', async () => {
  summariesAPI.getSummaryByDate.mockResolvedValue(null);
  timelineAPI.getTimeline.mockImplementation(() => new Promise(() => {}));
  historyAPI.list.mockResolvedValue({
    items: [
      {
        id: 'photo',
        source_type: 'event',
        event_type: 'photo_library',
        extension_id: 'com.lifelog.ios',
        record_kind: 'observed',
        occurred_at: '2026-10-20T17:42:00',
        received_at: '2026-10-20T18:15:00',
        data: {},
      },
      {
        id: 'voice',
        source_type: 'capture',
        event_type: 'audio',
        extension_id: 'capture',
        record_kind: 'observed',
        occurred_at: '2026-10-20T18:45:00',
        received_at: '2026-10-20T18:46:00',
        data: { reading: { status: 'failed' } },
      },
    ],
    next_cursor: 'older',
  });
  renderTimeline();
  expect(await screen.findByText(/Metadata only/)).toBeTruthy();
  expect(screen.getByText('Open original & understanding').getAttribute('href')).toBe('/captures/voice');
  await userEvent.click(screen.getByRole('button', { name: 'Source records' }));
  await userEvent.click(screen.getByRole('button', { name: 'Load more of this day' }));
  expect(historyAPI.list.mock.lastCall[0].cursor).toBe('older');
});

it('keeps recorded history reachable when AI requests fail', async () => {
  summariesAPI.getSummaryByDate.mockResolvedValue(null);
  historyAPI.list.mockResolvedValue({ items: [], next_cursor: null });
  timelineAPI.getTimeline.mockRejectedValue(new Error('AI unavailable'));
  renderTimeline();
  await screen.findByText('Interpretations are unavailable right now. Your original records are still below.');
  await screen.findByText('No moments recorded for this day yet');
  await userEvent.click(screen.getByRole('button', { name: 'Source records' }));
  expect(screen.queryByText('Interpretations are unavailable right now. Your original records are still below.')).toBeNull();
  await screen.findByText('No moments recorded for this day yet');
});

it('folds raw macOS background telemetry in story mode without hiding captures or source records', async () => {
  summariesAPI.getSummaryByDate.mockResolvedValue(null);
  timelineAPI.getTimeline.mockResolvedValue([]);
  historyAPI.list.mockResolvedValue({
    items: [
      {
        id: 'bg-1',
        source_type: 'event',
        event_type: 'desktop_context',
        extension_id: 'com.lifelog.macos',
        record_kind: 'observed',
        occurred_at: '2026-10-20T18:02:00',
        received_at: '2026-10-20T18:02:05',
        data: { app: 'Terminal', window_title: 'zsh' },
      },
      {
        id: 'bg-2',
        source_type: 'event',
        event_type: 'app_usage',
        extension_id: 'com.lifelog.macos',
        record_kind: 'observed',
        occurred_at: '2026-10-20T18:01:00',
        received_at: '2026-10-20T18:01:05',
        data: { app: 'Safari', title: 'Physics notes' },
      },
      {
        id: 'note-1',
        source_type: 'capture',
        event_type: 'note',
        extension_id: 'capture',
        record_kind: 'observed',
        occurred_at: '2026-10-20T17:50:00',
        received_at: '2026-10-20T17:50:01',
        text: 'Physics lab report due Friday on Teams',
        data: {},
      },
    ],
    next_cursor: null,
  });
  renderTimeline();
  expect(await screen.findByText('Background activity recorded')).toBeTruthy();
  expect(screen.getByText(/2 observations · Terminal, Safari/)).toBeTruthy();
  expect(screen.getByRole('heading', { name: 'Physics lab report due Friday on Teams' })).toBeTruthy();
  expect(screen.queryByText('Recorded · desktop context')).toBeNull();
  await userEvent.click(screen.getByRole('button', { name: 'Source records' }));
  expect(screen.queryByText('Background activity recorded')).toBeNull();
  expect(await screen.findByText(/Recorded · desktop context/)).toBeTruthy();
});
