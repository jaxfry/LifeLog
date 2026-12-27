import { capturesAPI } from './api';
import { requestId } from '../utils/requestId';

// Welcome (/welcome) drafts: the retiree front door's first thing, kept
// for real this time (CJ, REAUDIT-c15 ranked #2).
//
// A draft is written to IndexedDB — photo bytes included, as a Blob —
// before any "saved" receipt is shown, and the write is verified. If
// IndexedDB is unavailable (private mode, old browser) we fall back to
// localStorage with the photo encoded as a data URL, again verified by
// read-back. If neither store accepts it, saveWelcomeDraft throws and
// the page must say so plainly instead of showing a receipt: no silent
// discard, ever.
//
// Each draft carries a stable idempotency key minted at save time.
// After sign-in, ingestWelcomeDrafts sends each waiting draft exactly
// once through the normal capture endpoints (which dedupe on that key
// server-side, so a crash/retry/reload after the server committed
// returns the same capture instead of a duplicate). Only after the
// server confirms do we purge the text/photo bytes from this device,
// leaving a small receipt record (capture id + time) until dismissed.
// A failed send keeps the draft untouched for retry; abandoning
// sign-in keeps it waiting on this device, recoverable from /welcome.

const DB_NAME = 'lifelog-welcome';
const STORE = 'drafts';
const FALLBACK_KEY = 'lifelog-welcome-drafts-v2';
const LEGACY_KEY = 'lifelog-welcome-draft';
export const DRAFT_CHANGED_EVENT = 'lifelog-welcome-draft-changed';
const SENDING_LEASE_MS = 2 * 60 * 1000;

function announce() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(DRAFT_CHANGED_EVENT));
  }
}

// --- storage backends -------------------------------------------------

function idbAvailable() {
  return typeof window !== 'undefined' && Boolean(window.indexedDB);
}

function openDb() {
  return new Promise((resolve, reject) => {
    const request = window.indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains(STORE)) {
        request.result.createObjectStore(STORE, { keyPath: 'id' });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function idbRequest(makeRequest) {
  return openDb().then((db) => new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, 'readwrite');
    const request = makeRequest(tx.objectStore(STORE));
    let result;
    // Resolve only when the transaction commits: a request can report
    // success and the transaction still abort (quota, private mode),
    // and a receipt must never rest on an uncommitted write.
    request.onsuccess = () => { result = request.result; };
    request.onerror = () => reject(request.error);
    tx.oncomplete = () => { db.close(); resolve(result); };
    tx.onerror = () => { db.close(); reject(tx.error); };
    tx.onabort = () => { db.close(); reject(tx.error || new Error('draft store aborted')); };
  }));
}

const idbBackend = {
  async all() { return (await idbRequest((s) => s.getAll())) || []; },
  async put(record) { await idbRequest((s) => s.put(record)); },
  async remove(id) { await idbRequest((s) => s.delete(id)); },
};

function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

function dataUrlToBlob(dataUrl, type) {
  const base64 = String(dataUrl).split(',')[1] || '';
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return new Blob([bytes], { type: type || 'application/octet-stream' });
}

const fallbackBackend = {
  read() {
    try {
      const parsed = JSON.parse(window.localStorage.getItem(FALLBACK_KEY) || '[]');
      return Array.isArray(parsed) ? parsed : [];
    } catch { return []; }
  },
  write(records) {
    window.localStorage.setItem(FALLBACK_KEY, JSON.stringify(records));
    // Verify: a quota/private-mode failure must surface, not be swallowed.
    const back = JSON.parse(window.localStorage.getItem(FALLBACK_KEY) || '[]');
    if (back.length !== records.length) throw new Error('draft store verify failed');
  },
  async all() { return this.read(); },
  async put(record) {
    const stored = { ...record };
    if (record.photo?.blob) {
      stored.photo = { ...record.photo, blob: undefined,
        dataUrl: await blobToDataUrl(record.photo.blob) };
    }
    const records = this.read().filter((r) => r.id !== record.id);
    records.push(stored);
    this.write(records);
  },
  async remove(id) { this.write(this.read().filter((r) => r.id !== id)); },
};

// Both stores are read and merged, newest copy of a draft wins.
// IndexedDB can open yet refuse writes (private mode) or fail
// transiently after holding drafts; picking one store per visit
// could hide a waiting draft in the other. Merging means a draft
// is never invisible just because the healthy store changed.
const STATE_RANK = { sending: 0, waiting: 1, saved: 2 };

