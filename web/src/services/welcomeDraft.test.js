import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  deleteWelcomeDraft, ingestWelcomeDrafts, listWelcomeDrafts,
  saveWelcomeDraft, waitingWelcomeDrafts,
} from './welcomeDraft';

// jsdom has no IndexedDB, so these run the verified localStorage
// fallback (photo as data URL). The IndexedDB path stores the same
// record shape with the Blob itself.
afterEach(() => {
  window.localStorage.clear(); vi.restoreAllMocks(); delete window.indexedDB;
});

const photo = () => new File(['fake-jpeg-bytes'], 'letter.jpg', { type: 'image/jpeg' });

describe('welcome draft store', () => {
  it('retains the actual photo bytes and words across a reload', async () => {
    const saved = await saveWelcomeDraft({
      text: 'Clinic letter', source: 'typed', helper: true, photoFile: photo(),
    });
    expect(saved.state).toBe('waiting');
    const [again] = await listWelcomeDrafts(); // fresh read = return visit
    expect(again.text).toBe('Clinic letter');
    expect(again.helper).toBe(true);
    expect(again.photoFile.name).toBe('letter.jpg');
    expect(again.photoFile.type).toBe('image/jpeg');
    expect(await again.photoFile.text()).toBe('fake-jpeg-bytes');
  });

  it('ingests photo+text exactly once, then purges bytes keeping a receipt', async () => {
    await saveWelcomeDraft({ text: 'Clinic letter', helper: false, photoFile: photo() });
    const api = {
      createFiles: vi.fn(async () => ({ capture: { id: 'cap-1' } })),
      createNote: vi.fn(),
    };
    const [first, second] = await Promise.all([
      ingestWelcomeDrafts(api), ingestWelcomeDrafts(api),
    ]);
    expect(first).toEqual(second);
    await ingestWelcomeDrafts(api); // later trigger: nothing waiting
    expect(api.createFiles).toHaveBeenCalledTimes(1);
    const payload = api.createFiles.mock.calls[0][0];
    expect(payload.kind).toBe('photo');
    expect(payload.caption).toBe('Clinic letter');
    expect(payload.idempotencyKey).toMatch(/^welcome-/);
    expect(payload.capturedAt).toBeTruthy();
    expect(await payload.files[0].text()).toBe('fake-jpeg-bytes');
    expect(payload.contextHints).toMatchObject({ welcome_draft: true, input: 'photo+text' });

    const [receipt] = await listWelcomeDrafts();
    expect(receipt).toMatchObject({ state: 'saved', captureId: 'cap-1', text: '' });
    expect(receipt.photoFile).toBeNull();
    expect(await waitingWelcomeDrafts()).toEqual([]);
  });

  it('a failed send keeps the draft and retries with the same key', async () => {
    await saveWelcomeDraft({ text: 'Dentist Thursday', source: 'voice', helper: false });
    const api = {
      createFiles: vi.fn(),
      createNote: vi.fn()
        .mockRejectedValueOnce(new Error('offline'))
        .mockResolvedValue({ capture: { id: 'cap-2' } }),
    };
    const [failed] = await ingestWelcomeDrafts(api);
    expect(failed.ok).toBe(false);
    const [kept] = await waitingWelcomeDrafts();
    expect(kept.text).toBe('Dentist Thursday');
    expect(kept.lastError).toMatch(/still kept on this device/);

    const [retried] = await ingestWelcomeDrafts(api);
    expect(retried).toMatchObject({ ok: true, captureId: 'cap-2' });
    const keys = api.createNote.mock.calls.map((c) => c[0].idempotency_key);
    expect(keys[0]).toBe(keys[1]); // server dedupes on this key
    expect(api.createNote.mock.calls[0][0].context_hints)
      .toMatchObject({ welcome_draft: true, input: 'voice' });
  });

  it('recovers a draft abandoned mid-send (stale lease), skips a fresh one', async () => {
    const saved = await saveWelcomeDraft({ text: 'Bins on Friday', helper: false });
    const key = 'lifelog-welcome-drafts-v2';
    const setSendingAt = (iso) => {
      const records = JSON.parse(window.localStorage.getItem(key));
      records[0].state = 'sending';
      records[0].sendingAt = iso;
      window.localStorage.setItem(key, JSON.stringify(records));
    };
    const api = { createFiles: vi.fn(), createNote: vi.fn(async () => ({ capture: { id: 'cap-3' } })) };

    setSendingAt(new Date().toISOString()); // another tab is sending
    expect(await ingestWelcomeDrafts(api)).toEqual([]);
    expect(api.createNote).not.toHaveBeenCalled();

    setSendingAt(new Date(Date.now() - 10 * 60 * 1000).toISOString()); // abandoned
    const [result] = await ingestWelcomeDrafts(api);
    expect(result).toMatchObject({ id: saved.id, ok: true, captureId: 'cap-3' });
  });

  it('imports the legacy text-only draft and flags a lost photo honestly', async () => {
    window.localStorage.setItem('lifelog-welcome-draft', JSON.stringify({
      text: 'Photo: letter.jpg', helper: true, savedAt: '2026-12-20T10:00:00Z',
    }));
    const [draft] = await waitingWelcomeDrafts();
    expect(draft.text).toBe('Photo: letter.jpg');
    expect(draft.legacyPhotoNameOnly).toBe(true);
    expect(draft.photoFile).toBeNull();
    expect(window.localStorage.getItem('lifelog-welcome-draft')).toBeNull();
  });

  it('only explicit delete removes a waiting draft', async () => {
    const saved = await saveWelcomeDraft({ text: 'Keep me', helper: false });
    expect(await waitingWelcomeDrafts()).toHaveLength(1);
    await deleteWelcomeDraft(saved.id);
    expect(await waitingWelcomeDrafts()).toEqual([]);
  });

  it('falls back to localStorage when IndexedDB opens but refuses writes', async () => {
    // Private-mode shape: open + read succeed, the write transaction
    // aborts. The draft must land in the fallback, not be refused.
    window.indexedDB = {
      open: () => {
        const req = {
          result: {
            objectStoreNames: { contains: () => true },
            close: () => {},
            transaction: () => {
              const tx = {};
              const request = (result, fail = false) => {
                const r = { result, error: fail ? new Error('quota') : null };
                queueMicrotask(() => {
                  if (fail) { r.onerror?.(); tx.onerror?.(); }
                  else { r.onsuccess?.(); tx.oncomplete?.(); }
                });
                return r;
              };
              tx.objectStore = () => ({
                getAll: () => request([]),
                put: () => request(undefined, true),
                delete: () => request(undefined),
              });
              return tx;
            },
          },
        };
        queueMicrotask(() => req.onsuccess?.());
        return req;
      },
    };
    const saved = await saveWelcomeDraft({
      text: 'Clinic letter', helper: false, photoFile: photo(),
    });
    expect(saved.state).toBe('waiting');
    const [again] = await listWelcomeDrafts();
    expect(await again.photoFile.text()).toBe('fake-jpeg-bytes');
    await deleteWelcomeDraft(saved.id);
    expect(await listWelcomeDrafts()).toEqual([]);
  });

  it('refuses to pretend when this device cannot store the draft', async () => {
    const real = window.localStorage.setItem.bind(window.localStorage);
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation((k, v) => {
      if (k === 'lifelog-welcome-drafts-v2') throw new Error('quota');
      return real(k, v);
    });
    await expect(saveWelcomeDraft({ text: 'Clinic', helper: false, photoFile: photo() }))
      .rejects.toThrow();
    expect(await waitingWelcomeDrafts()).toEqual([]);
  });
});
