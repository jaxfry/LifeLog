import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Download, Edit3, Heart, Plus, Trash2, Check, X } from 'lucide-react';
import { lifeAreasAPI, userContextAPI } from '../services/api';

const CATEGORIES = [
  { id: 'background', label: 'My life right now', placeholder: 'e.g. Working from home on Tuesdays and taking evening pottery classes.' },
  { id: 'goal', label: 'Goals', placeholder: 'e.g. Train for a 10K this spring and keep Sunday evenings screen-free.' },
  { id: 'instruction', label: 'How LifeLog should help', placeholder: 'e.g. Whenever I borrow something, remind me the day before it is due.' },
  { id: 'preference', label: 'Preferences', placeholder: 'e.g. Keep morning summaries short and calm.' },
  { id: 'decision', label: 'Decisions', placeholder: 'e.g. Always ask before turning a photographed note into a task.' },
];

const STARTERS = [
  { kind: 'background', title: 'My classes & routine', hint: 'Share your schedule, work, or daily rhythm…' },
  { kind: 'goal', title: 'What I am aiming for', hint: 'A goal or milestone that matters this season…' },
  { kind: 'instruction', title: 'How I like reminders', hint: 'e.g. Remind me the day before whenever I borrow something…' },
  { kind: 'background', title: 'Projects I care about', hint: 'Creative, coding, or personal projects you return to…' },
  { kind: 'preference', title: 'How to talk with me', hint: 'Short bullets, calm tone, no nagging about old ideas…' },
];

function slugifyTitle(title) {
  const cleaned = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 80);
  return cleaned || `note_${Date.now()}`;
}

