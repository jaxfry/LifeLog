import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import QuarantineRepairPanel from './QuarantineRepairPanel';

const DATA = {
  source: 'banking',
  mappable_kinds: ['balance', 'txn'],
  egress: {
    model_call: false, values_leave_device: false, banking_local_only: true,
    note: 'Proposals are generated locally; banking samples are headers and types only.',
  },
  drift: {
    status: 'drift_alarm_open', pending: 2, baseline_rate: 0,
    alarm_count: 1, unacknowledged_alarm: true,
    headline: 'Shape drift suspected: 2 record(s) quarantined.',
    last_alarm: { message: 'banking quarantine rate 100% (2/2)' },
  },
  groups: [{
    shape_fingerprint: 'debit,pan,payee,posted',
    shape_paths: ['debit', 'pan', 'payee', 'posted'],
    count: 2, replayable_count: 2, unreplayable_count: 0,
    codes: { unknown_shape: 2 }, reasons: ['unrecognized banking raw shape'],
    sample: { headers_only: true, records: [{ payee: '<str>', debit: '<str>' }] },
    suggested_kind: 'txn',
  }],
  proposals: [{
    id: 'p1', kind: 'txn', status: 'proposed',
    field_map: { amount_minor: 'debit', merchant_raw: 'payee' },
    transforms: { amount_minor: 'debit_to_signed_minor' },
    holdout: { records: 2, passed: 2, pass: true, failures: [] },
  }],
  adapters: [],
};

describe('QuarantineRepairPanel', () => {
  it('shows drift, redacted shape, proposal, and wires actions', () => {
    const onPropose = vi.fn();
    const onRatify = vi.fn();
    const onReplay = vi.fn();
    const onAckDrift = vi.fn();
    render(
      <QuarantineRepairPanel
        data={DATA} busy={false}
        onPropose={onPropose} onRatify={onRatify} onReject={vi.fn()}
        onReplay={onReplay} onDismiss={vi.fn()} onAckDrift={onAckDrift}
      />,
    );
    expect(screen.getByRole('status').textContent).toContain('Shape drift');
    expect(screen.getAllByText(/headers and types only/).length).toBeGreaterThan(0);
    expect(screen.getByText(/amount_minor ← debit/)).toBeTruthy();
    expect(screen.getByText(/debit_to_signed_minor/)).toBeTruthy();
    fireEvent.click(screen.getByText('Propose mapping locally'));
    expect(onPropose).toHaveBeenCalledWith('debit,pan,payee,posted', 'txn');
    fireEvent.click(screen.getByText('Ratify adapter'));
    expect(onRatify).toHaveBeenCalledWith('p1');
    fireEvent.click(screen.getByText('Replay quarantined'));
    expect(onReplay).toHaveBeenCalledWith('debit,pan,payee,posted');
    fireEvent.click(screen.getByText('Acknowledge drift alarm'));
    expect(onAckDrift).toHaveBeenCalled();
  });

  it('renders nothing when there is no quarantine or drift', () => {
    const { container } = render(
      <QuarantineRepairPanel
        data={{ groups: [], proposals: [], adapters: [],
          drift: { status: 'ok', pending: 0 } }}
      />,
    );
    expect(container.textContent).toBe('');
  });
});
