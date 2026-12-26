import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import Welcome from './Welcome';

afterEach(() => { cleanup(); window.localStorage.clear(); vi.restoreAllMocks(); });

function renderWelcome() {
  return render(<MemoryRouter><Welcome /></MemoryRouter>);
}

describe('retiree front door', () => {
  it('minute zero: no login, password, or secrets wall; one thing at a time', () => {
    const { container } = renderWelcome();
    expect(screen.getByText(/Step 1 of 4/)).toBeTruthy();
    expect(screen.getByRole('heading').className).toMatch(/text-5xl/);
    expect(container.querySelector('input[type="password"]')).toBeNull();
    expect(screen.queryByLabelText(/password|token|secret|username/i)).toBeNull();
    expect(screen.queryByText(/clinic on Tuesday/i)).toBeNull(); // later step hidden
    fireEvent.click(screen.getByRole('button', { name: /Start — no account needed/ }));
    expect(screen.getByText(/Step 2 of 4/)).toBeTruthy();
    expect(screen.getByText(/cut them off any time/)).toBeTruthy(); // assisted setup
  });

  it('spoken prompt, assisted path, local draft receipt, sign-in deferred', () => {
    const speak = vi.fn();
    window.speechSynthesis = { speak, cancel: vi.fn() };
    window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
    renderWelcome();
    fireEvent.click(screen.getByRole('button', { name: /Read this aloud/ }));
    expect(speak).toHaveBeenCalled();
    expect(speak.mock.calls[0][0].text).toMatch(/remembers things/);

    fireEvent.click(screen.getByRole('button', { name: /Start/ }));
    fireEvent.click(screen.getByRole('button', { name: /someone is helping me/ }));
    fireEvent.change(screen.getByLabelText(/Your one thing/),
      { target: { value: 'Clinic on Tuesday at 10' } });
    fireEvent.click(screen.getByRole('button', { name: /Save this one thing/ }));

    expect(screen.getByText(/Saved\. You can put it out of your mind/)).toBeTruthy();
    expect(JSON.parse(window.localStorage.getItem('lifelog-welcome-draft')))
      .toMatchObject({ text: 'Clinic on Tuesday at 10', helper: true });
    expect(screen.getByRole('link', { name: /already have an account/ })).toBeTruthy();
  });
});
