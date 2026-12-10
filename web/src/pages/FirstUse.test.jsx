// Component-level interaction tests; these do not substitute for browser layout QA.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { AuthProvider } from '../contexts/AuthContext';
import Layout from '../components/Layout';
import Dashboard from './Dashboard';
import School from './School';
import AIInsights from './AIInsights';
import {
  aiChatAPI,
  capturesAPI,
  experienceAPI,
  historyAPI,
  lifeAreasAPI,
  personalAPI,
  schoolAPI,
  summariesAPI,
  timelineAPI,
} from '../services/api';

vi.mock('../services/api', () => ({
  personalAPI: { features: vi.fn(), workload: vi.fn(), activeFocus: vi.fn() },
  capturesAPI: { createNote: vi.fn(), createFiles: vi.fn(), get: vi.fn() },
  experienceAPI: { threads: vi.fn(), conversations: vi.fn(), conversation: vi.fn(), understanding: vi.fn() },
  historyAPI: { list: vi.fn(), time: vi.fn() },
  timelineAPI: { getTimeline: vi.fn() },
  summariesAPI: { getSummaryByDate: vi.fn() },
  schoolAPI: {
    terms: vi.fn(),
    courses: vi.fn(),
    dashboard: vi.fn(),
    workload: vi.fn(),
    work: vi.fn(),
    meetings: vi.fn(),
    plan: vi.fn(),
    readiness: vi.fn(),
    planningProfile: vi.fn(),
    createWork: vi.fn(),
  },
  aiChatAPI: { checkHealth: vi.fn(), sendMessage: vi.fn(), setMemoryMode: vi.fn() },
  lifeAreasAPI: { list: vi.fn() },
}));

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  personalAPI.activeFocus.mockResolvedValue(null);
  personalAPI.features.mockResolvedValue({ school: true });
  personalAPI.workload.mockResolvedValue({ items: [], next_action: null });
  capturesAPI.get.mockResolvedValue({ processing: { understanding: 'ready' } });
  experienceAPI.threads.mockResolvedValue({ items: [] });
  experienceAPI.conversations.mockResolvedValue({ items: [], next_offset: null });
  experienceAPI.understanding.mockResolvedValue({ available: true, items: [], has_more: false });
  historyAPI.list.mockResolvedValue({ items: [], next_cursor: null });
  historyAPI.time.mockResolvedValue({ total_seconds: 0, observation_count: 0, groups: [] });
  timelineAPI.getTimeline.mockResolvedValue([]);
  summariesAPI.getSummaryByDate.mockResolvedValue(null);
  schoolAPI.terms.mockResolvedValue([]);
  schoolAPI.courses.mockResolvedValue([]);
  schoolAPI.dashboard.mockResolvedValue({ open_work: [], overdue_count: 0, next_meeting: null });
  schoolAPI.workload.mockResolvedValue({ items: [], next_action: null });
  schoolAPI.work.mockResolvedValue([]);
  schoolAPI.meetings.mockResolvedValue([]);
  schoolAPI.plan.mockResolvedValue([]);
  schoolAPI.readiness.mockResolvedValue({ status: 'ready', capabilities: [] });
  schoolAPI.planningProfile.mockResolvedValue({});
  lifeAreasAPI.list.mockResolvedValue([]);
  aiChatAPI.checkHealth.mockResolvedValue({ configured: true });
  window.matchMedia = () => ({ matches: false });
});
function view(element, withLayout = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}><AuthProvider><MemoryRouter><Routes><Route path="/" element={withLayout ? <Layout>{element}</Layout> : element} /><Route path="/ai-insights" element={<AIInsights />} /></Routes></MemoryRouter></AuthProvider></QueryClientProvider>);
}

