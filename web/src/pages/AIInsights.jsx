import { useEffect, useRef, useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowUp, Loader2, MessageCircle, Plus } from 'lucide-react';
import { aiChatAPI, experienceAPI, lifeAreasAPI } from '../services/api';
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
      <ChatSession key={id || `new:${location.key}`} id={id} initialDraft={location.state?.draft || ''} initialArea={location.state?.areaId || ''} onBusy={setBusy} />
    </div>
  </div>;
}

function ConversationList({ items, selected, busy, onSelect }) {
  return <nav aria-label="Conversations" className="space-y-1 max-h-[65vh] overflow-auto">{items.map(item => <button key={item.id} disabled={busy} onClick={() => onSelect(item.id)} className={`w-full text-left px-3 py-3 rounded-xl transition ${item.id === selected ? 'bg-teal-50 text-teal-900' : 'text-stone-600 hover:bg-stone-100'}`}>
    <p className="text-sm font-medium line-clamp-2">{item.title}</p><p className="text-xs text-stone-400 mt-1">{formatDate(item.updated_at, 'MMM d')}{item.memory_mode === 'private' ? ' · Private' : ''}</p>
  </button>)}</nav>;
}

function ChatSession({ id, initialDraft, initialArea, onBusy }) {
  const [input, setInput] = useState(initialDraft);
  const [area, setArea] = useState(initialArea);
  const [mode, setMode] = useState('contribute');
  const request = useRef(null);
  const bottom = useRef(null);
  const navigate = useNavigate();
  const client = useQueryClient();
  const areas = useQuery({ queryKey: ['life-areas'], queryFn: lifeAreasAPI.list });
  const health = useQuery({ queryKey: ['ai-health'], queryFn: aiChatAPI.checkHealth });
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
    if (!text || send.isPending || (id && !conversation)) return;
    if (request.current?.message !== text) request.current = { message: text, id: crypto.randomUUID() };
    onBusy(true);
    send.mutate({ message: text, requestId: request.current.id, conversationId: id || null,
      lifeAreaId: scope || null, memoryMode: memory, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone });
  };
  const unavailable = health.isSuccess && !health.data?.configured;
  return <section className="flex flex-col min-w-0 rounded-2xl border border-stone-200 bg-white overflow-hidden">
    <div className="flex flex-wrap gap-3 items-center px-5 py-3 border-b border-stone-100 text-xs text-stone-500">
      <label className="flex gap-2 items-center">Scope <select aria-label="Conversation scope" className="bg-stone-50 rounded-lg p-2 text-stone-700 max-w-48" value={scope} disabled={!!id || send.isPending} onChange={event => setArea(event.target.value)}><option value="">Whole life</option>{areas.data?.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label className="flex gap-2 items-center">Memory <select aria-label="Conversation memory" className="bg-stone-50 rounded-lg p-2 text-stone-700" value={memoryChange.isPending ? memoryChange.variables : memory} disabled={send.isPending || memoryChange.isPending || (!!id && !conversation)} onChange={event => id ? memoryChange.mutate(event.target.value) : setMode(event.target.value)}><option value="contribute">Remember this conversation</option><option value="private">Keep it private</option></select></label>
      {memoryChange.isError && <p className="text-rose-700">Memory setting wasn’t changed. Please try again.</p>}
    </div>
    <div className="overflow-y-auto px-5 sm:px-7 py-6 space-y-6 min-h-[360px] max-h-[62vh]" aria-live="polite">
      {history.isLoading && id && <p role="status">Restoring your conversation…</p>}
      {history.isError && <p role="alert">This conversation couldn’t be restored. <button className="underline" onClick={() => history.refetch()}>Try again</button></p>}
      {history.hasNextPage && <button className="quiet-button mx-auto" disabled={history.isFetchingNextPage} onClick={() => history.fetchNextPage()}>Load earlier messages</button>}
      {!messages.length && !id && <div className="py-8"><MessageCircle className="text-teal-700" size={28} /><h2 className="text-2xl font-semibold mt-4">What would help right now?</h2><p className="text-stone-500 mt-3">We can look back, connect the dots, or work through what’s ahead.</p><div className="grid sm:grid-cols-2 gap-2 mt-6">{['What happened today?', 'What has changed with my projects?', 'What am I still trying to figure out?', 'Help me decide what to focus on next.'].map(question => <button className="rounded-xl border border-stone-200 p-3 text-left text-sm text-stone-600 hover:border-teal-400" key={question} onClick={() => setInput(question)}>{question}</button>)}</div></div>}
      {messages.map(message => <article key={message.id} className={message.role === 'user' ? 'ml-6 sm:ml-14 rounded-2xl bg-stone-100 px-5 py-4' : 'mr-2 sm:mr-8'}>
        <p className="eyebrow mb-2">{message.role === 'user' ? 'You' : 'LifeLog'}</p>
        {message.role === 'assistant' ? <MarkdownMessage content={message.content} /> : <p className="whitespace-pre-wrap break-words">{message.content}</p>}
        {!!message.result?.citations?.length && <details className="mt-4 text-xs text-stone-500"><summary className="cursor-pointer">Sources used · {message.result.citations.length}</summary><div className="space-y-2 mt-3">{message.result.citations.map(citation => <div key={citation.id} className="rounded-lg border border-stone-200 px-3 py-2"><span className="font-medium text-teal-800">[{citation.id}]</span> {citation.filename || citation.title || citation.tool || citation.source_type}{citation.quote && <blockquote className="mt-2 whitespace-pre-wrap">{citation.quote}</blockquote>}</div>)}</div></details>}
      </article>)}
      {send.isPending && <><article className="ml-6 sm:ml-14 rounded-2xl bg-stone-100 px-5 py-4"><p className="eyebrow mb-2">You</p><p className="whitespace-pre-wrap">{send.variables.message}</p></article><p className="flex items-center gap-2 text-sm text-teal-800"><Loader2 size={16} className="animate-spin" /> Looking through the relevant context…</p></>}
      <div ref={bottom} />
    </div>
    {unavailable && <p className="px-5 py-3 text-sm text-amber-800">Configure an AI provider in <Link className="underline" to="/settings">Settings</Link> to continue. Your saved conversations are available above.</p>}
    {health.isError && <p className="px-5 text-xs text-stone-500">Provider status couldn’t be checked. You can still try sending your message.</p>}
    {send.isError && <p role="alert" className="px-5 py-3 text-sm text-rose-700">{send.error.response?.data?.detail || 'The response didn’t arrive. Your message is still below; send it again to retry.'}</p>}
    <form onSubmit={submit} className="border-t border-stone-100 p-4">
      <div className="flex gap-3 items-end"><textarea aria-label="Message LifeLog" maxLength={20000} value={input} disabled={send.isPending} onChange={event => setInput(event.target.value)} rows={3} placeholder="Ask, reflect, or pick up a thought…" className="flex-1 min-w-0 resize-y outline-none px-2 py-2" onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); submit(event); } }} /><button aria-label="Send message" disabled={!input.trim() || send.isPending || unavailable || (!!id && !conversation)} className="btn-primary p-3"><ArrowUp size={19} /></button></div>
      <p className="text-[11px] text-stone-400 mt-3 px-2">{memory === 'contribute' ? 'This conversation can inform your memory. Tasks and notifications aren’t created from conversation alone.' : 'Saved in this conversation, excluded from general memory. Your configured AI provider still processes messages.'}</p>
    </form>
  </section>;
}
