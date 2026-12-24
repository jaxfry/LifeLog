import { requestId } from '../utils/requestId';
import { useEffect, useRef, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowUp, Check, Loader2, MessageCircle, Plus, X } from 'lucide-react';
import { aiChatAPI, experienceAPI, inboxAPI, lifeAreasAPI } from '../services/api';
import MarkdownMessage from '../components/MarkdownMessage';
import { formatDate } from '../utils/dateUtils';

export default function AIInsights() {
  const [params] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const id = params.get('conversation');
  const fresh = params.has('new') || Boolean(location.state?.draft);
  const conversations = useInfiniteQuery({ queryKey: ['conversations', 'list'], initialPageParam: 0,
    queryFn: ({ pageParam }) => experienceAPI.conversations(pageParam),
    getNextPageParam: last => last.next_offset ?? undefined });
  const items = [...new Map((conversations.data?.pages.flatMap(page => page.items) || []).map(item => [item.id, item])).values()];
  if (!id && !fresh && items.length) return <Navigate replace to={`/ai-insights?conversation=${items[0].id}`} />;
  return <div className="max-w-6xl mx-auto space-y-6">
    <header><p className="eyebrow">One assistant, your whole life</p><h1 className="page-title mt-2">Talk with LifeLog</h1><p className="page-description">Remember, make sense of things, and pick up where you left off.</p></header>
    <div className="grid lg:grid-cols-[230px_minmax(0,1fr)] gap-6">
      <aside className="space-y-3">
        <button className="btn-secondary w-full flex items-center justify-center gap-2" disabled={busy} onClick={() => navigate('/ai-insights?new=1', { state: null })}><Plus size={16} /> New conversation</button>
        <details className="lg:hidden"><summary className="cursor-pointer text-sm text-stone-600 py-2">Previous conversations ({items.length})</summary><ConversationList items={items} selected={id} busy={busy} onSelect={value => navigate(`/ai-insights?conversation=${value}`, { state: null })} /></details>
        <div className="hidden lg:block"><ConversationList items={items} selected={id} busy={busy} onSelect={value => navigate(`/ai-insights?conversation=${value}`, { state: null })} /></div>
        {conversations.isLoading && <p className="text-xs text-stone-500">Loading conversations…</p>}
        {conversations.isError && <p className="text-xs text-rose-700">Could not load conversations. <button className="underline" onClick={() => conversations.refetch()}>Retry</button></p>}
        {conversations.hasNextPage && <button className="quiet-button text-xs" disabled={conversations.isFetchingNextPage || busy} onClick={() => conversations.fetchNextPage()}>Older conversations</button>}
      </aside>
      <ChatSession key={id || `new:${location.key}`} id={id} initialAnchor={location.state?.anchor} initialDraft={location.state?.draft || ''} initialArea={location.state?.areaId || ''} onBusy={setBusy} />
    </div>
  </div>;
}

const ACTION_LABELS = {
  create_commitment: 'New task',
  set_reminder: 'Set reminder',
  reschedule_commitment: 'Reschedule deadline',
  save_user_context: 'Save to About Me',
  cancel_commitment: 'Cancel task',
};

function ProposedActionCard({ proposal, pendingIds, onDecided }) {
  const [localStatus, setLocalStatus] = useState(null);
  const [error, setError] = useState('');
  const status = localStatus
    || (pendingIds && !pendingIds.has(proposal.review_item_id) ? 'decided' : (proposal.status || 'pending'));
  const decide = useMutation({
    mutationFn: (decision) => inboxAPI.decide(proposal.review_item_id, decision),
    onSuccess: (data) => {
      setLocalStatus(data?.status || 'accepted');
      setError('');
      onDecided?.();
    },
    onError: (err) => {
      const detail = err?.response?.data?.detail || 'Could not update this proposal.';
      if (detail.toLowerCase().includes('already been decided')) {
        setLocalStatus('decided');
        setError('');
        return;
      }
      setError(detail);
    },
  });
  const detail = proposal.action || {};
  const subtitle = [
    detail.due_date && `Due ${detail.due_date}`,
    detail.new_due_date && `New date ${detail.new_due_date}`,
    detail.reminder_phrase && `Reminder: ${detail.reminder_phrase}`,
    detail.reminder_lead_days != null && `${detail.reminder_lead_days} day${detail.reminder_lead_days === 1 ? '' : 's'} before`,
    detail.content,
  ].filter(Boolean).join(' · ');

  return (
    <div className="mt-3 rounded-xl border border-teal-200 bg-teal-50/60 p-4 space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-teal-900">
          {ACTION_LABELS[proposal.action_type] || 'Proposed action'}
        </span>
        {status !== 'pending' && (
          <span className="text-xs font-medium text-teal-900 capitalize">{status}</span>
        )}
      </div>
      <p className="text-sm font-medium text-stone-900">{proposal.title}</p>
      {subtitle && <p className="text-xs text-stone-600">{subtitle}</p>}
      {error && <p role="alert" className="text-xs text-rose-700">{error}</p>}
      {status === 'pending' && (
        <div className="flex flex-wrap gap-2 pt-1">
          <button
            type="button"
            disabled={decide.isPending}
            onClick={() => decide.mutate('accept')}
            className="inline-flex items-center gap-1.5 rounded-lg bg-teal-800 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-900 disabled:opacity-50"
          >
            <Check size={14} /> Confirm
          </button>
          <button
            type="button"
            disabled={decide.isPending}
            onClick={() => decide.mutate('reject')}
            className="inline-flex items-center gap-1.5 rounded-lg border border-stone-300 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-100 disabled:opacity-50"
          >
            <X size={14} /> Decline
          </button>
        </div>
      )}
    </div>
  );
}

