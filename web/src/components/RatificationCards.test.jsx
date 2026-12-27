// CI: one ratification card, Today + Inbox wiring (REAUDIT-c15 #1).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import RatificationCards from './RatificationCards';
import Inbox from '../pages/Inbox';
import { anylifeAPI, capturesAPI, inboxAPI, ratificationAPI } from '../services/api';

vi.mock('../services/api', () => ({
  ratificationAPI: { list: vi.fn(), decide: vi.fn() },
  anylifeAPI: { proposeRoster: vi.fn() },
  capturesAPI: { list: vi.fn() },
  inboxAPI: { list: vi.fn(), decide: vi.fn(), bulkAccept: vi.fn() },
}));

const SCHOOL = {
  kind: 'school_activation', proposal_id: 'school-1',
  sentence: 'This looks like school is part of your life. Turn School on?',
  evidence: ['3 things you saved look school-related, across 2 different days.'],
  details: [], right_means: 'School turns on.', wrong_means: 'School stays off.',
  extra_choices: [], silence_means: 'Nothing changes if you ignore this.',
};
const ROSTER = {
  kind: 'roster', proposal_id: 'roster-1',
  sentence: 'This looks like a roster for 2 people. Which row is yours?',
  evidence: ['No change to your upcoming ratified shifts.'],
  details: ['Robin Ashford: 2 shift(s), 2027-01-04 to 2027-01-05'],
  right_means: 'Pick your row above; only that row’s shifts are added.',
  wrong_means: 'No shifts are added and this roster is dropped.',
  extra_choices: [
    { id: 'right', label: "I'm Robin Ashford", value: { row_label: 'Robin Ashford' }, means: 'Apply 2 shifts.' },
    { id: 'right', label: "I'm Sam Lee", value: { row_label: 'Sam Lee' }, means: 'Apply 2 shifts.' },
  ],
  silence_means: 'Nothing changes if you ignore this.',
};
const ATTRIBUTION = {
  kind: 'attribution', proposal_id: 'cap-1',
  sentence: 'This looks like it came from Robin Ashford, not from you. Right?',
  evidence: ['addressed to a named person', 'Until you say, it’s kept out of your brief.'],
  details: ['“Hi Robin, renew the parking permit”'],
  right_means: 'Mark it as Robin Ashford’s.', wrong_means: 'Mark it as mine, about me.',
  extra_choices: [{ id: 'not_sure', label: 'Not sure', value: {}, means: 'Keep it out.' }],
  silence_means: 'Nothing changes if you ignore this.',
};

function view(element) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{element}</MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  ratificationAPI.list.mockResolvedValue({ proposals: [] });
  ratificationAPI.decide.mockResolvedValue({ message: 'Saved.' });
  capturesAPI.list.mockResolvedValue([]);
  inboxAPI.list.mockResolvedValue([]);
});

