import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import EgressPanel from './EgressPanel';

const base = {
  ledger_calls: 3,
  remote_calls: 2,
  local_calls: 1,
  payload_bytes: 9000,
  remote_payload_bytes: 8192,
  last_remote_egress_at: '2026-12-26T10:00:00',
  last_egress_at: '2026-12-26T10:00:00',
  evidence_items: 7,
  by_purpose: { legacy_interpretation: 2, legacy_embedding: 1 },
  by_provider_model: { 'openrouter:m1': 2, 'test:fake': 1 },
  excluded_before_egress: { sealed_partition: 4, sensitive_title: 1 },
  withheld_calls: 1,
  queued_calls: 0,
  usage_accounted: { calls: 5, input_tokens: 1234, by_operation: {} },
  coverage: {
    packet_ledgered: ['legacy_interpretation', 'legacy_embedding'],
    usage_accounted_only: 'older rows have no pre-send fingerprint',
    not_covered: 'connector pollers talk to their own providers',
  },
  recent: [{
    action: 'model_egress',
    target_type: 'legacy_interpretation',
    created_at: '2026-12-26T10:00:00',
    detail: {
      purpose: 'legacy_interpretation', operation: 'note_reading',
      provider: 'openrouter', model: 'm1', remote: true,
      payload_bytes: 4096, evidence_items: 3,
      packet_hash: 'abcdef0123456789abcdef',
      secret_payload_text: 'MUST-NOT-RENDER',
      api_key: 'sk-MUST-NOT-RENDER',
    },
  }],
};

const lanesOff = {
  lanes: [{ id: 'a', enabled: false }, { id: 'b', enabled: false }],
  provider: {
    egress_host: 'api.deepseek.com', key_configured: false,
    key_env: 'DEEPSEEK_API_KEY',
  },
};

describe('EgressPanel', () => {
  it('plain verdict, lanes-off caveat, and no planted content/key', () => {
    const { container } = render(
      <EgressPanel egress={base} modelStatus={lanesOff} />,
    );
    expect(screen.getByText(/2 model calls left this machine/)).toBeTruthy();
    expect(screen.getByText(/Lanes being off does not cover/)).toBeTruthy();
    expect(screen.getAllByText(/Note\/document interpretation/).length)
      .toBeGreaterThan(0);
    expect(screen.getByText(/sealed partition/)).toBeTruthy();
    expect(screen.getByText(/abcdef012345…/)).toBeTruthy();
    expect(screen.getByText(/older rows have no pre-send fingerprint/))
      .toBeTruthy();
    expect(container.textContent).not.toContain('MUST-NOT-RENDER');
  });

  it('usage-only history never reads as proven local-only', () => {
    render(
      <EgressPanel
        egress={{
          ...base, ledger_calls: 0, remote_calls: 0, local_calls: 0,
          by_purpose: {}, by_provider_model: {},
          excluded_before_egress: {}, recent: [],
        }}
        modelStatus={lanesOff}
      />,
    );
    expect(screen.getByText(/cannot prove nothing left/)).toBeTruthy();
  });

  it('empty ledger and error states stay honest', () => {
    render(
      <EgressPanel
        egress={{
          ...base, ledger_calls: 0, remote_calls: 0, local_calls: 0,
          usage_accounted: { calls: 0, input_tokens: 0 },
          by_purpose: {}, by_provider_model: {},
          excluded_before_egress: {}, recent: [],
        }}
      />,
    );
    expect(screen.getByText(/No model calls are recorded/)).toBeTruthy();
  });

  it('error does not imply nothing left', () => {
    render(<EgressPanel egress={null} error={new Error('x')} />);
    expect(screen.getByRole('alert').textContent)
      .toContain('says nothing about whether');
  });
});
