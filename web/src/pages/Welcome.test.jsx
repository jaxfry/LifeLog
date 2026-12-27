import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import Welcome from './Welcome';
import { listWelcomeDrafts, saveWelcomeDraft } from '../services/welcomeDraft';

afterEach(() => { cleanup(); window.localStorage.clear(); vi.restoreAllMocks(); });

function renderWelcome() {
  return render(<MemoryRouter><Welcome /></MemoryRouter>);
}

async function toFirstThing(helper = false) {
  fireEvent.click(screen.getByRole('button', { name: /Start|Save something new/ }));
  fireEvent.click(screen.getByRole('button', {
    name: helper ? /someone is helping me/ : /No, just me/,
  }));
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
    // Assisted-setup boundaries, in plain words.
    expect(screen.getByText(/cut them off any time/)).toBeTruthy();
    expect(screen.getByText(/does not give them your account, your password, or your memories/)).toBeTruthy();
    expect(screen.getByText(/nothing is sent to them/)).toBeTruthy();
    expect(screen.getByText(/Only save when you say yes/)).toBeTruthy();
  });

  it('spoken prompt, assisted path, honest not-sent-yet receipt', async () => {
    const speak = vi.fn();
    window.speechSynthesis = { speak, cancel: vi.fn() };
    window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
    renderWelcome();
    fireEvent.click(screen.getByRole('button', { name: /Read this aloud/ }));
    expect(speak).toHaveBeenCalled();
    expect(speak.mock.calls[0][0].text).toMatch(/remembers things/);

    await toFirstThing(true);
    expect(screen.getByText(/only save\s+when they say yes/)).toBeTruthy(); // helper boundary at save
    fireEvent.change(screen.getByLabelText(/Your one thing/),
      { target: { value: 'Clinic on Tuesday at 10' } });
    fireEvent.click(screen.getByRole('button', { name: /Save this one thing/ }));

    // Honest pre-sign-in state: kept here, NOT in LifeLog yet.
    expect(await screen.findByText(/Kept on this device\. Not sent yet\./)).toBeTruthy();
    expect(screen.getByText(/not in\s+your LifeLog yet/)).toBeTruthy();
    expect(screen.getByText(/still be here when you come back/)).toBeTruthy();
    expect(screen.getByText(/if this device is lost/)).toBeTruthy();
    const [draft] = await listWelcomeDrafts();
    expect(draft).toMatchObject({ text: 'Clinic on Tuesday at 10', helper: true, state: 'waiting' });
    expect(screen.getByRole('link', { name: /already have an account/ })).toBeTruthy();
    expect(screen.getByText(/helper should look away/)).toBeTruthy();
    expect(speak.mock.calls.at(-1)[0].text).toMatch(/not sent yet/);
  });

  it('photo draft keeps the actual image, previewed, and survives return', async () => {
    URL.createObjectURL = vi.fn(() => 'blob:preview');
    URL.revokeObjectURL = vi.fn();
    const first = renderWelcome();
    await toFirstThing();
    const file = new File(['jpeg-bytes-here'], 'letter.jpg', { type: 'image/jpeg' });
    fireEvent.change(screen.getByLabelText(/Take a photo of it/), { target: { files: [file] } });
    expect(screen.getByAltText(/photo you just took/)).toBeTruthy();
    expect(screen.getByText(/photo itself will be kept/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Save this one thing/ }));
    expect(await screen.findByText(/Your photo is kept on this device/)).toBeTruthy();
    const [draft] = await listWelcomeDrafts();
    expect(await draft.photoFile.text()).toBe('jpeg-bytes-here');

    // Abandon sign-in, come back later: draft is offered, not lost.
    first.unmount();
    renderWelcome();
    expect(await screen.findByText(/You already saved something on this device/)).toBeTruthy();
    expect(screen.getByText(/has not been sent yet/)).toBeTruthy();
    expect(screen.getByRole('link', { name: /Sign in to add it/ })).toBeTruthy();
    // Discard is explicit and two-step.
    fireEvent.click(screen.getByRole('button', { name: /^Throw it away$/ }));
    expect(await listWelcomeDrafts()).toHaveLength(1);
    fireEvent.click(screen.getByRole('button', { name: /throw it away for good/ }));
    expect(await screen.findByRole('button', { name: /Start — no account needed/ })).toBeTruthy();
    expect(await listWelcomeDrafts()).toEqual([]);
  });

  it('storage failure shows no receipt and keeps the words on screen', async () => {
    const real = window.localStorage.setItem.bind(window.localStorage);
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation((k, v) => {
      if (k === 'lifelog-welcome-drafts-v2') throw new Error('quota');
      return real(k, v);
    });
    renderWelcome();
    await toFirstThing();
    fireEvent.change(screen.getByLabelText(/Your one thing/),
      { target: { value: 'Clinic on Tuesday' } });
    fireEvent.click(screen.getByRole('button', { name: /Save this one thing/ }));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByText(/NOT saved yet/)).toBeTruthy();
    expect(screen.getByLabelText(/Your one thing/).value).toBe('Clinic on Tuesday');
    expect(screen.queryByText(/Kept on this device/)).toBeNull();
  });

  it('returning draft words stay hidden until the owner taps to show them', async () => {
    await saveWelcomeDraft({ text: 'Clinic on Tuesday at 10', helper: true });
    renderWelcome();
    expect(await screen.findByText(/You already saved something/)).toBeTruthy();
    expect(screen.queryByText(/Clinic on Tuesday at 10/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Show my saved words/ }));
    expect(screen.getByText(/Clinic on Tuesday at 10/)).toBeTruthy();
  });

  it('returning with a saved receipt shows it was added once', async () => {
    await saveWelcomeDraft({ text: 'Bins', helper: false });
    const records = JSON.parse(window.localStorage.getItem('lifelog-welcome-drafts-v2'));
    records[0] = { ...records[0], state: 'saved', captureId: 'cap-9', text: '' };
    window.localStorage.setItem('lifelog-welcome-drafts-v2', JSON.stringify(records));
    renderWelcome();
    expect(await screen.findByText(/Your saved thing is in your LifeLog/)).toBeTruthy();
    expect(screen.getByRole('link', { name: /See it in LifeLog/ })).toBeTruthy();
  });
});
