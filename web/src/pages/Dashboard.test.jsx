import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import Dashboard from './Dashboard';
import {
  capturesAPI,
  experienceAPI,
  historyAPI,
  personalAPI,
  summariesAPI,
  timelineAPI,
  lifemapAPI,
  ratificationAPI,
} from '../services/api';

vi.mock('../services/api', () => ({
  personalAPI: { keepMemory: vi.fn(), features: vi.fn(), workload: vi.fn(), activeFocus: vi.fn() },
  capturesAPI: { list: vi.fn(), createNote: vi.fn(), createFiles: vi.fn(), get: vi.fn() },
  experienceAPI: {
    questionLinks: vi.fn(),
    decideLink: vi.fn(),
    threads: vi.fn(),
    conversations: vi.fn(),
    understanding: vi.fn(),
  },
  historyAPI: { list: vi.fn(), time: vi.fn() },
  timelineAPI: { getTimeline: vi.fn() },
  summariesAPI: { getSummaryByDate: vi.fn() },
  lifeAreasAPI: { list: vi.fn() },
  lifemapAPI: { get: vi.fn(), decide: vi.fn() },
  ratificationAPI: { list: vi.fn(), decide: vi.fn() },
  anylifeAPI: { surface: vi.fn(), proposeRoster: vi.fn() },
}));

afterEach(cleanup);

beforeEach(() => {
  vi.resetAllMocks();
  personalAPI.workload.mockResolvedValue({ items: [], next_action: null, calendar_today: [] });
  experienceAPI.questionLinks.mockResolvedValue({ items: [] });
  experienceAPI.threads.mockResolvedValue({ items: [] });
  experienceAPI.conversations.mockResolvedValue({ items: [], next_offset: null });
  historyAPI.list.mockResolvedValue({ items: [], next_cursor: null });
  historyAPI.time.mockResolvedValue({ total_seconds: 0, observation_count: 0, groups: [] });
  timelineAPI.getTimeline.mockResolvedValue([]);
  summariesAPI.getSummaryByDate.mockResolvedValue(null);
  lifemapAPI.get.mockResolvedValue({ proposals: [] });
  ratificationAPI.list.mockResolvedValue({ proposals: [] });
});

function mountDashboard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Routes>
          <Route path="/" element={<Dashboard />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('Today completeness (Real Calm, Never Hide Responsibilities)', () => {
  it('shows all 5 due tasks, explicit upcoming overflow, calendar today, consequence-only Inbox surfacing with no count, question cue, and return point overflow', async () => {
    personalAPI.workload.mockResolvedValue({
      next_action: null,
      pending_decisions: 3,
      decisions: [{ id: 'rev-1', kind: 'missed_reminder', title: 'Reminder never reached your phone', summary: 'Moved to Friday.' }, { id: 'rev-2', kind: 'classification', title: 'Generic decision stays quiet' }],
      calendar_today: [
        {
          id: 'cal-1',
          title: 'Dentist appointment',
          start_at: '2026-12-24T19:30:00Z',
          end_at: '2026-12-24T20:15:00Z',
          all_day: false,
          location: 'Main St Dental',
        },
        {
          id: 'cal-2',
          title: 'Winter break begins',
          start_at: '2026-12-24T00:00:00Z',
          end_at: null,
          all_day: true,
          location: null,
        },
      ],
      items: [
        { id: 't1', title: 'Overdue lab report', status: 'planned', is_overdue: true, is_due_today: false, due_date: '2026-12-22' },
        { id: 't2', title: 'Overdue permission slip', status: 'planned', is_overdue: true, is_due_today: false, due_date: '2026-12-23' },
        { id: 't3', title: 'Due today math sheet', status: 'planned', is_overdue: false, is_due_today: true, due_date: '2026-12-24' },
        { id: 't4', title: 'Due today return recorder', status: 'planned', is_overdue: false, is_due_today: true, due_date: '2026-12-24' },
        { id: 't5', title: 'Due today call mechanic', status: 'planned', is_overdue: false, is_due_today: true, due_date: '2026-12-24' },
        { id: 't6', title: 'Next week essay', status: 'planned', is_overdue: false, is_due_today: false, due_date: '2027-01-05' },
        { id: 't7', title: 'Next month renewal', status: 'planned', is_overdue: false, is_due_today: false, due_date: '2027-01-20' },
      ],
    });
    experienceAPI.questionLinks.mockResolvedValue({
      items: [
        {
          token: 'tok-1',
          question_id: 'q1',
          source_id: 'a1',
          capture_id: 'a1',
          kind: 'note',
          question: 'Where did I put the spare key?',
          quote: 'Spare key is in the tin.',
          asked_at: '2026-12-20T12:00:00Z',
          occurred_at: '2026-12-23T12:00:00Z',
        },
      ],
      more_questions_count: 2,
    });
    experienceAPI.threads.mockResolvedValue({
      items: [
        { thread_id: 'th-1', claim_id: 'c1', title: 'Lead thread', statement: 'Latest update', observed_at: '2026-12-23T12:00:00Z' },
        { thread_id: 'th-2', claim_id: 'c2', title: 'Second thread', statement: 'Update 2', observed_at: '2026-12-22T12:00:00Z' },
        { thread_id: 'th-3', claim_id: 'c3', title: 'Third thread', statement: 'Update 3', observed_at: '2026-12-21T12:00:00Z' },
        { thread_id: 'th-4', claim_id: 'c4', title: 'Fourth thread', statement: 'Update 4', observed_at: '2026-12-20T12:00:00Z' },
        { thread_id: 'th-5', claim_id: 'c5', title: 'Fifth thread', statement: 'Update 5', observed_at: '2026-12-19T12:00:00Z' },
      ],
    });

    mountDashboard();

    // All 5 overdue/due-today commitments are visible without truncation
    expect(await screen.findByText('Overdue lab report')).toBeTruthy();
    expect(screen.getByText('Overdue permission slip')).toBeTruthy();
    expect(screen.getByText('Due today math sheet')).toBeTruthy();
    expect(screen.getByText('Due today return recorder')).toBeTruthy();
    expect(screen.getByText('Due today call mechanic')).toBeTruthy();

    // Later commitments are explicitly accounted for with an overflow link to /work
    expect(screen.queryByText('Next week essay')).toBeNull();
    const upcomingLink = screen.getByRole('link', { name: /\+ 2 more upcoming/i });
    expect(upcomingLink.getAttribute('href')).toBe('/work');

    // On your calendar today card shows events, location, All day, and links to /timeline
    expect(screen.getByText('On your calendar today')).toBeTruthy();
    expect(screen.getByText('Dentist appointment')).toBeTruthy();
    expect(screen.getByText('Main St Dental')).toBeTruthy();
    expect(screen.getByText('Winter break begins')).toBeTruthy();
    expect(screen.getByText('All day')).toBeTruthy();

    // Consequence surfaces; generic decisions and every count stay off Today
    expect(screen.getByText('Missed reminder')).toBeTruthy();
    expect(screen.queryByText(/3 waiting|decisions waiting|Inbox clear/)).toBeNull();
    expect(screen.queryByText('Generic decision stays quiet')).toBeNull();

    // Multi-question awareness cue is shown
    expect(screen.getByText('+ 2 more questions with possible answers')).toBeTruthy();

    // Return points overflow link to /memory is shown (4 rest items -> 2 shown + 2 more)
    const moreMemories = screen.getByRole('link', { name: /\+ 2 more active memories/i });
    expect(moreMemories.getAttribute('href')).toBe('/memory');
  });
});
