import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import VoiceAsk from './VoiceAsk';

const CITED = {
  question: 'where is the blue recorder',
  spoken_text: 'From your note: The blue recorder is in the top drawer.',
  display_text: 'From your note: The blue recorder is in the top drawer.',
  abstained: false,
  confidence: 'high',
  citations: [{
    source_type: 'capture', source_id: 'cap-1', title: 'Desk note',
    quote: 'The blue recorder is in the top drawer.',
    occurred_at: '2026-12-20T12:00:00Z', coverage: 0.9,
  }],
};
const ABSTAINED = {
  question: 'what is my blood type',
  spoken_text: 'I don’t have anything saved that answers that.',
  display_text: 'I don’t have anything saved that answers that.',
  abstained: true, confidence: 'none', citations: [],
};

let recognition;
class FakeRecognition {
  constructor() { recognition = this; }
  start() {}
  stop() { this.onend?.(); }
  abort() {}
  hear(text) {
    this.onresult?.({ results: [[{ transcript: text }]] });
  }
  fail(error) { this.onerror?.({ error }); this.onend?.(); }
}

let utterances;
beforeEach(() => {
  utterances = [];
  window.SpeechRecognition = FakeRecognition;
  window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
  window.speechSynthesis = {
    speak: vi.fn((u) => utterances.push(u)),
    cancel: vi.fn(),
  };
});
afterEach(() => {
  cleanup();
  delete window.SpeechRecognition;
  delete window.webkitSpeechRecognition;
  delete window.speechSynthesis;
  delete window.SpeechSynthesisUtterance;
});

const renderAsk = (ask) => render(
  <MemoryRouter><VoiceAsk ask={ask} /></MemoryRouter>,
);

describe('VoiceAsk (CU2 web push-to-talk)', () => {
  it('push-to-talk asks once and speaks spoken_text verbatim with citations', async () => {
    const ask = vi.fn(async () => CITED);
    renderAsk(ask);
    fireEvent.click(screen.getByRole('button', { name: /tap and ask/i }));
    act(() => recognition.hear('where is the blue recorder'));
    expect(screen.getByText(/Heard so far/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /listening/i }));
    await waitFor(() => expect(ask).toHaveBeenCalledTimes(1));
    expect(ask).toHaveBeenCalledWith('where is the blue recorder');
    await screen.findByText(CITED.spoken_text);
    expect(utterances.map((u) => u.text)).toEqual([CITED.spoken_text]);
    expect(screen.getByText(/Your note · Desk note/)).toBeTruthy();
    expect(screen.getByText(/“The blue recorder is in the top drawer\.”/)).toBeTruthy();
    expect(screen.getByRole('link', { name: /open the original/i })
      .getAttribute('href')).toBe('/captures/cap-1');
    // Privacy honesty: browser may send audio to its maker; answer is audible.
    expect(screen.getByText(/send\s+the audio to their maker/)).toBeTruthy();
    expect(screen.getByText(/anyone nearby can hear it/)).toBeTruthy();
    // No pre-flight pickers.
    expect(document.querySelectorAll('select')).toHaveLength(0);
  });

  it('speaks the abstention verbatim and shows no citations', async () => {
    const ask = vi.fn(async () => ABSTAINED);
    renderAsk(ask);
    fireEvent.change(screen.getByLabelText(/type your question/i),
      { target: { value: 'what is my blood type' } });
    fireEvent.click(screen.getByRole('button', { name: /^ask$/i }));
    await screen.findByText(ABSTAINED.spoken_text);
    expect(utterances.map((u) => u.text)).toEqual([ABSTAINED.spoken_text]);
    expect(screen.getByText('No matching record')).toBeTruthy();
    expect(screen.queryByRole('link', { name: /open the original/i })).toBeNull();
  });

  it('hear-again replays verbatim; stop cancels speech', async () => {
    renderAsk(vi.fn(async () => CITED));
    fireEvent.change(screen.getByLabelText(/type your question/i),
      { target: { value: 'recorder?' } });
    fireEvent.click(screen.getByRole('button', { name: /^ask$/i }));
    await screen.findByText(CITED.spoken_text);
    fireEvent.click(screen.getByRole('button', { name: /hear it again/i }));
    expect(utterances.map((u) => u.text)).toEqual([CITED.spoken_text, CITED.spoken_text]);
    fireEvent.click(screen.getByRole('button', { name: /stop speaking/i }));
    expect(window.speechSynthesis.cancel).toHaveBeenCalled();
  });

  it('mic permission denial is honest and typed fallback still works', async () => {
    const ask = vi.fn(async () => CITED);
    renderAsk(ask);
    fireEvent.click(screen.getByRole('button', { name: /tap and ask/i }));
    act(() => recognition.fail('not-allowed'));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByRole('alert').textContent).toMatch(/microphone is blocked/i);
    expect(ask).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText(/type your question/i),
      { target: { value: 'where is the blue recorder' } });
    fireEvent.click(screen.getByRole('button', { name: /^ask$/i }));
    await screen.findByText(CITED.spoken_text);
    expect(ask).toHaveBeenCalledWith('where is the blue recorder');
  });

  it('no-speech and unsupported browser never pretend to listen', async () => {
    const ask = vi.fn(async () => CITED);
    const { unmount } = renderAsk(ask);
    fireEvent.click(screen.getByRole('button', { name: /tap and ask/i }));
    act(() => recognition.stop());
    expect((await screen.findByRole('alert')).textContent).toMatch(/did not hear/i);
    expect(ask).not.toHaveBeenCalled();
    unmount();

    delete window.SpeechRecognition;
    renderAsk(ask);
    expect(screen.queryByRole('button', { name: /tap and ask/i })).toBeNull();
    expect(screen.getByText(/cannot listen/i)).toBeTruthy();
    expect(screen.getByLabelText(/type your question/i)).toBeTruthy();
  });

  it('server failure keeps the question for retry and speaks nothing', async () => {
    const ask = vi.fn(async () => { throw new Error('down'); });
    renderAsk(ask);
    const input = screen.getByLabelText(/type your question/i);
    fireEvent.change(input, { target: { value: 'where is the blue recorder' } });
    fireEvent.click(screen.getByRole('button', { name: /^ask$/i }));
    expect((await screen.findByRole('alert')).textContent)
      .toMatch(/could not answer just now/i);
    expect(input.value).toBe('where is the blue recorder');
    expect(utterances).toEqual([]);
  });

  it('targets are large', () => {
    renderAsk(vi.fn(async () => CITED));
    for (const name of [/tap and ask/i, /^ask$/i]) {
      expect(screen.getByRole('button', { name }).className).toMatch(/min-h-16/);
    }
    expect(screen.getByLabelText(/type your question/i).className).toMatch(/min-h-16/);
  });
});
