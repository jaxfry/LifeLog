import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import AnyLife from './AnyLife';
import {
  anylifeAPI, capturesAPI, openLoopsAPI, personalDayAPI,
} from '../services/api';

vi.mock('../services/api', () => ({
  anylifeAPI: {
    surface: vi.fn(), scanShapeProposals: vi.fn(), acceptShapeProposal: vi.fn(),
  },
  personalDayAPI: {
    get: vi.fn(), propose: vi.fn(), ratify: vi.fn(), clear: vi.fn(),
  },
  openLoopsAPI: {
    list: vi.fn(), ratify: vi.fn(), drop: vi.fn(), done: vi.fn(),
    snooze: vi.fn(), draft: vi.fn(), approveDraft: vi.fn(),
  },
  capturesAPI: { correctAttribution: vi.fn() },
}));

const SURFACE = {
  personal_day: {
    timezone: 'America/Vancouver',
    anchor: null,
    proposal: {
      boundary_time: '17:00', sleep_start: '08:00', sleep_end: '16:00',
      confidence: 0.74, evidence: 'wake times cluster near 17:00',
    },
    current: { label: '2026-12-26', boundary_time: '00:00', source: 'default' },
    proposal_applied: false,
  },
  commitments: {
    shaped: [{
      id: 'c1', title: 'Feed the baby', status: 'planned',
      shape: { type: 'interval', every_minutes: 180, inferred: true },
      shape_state: { state: 'unknown', minutes_since_last: null },
      subject: { kind: 'other', label: 'Baby' },
    }],
    plain_due_count: 2,
  },
  open_loops: [{
    id: 'loop1', kind: 'owe_deliverable', state: 'proposed',
    origin: 'extraction', title: 'Send the contract', counterparty: 'Acme',
    why_now: 'promised Thursday', evidence: [{ quote: "I'll send it" }],
    confidence: 0.7, closure_state: 'none', draft_state: 'none',
    draft_text: null,
  }],
  attribution_queue: [{
    capture_id: 'cap1', kind: 'note', snippet: 'Partner logged a feed.',
    actor_kind: 'other', actor_label: 'Partner', subject_kind: 'other',
    subject_label: 'Baby', attribution_source: 'inferred',
    attribution_confidence: 0.5,
  }],
  subject_walls: {
    state: 'enforced',
    enforced_today: ['subject partitions with recorded consent'],
    not_built: ['subject tagging for derived claims/threads/open-loops'],
    partitions: [],
    subjects: [{
      kind: 'other', label: 'Baby', captures: 3, commitments: 1,
      quarantined_captures: 1, wall: 'label',
    }],
  },
  voice_ratify: {
    ratify_grants: [{
      id: 'g1', name: 'Solace clock', active: true, scope: 'whole_life',
    }],
    any_active_ratify_grant: true,
    pending_voice_ratifiable: 1,
    pending_by_kind: { commitment_acceptance: 1 },
    max_questions_per_day: 1,
    answered_today_utc: 0,
    last_answer: null,
    never_by_voice: 'Identity structure is never ratified by voice.',
  },
};

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  anylifeAPI.surface.mockResolvedValue(SURFACE);
  personalDayAPI.ratify.mockResolvedValue({});
  openLoopsAPI.ratify.mockResolvedValue({});
  capturesAPI.correctAttribution.mockResolvedValue({});
  anylifeAPI.scanShapeProposals.mockResolvedValue({
    created: 0,
    proposals: [{
      capture_id: 'cap2', proposal_key: 'k'.repeat(32),
      title: 'Acme owes me CAD 1200', evidence: 'Acme owes me CAD 1,200',
      confidence: 0.82,
      shape: {
        type: 'owed_to_me', counterparty: 'Acme', amount: 1200,
        currency: 'CAD', state: 'sent',
      },
      subject: { kind: 'self', label: null },
    }],
  });
  anylifeAPI.acceptShapeProposal.mockResolvedValue({ created: true });
});

