import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import ModelStatusPanel from './ModelStatusPanel';

const base = {
  overall: 'enabled_no_key',
  headline: 'Enabled but not working: Nightly brief phrasing. No model key is configured.',
  next_step: 'Set DEEPSEEK_API_KEY in the server environment and restart the server.',
  provider: {
    name: 'deepseek', model: 'deepseek-flash',
    egress_host: 'api.deepseek.com', remote: true,
    key_env: 'DEEPSEEK_API_KEY', key_configured: false,
  },
  lanes: [{
    id: 'brief_phrasing', label: 'Nightly brief phrasing',
    flag: 'MODEL_BRIEF_PHRASING_ENABLED', enabled: true,
    state: 'on_no_key', schedule: 'Nightly at 03:45 server time',
    egress: 'Only gate-admitted entries.', fallback: 'Template lines.',
    pending: 0, stale: false, last_success_at: null,
    ever_succeeded: false, egress_calls_7d: 0, last_egress_at: null,
  }],
  egress: { window_days: 7, calls: 0, last_egress_at: null, ledger: 'Content-free audit rows.' },
  guarantees: ['Sealed partitions never egress.'],
};

describe('ModelStatusPanel', () => {
  it('says on-but-no-key is not running, with exact next step', () => {
    render(<ModelStatusPanel status={base} />);
    expect(screen.getByText(/Enabled but not working/)).toBeTruthy();
    expect(screen.getByText(/On, but no key — not running/)).toBeTruthy();
    expect(screen.getByText(/Set DEEPSEEK_API_KEY/)).toBeTruthy();
    expect(screen.getByText(/not configured/)).toBeTruthy();
    expect(screen.getByText(/not yet proven/)).toBeTruthy();
    expect(screen.getByText(/api\.deepseek\.com/)).toBeTruthy();
  });

  it('ratification and per-lane switch are in-product controls', () => {
    const onRatify = vi.fn();
    const onSwitchLane = vi.fn();
    const ratified = {
      ...base,
      ratification: { ratified: true, ratified_at: '2027-01-04T12:00:00' },
      cost_caps: { background_daily_usd: 0.25, monthly_ceiling_cad: 10, interactive_reserve_fraction: 0.2 },
      lanes: [{ ...base.lanes[0], source: 'ratified', env_override: null, switchable: true }],
    };
    render(<ModelStatusPanel status={ratified} onRatify={onRatify} onSwitchLane={onSwitchLane} />);
    expect(screen.getByText(/Cost caps bind every lane/)).toBeTruthy();
    expect(screen.getAllByText(/ratification\./)[0]).toBeTruthy();
    fireEvent.click(screen.getByText('Switch this lane off'));
    expect(onSwitchLane).toHaveBeenCalledWith('brief_phrasing', false);
    fireEvent.click(screen.getByText(/Turn model lanes off/));
    expect(onRatify).toHaveBeenCalledWith(false);
  });

  it('error state keeps deterministic reassurance', () => {
    render(<ModelStatusPanel status={null} error={new Error('x')} />);
    expect(screen.getByRole('alert').textContent).toContain('Deterministic LifeLog is unaffected');
  });
});
