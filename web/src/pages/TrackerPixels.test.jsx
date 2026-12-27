// REAUDIT-c3 items 7/8/12/16/18/26/30: judgment surfaces stay dead.
// Data fields (productivity_score, overdue_count, confidence, minutes)
// still arrive from the API; none of them may render as a grade.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { AuthProvider } from '../contexts/AuthContext';
import Layout from '../components/Layout';
import RatificationCards from '../components/RatificationCards';
import DailySummaries from './DailySummaries';
import Inbox from './Inbox';
import School from './School';
import { confidenceWords } from '../utils/confidenceWords';
import {
  dailySummaryAPI, inboxAPI, lifeAreasAPI, lifemapAPI, personalAPI, capturesAPI, ratificationAPI, schoolAPI,
} from '../services/api';

vi.mock('../services/api', () => ({
  personalAPI: { features: vi.fn() },
  dailySummaryAPI: { getSummary: vi.fn(), generateSummary: vi.fn() },
  inboxAPI: { list: vi.fn(), decide: vi.fn(), bulkAccept: vi.fn() },
  lifemapAPI: { get: vi.fn(), decide: vi.fn() },
  ratificationAPI: { list: vi.fn(), decide: vi.fn() },
  capturesAPI: { list: vi.fn() },
  anylifeAPI: { surface: vi.fn(), proposeRoster: vi.fn() },
  lifeAreasAPI: { list: vi.fn() },
  schoolAPI: {
    terms: vi.fn(), courses: vi.fn(), dashboard: vi.fn(), workload: vi.fn(),
    work: vi.fn(), meetings: vi.fn(), plan: vi.fn(), readiness: vi.fn(),
    planningProfile: vi.fn(), outcome: vi.fn(), startFocus: vi.fn(),
    finishFocus: vi.fn(), generatePlan: vi.fn(), updatePlanBlock: vi.fn(),
  },
}));

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  window.localStorage.clear();
  window.matchMedia = () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() });
  personalAPI.features.mockResolvedValue({ school: true });
  lifemapAPI.get.mockResolvedValue({ proposals: [] });
  ratificationAPI.list.mockResolvedValue({ proposals: [] });
  capturesAPI.list.mockResolvedValue([]);
  lifeAreasAPI.list.mockResolvedValue([]);
});

function view(element) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}><AuthProvider><MemoryRouter>
    <Routes><Route path="/" element={element} /></Routes>
  </MemoryRouter></AuthProvider></QueryClientProvider>);
}

describe('confidence in words, never percent', () => {
  it('maps readings to plain words', () => {
    expect(confidenceWords(0.97)).toMatch(/fairly sure/);
    expect(confidenceWords(0.7)).toMatch(/worth a check/);
    expect(confidenceWords(0.2)).toMatch(/not sure/);
    expect(confidenceWords(null)).toBeNull();
  });
});

