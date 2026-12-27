// Component-level interaction tests; these do not substitute for browser layout QA.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { AuthProvider } from '../contexts/AuthContext';
import Layout from '../components/Layout';
import Timeline from './Timeline';
import Dashboard from './Dashboard';
import Inbox from './Inbox';
import Memory from './Memory';
import MemoryDetail from './MemoryDetail';
import Captures from './Captures';
import DayStory from '../components/DayStory';
import School from './School';
import AIInsights from './AIInsights';
import {
  aiChatAPI,
  capturesAPI,
  experienceAPI,
  historyAPI,
  inboxAPI,
  lifeAreasAPI,
  lifemapAPI,
  ratificationAPI,
  personalAPI,
  schoolAPI,
  summariesAPI,
  timelineAPI,
} from '../services/api';

vi.mock('../services/api', () => ({
  inboxAPI: { list: vi.fn(), decide: vi.fn() },
  personalAPI: { keepMemory: vi.fn(), features: vi.fn(), workload: vi.fn(), activeFocus: vi.fn() },
  capturesAPI: { list: vi.fn(), createNote: vi.fn(), createFiles: vi.fn(), get: vi.fn() },
  experienceAPI: { questionLinks: vi.fn(), decideLink: vi.fn(), selection: vi.fn(), separate: vi.fn(), thread: vi.fn(), threads: vi.fn(), conversations: vi.fn(), conversation: vi.fn(), understanding: vi.fn() },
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
  voiceAPI: { ask: vi.fn() },  // CU VoiceAsk mounts on the Ask surface
  lifeAreasAPI: { list: vi.fn() },
  lifemapAPI: { get: vi.fn(), decide: vi.fn() },
  ratificationAPI: { list: vi.fn(), decide: vi.fn() },
  anylifeAPI: { surface: vi.fn(), proposeRoster: vi.fn() },
}));

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  personalAPI.activeFocus.mockResolvedValue(null);
  personalAPI.features.mockResolvedValue({ school: true });
  personalAPI.workload.mockResolvedValue({ items: [], next_action: null });
  capturesAPI.list.mockResolvedValue([]);
  capturesAPI.get.mockResolvedValue({ processing: { understanding: 'ready' } });
  experienceAPI.questionLinks.mockResolvedValue({ items: [] });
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
  lifemapAPI.get.mockResolvedValue({ proposals: [] });
  ratificationAPI.list.mockResolvedValue({ proposals: [] });
  aiChatAPI.checkHealth.mockResolvedValue({ configured: true });
  window.matchMedia = () => ({ matches: false });
});
function view(element, withLayout = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}><AuthProvider><MemoryRouter><Routes><Route path="/" element={withLayout ? <Layout>{element}</Layout> : element} /><Route path="/ai-insights" element={<AIInsights />} /><Route path="/timeline" element={<Timeline />} /><Route path="/memory/:id" element={<MemoryDetail />} /></Routes></MemoryRouter></AuthProvider></QueryClientProvider>);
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
  it('hero capture photographs and saves with zero fields; receipt ratifies', async () => {
    const user = userEvent.setup();
    capturesAPI.createFiles.mockResolvedValue({ capture: { id: 'board' } });
    experienceAPI.understanding.mockResolvedValue({
      available: true, has_more: false, reviews: [],
      items: [{ claim_id: 'c1', kind: 'commitment', statement: 'Physics problem set due Friday', quote: 'PS due Fri', thread_id: 't1' }],
      work: [],
    });
    const { container } = view(<Dashboard />);
    expect(screen.getByRole('button', { name: /Photograph it/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Say it/ })).toBeTruthy();
    const photo = new File(['jpg'], 'board.jpg', { type: 'image/jpeg' });
    await user.upload(container.querySelector('input[capture="environment"]'), photo);
    await waitFor(() => expect(capturesAPI.createFiles).toHaveBeenCalledTimes(1));
    expect(capturesAPI.createFiles.mock.calls[0][0]).toMatchObject({
      kind: 'photo', files: [photo], lifeAreaIds: [],
      privacy: { visibility: 'global' },
    });
    await screen.findByText('Physics problem set due Friday');
    await user.click(screen.getByRole('button', { name: 'Looks right' }));
    await screen.findByText(/Going with this/);
  });
  it('honors save-only choice and retains text on failure', async () => {
    const user = userEvent.setup();
    capturesAPI.createNote.mockRejectedValue(new Error('offline'));
    view(<Dashboard />);
    await user.type(screen.getByLabelText('Add something to your life log'), 'Keep this thought');
    await user.click(screen.getByText('Options'));
    await user.click(screen.getByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByRole('alert');
    expect(screen.getByLabelText('Add something to your life log').value).toBe('Keep this thought');
    expect(capturesAPI.createNote.mock.calls[0][0].privacy.process).toBe(false);
  });
  it('hands a question to the existing assistant for review without silently sending it', async () => {
    // CW: no Remember-vs-Talk fork up front. The words save first;
    // Talk it through is a receipt action carrying the exact draft.
    const user = userEvent.setup();
    capturesAPI.createNote.mockResolvedValue({ capture: { id: 'q-travel' } });
    view(<Dashboard />);
    await user.type(screen.getByLabelText('Add something to your life log'), 'What did I say about travel?');
    expect(screen.queryByRole('button', { name: 'Talk it through' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Talk it through' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Remember' }));
    await user.click(await screen.findByRole('link', { name: 'Talk it through' }));
    await screen.findByDisplayValue('What did I say about travel?');
    expect(capturesAPI.createNote).toHaveBeenCalledTimes(1);
    expect(aiChatAPI.sendMessage).not.toHaveBeenCalled();
  });
  it('adds an assignment with complete instructions before any School setup', async () => {
    const user = userEvent.setup();
    schoolAPI.createWork.mockImplementation(() => new Promise(() => {}));
    view(<School />);
    // Manual CRUD is a correction disclosure, not a peer button: the
    // header door is photographing the board.
    expect(await screen.findByRole('link', { name: /Photograph the board/ })).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Work' }));
    await user.click(screen.getByText(/Something missing\? Add it yourself/));
    await user.click(screen.getByRole('button', { name: 'Add assignment' }));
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
    await screen.findByText('No open tasks.');
    expect(screen.queryByRole('link', { name: 'School' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Toggle navigation' }).getAttribute('aria-expanded')).toBe('false');
    expect(screen.getByText('More').parentElement.open).toBe(false);
    const toggle = screen.getByRole('button', { name: 'Toggle navigation' });
    const nav = screen.getByRole('navigation', { name: 'Main navigation' }).closest('aside');
    expect(nav.hasAttribute('inert')).toBe(true);
    await userEvent.click(toggle);
    expect(nav.hasAttribute('inert')).toBe(false);
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Close navigation' }));
    // Four primary doors only; admin/developer surfaces are not primary
    for (const name of ['Today', 'Capture', 'Ask LifeLog', 'Things to do']) {
      expect(screen.getByRole('link', { name })).toBeTruthy();
    }
    expect(screen.queryByRole('link', { name: 'Analytics' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Daily Summaries' })).toBeNull();
    await userEvent.keyboard('{Escape}');
    expect(nav.hasAttribute('inert')).toBe(true);
    expect(document.activeElement).toBe(toggle);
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
    await screen.findByText('Saved to your life log');
    fireEvent.paste(input, { clipboardData: { files: [screenshot] } });
    await screen.findByText('teams-assignment.png');
    expect(capturesAPI.createFiles).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Remember' }));
    await waitFor(() => expect(capturesAPI.createFiles).toHaveBeenCalledTimes(1));
    expect(capturesAPI.createFiles.mock.calls[0][0]).toMatchObject({ kind: 'photo', files: [screenshot] });
  });
  it('keeps dropped files and context on failure and retries with the reviewed settings', async () => {
    const user = userEvent.setup();
    capturesAPI.createFiles.mockRejectedValueOnce(new Error('Offline')).mockResolvedValue({ capture: { id: 'ok' } });
    view(<Dashboard />);
    const input = screen.getByLabelText('Add something to your life log');
    await user.type(input, 'Lab notes');
    const file = new File(['report'], 'report.pdf', { type: 'application/pdf' });
    fireEvent.drop(input, { dataTransfer: { files: [file, new File(['x'], 'remove.txt')] } });
    await user.click(screen.getByRole('button', { name: 'Remove remove.txt' }));
    await user.click(screen.getByText('Options'));
    await user.click(screen.getByRole('checkbox'));
    expect(capturesAPI.createFiles).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByRole('alert');
    expect(input.value).toBe('Lab notes');
    expect(screen.getByText('report.pdf')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByText('Saved to your life log');
    const [first, retry] = capturesAPI.createFiles.mock.calls;
    expect(first[0]).toMatchObject({ files: [file], caption: 'Lab notes', contextHints: {}, privacy: { process: false } });
    expect(retry[0].idempotencyKey).toBe(first[0].idempotencyKey);
    expect(input.value).toBe('');
    expect(screen.queryByText('report.pdf')).toBeNull();
  });
  it('captures on the full capture page with no mode, area, or privacy picker', async () => {
    const user = userEvent.setup();
    capturesAPI.createFiles.mockResolvedValue({ capture: { id: 'file' } });
    const { container } = view(<Captures />);
    expect(screen.queryByLabelText(/Privacy/)).toBeNull();
    expect(screen.queryByText(/Life Areas/)).toBeNull();
    // CW: the Capture page is the same one hero capture as Today —
    // say/photo/type, one save, no note-vs-files fork.
    expect(screen.getByRole('button', { name: /Photograph it/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: /Say it/ })).toBeTruthy();
    expect(screen.getByLabelText('Add something to your life log')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Save note' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Save files' })).toBeNull();
    const file = new File(['a'], 'board.png', { type: 'image/png' });
    await user.upload(container.querySelector('input[capture="environment"]'), file);
    await screen.findByText('Saved to your life log');
    expect(capturesAPI.createFiles.mock.calls[0][0]).toMatchObject({
      files: [file], kind: 'photo', lifeAreaIds: [],
      privacy: { visibility: 'global', allowed_area_ids: [] },
    });
  });
  it('opens a fresh evidence question without sending it or resuming a previous chat', async () => {
    summariesAPI.getSummaryByDate.mockResolvedValue({ summary_text: 'Reading', episodes: [{ title: 'Project review', entry_ids: ['entry-1'] }] });
    experienceAPI.conversations.mockResolvedValue({ items: [{ id: 'old', title: 'Old chat' }] });
    view(<DayStory day="2026-10-20" />);
    const link = await screen.findByRole('link', { name: /Explore the evidence/ });
    expect(link.getAttribute('href')).toBe('/ai-insights?new=1');
    await userEvent.click(link);
    await screen.findByDisplayValue(/2026-10-20.*Project review.*entry-1/);
    expect(aiChatAPI.sendMessage).not.toHaveBeenCalled();
  });
  it('does not grade Today with tracked time or app-activity counts', async () => {
    historyAPI.time.mockResolvedValue({
      total_seconds: 4500,
      observation_count: 18,
      groups: [{ label: 'VS Code', seconds: 3000 }],
    });
    view(<Dashboard />);
    await screen.findByText('No open tasks.');
    expect(screen.queryByText(/tracked automatically|observations|VS Code/)).toBeNull();
    expect(historyAPI.time).not.toHaveBeenCalled();
  });
});

describe('Coming back to a memory', () => {
  const lead = {
    thread_id: 'entity:project', claim_id: 'later', title: 'Planters', quote: 'Half built.',
    observed_at: '2026-10-20T18:00:00', previous: { observed_at: '2026-04-15T17:00:00', quote: 'We made a sketch.' },
    change: { property: 'progress', before: 'not_started', after: 'half_complete' },
  };

  it('shows what changed and carries that subject into a draft with its scope intact', async () => {
    experienceAPI.threads.mockResolvedValue({ items: [lead] });
    experienceAPI.conversations.mockResolvedValue({ items: [
      { id: 'private', memory_mode: 'private', title: 'Secret' },
      { id: 'scoped', memory_mode: 'contribute', area_id: 'school', title: 'Exam draft' },
    ] });
    experienceAPI.thread.mockResolvedValue({ observations: [{ claim_id: 'later', statement: lead.quote }] });
    aiChatAPI.sendMessage.mockImplementation(() => new Promise(() => {}));
    view(<Dashboard />);
    await screen.findByText('“We made a sketch.”');
    expect(screen.getByText('half complete')).toBeTruthy();
    expect(experienceAPI.threads).toHaveBeenCalledWith({ highlights: true });
    expect(historyAPI.list.mock.calls[0][0].moments_only).toBe(true);
    expect(screen.queryByText('Secret')).toBeNull();
    expect(screen.queryByText('Exam draft')).toBeNull();
    await userEvent.click(screen.getByRole('link', { name: 'Ask about this' }));
    await screen.findByText(lead.quote);
    expect(screen.queryByLabelText('Conversation scope')).toBeNull();
    expect(screen.queryByLabelText('Conversation memory')).toBeNull();
    expect(aiChatAPI.sendMessage).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Send message' }));
    await waitFor(() => expect(aiChatAPI.sendMessage.mock.calls[0][0].anchorId).toBe('later'));
  });

  it('carries a selected timeline original through chat by exact ID', async () => {
    historyAPI.list.mockResolvedValue({ items: [
      { id: 'blue', source_type: 'capture', event_type: 'note', occurred_at: '2026-12-18T20:00:00', text: 'The key.' },
    ] });
    experienceAPI.selection.mockResolvedValue({ title: 'Key', content: 'The key fits the blue box.' });
    aiChatAPI.sendMessage.mockImplementation(() => new Promise(() => {}));
    view(<Dashboard />);
    await userEvent.click(await screen.findByRole('button', { name: 'Ask about this moment' }));
    await screen.findByText('The key fits the blue box.');
    expect(experienceAPI.selection).toHaveBeenCalledWith('capture', 'blue', null);
    expect(aiChatAPI.sendMessage).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Send message' }));
    await waitFor(() => expect(aiChatAPI.sendMessage.mock.calls[0][0]).toMatchObject({ anchorType: 'capture', anchorId: 'blue' }));
  });

  it('adds an update in the original words and allows a mistaken connection to be separated', async () => {
    experienceAPI.threads.mockResolvedValue({ items: [lead] });
    experienceAPI.thread.mockResolvedValue({ ...lead, observations: [{ claim_id: 'later', statement: lead.quote,
      continuity: { status: 'linked' } }] });
    experienceAPI.separate.mockResolvedValue({ thread_id: 'claim:later' });
    capturesAPI.createNote.mockResolvedValue({ capture: { id: 'added' } });
    view(<Dashboard />);
    await userEvent.click(await screen.findByRole('link', { name: 'See the story' }));
    await userEvent.type(await screen.findByLabelText('What changed with Planters?'), 'Moved it into the sun.');
    await userEvent.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByText('Saved to your life log');
    expect(capturesAPI.createNote.mock.calls[0][0]).toMatchObject({
      text: 'Moved it into the sun.', context_hints: { subject_claim_id: 'later' },
    });
    await userEvent.click(screen.getByText('Wrong connection?'));
    await userEvent.click(screen.getByRole('button', { name: 'Separate this observation' }));
    await waitFor(() => expect(experienceAPI.separate).toHaveBeenCalledWith('later', null));
  });

  it('shows the actual reminder and removes a mistaken task without deleting the memory', async () => {
    const task = { id: 'task', status: 'planned', title: 'Renew passport', due_date: '2026-12-18',
      reminder_at: '2026-12-18T17:00:00', can_keep_as_memory: true };
    capturesAPI.createNote.mockResolvedValue({ capture: { id: 'note' } });
    experienceAPI.understanding.mockResolvedValue({ available: true, items: [], work: [task] });
    personalAPI.keepMemory.mockImplementation(async () => {
      const done = { ...task, status: 'cancelled', kept_as_memory: true, reminder_at: null };
      experienceAPI.understanding.mockResolvedValue({ available: true, items: [], work: [done] });
      return done;
    });
    view(<Dashboard />);
    await userEvent.type(screen.getByLabelText('Add something to your life log'), 'Renew passport due Friday');
    await userEvent.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByText(/Reminder set for/);
    await userEvent.click(screen.getByRole('button', { name: 'Keep as memory only' }));
    await screen.findByText(/Kept as a memory/);
    expect(personalAPI.keepMemory).toHaveBeenCalledWith('task');
    expect(screen.queryByText(/Reminder set for/)).toBeNull();
    expect(screen.getByRole('link', { name: /Open original/ }).getAttribute('href')).toBe('/captures/note');
  });

  it('distinguishes an unavailable Inbox from an empty one and compares dates before agreeing', async () => {
    inboxAPI.list.mockRejectedValueOnce(new Error('Offline')).mockResolvedValue([{
      id: 'rev', kind: 'commitment_update', title: 'Review date', payload: {
        previous_due_date: '2026-12-18', changes: { due_date: '2026-12-21' },
      },
    }]);
    view(<Inbox />);
    await screen.findByRole('alert');
    expect(screen.queryByText('Nothing here needs you.')).toBeNull();
    await userEvent.click(screen.getByText('Try again'));
    await screen.findByText(/Dec 18/);
    expect(screen.getByText(/Dec 21/)).toBeTruthy();
    expect(inboxAPI.decide).not.toHaveBeenCalled();
  });
});

describe('Something I saved might answer a question', () => {
  const match = {
    token: 'link', question_id: 'q1', source_id: 'n1', capture_id: 'n1', kind: 'note',
    question: 'Where did I leave the mailbox key?', quote: 'Mailbox key is inside the tea tin.',
    asked_at: '2025-02-01T12:00:00', occurred_at: '2026-10-01T12:00:00',
  };

  it('shows one connection when the answer is saved and lets me correct it', async () => {
    capturesAPI.createNote.mockResolvedValue({ capture: { id: 'n1' } });
    let hidden = false;
    experienceAPI.questionLinks.mockImplementation(async id => ({ items: id && !hidden ? [match] : [] }));
    experienceAPI.decideLink.mockImplementation(async (_, choice) => { hidden = choice === 'dismiss'; });
    view(<Dashboard />);
    await userEvent.type(screen.getByLabelText('Add something to your life log'), match.quote);
    await userEvent.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByText(match.question);
    expect(screen.getAllByText(/tea tin/)).toHaveLength(1);
    expect(screen.getByRole('link', { name: /You asked/ }).getAttribute('href')).toBe('/captures/q1');
    await userEvent.click(screen.getByRole('button', { name: 'Not related' }));
    await waitFor(() => expect(screen.queryByText(match.question)).toBeNull());
    expect(experienceAPI.decideLink).toHaveBeenCalledWith(match, 'dismiss', null);
    await userEvent.click(screen.getByRole('button', { name: 'Undo' }));
    await screen.findByText(match.question);
    expect(experienceAPI.decideLink).toHaveBeenCalledWith(match, 'undo', null);
    expect(aiChatAPI.sendMessage).not.toHaveBeenCalled();
  });

  it('can keep an answer on Today and undo it without losing the originals', async () => {
    let kept = false;
    experienceAPI.questionLinks.mockImplementation(async () => ({ items: kept ? [] : [match] }));
    experienceAPI.decideLink.mockImplementation(async (_, choice) => { kept = choice === 'keep'; });
    view(<Dashboard />);
    await userEvent.click(await screen.findByRole('button', { name: 'That’s it' }));
    await screen.findByText('Kept with your question');
    await waitFor(() => expect(screen.queryByText(match.question)).toBeNull());
    await userEvent.click(screen.getByRole('button', { name: 'Undo' }));
    await screen.findByText(match.question);
    expect(aiChatAPI.sendMessage).not.toHaveBeenCalled();
  });

  it('compares a later change with a kept answer before replacing anything', async () => {
    const later = { ...match, token: 'new', capture_id: 'new', source_id: 'new', quote: 'Mailbox key is under the blue pot.' };
    experienceAPI.questionLinks.mockResolvedValue({ items: [later], previous: { ...match, choice: 'keep' } });
    experienceAPI.decideLink.mockResolvedValue({});
    view(<Dashboard />);
    await screen.findByText('A possible update');
    expect(screen.getByText(/tea tin/)).toBeTruthy();
    expect(screen.getByText(/blue pot/)).toBeTruthy();
    expect(experienceAPI.decideLink).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Keep previous' }));
    expect(experienceAPI.decideLink).toHaveBeenCalledWith(later, 'dismiss', null);
  });

  it('finds a kept answer again even before a subject exists', async () => {
    experienceAPI.questionLinks.mockResolvedValue({ items: [{ ...match, choice: 'keep' }] });
    view(<Memory />);
    await screen.findByText('Answers you kept');
    expect(experienceAPI.questionLinks).toHaveBeenCalledWith(null, null, true);
    expect(screen.getByRole('link', { name: /tea tin/ }).getAttribute('href')).toBe('/captures/q1');
    expect(screen.queryByText('Your subjects will take shape here')).toBeNull();
  });

  it('keeps the question open when nothing matches yet', async () => {
    capturesAPI.createNote.mockResolvedValue({ capture: { id: 'q1' } });
    experienceAPI.questionLinks.mockImplementation(async id => ({ items: [], open_question: id ? match.question : null }));
    view(<Dashboard />);
    await userEvent.type(screen.getByLabelText('Add something to your life log'), match.question);
    await userEvent.click(screen.getByRole('button', { name: 'Remember' }));
    await screen.findByText(/No answer linked yet/);
    expect(aiChatAPI.sendMessage).not.toHaveBeenCalled();
  });

  it('opens the precise scheduled event, including its original time', async () => {
    const event = { ...match, question: 'When is the pottery studio induction?', kind: 'calendar',
      capture_id: null, source_id: 'calendar-one', quote: 'Pottery studio induction' };
    experienceAPI.questionLinks.mockResolvedValue({ items: [event] });
    experienceAPI.selection.mockResolvedValue({ content: event.quote, occurred_at: event.occurred_at });
    view(<Dashboard />);
    await userEvent.click(await screen.findByRole('link', { name: /Scheduled/ }));
    await screen.findByText('Pottery studio induction');
    expect(experienceAPI.selection).toHaveBeenCalledWith('event', 'calendar-one', null);
    expect(screen.getByRole('link', { name: /See the whole day/ }).getAttribute('href')).toMatch(/^\/timeline\?day=/);
  });

  it('offers a draft with the actual answering source and no implicit model call', async () => {
    experienceAPI.questionLinks.mockResolvedValue({ items: [match] });
    experienceAPI.selection.mockResolvedValue({ title: 'Note', content: match.quote });
    view(<Dashboard />);
    await userEvent.click(await screen.findByRole('link', { name: /Talk it through/ }));
    await screen.findByDisplayValue(match.question);
    expect(experienceAPI.selection).toHaveBeenCalledWith('capture', 'n1', null);
    expect(aiChatAPI.sendMessage).not.toHaveBeenCalled();
  });
});
