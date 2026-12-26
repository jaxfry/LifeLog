import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import WorkDetail from './WorkDetail';
import { personalAPI } from '../services/api';

vi.mock('../services/api', () => ({ personalAPI: { setReminder: vi.fn(), reminderFeedback: vi.fn(), activeFocus: vi.fn(), commitment: vi.fn(), breakdown: vi.fn(), workload: vi.fn(), progress: vi.fn(), outcome: vi.fn(), startFocus: vi.fn(), finishFocus: vi.fn() } }));
let record;
afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  record = { id: 'task', title: 'Scholarship profile', status: 'planned', due_at: null,
    description: 'Write and submit the profile.', data: { due_date: '2026-10-26', fulfillment_action: 'submit', source_verified: false } };
  personalAPI.activeFocus.mockResolvedValue(null);
  personalAPI.commitment.mockImplementation(async () => record);
  personalAPI.breakdown.mockResolvedValue([{ id: 'step', title: 'Write the profile', status: 'ready' }]);
  personalAPI.workload.mockResolvedValue({ next_action: { commitment_id: 'task', step: { title: 'Write the profile', evidence_quote: 'write it and all that' } } });
  personalAPI.outcome.mockImplementation(async (id, state) => {
    record = { ...record, status: state === 'finished' ? 'in_progress' : 'completed', data: { ...record.data,
      fulfillment_pending: state === 'finished', completion_verification: { state, verified: false } } };
    return record;
  });
});
function view() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/work/task']}><Routes><Route path="/work/:id" element={<WorkDetail />} /></Routes></MemoryRouter></QueryClientProvider>);
}

describe('Shared work without School setup', () => {
  it('shows the origin of a reminder and clears it without changing the deadline timezone', async () => {
    const user = userEvent.setup();
    record.data.deadline_timezone = 'America/Vancouver';
    personalAPI.workload.mockResolvedValue({ items: [{ id: 'task', reminder_at: '2027-01-01T17:00:00Z', reminder_default: 'instructions' }] });
    personalAPI.setReminder.mockResolvedValue({ cleared: true });
    view();
    await screen.findByText(/From what you told LifeLog/);
    await user.click(screen.getByRole('button', { name: 'Off' }));
    expect(personalAPI.setReminder).toHaveBeenCalledWith('task', { clear: true, deadline_timezone: 'America/Vancouver' });
    await screen.findByText('Pending reminder cleared.');
  });

  it('corrects reminder timing on the reminder itself, no settings maze', async () => {
    const user = userEvent.setup();
    personalAPI.workload.mockResolvedValue({ items: [{ id: 'task', reminder_at: '2027-01-01T17:00:00Z', reminder_default: 'learned' }] });
    personalAPI.reminderFeedback.mockResolvedValue({ cleared: false, scheduled_for: '2027-01-01T19:00:00Z' });
    view();
    await screen.findByText(/Timed from your habits/);
    await user.click(screen.getByRole('button', { name: 'Too early' }));
    expect(personalAPI.reminderFeedback).toHaveBeenCalledWith('task', 'too_early');
    await screen.findByText(/Future reminders will lean that way too/);
    expect(screen.getByRole('button', { name: 'Too late' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Never for this' })).toBeTruthy();
  });

  it('shows a date without inventing a clock time and separates preparation from submission', async () => {
    const user = userEvent.setup(); view();
    await screen.findByRole('heading', { name: 'Scholarship profile' });
    expect(screen.getByText(/time not stated/)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'I finished the work' }));
    await screen.findByText('Preparation is finished. Delivery or submission is still outstanding.');
    expect(personalAPI.outcome.mock.calls[0]).toEqual(['task', 'finished']);
    await user.click(screen.getByRole('button', { name: 'I submitted it' }));
    await screen.findByText(/Outcome: submitted/);
    expect(personalAPI.outcome.mock.calls[1]).toEqual(['task', 'submitted']);
    expect(screen.getByText(/Reported by you; not independently verified/)).toBeTruthy();
  });
  it('restores work in progress after reopening the page, with no minutes asked', async () => {
    personalAPI.activeFocus.mockResolvedValue({ id: 'saved-session', commitment_id: 'task' });
    view();
    await screen.findByRole('button', { name: 'Finish for now' });
    expect(personalAPI.startFocus).not.toHaveBeenCalled();
    expect(screen.getByRole('status')).toBeTruthy();
  });
  it('starts and finishes work without marking the whole obligation completed or asking minutes', async () => {
    const user = userEvent.setup(); personalAPI.startFocus.mockResolvedValue({ id: 'session' });
    personalAPI.finishFocus.mockResolvedValue({ id: 'session', status: 'completed' });
    view(); await screen.findByRole('button', { name: 'Start work' });
    expect(screen.queryByLabelText('Minutes')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Start work' }));
    await screen.findByRole('status');
    await user.click(screen.getByRole('button', { name: 'Finish for now' }));
    await screen.findByRole('button', { name: 'Start work' });
    expect(personalAPI.startFocus.mock.calls[0][0]).toMatchObject({ commitment_id: 'task', planned_minutes: 15 });
    expect(personalAPI.finishFocus.mock.calls[0]).toEqual(['session', { status: 'completed' }]);
    expect(personalAPI.outcome).not.toHaveBeenCalled();
  });
});