describe('First use without setup', () => {
  it('saves an unrestricted note from Home without creating a Life Area', async () => {
    const user = userEvent.setup();
    capturesAPI.createNote.mockResolvedValue({ capture: { id: 'saved' } });
    view(<Dashboard />);
    const note = 'A rambling thought. I might want to travel. Actually, maybe next year.';
    await user.type(screen.getByLabelText('Add something to your life log'), note);
    await user.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByText('Saved to your life log');
    expect(capturesAPI.createNote.mock.calls[0][0]).toMatchObject({ text: note, privacy: { process: true, visibility: 'global' } });
    expect(schoolAPI.terms).not.toHaveBeenCalled();
  });
  it('honors save-only choice and retains text on failure', async () => {
    const user = userEvent.setup();
    capturesAPI.createNote.mockRejectedValue(new Error('offline'));
    view(<Dashboard />);
    await user.type(screen.getByLabelText('Add something to your life log'), 'Keep this thought');
    await user.click(screen.getByText(/Whole-life memory/));
    await user.click(screen.getByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByRole('alert');
    expect(screen.getByLabelText('Add something to your life log').value).toBe('Keep this thought');
    expect(capturesAPI.createNote.mock.calls[0][0].privacy.process).toBe(false);
  });
  it('hands a question to the existing assistant for review without silently sending it', async () => {
    const user = userEvent.setup();
    view(<Dashboard />);
    await user.type(screen.getByLabelText('Add something to your life log'), 'What did I say about travel?');
    await user.click(screen.getByRole('button', { name: 'Talk it through' }));
    await screen.findByDisplayValue('What did I say about travel?');
    expect(aiChatAPI.sendMessage).not.toHaveBeenCalled();
  });
  it('adds an assignment with complete instructions before any School setup', async () => {
    const user = userEvent.setup();
    schoolAPI.createWork.mockImplementation(() => new Promise(() => {}));
    view(<School />);
    await user.click(await screen.findByRole('button', { name: 'Add assignment' }));
    expect(screen.queryByText(/school year name/i)).toBeNull();
    expect(screen.queryByRole('checkbox')).toBeNull();
    await user.type(screen.getByLabelText('What needs doing?'), 'Lab report');
    await user.type(screen.getByLabelText('Instructions'), 'Explain the method. Include every result. Upload the full report to Teams.');
    await user.click(screen.getByRole('button', { name: 'Save assignment' }));
    await waitFor(() => expect(schoolAPI.createWork).toHaveBeenCalled());
    expect(schoolAPI.createWork.mock.calls[0][0]).toMatchObject({ title: 'Lab report', course_section_id: null, course_name: null, estimate_min_minutes: null, estimate_max_minutes: null, description: 'Explain the method. Include every result. Upload the full report to Teams.' });
  });
  it('hides School when disabled and starts with navigation closed on mobile', async () => {
    personalAPI.features.mockResolvedValue({ school: false });
    view(<Dashboard />, true);
    await screen.findByText('No open commitments recorded. Ideas and moments can stay memories without becoming work.');
    expect(screen.queryByRole('link', { name: 'School' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Toggle navigation' }).getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByText('Explore & manage').parentElement.open).toBe(false);
    expect(screen.getByRole('link', { name: 'Timeline' })).toBeTruthy();
  });
  it('does not request School data when the Life Area is disabled', async () => {
    personalAPI.features.mockResolvedValue({ school: false });
    view(<School />);
    await screen.findByText('School is turned off');
    expect(schoolAPI.terms).not.toHaveBeenCalled();
    expect(screen.getByRole('link', { name: 'Return home' })).toBeTruthy();
  });
  it('does not misreport a pending health check as an unconfigured assistant', () => {
    aiChatAPI.checkHealth.mockImplementation(() => new Promise(() => {}));
    view(<AIInsights />);
    expect(screen.getByLabelText('Message LifeLog')).toBeTruthy();
    expect(screen.queryByText(/Configure an AI provider/)).toBeNull();
  });
  it('supports Cmd+Enter quick submit and clipboard screenshot paste on Home', async () => {
    const user = userEvent.setup();
    capturesAPI.createNote.mockResolvedValue({ capture: { id: 'fast-note' } });
    capturesAPI.createFiles.mockResolvedValue({ capture: { id: 'pasted-shot' } });
    view(<Dashboard />);
    const input = screen.getByLabelText('Add something to your life log');
    await user.type(input, 'Finish calc worksheet tonight{Meta>}{Enter}{/Meta}');
    await waitFor(() => expect(capturesAPI.createNote).toHaveBeenCalledTimes(1));
    expect(capturesAPI.createNote.mock.calls[0][0].text).toBe('Finish calc worksheet tonight');
    const screenshot = new File(['png-bytes'], 'teams-assignment.png', { type: 'image/png' });
    const pasteEvent = new Event('paste', { bubbles: true, cancelable: true });
    Object.defineProperty(pasteEvent, 'clipboardData', { value: { files: [screenshot] } });
    input.dispatchEvent(pasteEvent);
    await waitFor(() => expect(capturesAPI.createFiles).toHaveBeenCalledTimes(1));
    expect(capturesAPI.createFiles.mock.calls[0][0]).toMatchObject({ kind: 'photo', files: [screenshot] });
  });
  it('shows live automatic tracked time and top apps on Home without manual input', async () => {
    historyAPI.time.mockResolvedValue({
      total_seconds: 4500,
      observation_count: 18,
      groups: [
        { label: 'VS Code', seconds: 3000 },
        { label: 'Microsoft Teams', seconds: 1500 },
      ],
    });
    view(<Dashboard />);
    expect(await screen.findByText('1h 15m tracked automatically today')).toBeTruthy();
    expect(screen.getByText('VS Code')).toBeTruthy();
    expect(screen.getByText('Microsoft Teams')).toBeTruthy();
  });
});