describe('collapsed nav', () => {
  it('has four primary doors, no Inbox count, developer tools off by default', async () => {
    view(<Layout><p>page</p></Layout>);
    for (const name of ['Today', 'Capture', 'Ask LifeLog', 'Things to do']) {
      expect(screen.getByRole('link', { name })).toBeTruthy();
    }
    expect(screen.getByText('More').parentElement.open).toBe(false);
    expect(screen.queryByRole('link', { name: 'Analytics' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Data Explorer' })).toBeNull();
    expect(screen.queryByText(/focus session/i)).toBeNull();
    // CW: no developer checkbox in the drawer for everyone; the one
    // switch lives in Settings. Turning the flag on (there) is what
    // reveals the developer group here.
    expect(screen.queryByLabelText(/Developer tools/)).toBeNull();
    const { setDeveloperEnabled } = await import('../utils/developer');
    setDeveloperEnabled(true);
    expect(await screen.findByText('Developer tools')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Analytics' })).toBeTruthy();
    expect(window.localStorage.getItem('lifelog:developer')).toBe('1');
  });
});

describe('Daily Summaries without a grade', () => {
  it('never renders Productivity N/10 or an activities count', async () => {
    dailySummaryAPI.getSummary.mockResolvedValue({
      productivity_score: 7, mood: 'tired', summary_text: 'A long day.',
      key_activities: ['Physics', 'Walk'], open_loops: [], inferences: [],
    });
    view(<DailySummaries />);
    expect(await screen.findByText('A long day.')).toBeTruthy();
    expect(screen.queryByText(/Productivity|\/10/)).toBeNull();
    expect(screen.getByText(/The day felt/)).toBeTruthy();
  });
});

describe('Inbox: consequences framing, no counts', () => {
  it('shows confidence in words and a count-free bulk action', async () => {
    const obligation = {
      title: 'Problem set', due_date: '2026-12-29', confidence: 0.42, confident: true,
    };
    inboxAPI.list.mockResolvedValue([
      { id: 'a', kind: 'source_obligation', title: 'Track this?', obligation, choices: [{ id: 'accept', label: 'Track it' }] },
      { id: 'b', kind: 'source_obligation', title: 'And this?', obligation: { ...obligation, confidence: 0.95 }, choices: [{ id: 'accept', label: 'Track it' }] },
    ]);
    view(<Inbox />);
    expect(await screen.findByText(/not sure about this reading/)).toBeTruthy();
    expect(screen.getByText(/fairly sure about this reading/)).toBeTruthy();
    expect(screen.queryByText(/%|Confidence \d/)).toBeNull();
    expect(screen.getByRole('button', { name: 'Track the clear ones' })).toBeTruthy();
    expect(screen.getByText(/Only when it matters/)).toBeTruthy();
  });
});

describe('ratification proposals on Today (CI)', () => {
  it('shows one proposal with evidence and one-tap ratification', async () => {
    ratificationAPI.list.mockResolvedValue({
      proposals: [
        { kind: 'structure', proposal_id: 's1', sentence: 'Physics 12 is part of your week. Right?', confidence_words: 'fairly sure', evidence: ['Seen on two boards.'], details: [], right_means: 'Keep it.', wrong_means: 'Drop it.', extra_choices: [], silence_means: 'Nothing changes if you ignore this.' },
        { kind: 'structure', proposal_id: 's2', sentence: 'Second proposal waits.', evidence: [], details: [], extra_choices: [] },
      ],
    });
    ratificationAPI.decide.mockResolvedValue({ message: 'Saved.' });
    view(<RatificationCards mode="today" />);
    expect(await screen.findByText('Physics 12 is part of your week. Right?')).toBeTruthy();
    expect(screen.queryByText('Second proposal waits.')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /Right/ }));
    expect(ratificationAPI.decide).toHaveBeenCalledWith(
      { kind: 'structure', proposal_id: 's1', decision: 'right', value: {} });
  });

  it('renders nothing when there is nothing to check', async () => {
    const { container } = view(<RatificationCards mode="today" />);
    await vi.waitFor(() => expect(ratificationAPI.list).toHaveBeenCalled());
    expect(container.textContent).toBe('');
  });
});

describe('School without tracker pixels', () => {
  it('shows due work with no overdue count, minutes, capacity, or study-plan grid', async () => {
    schoolAPI.terms.mockResolvedValue([{ id: 'term', life_area_id: 'school-area' }]);
    schoolAPI.courses.mockResolvedValue([]);
    schoolAPI.dashboard.mockResolvedValue({
      overdue_count: 3, next_meeting: null,
      open_work: [{
        is_overdue: true,
        academic_work: { id: 'w1', kind: 'assignment', estimate_min_minutes: 30, estimate_max_minutes: 60 },
        commitment: { id: 'c1', title: 'Lab report', due_date: '2026-12-20' },
        course: { display_name: 'Physics 12', color: '#123456' },
      }],
    });
    schoolAPI.workload.mockResolvedValue({ items: [], next_action: null });
    schoolAPI.work.mockResolvedValue([]);
    schoolAPI.meetings.mockResolvedValue([]);
    schoolAPI.plan.mockResolvedValue([{
      id: 'block', commitment_id: 'c1', status: 'suggested',
      start_at: '2026-12-27T01:00:00', end_at: '2026-12-27T01:25:00',
    }]);
    schoolAPI.readiness.mockResolvedValue({ status: 'ready', capabilities: [] });
    schoolAPI.planningProfile.mockResolvedValue({ daily_capacity_minutes: { saturday: 90 } });
    view(<School />);
    expect(await screen.findByText('Lab report')).toBeTruthy();
    expect(screen.queryByText(/Overdue|Minutes worked|capacity|Study plan|30-60 min|Focus now/)).toBeNull();
    expect(screen.getByText(/A possible time for/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Keep that time' })).toBeTruthy();
  });
});