function mount() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter><AnyLife /></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('AnyLife surface', () => {
  it('shows the personal-day proposal as unapplied and ratifies in one tap', async () => {
    mount();
    expect(await screen.findByText(/I think your day starts around/))
      .toBeTruthy();
    expect(screen.getByText(/only a proposal/)).toBeTruthy();
    expect(screen.getByText(/wake times cluster near 17:00/)).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Yes, that’s my day' }));
    expect(personalDayAPI.ratify).toHaveBeenCalledWith({});
  });

  it('surfaces shapes honestly, scans captures, and accepts a proposal', async () => {
    mount();
    expect(await screen.findByText(/last done unknown/)).toBeTruthy();
    expect(screen.getByText(/About Baby, not you/)).toBeTruthy();
    await userEvent.click(
      screen.getByRole('button', { name: 'Look in my captures for these' }));
    expect(await screen.findByText(/From your capture/)).toBeTruthy();
    await userEvent.click(
      screen.getByRole('button', { name: 'Yes, track it like that' }));
    expect(anylifeAPI.acceptShapeProposal).toHaveBeenCalledWith(
      'cap2', 'k'.repeat(32));
  });

  it('shows proposed loops as unconfirmed and ratifies them', async () => {
    mount();
    expect(await screen.findByText(/proposed — not confirmed/)).toBeTruthy();
    expect(screen.getByText(/Why now: promised Thursday/)).toBeTruthy();
    await userEvent.click(
      screen.getByRole('button', { name: 'Yes, that’s still open' }));
    expect(openLoopsAPI.ratify).toHaveBeenCalledWith('loop1');
  });

  it('offers one-tap attribution correction', async () => {
    mount();
    expect(await screen.findByText('Partner logged a feed.')).toBeTruthy();
    await userEvent.click(
      screen.getByRole('button', { name: 'Mine, about me' }));
    expect(capturesAPI.correctAttribution).toHaveBeenCalledWith(
      'cap1', { actor_kind: 'owner', subject_kind: 'self' });
  });

  it('renders cards in the owner language with slow cadences as rhythms', async () => {
    anylifeAPI.surface.mockResolvedValue({
      ...SURFACE,
      language: 'fr',
      labels: {
        your_day: 'Votre journée',
        shapes: 'Ce qui se répète, attend, ou vous est dû',
        open_loops: 'En attente de quelqu’un (ou l’inverse)',
        attribution: 'De qui est-ce, et à propos de qui ?',
        voice: 'Questions par la voix',
        people: 'Les personnes concernées',
        reminder_timing: 'Quand les rappels arrivent',
        page_title: 'Votre journée',
      },
      reminder_timing: {
        preset: 'standard', preset_chosen: false, learned_applies: true,
        learned: {
          lead_days: 1, local_time: '19:00', sample_count: 8,
          confidence: 0.8, evidence: [],
        },
      },
      commitments: {
        plain_due_count: 0,
        shaped: [{
          id: 'c2', title: 'Renouveler le passeport', status: 'planned',
          shape: { type: 'interval', every_minutes: 365 * 1440 },
          shape_state: {
            state: 'due_soon', minutes_since_last: 345 * 1440,
            cadence: { kind: 'annual', days_until_next: 20 },
          },
          subject: { kind: 'self', label: null },
        }],
      },
    });
    mount();
    expect(await screen.findByRole('heading', { level: 1, name: 'Votre journée' })).toBeTruthy();
    expect(screen.getByText('Quand les rappels arrivent')).toBeTruthy();
    expect(screen.getByText(/D’après vos habitudes/)).toBeTruthy();
    // Annual rhythm in French, title verbatim, no minute counts.
    expect(screen.getByText(/chaque année · bientôt/)).toBeTruthy();
    expect(screen.getByText(/prochaine fois dans 20 jours/)).toBeTruthy();
    expect(screen.getByText('Renouveler le passeport')).toBeTruthy();
  });

  it('states voice status and that each person stays separate', async () => {
    mount();
    expect(await screen.findByText(/Solace clock — active/)).toBeTruthy();
    expect(screen.getByText(/at most 1 question a day/)).toBeTruthy();
    expect(screen.getByText(/never ratified by voice/)).toBeTruthy();
    expect(screen.getByText(/Each person's records stay separate/))
      .toBeTruthy();
    expect(screen.getByText(/subject tagging for derived claims/)).toBeTruthy();
  });
});
