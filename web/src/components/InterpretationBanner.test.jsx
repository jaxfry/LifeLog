import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import InterpretationBanner from './InterpretationBanner';

describe('InterpretationBanner', () => {
  it('renders nothing when no lane is pending', () => {
    const { container } = render(
      <InterpretationBanner interpretation={{ pending: 0, banner: null }} />,
    );
    expect(container.textContent).toBe('');
  });

  it('surfaces the stale banner with paused lanes', () => {
    render(
      <InterpretationBanner
        interpretation={{
          pending: 2,
          stale: true,
          banner: 'Interpretation paused (obligation extraction), 2 pending; structure may be stale',
          by_purpose: {
            obligation_extraction: { pending: 2, stale: true },
            stakes_tier: { pending: 0, stale: false },
          },
          last_success_at: '2027-01-01T03:45:00',
        }}
      />,
    );
    expect(screen.getByRole('status').textContent).toContain('structure may be stale');
    expect(screen.getByText(/Paused: obligation extraction \(2\)/)).toBeTruthy();
    expect(screen.getByText(/saved records and reminders still work/)).toBeTruthy();
  });
});
