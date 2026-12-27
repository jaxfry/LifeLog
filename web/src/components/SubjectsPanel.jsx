import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { subjectsAPI } from '../services/api';

// People this LifeLog is also about (REAUDIT-c7 item 3 / P0-1).
// Subject partitions existed server-side with recorded consent, but
// creating one, recording consent, or ending one was API-only — so a
// freelancer's client wall or a parent's baby partition was unusable.
// This panel is that surface. Plain words on the front: a person, why
// LifeLog may keep records about them, and what happens when that
// ends. Nothing here grants an app access; that stays in the grant
// form below, scoped by person instead of by Life Area.

const KIND_OPTIONS = [
  { id: 'household', label: 'Someone in my household' },
  { id: 'proxy', label: 'Someone I keep records for' },
  { id: 'client', label: 'A client' },
];

const BASIS_OPTIONS = [
  { id: 'subject_direct', label: 'They said yes themselves' },
  { id: 'guardian', label: 'I am their parent or guardian' },
  { id: 'legal_proxy', label: 'I am legally responsible for them' },
  { id: 'contract', label: 'Our contract covers it' },
];

const KIND_LABELS = {
  self: 'You', household: 'Household', proxy: 'Kept by you', client: 'Client',
};

function consentLine(subject) {
  if (subject.kind === 'self') return 'Your own records.';
  if (subject.ended_at || subject.consent_status === 'ended') {
    return 'Ended. Records are sealed: nothing new is added, no app can read them, and you can still export or erase them below.';
  }
  if (subject.consent_status === 'granted') {
    const basis = BASIS_OPTIONS.find((b) => b.id === subject.consent_basis);
    return `Permission recorded${basis ? `: ${basis.label.toLowerCase()}` : ''}. `
      + 'Their records stay walled off from yours and from every app you have not explicitly scoped to them.';
  }
  if (subject.consent_status === 'revoked') {
    return 'Permission withdrawn. Records are sealed and every app scoped to them was cut off.';
  }
  return 'Waiting for permission. Nothing can be filed about them, and no app can be scoped to them, until you record why LifeLog may keep their records.';
}