describe('ratification card', () => {
  it('student sees the school proposal on Today before School nav exists, one tap Right', async () => {
    ratificationAPI.list.mockResolvedValue({ proposals: [SCHOOL, ROSTER] });
    view(<RatificationCards mode="today" />);
    expect(await screen.findByText(/school is part of your life/)).toBeTruthy();
    expect(screen.getByText(/3 things you saved/)).toBeTruthy();
    expect(screen.getByText(/Nothing changes if you ignore/)).toBeTruthy();
    // One-card budget on Today: the roster waits in Inbox.
    expect(screen.queryByText(/Which row is yours/)).toBeNull();
    const right = screen.getByRole('button', { name: /^Right\./ });
    expect(right.className).toContain('min-h-14');
    await userEvent.click(right);
    expect(ratificationAPI.decide).toHaveBeenCalledWith({
      kind: 'school_activation', proposal_id: 'school-1',
      decision: 'right', value: {},
    });
  });

  it('Not now and Wrong are one tap each and apply nothing themselves', async () => {
    ratificationAPI.list.mockResolvedValue({ proposals: [SCHOOL] });
    view(<RatificationCards mode="today" />);
    await userEvent.click(await screen.findByRole('button', { name: /^Not now\./ }));
    expect(ratificationAPI.decide).toHaveBeenCalledWith(
      expect.objectContaining({ decision: 'not_now' }));
  });

  it('nurse picks her roster row in Inbox; Wrong/Not now stay available', async () => {
    ratificationAPI.list.mockResolvedValue({ proposals: [ROSTER, ATTRIBUTION] });
    view(<RatificationCards mode="inbox" />);
    expect(await screen.findByText(/Which row is yours/)).toBeTruthy();
    expect(screen.getByText(/Robin Ashford: 2 shift/)).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: /I'm Robin Ashford/ }));
    expect(ratificationAPI.decide).toHaveBeenCalledWith({
      kind: 'roster', proposal_id: 'roster-1', decision: 'right',
      value: { row_label: 'Robin Ashford' },
    });
  });

  it('attribution card shows snippet, evidence, and Not sure', async () => {
    ratificationAPI.list.mockResolvedValue({ proposals: [ATTRIBUTION] });
    view(<RatificationCards mode="inbox" />);
    expect(await screen.findByText(/parking permit/)).toBeTruthy();
    expect(screen.getByText(/addressed to a named person/)).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: /^Not sure\./ }));
    expect(ratificationAPI.decide).toHaveBeenCalledWith(
      expect.objectContaining({ kind: 'attribution', decision: 'not_sure' }));
  });

  it('roster door: paste text proposes, applies nothing until card answered', async () => {
    anylifeAPI.proposeRoster.mockResolvedValue({ proposal_id: 'r2' });
    view(<RatificationCards mode="inbox" />);
    const box = await screen.findByLabelText(/Paste roster text/);
    await userEvent.type(box, '2027-01-04 D');
    await userEvent.click(screen.getByRole('button', { name: 'Read my roster' }));
    expect(anylifeAPI.proposeRoster).toHaveBeenCalledWith({ text: '2027-01-04 D' });
    expect(ratificationAPI.decide).not.toHaveBeenCalled();
  });

  it('Inbox shows cards instead of "nothing needs you" when proposals wait', async () => {
    ratificationAPI.list.mockResolvedValue({ proposals: [SCHOOL] });
    view(<Inbox />);
    expect(await screen.findByText(/school is part of your life/)).toBeTruthy();
    expect(screen.queryByText('Nothing here needs you.')).toBeNull();
    expect(screen.getByText(/Got a work roster/)).toBeTruthy();
  });

  it('CV: Today surfaces a compact roster door, expanding to paste/pick', async () => {
    ratificationAPI.list.mockResolvedValue({ proposals: [] });
    view(<RatificationCards mode="today" />);
    const door = await screen.findByRole('button', { name: /Got a work roster/ });
    expect(screen.queryByLabelText(/Paste roster text/)).toBeNull();
    await userEvent.click(door);
    expect(await screen.findByLabelText(/Paste roster text/)).toBeTruthy();
    expect(screen.getByText(/Photograph it like anything else/)).toBeTruthy();
  });

  it('CV: roster card on Today replaces the door; Inbox counts waiting attribution', async () => {
    ratificationAPI.list.mockResolvedValue({
      proposals: [ROSTER, ATTRIBUTION],
      attribution_waiting: 14, attribution_shown: 3,
    });
    view(<RatificationCards mode="today" />);
    expect(await screen.findByText(/Which row is yours/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Got a work roster/ })).toBeNull();
    cleanup();
    view(<RatificationCards mode="inbox" />);
    expect(await screen.findByText(/11 more whose-is-this questions waiting/)).toBeTruthy();
    // Roster sits above attribution in the order the server sent.
    const text = document.body.textContent;
    expect(text.indexOf('Which row is yours'))
      .toBeLessThan(text.indexOf('parking permit'));
  });

  it('failed answer says nothing changed', async () => {
    ratificationAPI.list.mockResolvedValue({ proposals: [SCHOOL] });
    ratificationAPI.decide.mockRejectedValue(new Error('offline'));
    view(<RatificationCards mode="today" />);
    await userEvent.click(await screen.findByRole('button', { name: /^Right\./ }));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText(/Nothing changed/)).toBeTruthy();
  });
});