function fresher(a, b) {
  const at = Date.parse(a.updatedAt || a.createdAt || 0) || 0;
  const bt = Date.parse(b.updatedAt || b.createdAt || 0) || 0;
  if (at !== bt) return at > bt ? a : b;
  // Same-millisecond tie: the purge/receipt state must win over a
  // stale waiting copy, or purged photo bytes would resurrect.
  return (STATE_RANK[a.state] ?? 0) >= (STATE_RANK[b.state] ?? 0) ? a : b;
}

async function readAllRecords() {
  const byId = new Map();
  for (const record of fallbackBackend.read()) byId.set(record.id, record);
  if (idbAvailable()) {
    try {
      for (const record of await idbBackend.all()) {
        byId.set(record.id, byId.has(record.id) ? fresher(byId.get(record.id), record) : record);
      }
    } catch { /* IndexedDB unreadable this visit; fallback copy still shows */ }
  }
  return [...byId.values()];
}

// Normalize a stored record: photo always exposed as a File-like Blob
// with name/type, whichever backend kept it.
function normalize(record) {
  if (!record?.photo) return { ...record, photoFile: null };
  const { name, type, size, lastModified, blob, dataUrl } = record.photo;
  const raw = blob || (dataUrl ? dataUrlToBlob(dataUrl, type) : null);
  const photoFile = raw
    ? new File([raw], name || 'photo', { type: type || raw.type, lastModified })
    : null;
  return { ...record, photoFile, photoMeta: { name, type, size } };
}

async function putRecord(record) {
  const stamped = { ...record, updatedAt: new Date().toISOString() };
  if (idbAvailable()) {
    try {
      await idbBackend.put(stamped);
      // Mirror into the fallback if it holds this draft, so its copy
      // (photo bytes included) is purged/updated too. Best effort:
      // the updatedAt merge already prefers the fresher copy.
      if (fallbackBackend.read().some((r) => r.id === stamped.id)) {
        try { await fallbackBackend.put(stamped); } catch { /* merge covers it */ }
      }
      announce();
      return;
    } catch { /* IndexedDB refused the write; fall through */ }
  }
  await fallbackBackend.put(stamped); // throws if neither store keeps it
  announce();
}

async function migrateLegacyDraft() {
  let legacy = null;
  try { legacy = JSON.parse(window.localStorage.getItem(LEGACY_KEY) || 'null'); }
  catch { legacy = null; }
  if (!legacy?.text) return;
  // The old door kept only text (a photo became the words "Photo: name"
  // and the image itself was lost — say so on the record rather than
  // pretending otherwise). Import the words as a real waiting draft,
  // and only drop the legacy copy once the new store has it.
  const record = {
    id: requestId(),
    idempotencyKey: `welcome-${requestId()}`,
    text: legacy.text,
    source: 'typed',
    helper: Boolean(legacy.helper),
    createdAt: legacy.savedAt || new Date().toISOString(),
    photo: null,
    legacyPhotoNameOnly: /^Photo: /.test(legacy.text),
    state: 'waiting',
    attempts: 0,
    lastError: null,
  };
  await putRecord(record);
  window.localStorage.removeItem(LEGACY_KEY);
}

// --- public API -------------------------------------------------------

export async function listWelcomeDrafts() {
  await migrateLegacyDraft();
  const records = await readAllRecords();
  return records
    .map(normalize)
    .sort((a, b) => String(a.createdAt).localeCompare(String(b.createdAt)));
}

export async function waitingWelcomeDrafts() {
  return (await listWelcomeDrafts()).filter((d) => d.state !== 'saved');
}

export async function saveWelcomeDraft({ text = '', source = 'typed', helper = false, photoFile = null }) {
  const trimmed = text.trim();
  if (!trimmed && !photoFile) throw new Error('Nothing to save yet.');
  const record = {
    id: requestId(),
    idempotencyKey: `welcome-${requestId()}`,
    text: trimmed,
    source: photoFile ? (trimmed ? 'photo+text' : 'photo') : source,
    helper: Boolean(helper),
    createdAt: new Date().toISOString(),
    photo: photoFile ? {
      name: photoFile.name || 'photo',
      type: photoFile.type || 'image/jpeg',
      size: photoFile.size,
      lastModified: photoFile.lastModified || Date.now(),
      blob: photoFile,
    } : null,
    state: 'waiting',
    attempts: 0,
    lastError: null,
  };
  await putRecord(record); // throws if this device cannot keep it
  const [stored] = (await listWelcomeDrafts()).filter((d) => d.id === record.id);
  if (!stored || (photoFile && stored.photoFile?.size !== photoFile.size)) {
    throw new Error('This device could not keep your saved thing.');
  }
  return stored;
}