function ConversationList({ items, selected, busy, onSelect }) {
  return <nav aria-label="Conversations" className="space-y-1 max-h-[65vh] overflow-auto">{items.map(item => <button key={item.id} disabled={busy} onClick={() => onSelect(item.id)} className={`w-full text-left px-3 py-3 rounded-xl transition ${item.id === selected ? 'bg-teal-50 text-teal-900' : 'text-stone-600 hover:bg-stone-100'}`}>
    <p className="text-sm font-medium line-clamp-2">{item.title}</p><p className="text-xs text-stone-400 mt-1">{formatDate(item.updated_at, 'MMM d')}{item.memory_mode === 'private' ? ' · Private' : ''}</p>
  </button>)}</nav>;
}

function ChatSession({ id, initialDraft, initialArea, initialAnchor, onBusy }) {
  const [anchor, setAnchor] = useState(id ? null : initialAnchor);
  const [input, setInput] = useState(initialDraft);
  const original = anchor?.type && anchor.type !== 'memory_claim';
  const selection = useQuery({
    ...(original ? {
      queryKey: ['selected-original', anchor.type, anchor.id, initialArea],
      queryFn: () => experienceAPI.selection(anchor.type, anchor.id, initialArea || null),
    } : {
      queryKey: ['threads', 'detail', `claim:${anchor?.id}`, initialArea || null],
      queryFn: () => experienceAPI.thread(`claim:${anchor.id}`, initialArea || null),
    }),
    enabled: !!anchor, staleTime: 0,
  });
  const [area, setArea] = useState(initialArea);
  const [mode, setMode] = useState('contribute');
  const request = useRef(null);
  const bottom = useRef(null);
  const navigate = useNavigate();
  const client = useQueryClient();
  const areas = useQuery({ queryKey: ['life-areas'], queryFn: lifeAreasAPI.list });
  const health = useQuery({ queryKey: ['ai-health'], queryFn: aiChatAPI.checkHealth });
  const pendingInbox = useQuery({
    queryKey: ['inbox', 'pending'],
    queryFn: async () => (inboxAPI?.list ? (await inboxAPI.list('pending')) || [] : []),
    retry: false,
  });
  const pendingIds = Array.isArray(pendingInbox.data) ? new Set(pendingInbox.data.map((item) => item.id)) : null;
  const history = useInfiniteQuery({ queryKey: ['conversation', id], initialPageParam: null,
    queryFn: ({ pageParam }) => experienceAPI.conversation(id, pageParam), enabled: !!id,
    getNextPageParam: last => last.next_before || undefined });
  const conversation = history.data?.pages[0]?.conversation;
  const messages = history.data ? [...history.data.pages].reverse().flatMap(page => page.turns) : [];
  const scope = conversation?.area_id || (id ? '' : area);
  const memory = conversation?.memory_mode || mode;
  const memoryChange = useMutation({ mutationFn: value => aiChatAPI.setMemoryMode(id, value),
    onSuccess: () => { client.invalidateQueries({ queryKey: ['conversation', id] }); client.invalidateQueries({ queryKey: ['conversations'] }); } });
  const send = useMutation({ mutationFn: aiChatAPI.sendMessage,
    onSuccess: async result => {
      setInput('');
      request.current = null;
      await client.invalidateQueries({ queryKey: ['conversations'] });
      if (id) await history.refetch();
      else navigate(`/ai-insights?conversation=${result.conversation_id}`, { replace: true, state: null });
      client.invalidateQueries({ queryKey: ['threads'] });
    },
    onSettled: () => onBusy(false),
  });
  useEffect(() => { bottom.current?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' }); }, [messages.length, send.isPending]);
  const submit = event => {
    event.preventDefault();
    const text = input.trim();
    if (!text || send.isPending || (anchor && !selection.isSuccess) || (id && !conversation)) return;
    const signature = JSON.stringify([text, scope, memory, anchor?.id, anchor?.type]);
    if (request.current?.signature !== signature) request.current = { signature, id: requestId() };
    onBusy(true);
    send.mutate({ message: text, anchorId: anchor?.id || null, anchorType: anchor?.type, requestId: request.current.id, conversationId: id || null,
      lifeAreaId: scope || null, memoryMode: memory, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone });
  };
  const unavailable = health.isSuccess && !health.data?.configured;
  return <section className="flex flex-col min-w-0 rounded-2xl border border-stone-200 bg-white overflow-hidden">
    <div className="flex flex-wrap gap-3 items-center px-5 py-3 border-b border-stone-100 text-xs text-stone-500">
      <label className="flex gap-2 items-center">Scope <select aria-label="Conversation scope" className="bg-stone-50 rounded-lg p-2 text-stone-700 max-w-48" value={scope} disabled={!!id || !!anchor || send.isPending} onChange={event => setArea(event.target.value)}><option value="">Whole life</option>{areas.data?.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label className="flex gap-2 items-center">Memory <select aria-label="Conversation memory" className="bg-stone-50 rounded-lg p-2 text-stone-700" value={memoryChange.isPending ? memoryChange.variables : memory} disabled={send.isPending || memoryChange.isPending || (!!id && !conversation)} onChange={event => id ? memoryChange.mutate(event.target.value) : setMode(event.target.value)}><option value="contribute">Remember this conversation</option><option value="private">Keep it private</option></select></label>
      {memoryChange.isError && <p className="text-rose-700">Memory setting wasn’t changed. Please try again.</p>}
    </div>
    {anchor && <div className="flex justify-between items-center gap-2 bg-teal-50 px-5 py-3 text-sm text-teal-900">
      {original ? <span className="font-medium truncate">Using the selected {{ evidence_span: 'file passage', artifact_chunk: 'file passage', event: 'event', capture: 'original', timeline: 'timeline entry' }[anchor.type] || 'record'}</span> :
        <Link className="font-medium truncate hover:underline" to={`/memory/claim:${anchor.id}${scope ? `?area=${scope}` : ''}`}>Using the history of {anchor.title}</Link>}
      <button className="underline shrink-0" disabled={send.isPending} onClick={() => setAnchor(null)}>Remove</button>
    </div>}
    <div className="overflow-y-auto px-5 sm:px-7 py-6 space-y-6 min-h-[360px] max-h-[62vh]" aria-live="polite">
      {history.isLoading && id && <p role="status">Restoring your conversation…</p>}
      {history.isError && <p role="alert">This conversation couldn’t be restored. <button className="underline" onClick={() => history.refetch()}>Try again</button></p>}
      {history.hasNextPage && <button className="quiet-button mx-auto" disabled={history.isFetchingNextPage} onClick={() => history.fetchNextPage()}>Load earlier messages</button>}
      {anchor && !send.isPending && <section className="space-y-4">
        <p className="eyebrow">From your memory</p>
        {selection.isLoading && <p role="status">Checking this subject…</p>}
        {selection.isError && <p role="alert">No readable evidence is available in this view. <button className="underline" onClick={() => selection.refetch()}>Try again</button></p>}
        {original && selection.isSuccess && <blockquote className="border-l-2 border-teal-200 pl-4 text-sm text-stone-700">
          <p className="font-medium">{selection.data.title} · {formatDate(selection.data.occurred_at, anchor.type === 'event' ? 'MMM d, yyyy · p' : 'MMM d, yyyy')}</p>
          <p className="line-clamp-5 whitespace-pre-wrap break-words mt-1">{selection.data.content}</p>
        </blockquote>}
        {!selection.isError && selection.data?.observations?.slice(0, 2).map(item => <blockquote key={item.claim_id} className="border-l-2 border-teal-200 pl-4 text-sm text-stone-700">
          <time className="text-xs text-stone-500">{formatDate(item.observed_at, 'MMM d, yyyy')}</time>
          <p className="line-clamp-3 whitespace-pre-wrap break-words mt-1">{item.evidence?.[0]?.quote || String(item.statement)}</p>
        </blockquote>)}
      </section>}
      {!messages.length && !id && !anchor && <div className="py-8"><MessageCircle className="text-teal-700" size={28} /><h2 className="text-2xl font-semibold mt-4">What would help right now?</h2><p className="text-stone-500 mt-3">We can look back, connect the dots, or work through what’s ahead.</p><div className="grid sm:grid-cols-2 gap-2 mt-6">{['What happened today?', 'What has changed with my projects?', 'What am I still trying to figure out?', 'Help me decide what to focus on next.'].map(question => <button className="rounded-xl border border-stone-200 p-3 text-left text-sm text-stone-600 hover:border-teal-400" key={question} onClick={() => setInput(question)}>{question}</button>)}</div></div>}
      {messages.map(message => <article key={message.id} className={message.role === 'user' ? 'ml-6 sm:ml-14 rounded-2xl bg-stone-100 px-5 py-4' : 'mr-2 sm:mr-8'}>
        <p className="eyebrow mb-2">{message.role === 'user' ? 'You' : 'LifeLog'}</p>
        {message.role === 'assistant' ? <MarkdownMessage content={message.content} /> : <p className="whitespace-pre-wrap break-words">{message.content}</p>}
        {!!message.result?.proposed_actions?.length && (
          <div className="space-y-2">
            {message.result.proposed_actions.map((proposal) => (
              <ProposedActionCard
                key={proposal.review_item_id}
                proposal={proposal}
                pendingIds={pendingIds}
                onDecided={() => {
                  client.invalidateQueries({ queryKey: ['inbox'] });
                  client.invalidateQueries({ queryKey: ['current-work'] });
                  client.invalidateQueries({ queryKey: ['threads'] });
                  client.invalidateQueries({ queryKey: ['user-context'] });
                }}
              />
            ))}
          </div>
        )}
        {!!message.result?.citations?.length && <details className="mt-4 text-xs text-stone-500"><summary className="cursor-pointer">Sources checked · {message.result.citations.length}</summary><div className="space-y-2 mt-3">{message.result.citations.map(citation => <div key={citation.id} className="rounded-lg border border-stone-200 px-3 py-2"><span className="font-medium text-teal-800">[{citation.id}]</span> {(citation.source_type === 'capture' && citation.source_id) || (citation.source_type === 'evidence_span' && citation.capture_id) ?
          <Link className="underline text-teal-800" to={`/captures/${citation.source_type === 'capture' ? citation.source_id : citation.capture_id}${scope ? `?area=${scope}` : ''}`}>Open original →</Link>
          : citation.source_type === 'memory_claim' && citation.source_id ? <Link className="underline text-teal-800" to={`/memory/claim:${citation.source_id}${scope ? `?area=${scope}` : ''}`}>{citation.title || 'Open memory'} →</Link> : citation.filename || citation.title || citation.tool || citation.fact_tool || citation.source_type}{citation.quote && <blockquote className="mt-2 whitespace-pre-wrap">{citation.quote}</blockquote>}</div>)}</div></details>}
      </article>)}
      {send.isPending && <><article className="ml-6 sm:ml-14 rounded-2xl bg-stone-100 px-5 py-4"><p className="eyebrow mb-2">You</p><p className="whitespace-pre-wrap">{send.variables.message}</p></article><p className="flex items-center gap-2 text-sm text-teal-800"><Loader2 size={16} className="animate-spin" /> Looking through the relevant context…</p></>}
      <div ref={bottom} />
    </div>
    {unavailable && <p className="px-5 py-3 text-sm text-amber-800">Configure an AI provider in <Link className="underline" to="/settings">Settings</Link> to continue. Your saved conversations are available above.</p>}
    {health.isError && <p className="px-5 text-xs text-stone-500">Provider status couldn’t be checked. You can still try sending your message.</p>}
    {send.isError && <p role="alert" className="px-5 py-3 text-sm text-rose-700">{send.error.response?.data?.detail || 'The response didn’t arrive. Your message is still below. Send it again to retry.'}</p>}
    <form onSubmit={submit} className="border-t border-stone-100 p-4">
      <div className="flex gap-3 items-end"><textarea aria-label="Message LifeLog" maxLength={20000} value={input} disabled={send.isPending} onChange={event => setInput(event.target.value)} rows={3} placeholder="Ask, reflect, or pick up a thought…" className="flex-1 min-w-0 resize-y outline-none px-2 py-2" onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); submit(event); } }} /><button aria-label="Send message" disabled={!input.trim() || send.isPending || (anchor && !selection.isSuccess) || unavailable || (!!id && !conversation)} className="btn-primary p-3"><ArrowUp size={19} /></button></div>
      <p className="text-xs text-stone-600 mt-3 px-2">{memory === 'contribute' ? 'This conversation can inform your memory. Proposed reminders, tasks, and preferences wait for your confirmation.' : 'Saved in this conversation, excluded from general memory. Your configured AI provider still processes messages.'}</p>
    </form>
  </section>;
}