function humanizeKey(key) {
  return String(key || '')
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export default function AboutMe() {
  const queryClient = useQueryClient();
  const [kind, setKind] = useState('background');
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [areaId, setAreaId] = useState('');
  const [isPrivate, setIsPrivate] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [editText, setEditText] = useState('');
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState('');

  const itemsQuery = useQuery({
    queryKey: ['user-context'],
    queryFn: () => userContextAPI.list(),
  });
  const areasQuery = useQuery({
    queryKey: ['life-areas'],
    queryFn: lifeAreasAPI.list,
  });

  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['user-context'] });
  };

  const saveMutation = useMutation({
    mutationFn: (payload) => userContextAPI.save(payload),
    onSuccess: () => {
      setTitle('');
      setContent('');
      setEditingId(null);
      setEditText('');
      invalidate();
    },
  });

  const removeMutation = useMutation({
    mutationFn: (id) => userContextAPI.remove(id),
    onSuccess: invalidate,
  });

  const areas = areasQuery.data || [];
  const areaNames = Object.fromEntries(areas.map((a) => [a.id, a.name]));
  const items = itemsQuery.data || [];
  const selectedCategory = CATEGORIES.find((c) => c.id === kind) || CATEGORIES[0];

  const handleAdd = (event) => {
    event.preventDefault();
    if (!content.trim()) return;
    // Generate a unique key when Topic is left blank so adding a second note never silently overwrites an earlier one.
    const key = title.trim()
      ? slugifyTitle(title.trim())
      : `${kind}_${Date.now().toString(36)}`;
    saveMutation.mutate({
      kind,
      key,
      content: content.trim(),
      area_id: areaId || null,
      visibility: isPrivate ? 'private' : 'global',
    });
  };

  const handleSaveEdit = (item) => {
    if (!editText.trim()) return;
    saveMutation.mutate({
      kind: item.kind,
      key: item.key,
      content: editText.trim(),
      area_id: item.area_id || null,
      visibility: item.visibility || 'global',
    });
  };

  const handleDownloadCopy = async () => {
    setDownloading(true);
    setDownloadError('');
    try {
      const text = await userContextAPI.markdown();
      const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'about-me.md';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setDownloadError('Could not download right now. Please try again.');
    } finally {
      setDownloading(false);
    }
  };

  const grouped = CATEGORIES.map((cat) => ({
    ...cat,
    entries: items.filter((item) => item.kind === cat.id),
  })).filter((group) => group.entries.length > 0);

  return (
    <div className="max-w-4xl mx-auto space-y-8">
      <header className="space-y-2">
        <p className="eyebrow">Your personal context</p>
        <h1 className="page-title flex items-center gap-3">
          <Heart className="text-teal-700" size={26} />
          About Me
        </h1>
        <p className="page-description max-w-2xl">
          Tell LifeLog what matters right now—your routine, goals, and how you like to be helped.
          Everything here is written and controlled by you, never guessed behind your back.
        </p>
      </header>

      <form onSubmit={handleAdd} className="rounded-2xl border border-stone-200 bg-white p-6 space-y-4 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-stone-900 flex items-center gap-2">
            <Plus size={16} className="text-teal-700" /> Teach LifeLog something about you
          </h2>
        </div>

        <div className="flex flex-wrap gap-2">
          {STARTERS.map((starter) => (
            <button
              key={starter.title}
              type="button"
              onClick={() => {
                setKind(starter.kind);
                setTitle(starter.title);
              }}
              className="rounded-full border border-stone-200 bg-stone-50 px-3 py-1 text-xs text-stone-700 hover:border-teal-500 hover:bg-teal-50/50 hover:text-teal-900 transition-colors"
            >
              + {starter.title}
            </button>
          ))}
        </div>

        <div className="grid sm:grid-cols-2 gap-3">
          <div>
            <label htmlFor="about-category" className="block text-xs font-medium text-stone-600 mb-1">
              Section
            </label>
            <select
              id="about-category"
              value={kind}
              onChange={(e) => setKind(e.target.value)}
              className="w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm"
            >
              {CATEGORIES.map((c) => (
                <option key={c.id} value={c.id}>{c.label}</option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="about-title" className="block text-xs font-medium text-stone-600 mb-1">
              Topic
            </label>
            <input
              id="about-title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. My classes, Morning routine, Borrowed gear"
              className="w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm"
            />
          </div>
        </div>

        <div>
          <label htmlFor="about-content" className="block text-xs font-medium text-stone-600 mb-1">
            Details
          </label>
          <textarea
            id="about-content"
            rows={3}
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder={selectedCategory.placeholder}
            className="w-full rounded-xl border border-stone-300 bg-white px-3 py-2.5 text-sm"
          />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-4 pt-1">
          <div className="flex flex-wrap items-center gap-4 text-xs text-stone-600">
            {areas.length > 0 && (
              <label className="flex items-center gap-2">
                <span>Applies to</span>
                <select
                  aria-label="Applies to Life Area"
                  value={areaId}
                  onChange={(e) => setAreaId(e.target.value)}
                  className="rounded-lg border border-stone-300 bg-white px-2.5 py-1 text-xs text-stone-800"
                >
                  <option value="">Whole life</option>
                  {areas.map((area) => (
                    <option key={area.id} value={area.id}>{area.name}</option>
                  ))}
                </select>
              </label>
            )}
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={isPrivate}
                onChange={(e) => setIsPrivate(e.target.checked)}
              />
              <span>Keep private (don’t share with connected apps)</span>
            </label>
          </div>

          <button
            type="submit"
            disabled={saveMutation.isPending || !content.trim()}
            className="btn-primary text-sm disabled:opacity-50"
          >
            {saveMutation.isPending ? 'Saving…' : 'Save'}
          </button>
        </div>

        {saveMutation.isError && (
          <p role="alert" className="text-xs text-rose-700">
            {saveMutation.error?.response?.data?.detail || 'Could not save right now. Please try again.'}
          </p>
        )}
      </form>

      {itemsQuery.isLoading ? (
        <p className="text-sm text-stone-500">Loading what LifeLog knows…</p>
      ) : grouped.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-stone-300 bg-white/60 p-8 text-center space-y-2">
          <p className="font-medium text-stone-800">Nothing added yet</p>
          <p className="text-sm text-stone-500 max-w-md mx-auto">
            Pick one of the prompts above or write a sentence about your life right now. You can edit or remove anything anytime.
          </p>
        </div>
      ) : (
        <div className="space-y-6">
          {grouped.map((group) => (
            <section key={group.id} className="space-y-3">
              <h2 className="section-title">{group.label}</h2>
              <div className="space-y-3">
                {group.entries.map((item) => {
                  const isEditing = editingId === item.id;
                  return (
                    <article
                      key={item.id}
                      className="rounded-2xl border border-stone-200 bg-white p-5 space-y-2"
                    >
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="font-medium text-stone-900">{humanizeKey(item.key)}</h3>
                          {item.area_id && areaNames[item.area_id] && (
                            <span className="rounded-full bg-teal-50 text-teal-900 px-2.5 py-0.5 text-xs">
                              {areaNames[item.area_id]}
                            </span>
                          )}
                          {item.visibility === 'private' && (
                            <span className="rounded-full bg-amber-50 text-amber-900 px-2.5 py-0.5 text-xs">
                              Private
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-1 shrink-0">
                          {!isEditing && (
                            <button
                              type="button"
                              aria-label={`Edit ${humanizeKey(item.key)}`}
                              onClick={() => {
                                setEditingId(item.id);
                                setEditText(item.content);
                              }}
                              className="p-1.5 rounded-lg text-stone-400 hover:text-teal-800 hover:bg-stone-100"
                            >
                              <Edit3 size={15} />
                            </button>
                          )}
                          <button
                            type="button"
                            aria-label={`Remove ${humanizeKey(item.key)}`}
                            disabled={removeMutation.isPending}
                            onClick={() => removeMutation.mutate(item.id)}
                            className="p-1.5 rounded-lg text-stone-400 hover:text-rose-700 hover:bg-rose-50"
                          >
                            <Trash2 size={15} />
                          </button>
                        </div>
                      </div>

                      {isEditing ? (
                        <div className="space-y-2 pt-1">
                          <textarea
                            rows={3}
                            value={editText}
                            onChange={(e) => setEditText(e.target.value)}
                            className="w-full rounded-xl border border-stone-300 px-3 py-2 text-sm"
                          />
                          <div className="flex gap-2">
                            <button
                              type="button"
                              disabled={saveMutation.isPending || !editText.trim()}
                              onClick={() => handleSaveEdit(item)}
                              className="inline-flex items-center gap-1.5 rounded-lg bg-teal-800 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-900"
                            >
                              <Check size={14} /> Save changes
                            </button>
                            <button
                              type="button"
                              onClick={() => setEditingId(null)}
                              className="inline-flex items-center gap-1.5 rounded-lg border border-stone-300 px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-50"
                            >
                              <X size={14} /> Cancel
                            </button>
                          </div>
                        </div>
                      ) : (
                        <p className="text-sm text-stone-700 whitespace-pre-wrap break-words leading-relaxed">
                          {item.content}
                        </p>
                      )}
                    </article>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}

      {items.length > 0 && (
        <footer className="pt-2 flex flex-col items-end gap-1">
          {downloadError && <p role="alert" className="text-xs text-rose-700">{downloadError}</p>}
          <button
            type="button"
            disabled={downloading}
            onClick={handleDownloadCopy}
            className="inline-flex items-center gap-1.5 text-xs text-stone-500 hover:text-teal-800 underline"
          >
            <Download size={13} />
            {downloading ? 'Preparing download…' : 'Download a readable copy'}
          </button>
        </footer>
      )}
    </div>
  );
}