// Explicit, user-chosen discard only. Nothing in the flow calls this
// silently; the UI asks first, in big letters.
export async function deleteWelcomeDraft(id) {
  // Remove from both stores: a copy left in either would resurrect
  // a draft the person explicitly threw away.
  let removed = false;
  if (idbAvailable()) {
    try { await idbBackend.remove(id); removed = true; } catch { /* try fallback */ }
  }
  try { await fallbackBackend.remove(id); removed = true; } catch { /* verified below */ }
  if (!removed || (await readAllRecords()).some((r) => r.id === id)) {
    throw new Error('This device could not throw that away.');
  }
  announce();
}

export async function dismissWelcomeReceipt(id) {
  const drafts = await listWelcomeDrafts();
  const receipt = drafts.find((d) => d.id === id && d.state === 'saved');
  if (receipt) await deleteWelcomeDraft(id);
}

export function describeDraft(draft) {
  if (draft.photoFile && draft.text) return 'your photo and words';
  if (draft.photoFile) return 'your photo';
  if (draft.source === 'voice') return 'the words you said';
  return 'your words';
}

let ingestInFlight = null;

async function ingestOne(draft, api) {
  const hints = {
    welcome_draft: true,
    input: draft.source,
    helper_assisted: Boolean(draft.helper),
  };
  const privacy = { process: true, visibility: 'global', allowed_area_ids: [] };
  if (draft.photoFile) {
    return api.createFiles({
      files: [draft.photoFile],
      kind: 'photo',
      intent: null,
      caption: draft.text || '',
      contextHints: hints,
      lifeAreaIds: [],
      privacy,
      idempotencyKey: draft.idempotencyKey,
      capturedAt: draft.createdAt,
    });
  }
  return api.createNote({
    text: draft.text,
    captured_at: draft.createdAt,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    context_hints: hints,
    privacy,
    life_area_ids: [],
    idempotency_key: draft.idempotencyKey,
  });
}

async function ingestAll(api) {
  const results = [];
  for (const draft of await waitingWelcomeDrafts()) {
    const leaseFresh = draft.state === 'sending' && draft.sendingAt
      && Date.now() - Date.parse(draft.sendingAt) < SENDING_LEASE_MS;
    if (leaseFresh) continue; // another tab is sending this one
    const stored = { ...draft };
    delete stored.photoFile;
    delete stored.photoMeta;
    await putRecord({
      ...stored, state: 'sending', sendingAt: new Date().toISOString(),
      attempts: (draft.attempts || 0) + 1,
    });
    try {
      const response = await ingestOne(draft, api);
      const captureId = response?.capture?.id || null;
      // Server confirmed: purge the words/photo bytes from this device,
      // keep only the receipt. If we crash before this write, the retry
      // replays the same idempotency key and gets the same capture.
      await putRecord({
        id: draft.id,
        idempotencyKey: draft.idempotencyKey,
        text: '', source: draft.source, helper: draft.helper,
        createdAt: draft.createdAt, photo: null,
        state: 'saved', captureId, savedAt: new Date().toISOString(),
        attempts: (draft.attempts || 0) + 1, lastError: null,
      });
      results.push({ id: draft.id, ok: true, captureId });
    } catch (error) {
      const status = error?.response?.status;
      if (status === 410) {
        // The capture was erased server-side; the server explicitly
        // says to discard the queued retry. Record that honestly
        // instead of retrying forever or vanishing silently.
        await putRecord({
          id: draft.id, idempotencyKey: draft.idempotencyKey,
          text: '', source: draft.source, helper: draft.helper,
          createdAt: draft.createdAt, photo: null, state: 'saved',
          captureId: null, erased: true, savedAt: new Date().toISOString(),
          attempts: (draft.attempts || 0) + 1, lastError: null,
        });
        results.push({ id: draft.id, ok: true, captureId: null, erased: true });
        continue;
      }
      await putRecord({
        ...stored, state: 'waiting', sendingAt: null,
        attempts: (draft.attempts || 0) + 1,
        lastError: status === 401
          ? 'Sign-in needed before this can be added.'
          : 'Could not reach LifeLog. It is still kept on this device.',
      });
      results.push({ id: draft.id, ok: false, error });
    }
  }
  announce();
  return results;
}

// Send every waiting draft. Single-flight in this tab, and under a Web
// Lock across tabs when the browser offers one; the per-draft sending
// lease + server idempotency key cover the rest.
export function ingestWelcomeDrafts(api = capturesAPI) {
  if (ingestInFlight) return ingestInFlight;
  const run = () => ingestAll(api);
  ingestInFlight = (typeof navigator !== 'undefined' && navigator.locks?.request
    ? navigator.locks.request('lifelog-welcome-ingest', run)
    : run()
  ).finally(() => { ingestInFlight = null; });
  return ingestInFlight;
}
