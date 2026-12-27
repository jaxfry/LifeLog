import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import WelcomeDraftBanner from './WelcomeDraftBanner';
import { capturesAPI } from '../services/api';
import { listWelcomeDrafts, saveWelcomeDraft } from '../services/welcomeDraft';

vi.mock('../services/api', () => ({
  capturesAPI: { createNote: vi.fn(), createFiles: vi.fn() },
}));

afterEach(() => { cleanup(); window.localStorage.clear(); vi.clearAllMocks(); });

describe('signed-in welcome receipt', () => {
  it('sends the waiting draft once on arrival and shows the receipt', async () => {
    capturesAPI.createNote.mockResolvedValue({ capture: { id: 'cap-1' } });
    await saveWelcomeDraft({ text: 'Clinic on Tuesday', helper: false });
    render(<MemoryRouter><WelcomeDraftBanner /></MemoryRouter>);
    expect(await screen.findByText(/Saved in your LifeLog/)).toBeTruthy();
    expect(capturesAPI.createNote).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('link', { name: /See it/ })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /^Done$/ }));
    await waitFor(async () => expect(await listWelcomeDrafts()).toEqual([]));
  });

  it('failed send stays visible with retry; nothing is dropped', async () => {
    capturesAPI.createFiles
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue({ capture: { id: 'cap-2' } });
    await saveWelcomeDraft({
      text: '', helper: true,
      photoFile: new File(['jpeg'], 'letter.jpg', { type: 'image/jpeg' }),
    });
    render(<MemoryRouter><WelcomeDraftBanner /></MemoryRouter>);
    expect(await screen.findByText(/not in LifeLog yet/)).toBeTruthy();
    expect(screen.getByText(/will not be thrown away/)).toBeTruthy();
    expect(await listWelcomeDrafts()).toHaveLength(1);

    fireEvent.click(screen.getByRole('button', { name: /Try adding it now/ }));
    expect(await screen.findByText(/Saved in your LifeLog/)).toBeTruthy();
    expect(capturesAPI.createFiles).toHaveBeenCalledTimes(2);
    const keys = capturesAPI.createFiles.mock.calls.map((c) => c[0].idempotencyKey);
    expect(keys[0]).toBe(keys[1]);
  });
});
