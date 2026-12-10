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
import { personalAPI, capturesAPI, schoolAPI, aiChatAPI, lifeAreasAPI } from '../services/api';

vi.mock('../services/api', () => ({
  personalAPI: { features: vi.fn(), workload: vi.fn(), activeFocus: vi.fn() },
  capturesAPI: { createNote: vi.fn() },
  schoolAPI: { terms: vi.fn(), createWork: vi.fn() },
  aiChatAPI: { checkHealth: vi.fn(), sendMessage: vi.fn() },
  lifeAreasAPI: { list: vi.fn() },
}));

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  personalAPI.activeFocus.mockResolvedValue(null);
  personalAPI.features.mockResolvedValue({ school: true });
  personalAPI.workload.mockResolvedValue({ items: [], next_action: null });
  schoolAPI.terms.mockResolvedValue([]);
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
    capturesAPI.createNote.mockResolvedValue({ id: 'saved' });
    view(<Dashboard />);
    const note = 'A rambling thought. I might want to travel. Actually, maybe next year.';
    await user.type(screen.getByLabelText('Write anything'), note);
    await user.click(screen.getByRole('button', { name: 'Save note' }));
    await screen.findByRole('status');
    expect(capturesAPI.createNote.mock.calls[0][0]).toMatchObject({ text: note, privacy: { process: true, visibility: 'global' } });
    expect(schoolAPI.terms).not.toHaveBeenCalled();
  });
  it('honors save-only choice and retains text on failure', async () => {
    const user = userEvent.setup();
    capturesAPI.createNote.mockRejectedValue(new Error('offline'));
    view(<Dashboard />);
    await user.type(screen.getByLabelText('Write anything'), 'Keep this thought');
    await user.click(screen.getByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: 'Save note' }));
    await screen.findByRole('alert');
    expect(screen.getByLabelText('Write anything').value).toBe('Keep this thought');
    expect(capturesAPI.createNote.mock.calls[0][0].privacy.process).toBe(false);
  });
  it('hands a question to the existing assistant for review without silently sending it', async () => {
    const user = userEvent.setup();
    view(<Dashboard />);
    await user.type(screen.getByLabelText('Write anything'), 'What did I say about travel?');
    await user.click(screen.getByRole('button', { name: 'Ask LifeLog' }));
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
    await screen.findByText('No open commitments recorded yet. Capture something you need to do.');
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
    expect(screen.getByText('Connecting to LifeLog…')).toBeTruthy();
    expect(screen.queryByText('AI Service Not Configured')).toBeNull();
  });
});