export default function SubjectsPanel() {
  const queryClient = useQueryClient();
  const [name, setName] = useState('');
  const [kind, setKind] = useState('household');
  const [basis, setBasis] = useState('');
  const [note, setNote] = useState('');
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');

  const subjectsQuery = useQuery({
    queryKey: ['subjects'], queryFn: subjectsAPI.list,
  });
  const subjects = (subjectsQuery.data || []).filter((s) => s.kind !== 'self');

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['subjects'] });
    queryClient.invalidateQueries({ queryKey: ['client-grants'] });
  };
  const fail = (e) => setError(
    e?.response?.data?.detail || 'That did not save. Nothing was changed.');

  const create = useMutation({
    mutationFn: () => subjectsAPI.create({
      display_name: name.trim(),
      kind,
      consent_basis: basis || null,
      consent_note: note.trim() || null,
    }),
    onSuccess: (subject) => {
      setName(''); setBasis(''); setNote(''); setError('');
      setStatus(subject.consent_status === 'granted'
        ? `${subject.display_name} added, with permission recorded.`
        : `${subject.display_name} added. Record their permission before filing anything about them.`);
      invalidate();
    },
    onError: fail,
  });

  const act = useMutation({
    mutationFn: async ({ action, subject, value }) => {
      if (action === 'consent') return subjectsAPI.recordConsent(subject.id, value);
      if (action === 'revoke') return subjectsAPI.revokeConsent(subject.id);
      if (action === 'end') return subjectsAPI.end(subject.id, value || null);
      if (action === 'export') {
        const password = window.prompt(
          `Confirm your password to export ${subject.display_name}’s records.`);
        if (!password) return null;
        const passphrase = window.prompt(
          'Choose an export passphrase (12+ characters). The archive is '
          + 'encrypted with it and cannot be opened without it.');
        if (!passphrase || passphrase.length < 12) {
          setError('Export passphrase must be at least 12 characters.');
          return null;
        }
        const blob = await subjectsAPI.exportZip(subject.id, password, passphrase);
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = `lifelog-${subject.slug || 'subject'}-export.zip.llenc`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        return { exported: true };
      }
      if (action === 'erase') {
        const password = window.prompt(
          `Confirm your password to permanently erase ${subject.display_name}’s records. This cannot be undone.`);
        if (!password) return null;
        return subjectsAPI.erase(subject.id, password);
      }
      return null;
    },
    onSuccess: (result, { action, subject }) => {
      setError('');
      if (result && action === 'revoke') {
        setStatus(`${subject.display_name}’s permission is withdrawn and their records are sealed.`);
      } else if (result && action === 'end') {
        setStatus(`${subject.display_name}’s partition has ended and is sealed. Export or erase it whenever you are ready — there is no deadline.`);
      } else if (result && action === 'consent') {
        setStatus(`Permission recorded for ${subject.display_name}.`);
      } else if (result && action === 'erase') {
        setStatus(`${subject.display_name}’s records have been erased.`);
      }
      invalidate();
    },
    onError: fail,
  });

  return (
    <section aria-label="People this is about" className="space-y-4">
      <div>
        <h3 className="text-sm font-semibold text-stone-900">
          People this LifeLog is also about
        </h3>
        <p className="text-xs text-stone-600 mt-1 max-w-2xl">
          A partner, a baby, a client: their records live behind a wall,
          separate from yours. Apps see a person’s records only if you
          scope the app to that person below — never by default, and
          never because you made a folder.
        </p>
      </div>

      {subjectsQuery.isLoading ? (
        <p className="text-sm text-stone-500">Loading people…</p>
      ) : subjects.length === 0 ? (
        <p className="text-sm text-stone-500 rounded-xl border border-dashed border-stone-300 p-4">
          Only you so far. When something about someone else arrives, it
          waits for your say-so before anything is filed about them —
          you don’t have to set anyone up in advance.
        </p>
      ) : (
        <ul className="space-y-3">
          {subjects.map((subject) => {
            const open = subject.consent_status === 'granted' && !subject.ended_at;
            const counts = subject.counts || {};
            const held = Object.entries(counts)
              .filter(([, n]) => n > 0)
              .map(([key, n]) => `${n} ${key.replaceAll('_', ' ')}`)
              .join(', ');
            return (
              <li key={subject.id} className="rounded-2xl border border-stone-200 bg-white p-4 space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-stone-900">{subject.display_name}</span>
                  <span className="text-xs rounded-full bg-stone-100 text-stone-700 px-2.5 py-0.5">
                    {KIND_LABELS[subject.kind] || subject.kind}
                  </span>
                  <span className={`text-xs rounded-full px-2.5 py-0.5 font-medium ${
                    open ? 'bg-emerald-50 text-emerald-800' : 'bg-stone-200 text-stone-600'}`}>
                    {open ? 'Open' : subject.consent_status === 'pending' ? 'Waiting for permission' : 'Sealed'}
                  </span>
                </div>
                <p className="text-xs text-stone-600">{consentLine(subject)}</p>
                {held && <p className="text-xs text-stone-500">Holding: {held}.</p>}
                <div className="flex flex-wrap gap-2 pt-1">
                  {subject.consent_status === 'pending' && (
                    <label className="text-xs text-stone-700">
                      Record permission:{' '}
                      <select
                        aria-label={`Permission basis for ${subject.display_name}`}
                        className="rounded-lg border border-stone-300 bg-white px-2 py-1.5 text-xs"
                        defaultValue=""
                        disabled={act.isPending}
                        onChange={(e) => {
                          if (e.target.value) {
                            act.mutate({ action: 'consent', subject, value: e.target.value });
                          }
                        }}
                      >
                        <option value="">Choose why…</option>
                        {BASIS_OPTIONS.map((b) => (
                          <option key={b.id} value={b.id}>{b.label}</option>
                        ))}
                      </select>
                    </label>
                  )}
                  {open && (
                    <>
                      <button type="button" className="btn-secondary text-xs"
                        disabled={act.isPending}
                        onClick={() => {
                          if (window.confirm(
                            `Withdraw permission for ${subject.display_name}? Their records seal immediately and apps scoped to them lose access.`)) {
                            act.mutate({ action: 'revoke', subject });
                          }
                        }}>
                        Permission withdrawn
                      </button>
                      <button type="button" className="quiet-button text-xs"
                        disabled={act.isPending}
                        onClick={() => {
                          // End-of-subject / bereavement path: sealing is
                          // immediate, export/erase stay available with
                          // no deadline and no nagging.
                          if (window.confirm(
                            `End ${subject.display_name}’s partition? Use this when the relationship, contract, or their life has ended. Records seal now; you can export or erase them whenever you are ready.`)) {
                            act.mutate({ action: 'end', subject });
                          }
                        }}>
                        This has ended
                      </button>
                    </>
                  )}
                  <button type="button" className="btn-secondary text-xs"
                    disabled={act.isPending}
                    onClick={() => act.mutate({ action: 'export', subject })}>
                    Export their records
                  </button>
                  <button type="button"
                    className="px-3 py-1.5 text-xs text-rose-700 hover:bg-rose-50 rounded-lg"
                    disabled={act.isPending}
                    onClick={() => {
                      if (window.confirm(
                        `Permanently erase everything LifeLog holds about ${subject.display_name}?`)) {
                        act.mutate({ action: 'erase', subject });
                      }
                    }}>
                    Erase their records
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <details className="rounded-2xl border border-stone-200 bg-stone-50/70 px-4 py-3">
        <summary className="cursor-pointer text-sm text-stone-600 hover:text-stone-900">
          Someone missing? Add them yourself
        </summary>
      <form
        className="space-y-3 mt-4"
        onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }}
      >
        <div className="grid md:grid-cols-2 gap-3">
          <label className="text-xs font-medium text-stone-700">
            Their name
            <input
              className="input-field w-full mt-1"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Baby, or a client’s name"
            />
          </label>
          <label className="text-xs font-medium text-stone-700">
            Who they are to you
            <select
              className="input-field w-full mt-1"
              value={kind}
              onChange={(e) => setKind(e.target.value)}
            >
              {KIND_OPTIONS.map((k) => (
                <option key={k.id} value={k.id}>{k.label}</option>
              ))}
            </select>
          </label>
          <label className="text-xs font-medium text-stone-700">
            Why LifeLog may keep their records
            <select
              className="input-field w-full mt-1"
              value={basis}
              onChange={(e) => setBasis(e.target.value)}
            >
              <option value="">Not recorded yet — add them now, record it before filing anything</option>
              {BASIS_OPTIONS.map((b) => (
                <option key={b.id} value={b.id}>{b.label}</option>
              ))}
            </select>
          </label>
          <label className="text-xs font-medium text-stone-700">
            Note (optional)
            <input
              className="input-field w-full mt-1"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Anything future-you should know about this permission"
            />
          </label>
        </div>
        <button type="submit" className="btn-primary text-sm"
          disabled={!name.trim() || create.isPending}>
          {create.isPending ? 'Adding…' : 'Add person'}
        </button>
      </form>
      </details>

      {status && <p role="status" className="text-sm text-teal-800">{status}</p>}
      {error && <p role="alert" className="text-sm text-rose-700">{error}</p>}
    </section>
  );
}
