import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ArrowLeft,
  BookOpen,
  CalendarDays,
  Camera,
  CheckCircle2,
  ChevronRight,
  Circle,
  Clock3,
  GraduationCap,
  Loader2,
  Mic,
  Plus,
  Sparkles,
  Target,
  FileText,
  PlayCircle,
} from 'lucide-react';
import { Link, useLocation } from 'react-router-dom';
import WorkItems from '../components/WorkItems';
import { dueLabel } from '../utils/commitmentDates';
import { schoolAPI, personalAPI, lifeAreasAPI } from '../services/api';

const tabs = ['Today', 'Work', 'Classes', 'Courses', 'Review'];

function formatDateTime(value) {
  if (!value) return 'No due date';
  return new Intl.DateTimeFormat(undefined, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  }).format(new Date(`${value}${value.endsWith('Z') ? '' : 'Z'}`));
}

function minutesLabel(min, max) {
  if (min == null && max == null) return 'Estimate not set';
  if (max == null || min === max) return `${min ?? max} min`;
  return `${min ?? 0}-${max} min`;
}

function TermForm({ onDone, onClose }) {
  const [form, setForm] = useState({ name: '', starts_on: '', ends_on: '', timezone: Intl.DateTimeFormat().resolvedOptions().timeZone });
  const mutation = useMutation({ mutationFn: schoolAPI.setup, onSuccess: onDone });
  return <form className="card grid sm:grid-cols-2 gap-3" onSubmit={(event) => { event.preventDefault(); mutation.mutate(form); }}>
    <h2 className="font-semibold sm:col-span-2">Add a term (optional)</h2>
    <label className="sm:col-span-2">Name<input className="input-field" value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} required /></label>
    <label>First day<input type="date" className="input-field" value={form.starts_on} onChange={(event) => setForm({ ...form, starts_on: event.target.value })} required /></label>
    <label>Last day<input type="date" className="input-field" value={form.ends_on} onChange={(event) => setForm({ ...form, ends_on: event.target.value })} required /></label>
    <button className="btn-primary" disabled={mutation.isPending}>Save term</button><button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
    {mutation.error && <p role="alert" className="text-rose-700 sm:col-span-2">Could not create the term. Check the name and dates.</p>}
  </form>;
}

function WorkCard({ item, onComplete, onFocus, step }) {
  const { academic_work: work, commitment, course, is_overdue: overdue } = item;
  return <article className={`bg-white rounded-2xl border p-4 flex gap-4 ${overdue ? 'border-rose-200' : 'border-slate-200'}`}>
    <button aria-label={`Mark work finished for ${commitment.title}; submission is separate`} onClick={() => onComplete(item)} className="mt-0.5 text-slate-400 hover:text-emerald-600"><Circle size={22} /></button>
    <div className="min-w-0 flex-1">
      <div className="flex flex-wrap gap-2 items-center">
        <span className="h-2.5 w-2.5 rounded-full" style={{ background: course.color || '#6366f1' }} />
        <span className="text-xs font-semibold uppercase tracking-wide text-slate-500">{course.display_name}</span>
        <span className="text-xs rounded-full bg-slate-100 px-2 py-0.5 capitalize">{work.kind}</span>
      </div>
      <h3 className="font-semibold text-slate-900 mt-1">{commitment.title}</h3>
      {commitment.description && <p className="text-sm text-slate-600 mt-1 line-clamp-2">{commitment.description}</p>}
      <div className={`flex flex-wrap gap-x-4 gap-y-1 mt-3 text-sm ${overdue ? 'text-rose-700 font-medium' : 'text-slate-500'}`}>
        <span className="flex items-center gap-1"><CalendarDays size={15} />{dueLabel(commitment)}</span>
        <span className="flex items-center gap-1"><Clock3 size={15} />{minutesLabel(work.estimate_min_minutes, work.estimate_max_minutes)}</span>
      </div>
      <button onClick={() => onFocus(item, step)} className="mt-3 text-sm font-semibold text-indigo-700 flex items-center gap-1"><Target size={15} /> {step ? `Start: ${step.title}` : 'Focus now'}</button>
    </div>
    <Link aria-label={`Open ${commitment.title}`} to={`/school/work/${work.id}`} className="text-slate-300 hover:text-indigo-600 mt-1"><ChevronRight size={20} /></Link>
  </article>;
}

function DetailShell({ title, eyebrow, children }) {
  return <div className="max-w-5xl mx-auto space-y-5">
    <Link to="/school" className="inline-flex items-center gap-2 text-sm font-semibold text-indigo-700"><ArrowLeft size={16} /> Back to School</Link>
    <header><p className="text-sm font-semibold uppercase tracking-wider text-indigo-600">{eyebrow}</p><h1 className="text-3xl font-bold mt-1">{title}</h1></header>
    {children}
  </div>;
}

function WorkDetail({ id }) {
  const client = useQueryClient();
  const detail = useQuery({ queryKey: ['school-work-detail', id], queryFn: () => schoolAPI.workDetail(id) });
  const [step, setStep] = useState('');
  const [workedMinutes, setWorkedMinutes] = useState(15);
  const addStep = useMutation({
    mutationFn: () => schoolAPI.addBreakdown(detail.data.commitment.id, { title: step, estimated_minutes: 15 }),
    onSuccess: () => { setStep(''); client.invalidateQueries({ queryKey: ['school-work-detail', id] }); },
  });
  const outcome = useMutation({
    mutationFn: (value) => schoolAPI.outcome(detail.data.academic_work.id, value),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['school-work-detail', id] });
      client.invalidateQueries({ queryKey: ['school-work'] });
      client.invalidateQueries({ queryKey: ['school-today'] });
      client.invalidateQueries({ queryKey: ['school-workload'] });
      client.invalidateQueries({ queryKey: ['current-work'] });
    },
  });
  if (detail.isLoading) return <Loader2 className="animate-spin text-indigo-600" />;
  if (detail.error) return <DetailShell title="Schoolwork unavailable" eyebrow="School work"><p className="card text-rose-700">{detail.error.response?.data?.detail || detail.error.message}</p></DetailShell>;
  const item = detail.data;
  return <DetailShell title={item.commitment.title} eyebrow={`${item.course.display_name} · ${item.academic_work.kind}`}>
    <section className="card border border-slate-200 grid sm:grid-cols-3 gap-5">
      <div><p className="text-xs uppercase font-semibold text-slate-500">Due</p><p className="font-semibold mt-1">{dueLabel(item.commitment)}</p></div>
      <div><p className="text-xs uppercase font-semibold text-slate-500">Effort</p><p className="font-semibold mt-1">{minutesLabel(item.academic_work.estimate_min_minutes, item.academic_work.estimate_max_minutes)}</p></div>
      <div><p className="text-xs uppercase font-semibold text-slate-500">State</p><p className="font-semibold mt-1 capitalize">{item.commitment.status.replace('_', ' ')}</p></div>
      {item.commitment.description && <p className="sm:col-span-3 text-slate-700 whitespace-pre-wrap">{item.commitment.description}</p>}
      {item.commitment.data?.completion_verification && <div className="sm:col-span-3 rounded-xl bg-slate-50 p-3 text-sm"><p className="font-semibold capitalize">Outcome: {item.commitment.data.completion_verification.state}</p><p className="text-slate-500 mt-1">{item.commitment.data.completion_verification.verified ? 'Verified by an authoritative source receipt.' : 'Reported by you; not source-verified.'}</p></div>}
      {outcome.error && <p className="sm:col-span-3 text-sm text-rose-700">{outcome.error.response?.data?.detail || outcome.error.message}</p>}
      <div className="sm:col-span-3 flex flex-wrap items-end gap-2">
        <label className="text-sm font-medium">Minutes worked<input type="number" min="1" max="240" className="input-field mt-1 w-28" value={workedMinutes} onChange={(event) => setWorkedMinutes(Number(event.target.value))} /></label>
        <button className="btn-secondary" onClick={() => outcome.mutate({ state: 'worked', minutes: workedMinutes })} disabled={outcome.isPending}>Log work</button>
        <button className="btn-primary" onClick={() => outcome.mutate({ state: 'finished' })} disabled={outcome.isPending}>I finished it</button>
        <button className="btn-primary" onClick={() => outcome.mutate({ state: 'submitted' })} disabled={outcome.isPending}>I submitted it</button>
      </div>
    </section>
    <section className="card border border-indigo-100 bg-indigo-50/40">
      <h2 className="font-bold text-lg">Why LifeLog believes this</h2>
      {item.evidence_span ? <div className="mt-3"><blockquote className="border-l-4 border-indigo-400 pl-4 text-slate-700">{item.evidence_span.text}</blockquote><p className="text-xs text-slate-500 mt-2">{item.evidence_span.page_number ? `Page ${item.evidence_span.page_number}` : item.evidence_span.start_seconds != null ? `Recording at ${Math.floor(item.evidence_span.start_seconds / 60)}:${String(Math.floor(item.evidence_span.start_seconds % 60)).padStart(2, '0')}` : 'Exact captured evidence'}</p></div> : <p className="text-slate-600 mt-2">This item was entered manually or its exact evidence is not available.</p>}
      {!!item.source_links.length && <p className="text-sm text-slate-600 mt-3">Connected source revision: {item.source_links[0].external_revision || 'initial observation'}</p>}
    </section>
    <div className="grid md:grid-cols-2 gap-5">
      <section className="card border border-slate-200"><h2 className="font-bold text-lg">Small steps</h2><div className="space-y-2 mt-3">{item.breakdown.map((part) => <div key={part.id} className="rounded-xl bg-slate-50 p-3 flex justify-between"><span>{part.title}</span><span className="text-sm text-slate-500">{part.estimated_minutes} min</span></div>)}</div><form className="flex gap-2 mt-3" onSubmit={(event) => { event.preventDefault(); if (step.trim()) addStep.mutate(); }}><input className="input-field" value={step} onChange={(event) => setStep(event.target.value)} placeholder="One concrete next step" /><button className="btn-secondary">Add</button></form></section>
      <section className="card border border-slate-200"><h2 className="font-bold text-lg">Progress and plan</h2><p className="text-sm text-slate-500 mt-1">Only confirmed work counts toward completion.</p><div className="space-y-2 mt-3">{item.progress.map((entry) => <div key={entry.id} className="text-sm flex justify-between"><span>{entry.note || entry.origin || 'Progress'}</span><span>{entry.amount} {entry.unit}</span></div>)}{item.plan_blocks.map((block) => <div key={block.id} className="rounded-xl bg-slate-50 p-3"><p className="font-medium">{formatDateTime(block.start_at)}</p><p className="text-xs capitalize text-slate-500">{block.status} · {block.rationale || 'planned before the deadline'}</p></div>)}</div>{!item.progress.length && !item.plan_blocks.length && <p className="text-slate-500 mt-4">No confirmed progress or planned blocks yet.</p>}</section>
    </div>
    <section className="card border border-slate-200"><h2 className="font-bold text-lg">Submission history</h2>{item.submission_history.length ? <div className="space-y-2 mt-3">{item.submission_history.map((state) => <div key={state.id} className="flex justify-between text-sm"><span className="capitalize">{state.state}</span><span className="text-slate-500">{formatDateTime(state.observed_at)}</span></div>)}</div> : <p className="text-slate-500 mt-2">No submission receipt has been observed.</p>}</section>
  </DetailShell>;
}

function ClassDetail({ id }) {
  const detail = useQuery({ queryKey: ['school-class-detail', id], queryFn: () => schoolAPI.meetingDetail(id) });
  const [mediaURL, setMediaURL] = useState(null);
  const [mediaLoading, setMediaLoading] = useState(false);
  const [pendingSeek, setPendingSeek] = useState(null);
  const [activeMediaID, setActiveMediaID] = useState(null);
  const [activeMediaType, setActiveMediaType] = useState('audio/');
  useEffect(() => () => { if (mediaURL) URL.revokeObjectURL(mediaURL); }, [mediaURL]);
  useEffect(() => {
    if (mediaURL && pendingSeek != null) {
      const player = document.getElementById('class-recording');
      if (player) {
        player.currentTime = pendingSeek;
        player.play();
        setPendingSeek(null);
      }
    }
  }, [mediaURL, pendingSeek]);
  if (detail.isLoading) return <Loader2 className="animate-spin text-indigo-600" />;
  if (detail.error) return <DetailShell title="Class unavailable" eyebrow="Class"><p className="card text-rose-700">{detail.error.response?.data?.detail || detail.error.message}</p></DetailShell>;
  const item = detail.data;
  const recording = item.artifacts.find(({ attachment }) => attachment.mime_type.startsWith('audio/') || attachment.mime_type.startsWith('video/'));
  const loadRecording = async (target = recording) => {
    if (!target || mediaLoading) return;
    setMediaLoading(true);
    try {
      const blob = await schoolAPI.downloadFile(target.attachment.id);
      setActiveMediaID(target.attachment.id);
      setActiveMediaType(target.attachment.mime_type);
      setMediaURL(URL.createObjectURL(blob));
    } finally {
      setMediaLoading(false);
    }
  };
  const playAt = async (target, seconds) => {
    if (!mediaURL || activeMediaID !== target.attachment.id) {
      setPendingSeek(seconds);
      await loadRecording(target);
      return;
    }
    const player = document.getElementById('class-recording');
    if (player) { player.currentTime = seconds; player.play(); }
  };
  return <DetailShell title={item.course?.display_name || 'Class'} eyebrow={formatDateTime(item.meeting.scheduled_start_at)}>
    <section className="card border border-slate-200"><div className="flex items-center gap-3"><PlayCircle className="text-indigo-600" /><div className="flex-1"><p className="font-semibold capitalize">{item.meeting.status}</p><p className="text-sm text-slate-500">{item.capture ? `Capture ${item.capture.status.replace('_', ' ')}` : 'No class capture attached yet'}</p></div>{recording && !mediaURL && <button className="btn-secondary" onClick={() => loadRecording()} disabled={mediaLoading}>{mediaLoading ? 'Loading…' : 'Load recording'}</button>}</div>{mediaURL && (activeMediaType.startsWith('video/') ? <video id="class-recording" className="w-full mt-4 max-h-96" src={mediaURL} controls preload="metadata" /> : <audio id="class-recording" className="w-full mt-4" src={mediaURL} controls preload="metadata" />)}</section>
    <section className="card border border-indigo-100 bg-indigo-50/40"><h2 className="font-bold text-lg">Grounded class recap</h2>{item.summary ? <div className="mt-3 whitespace-pre-line text-slate-700">{item.summary.summary_text}</div> : <p className="text-slate-500 mt-2">A recap appears after searchable evidence is ready. Unsupported points are omitted.</p>}</section>
    {!!item.learning_objectives.length && <section className="card border border-slate-200"><h2 className="font-bold text-lg">Learning objectives</h2><ul className="mt-3 space-y-2 list-disc pl-5">{item.learning_objectives.map((objective) => <li key={objective.id}>{objective.description}</li>)}</ul></section>}
    <section className="space-y-4"><h2 className="text-xl font-bold">Class evidence</h2>{item.artifacts.map(({ attachment, chunks }) => <article key={attachment.id} className="card border border-slate-200"><div className="flex items-center gap-3"><FileText className="text-indigo-600" /><div><p className="font-semibold">{attachment.filename}</p><p className="text-xs text-slate-500 capitalize">{attachment.processing_status} · extraction {attachment.ai_metadata?.extraction_quality || 'pending'}</p></div></div><div className="mt-4 space-y-4">{chunks.map(({ chunk, evidence_span: span }) => <div key={chunk.id} className="rounded-xl bg-slate-50 p-4"><p className="whitespace-pre-wrap text-sm text-slate-700">{chunk.content}</p>{span?.start_seconds != null && (attachment.mime_type.startsWith('audio/') || attachment.mime_type.startsWith('video/')) ? <button className="text-xs font-semibold text-indigo-700 mt-2" onClick={() => playAt({ attachment }, span.start_seconds)}>{Math.floor(span.start_seconds / 60)}:{String(Math.floor(span.start_seconds % 60)).padStart(2, '0')}{span.speaker_label ? ` · ${span.speaker_label}` : ''} · play</button> : <p className="text-xs text-slate-500 mt-2">{span?.page_number ? `Page ${span.page_number}` : chunk.content_type}</p>}</div>)}</div></article>)}</section>
  </DetailShell>;
}

function CourseDetail({ id }) {
  const detail = useQuery({ queryKey: ['school-course-detail', id], queryFn: () => schoolAPI.courseDetail(id) });
  if (detail.isLoading) return <Loader2 className="animate-spin text-indigo-600" />;
  if (detail.error) return <DetailShell title="Course unavailable" eyebrow="Course"><p className="card text-rose-700">{detail.error.response?.data?.detail || detail.error.message}</p></DetailShell>;
  const item = detail.data;
  return <DetailShell title={item.course.display_name} eyebrow={[item.course.code, item.course.room].filter(Boolean).join(' · ') || 'School course'}>
    <div className="grid md:grid-cols-2 gap-5"><section className="card border border-slate-200"><h2 className="font-bold text-lg">Weekly timetable</h2>{item.meeting_patterns.length ? <div className="space-y-2 mt-3">{item.meeting_patterns.map((pattern) => <p key={pattern.id}>{['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][pattern.weekday]} · {pattern.starts_at.slice(0, 5)}–{pattern.ends_at.slice(0, 5)}</p>)}</div> : <p className="text-slate-500 mt-2">No class time set.</p>}</section><section className="card border border-slate-200"><h2 className="font-bold text-lg">Learning objectives</h2>{item.learning_objectives.length ? <ul className="list-disc pl-5 mt-3 space-y-2">{item.learning_objectives.map((objective) => <li key={objective.id}>{objective.description}</li>)}</ul> : <p className="text-slate-500 mt-2">Objectives appear as class material is processed.</p>}</section></div>
    <section><h2 className="text-xl font-bold mb-3">Open work</h2><div className="space-y-3">{item.work.filter((work) => !['completed', 'cancelled'].includes(work.commitment.status)).map((work) => <Link key={work.academic_work.id} to={`/school/work/${work.academic_work.id}`} className="card border border-slate-200 block hover:border-indigo-300"><p className="font-semibold">{work.commitment.title}</p><p className="text-sm text-slate-500">{formatDateTime(work.commitment.due_at)}</p></Link>)}</div></section>
    <section><h2 className="text-xl font-bold mb-3">Recent classes</h2><div className="space-y-3">{item.meetings.map((meeting) => <Link key={meeting.id} to={`/school/classes/${meeting.id}`} className="card border border-slate-200 block hover:border-indigo-300"><p className="font-semibold">{formatDateTime(meeting.scheduled_start_at)}</p><p className="text-sm text-slate-500 capitalize">{meeting.status}</p></Link>)}</div></section>
  </DetailShell>;
}

function AddCourse({ terms, onClose }) {
  const client = useQueryClient();
  const [form, setForm] = useState({ term_id: terms[0]?.id || '', display_name: '', code: '', room: '', color: '#6366f1' });
  const mutation = useMutation({
    mutationFn: (value) => schoolAPI.createCourse({ ...value, term_id: value.term_id || null, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['school-courses'] });
      client.invalidateQueries({ queryKey: ['school-terms'] });
      onClose();
    },
  });
  return <form className="card border border-slate-200 grid sm:grid-cols-2 gap-3" onSubmit={(event) => { event.preventDefault(); mutation.mutate(form); }}>
    <h2 className="font-semibold text-lg sm:col-span-2">Add a course</h2>
    <label className="text-sm font-medium sm:col-span-2">Course name<input className="input-field mt-1" placeholder="Calculus 12" value={form.display_name} onChange={(event) => setForm({ ...form, display_name: event.target.value })} required /></label>
    <label className="text-sm font-medium">Code<input className="input-field mt-1" placeholder="CALC12" value={form.code} onChange={(event) => setForm({ ...form, code: event.target.value })} /></label>
    <label className="text-sm font-medium">Room<input className="input-field mt-1" placeholder="204" value={form.room} onChange={(event) => setForm({ ...form, room: event.target.value })} /></label>
    <label className="text-sm font-medium sm:col-span-2">Term (optional)<select className="input-field mt-1" value={form.term_id} onChange={(event) => setForm({ ...form, term_id: event.target.value })}><option value="">Use current grouping</option>{terms.map((term) => <option key={term.id} value={term.id}>{term.name}</option>)}</select></label>
    {mutation.error && <p role="alert" className="sm:col-span-2 text-rose-700">Could not add this course. Check for an existing course with the same name.</p>}
    <button className="btn-primary" disabled={mutation.isPending}>Add course</button><button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
  </form>;
}

function AddWork({ courses, terms, onClose }) {
  const client = useQueryClient();
  const [form, setForm] = useState({ course_section_id: '', course_name: '', term_id: '', title: '', description: '', kind: 'assignment', due_at: '', submission_method: '', estimate_min_minutes: '', estimate_max_minutes: '' });
  const mutation = useMutation({
    mutationFn: schoolAPI.createWork,
    onSuccess: () => {
      ['school-work', 'school-today', 'school-workload', 'school-terms', 'school-courses', 'current-work'].forEach((key) => client.invalidateQueries({ queryKey: [key] }));
      onClose();
    },
  });
  return <form className="card border border-slate-200 grid sm:grid-cols-2 gap-3" onSubmit={(event) => { event.preventDefault(); mutation.mutate({ ...form, course_section_id: form.course_section_id || null, course_name: form.course_section_id ? null : form.course_name.trim() || null, term_id: form.course_section_id ? null : form.term_id || null, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, estimate_min_minutes: form.estimate_min_minutes === '' ? null : Number(form.estimate_min_minutes), estimate_max_minutes: form.estimate_max_minutes === '' ? null : Number(form.estimate_max_minutes), due_at: form.due_at ? new Date(form.due_at).toISOString() : null, data: { user_confirmed: true, source: 'manual' } }); }}>
    <h2 className="font-semibold text-lg sm:col-span-2">Add an assignment</h2>
    <label className="text-sm font-medium">Course (optional)<select className="input-field mt-1" value={form.course_section_id} onChange={(event) => setForm({ ...form, course_section_id: event.target.value })}><option value="">New course / decide later</option>{courses.map((course) => <option key={course.id} value={course.id}>{course.display_name}</option>)}</select></label>
    {!form.course_section_id && <><label className="text-sm font-medium">New course name (optional)<input className="input-field mt-1" placeholder="e.g. Physics 12" value={form.course_name} onChange={(event) => setForm({ ...form, course_name: event.target.value })} /></label>{terms.length > 1 && <label className="text-sm font-medium">Term (optional)<select className="input-field mt-1" value={form.term_id} onChange={(event) => setForm({ ...form, term_id: event.target.value })}><option value="">Use current grouping</option>{terms.map((term) => <option key={term.id} value={term.id}>{term.name}</option>)}</select></label>}</>}
    <label className="text-sm font-medium">Type<select className="input-field mt-1" value={form.kind} onChange={(event) => setForm({ ...form, kind: event.target.value })}>{['assignment', 'test', 'quiz', 'project', 'reading', 'practice', 'other'].map((kind) => <option key={kind}>{kind}</option>)}</select></label>
    <label className="text-sm font-medium sm:col-span-2">What needs doing?<input className="input-field mt-1" placeholder="Limits worksheet, questions 1-20" value={form.title} onChange={(event) => setForm({ ...form, title: event.target.value })} required /></label>
    <label className="text-sm font-medium sm:col-span-2">Instructions<textarea className="input-field mt-1" rows="6" placeholder="Paste the complete Teams assignment instructions so LifeLog can suggest a grounded first step." value={form.description} onChange={(event) => setForm({ ...form, description: event.target.value })} /></label>
    <label className="text-sm font-medium sm:col-span-2">Due<input type="datetime-local" className="input-field mt-1" value={form.due_at} onChange={(event) => setForm({ ...form, due_at: event.target.value })} /></label>
    <label className="text-sm font-medium">How is it submitted?<input className="input-field mt-1" placeholder="Teams, paper, upload" value={form.submission_method} onChange={(event) => setForm({ ...form, submission_method: event.target.value })} /></label>
<details className="sm:col-span-2"><summary className="text-sm text-slate-600 cursor-pointer">Optional effort estimate</summary><div className="flex gap-2"><label className="text-sm font-medium">Min estimate (min)<input type="number" min="0" className="input-field mt-1" value={form.estimate_min_minutes} onChange={(event) => setForm({ ...form, estimate_min_minutes: event.target.value })} /></label><label className="text-sm font-medium">Max estimate (min)<input type="number" min="0" className="input-field mt-1" value={form.estimate_max_minutes} onChange={(event) => setForm({ ...form, estimate_max_minutes: event.target.value })} /></label></div></details>
    {mutation.error && <p className="sm:col-span-2 text-rose-700">{typeof mutation.error.response?.data?.detail === 'string' ? mutation.error.response.data.detail : 'Could not save. Check the course, due date and estimates, then try again.'}</p>}
    <button className="btn-primary" disabled={mutation.isPending}>Save assignment</button><button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
  </form>;
}

function AddTimetable({ courses, term, onClose }) {
  const client = useQueryClient();
  const [courseId, setCourseId] = useState(courses[0]?.id || '');
  const [form, setForm] = useState({ weekday: 0, starts_at: '09:00', ends_at: '10:20', room: '' });
  const mutation = useMutation({
    mutationFn: () => schoolAPI.createMeetingPattern(courseId, {
      ...form,
      starts_at: `${form.starts_at}:00`,
      ends_at: `${form.ends_at}:00`,
      effective_from: term.starts_on,
      effective_until: term.ends_on,
      room: form.room || null,
    }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['school-meetings'] });
      client.invalidateQueries({ queryKey: ['school-today'] });
      onClose();
    },
  });
  const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
  return <form className="card border border-slate-200 grid sm:grid-cols-2 gap-3" onSubmit={(event) => { event.preventDefault(); mutation.mutate(); }}>
    <h2 className="font-semibold text-lg sm:col-span-2">Add a weekly class time</h2>
    <label className="text-sm font-medium">Course<select className="input-field mt-1" value={courseId} onChange={(event) => setCourseId(event.target.value)}>{courses.map((course) => <option key={course.id} value={course.id}>{course.display_name}</option>)}</select></label>
    <label className="text-sm font-medium">Day<select className="input-field mt-1" value={form.weekday} onChange={(event) => setForm({ ...form, weekday: Number(event.target.value) })}>{weekdays.map((day, index) => <option key={day} value={index}>{day}</option>)}</select></label>
    <label className="text-sm font-medium">Starts<input type="time" className="input-field mt-1" value={form.starts_at} onChange={(event) => setForm({ ...form, starts_at: event.target.value })} required /></label>
    <label className="text-sm font-medium">Ends<input type="time" className="input-field mt-1" value={form.ends_at} onChange={(event) => setForm({ ...form, ends_at: event.target.value })} required /></label>
    <label className="text-sm font-medium sm:col-span-2">Room (optional)<input className="input-field mt-1" value={form.room} onChange={(event) => setForm({ ...form, room: event.target.value })} /></label>
    <button className="btn-primary" disabled={mutation.isPending || !courseId}>Add class time</button><button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
    {mutation.error && <p className="sm:col-span-2 text-sm text-red-600">{mutation.error.response?.data?.detail || mutation.error.message}</p>}
  </form>;
}

export default function School() {
  const client = useQueryClient();
  const location = useLocation();
  const [tab, setTab] = useState('Today');
  const features = useQuery({ queryKey: ['features'], queryFn: personalAPI.features });
  const [composer, setComposer] = useState(null);
  const [focus, setFocus] = useState(null);
  const terms = useQuery({ queryKey: ['school-terms'], queryFn: schoolAPI.terms, enabled: features.data?.school === true });
  const courses = useQuery({ queryKey: ['school-courses'], queryFn: () => schoolAPI.courses(), enabled: (terms.data?.length || 0) > 0 });
  const today = useQuery({ queryKey: ['school-today'], queryFn: schoolAPI.dashboard, enabled: (terms.data?.length || 0) > 0 });
  const areas = useQuery({ queryKey: ['life-areas'], queryFn: lifeAreasAPI.list, refetchInterval: 10000 });
  const schoolAreaId = terms.data?.[0]?.life_area_id || areas.data?.find((area) => area.slug === 'school')?.id || null;
  const workload = useQuery({ queryKey: ['school-workload', schoolAreaId], queryFn: () => schoolAPI.workload(schoolAreaId), enabled: !!schoolAreaId, refetchInterval: 10000 });
  const work = useQuery({ queryKey: ['school-work'], queryFn: () => schoolAPI.work(), enabled: (terms.data?.length || 0) > 0 });
  const meetings = useQuery({ queryKey: ['school-meetings'], queryFn: () => schoolAPI.meetings(), enabled: (terms.data?.length || 0) > 0 });
  const plan = useQuery({ queryKey: ['school-plan'], queryFn: () => schoolAPI.plan(), enabled: (terms.data?.length || 0) > 0 });
  const readiness = useQuery({ queryKey: ['school-readiness'], queryFn: schoolAPI.readiness, enabled: (terms.data?.length || 0) > 0 });
  const planningProfile = useQuery({ queryKey: ['planning-profile'], queryFn: schoolAPI.planningProfile, enabled: (terms.data?.length || 0) > 0 });
  const generatePlan = useMutation({
    mutationFn: () => schoolAPI.generatePlan({
      start_at: new Date().toISOString(),
      end_at: new Date(Date.now() + 7 * 24 * 60 * 60 * 1000).toISOString(),
      daily_capacity_minutes: planningProfile.data?.daily_capacity_minutes?.[['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday'][new Date().getDay()]] || 120,
      block_minutes: planningProfile.data?.preferred_block_minutes?.includes(25) ? 25 : planningProfile.data?.preferred_block_minutes?.[0] || 25,
    }),
    onSuccess: () => client.invalidateQueries({ queryKey: ['school-plan'] }),
  });
  const acceptBlock = useMutation({
    mutationFn: (id) => schoolAPI.updatePlanBlock(id, 'accepted'),
    onSuccess: () => client.invalidateQueries({ queryKey: ['school-plan'] }),
  });
  const complete = useMutation({
    mutationFn: (item) => schoolAPI.outcome(item.academic_work.id, { state: 'finished' }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['school-work'] });
      client.invalidateQueries({ queryKey: ['school-today'] });
      client.invalidateQueries({ queryKey: ['school-workload'] });
      client.invalidateQueries({ queryKey: ['current-work'] });
    },
  });
  const startFocus = useMutation({
    mutationFn: ({ item, step }) => {
      const minutes = step?.start_minutes || 25;
      return schoolAPI.startFocus({
        commitment_id: item.commitment.id,
        planned_minutes: minutes,
        ...(step?.token ? { step_token: step.token } : {}),
      });
    },
    onSuccess: (session, variables) => setFocus({
      session,
      item: variables.item,
      step: variables.step,
      startedAt: Date.now(),
    }),
  });
  const finishFocus = useMutation({
    mutationFn: async ({ status = 'completed', outcome = null } = {}) => {
      const session = await schoolAPI.finishFocus(focus.session.id, { status });
      if (outcome) {
        await schoolAPI.outcome(focus.item.academic_work.id, { state: outcome });
      }
      return session;
    },
    onSuccess: () => {
      setFocus(null);
      client.invalidateQueries({ queryKey: ['school-work'] });
      client.invalidateQueries({ queryKey: ['school-today'] });
      client.invalidateQueries({ queryKey: ['school-workload'] });
      client.invalidateQueries({ queryKey: ['current-work'] });
    },
  });
  const courseById = useMemo(() => Object.fromEntries((courses.data || []).map((course) => [course.id, course])), [courses.data]);
  if (features.isLoading) return <p className="text-slate-600">Loading School…</p>;
  if (features.error) return <p role="alert" className="text-rose-700">Could not load available Life Areas. Please reload.</p>;
  if (features.data?.school === false) return <section className="card"><h1 className="text-2xl font-bold">School is turned off</h1><p className="mt-2">Capture, your memory and the assistant remain available.</p><Link className="text-blue-700" to="/">Return home</Link></section>;
  const detailMatch = location.pathname.match(/^\/school\/(work|classes|courses)\/([0-9a-f-]+)$/i);
  if (detailMatch?.[1] === 'work') return <WorkDetail id={detailMatch[2]} />;
  if (detailMatch?.[1] === 'classes') return <ClassDetail id={detailMatch[2]} />;
  if (detailMatch?.[1] === 'courses') return <CourseDetail id={detailMatch[2]} />;
  if (terms.isLoading) return <Loader2 className="animate-spin text-indigo-600" />;

  if (terms.error) return <p role="alert" className="text-rose-700">School could not load. <button className="underline" onClick={() => terms.refetch()}>Try again</button></p>;
  const noteWork = (workload.data?.items || []).filter((item) => !(work.data || []).some((entry) => entry.commitment.id === item.id));
  const next = today.data?.next_meeting;
  const nextAction = workload.data?.next_action;
  const nextWork = (work.data || []).find((entry) => entry.commitment.id === nextAction?.commitment_id);
  const focusItem = (item) => {
    const step = nextAction?.commitment_id === item.commitment.id ? nextAction.step : null;
    startFocus.mutate({ item, step });
  };

  return <div className="max-w-6xl mx-auto space-y-6">
    {focus && <section className="sticky top-20 z-20 rounded-2xl bg-slate-950 text-white p-4 shadow-xl flex flex-col sm:flex-row sm:items-center gap-4">
      <div className="w-11 h-11 rounded-full bg-indigo-500 flex items-center justify-center"><Target /></div>
      <div className="flex-1"><p className="text-xs font-semibold text-indigo-300">FOCUS SESSION</p><p className="font-semibold">{focus.item.commitment.title}</p><p className="text-xs text-slate-400">{focus.step?.title || `${focus.session.planned_minutes || 25} minute intention`} · progress is recorded when you finish</p></div>
      <div className="flex flex-wrap gap-2"><button className="bg-white text-slate-950 rounded-xl font-semibold px-4 py-2" onClick={() => finishFocus.mutate({ status: 'completed' })} disabled={finishFocus.isPending}>Done block</button><button className="bg-emerald-400 text-slate-950 rounded-xl font-semibold px-4 py-2" onClick={() => finishFocus.mutate({ status: 'completed', outcome: 'finished' })} disabled={finishFocus.isPending}>Finished assignment</button><button className="border border-slate-600 rounded-xl px-4 py-2" onClick={() => finishFocus.mutate({ status: 'blocked' })} disabled={finishFocus.isPending}>Blocked</button><button className="border border-slate-600 rounded-xl px-4 py-2" onClick={() => finishFocus.mutate({ status: 'abandoned' })} disabled={finishFocus.isPending}>Skip</button></div>
    </section>}
    <header className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-4">
      <div><p className="text-sm font-semibold uppercase tracking-wider text-indigo-600">Your learning</p><h1 className="text-3xl font-bold text-slate-950">School</h1><p className="text-slate-600 mt-1">One calm place for what happened, what is due, and what to do next.</p></div>
      <button className="btn-primary flex items-center gap-2" onClick={() => { setTab('Work'); setComposer('work'); }}><Plus size={17} /> Add assignment</button>
    </header>
    <nav className="flex gap-1 bg-slate-100 p-1 rounded-xl overflow-x-auto">{tabs.map((name) => <button key={name} onClick={() => setTab(name)} className={`px-4 py-2 rounded-lg font-medium whitespace-nowrap ${tab === name ? 'bg-white text-indigo-700 shadow-sm' : 'text-slate-600'}`}>{name}</button>)}</nav>

    {tab === 'Today' && <div className="space-y-5">
      {noteWork.length > 0 && <section><h2 className="text-xl font-bold mb-3">From your notes</h2>{workload.data?.next_action && !nextWork && <Link className="card block border border-indigo-200 mb-3" to={`/work/${workload.data.next_action.commitment_id}`}><p className="text-sm text-indigo-700 font-semibold">Suggested Start</p><p className="font-bold mt-1">{workload.data.next_action.step?.title || workload.data.next_action.title}</p><p className="text-sm text-slate-500 mt-1">Open to begin, record progress or confirm submission.</p></Link>}<WorkItems items={noteWork} /></section>}

      {next ? <section className="rounded-2xl bg-gradient-to-br from-indigo-600 to-violet-700 text-white p-6 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div><p className="text-indigo-100 text-sm font-semibold">NEXT CLASS</p><h2 className="text-2xl font-bold mt-1">{courseById[next.course_section_id]?.display_name || 'Upcoming class'}</h2><p className="text-indigo-100 mt-1">{formatDateTime(next.scheduled_start_at)} · {courseById[next.course_section_id]?.room || 'Room not set'}</p></div>
        <Link to="/captures" className="bg-white text-indigo-700 font-semibold rounded-xl px-5 py-3 flex items-center justify-center gap-2"><Mic size={18} /> Start class capture</Link>
      </section> : <section className="rounded-2xl bg-indigo-50 border border-indigo-100 p-5"><p className="font-semibold text-indigo-900">Add what you need to do.</p><p className="text-indigo-700 text-sm mt-1">Start with an assignment and its full instructions. Courses and terms can be organized later.</p></section>}
      <div className="grid md:grid-cols-3 gap-4">
        <div className="card border border-slate-200 shadow-sm"><Target className="text-indigo-600" /><p className="text-sm text-slate-500 mt-3">Open work</p><p className="text-3xl font-bold">{today.data?.open_work.length || 0}</p></div>
        <div className="card border border-slate-200 shadow-sm"><AlertTriangle className={today.data?.overdue_count ? 'text-rose-600' : 'text-emerald-600'} /><p className="text-sm text-slate-500 mt-3">Overdue</p><p className="text-3xl font-bold">{today.data?.overdue_count || 0}</p></div>
        <div className="card border border-slate-200 shadow-sm"><Sparkles className="text-amber-500" /><p className="text-sm text-slate-500 mt-3">Best next step</p><p className="font-semibold mt-1 line-clamp-2">{nextAction?.step?.title || nextAction?.title || 'No suggested start yet'}</p></div>
      </div>
      {nextAction && nextWork && <section className="card border border-indigo-200 bg-indigo-50/50">
        <div className="flex flex-col sm:flex-row sm:items-center gap-4">
          <div className="w-11 h-11 rounded-2xl bg-indigo-600 text-white flex items-center justify-center"><Sparkles size={20} /></div>
          <div className="flex-1"><p className="text-xs font-semibold uppercase tracking-wide text-indigo-700">Suggested start · {nextAction.start_minutes} min</p><h2 className="text-xl font-bold mt-1">{nextAction.step?.title || nextAction.title}</h2><p className="text-sm text-slate-600 mt-1">{nextAction.step?.uncertainty || nextAction.reason}</p>{nextAction.step?.evidence_quote && <blockquote className="border-l-4 border-indigo-400 pl-3 text-sm text-slate-700 mt-2">{nextAction.step.evidence_quote}</blockquote>}</div>
          <button className="btn-primary" onClick={() => startFocus.mutate({ item: nextWork, step: nextAction.step })} disabled={startFocus.isPending}>Begin</button>
        </div>
      </section>}
      <details className="card border border-slate-200"><summary className="cursor-pointer text-sm font-semibold text-slate-500">Connection and processing status</summary><div className="flex items-center justify-between gap-3 mt-3"><div><h2 className="text-xl font-bold">School readiness</h2><p className="text-sm text-slate-500">Each part fails independently, so a provider outage never hides your originals.</p></div><span className={`rounded-full px-3 py-1 text-sm font-semibold ${readiness.data?.status === 'ready' ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}`}>{readiness.data?.status === 'ready' ? 'Core ready' : 'Check status'}</span></div><div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-2 mt-4">{readiness.data?.capabilities.map((capability) => <div key={capability.key} className="rounded-xl bg-slate-50 p-3"><div className="flex items-center gap-2"><span className={`w-2.5 h-2.5 rounded-full ${capability.status === 'ready' ? 'bg-emerald-500' : capability.status === 'limited' || capability.status === 'device_check' ? 'bg-amber-500' : 'bg-rose-500'}`} /><p className="font-semibold text-sm">{capability.label}</p></div><p className="text-xs text-slate-500 mt-1">{capability.detail}</p></div>)}</div></details>
      <section><div className="flex justify-between items-center mb-3"><h2 className="text-xl font-bold">What needs attention</h2><button className="text-indigo-700 font-medium flex gap-1 items-center" onClick={() => { setTab('Work'); setComposer('work'); }}><Plus size={17} /> Add</button></div><div className="space-y-3">{today.isLoading ? <Loader2 className="animate-spin" /> : today.data?.open_work.length ? today.data.open_work.slice(0, 5).map((item) => <WorkCard key={item.academic_work.id} item={item} onComplete={(value) => complete.mutate(value)} onFocus={focusItem} step={nextAction?.commitment_id === item.commitment.id ? nextAction.step : null} />) : <div className="card text-center text-slate-500"><CheckCircle2 className="mx-auto text-emerald-500 mb-2" />Nothing urgent right now.</div>}</div></section>
      <section className="card border border-slate-200"><div className="flex flex-wrap justify-between items-center gap-3"><div><h2 className="text-xl font-bold">Study plan</h2><p className="text-sm text-slate-500">Suggested blocks respect deadlines, availability, capacity, and your protected buffer.</p></div><button className="btn-secondary" onClick={() => generatePlan.mutate()} disabled={generatePlan.isPending}>{generatePlan.isPending ? 'Planning…' : 'Plan the next 7 days'}</button></div>{generatePlan.error && <p className="mt-3 text-sm text-amber-700">{generatePlan.error.response?.data?.detail || generatePlan.error.message}</p>}<div className="mt-4 space-y-2">{plan.data?.slice(0, 8).map((block) => <div key={block.id} className="rounded-xl bg-slate-50 p-3 flex flex-col sm:flex-row sm:items-center gap-3"><div className="flex-1"><p className="font-semibold">{(work.data || []).find((entry) => entry.commitment.id === block.commitment_id)?.commitment.title || 'Study block'}</p><p className="text-sm text-slate-500">{formatDateTime(block.start_at)} · {Math.round((new Date(`${block.end_at}Z`) - new Date(`${block.start_at}Z`)) / 60000)} min</p><p className="text-xs text-slate-500 mt-1">{block.rationale || 'Scheduled before the deadline'}</p></div>{block.status === 'suggested' ? <button className="btn-secondary" onClick={() => acceptBlock.mutate(block.id)}>Keep this block</button> : <span className="text-sm font-semibold text-emerald-700 capitalize">{block.status}</span>}</div>)}{!plan.data?.length && <p className="text-slate-500">Generate a plan after adding estimates and availability. If it cannot fit, LifeLog explains why instead of making an impossible schedule.</p>}</div></section>
    </div>}

    {tab === 'Work' && <div className="space-y-4"><div className="flex items-center justify-between"><div><h2 className="text-xl font-bold">Schoolwork</h2><p className="text-sm text-slate-500">Assignments, tests, readings, and projects in due-date order.</p></div><button className="btn-primary flex gap-2 items-center" onClick={() => setComposer(composer === 'work' ? null : 'work')}><Plus size={17} /> Add assignment</button></div>{noteWork.length > 0 && <WorkItems items={noteWork} />}{composer === 'work' && <AddWork terms={terms.data || []} courses={courses.data || []} onClose={() => setComposer(null)} />}<div className="space-y-3">{work.data?.map((item) => <WorkCard key={item.academic_work.id} item={item} onComplete={(value) => complete.mutate(value)} onFocus={focusItem} step={nextAction?.commitment_id === item.commitment.id ? nextAction.step : null} />)}</div></div>}

    {tab === 'Classes' && <div className="space-y-4"><div className="flex items-center justify-between gap-4"><div><h2 className="text-xl font-bold">Class timeline</h2><p className="text-sm text-slate-500">Scheduled and captured lessons. Processed recordings become grounded class memory.</p></div><button className="btn-primary flex gap-2 items-center" disabled={!courses.data?.length} onClick={() => setComposer(composer === 'timetable' ? null : 'timetable')}><Plus size={17} /> Class time</button></div>{composer === 'timetable' && !!courses.data?.length && !!terms.data?.length && <AddTimetable courses={courses.data || []} term={terms.data[0]} onClose={() => setComposer(null)} />}{meetings.data?.length ? <div className="space-y-3">{meetings.data.map((meeting) => <Link to={`/school/classes/${meeting.id}`} key={meeting.id} className="card border border-slate-200 shadow-sm flex gap-4 hover:border-indigo-300"><div className="rounded-xl bg-indigo-50 text-indigo-700 p-3 h-fit"><BookOpen /></div><div><h3 className="font-semibold">{courseById[meeting.course_section_id]?.display_name || 'Class'}</h3><p className="text-sm text-slate-500">{formatDateTime(meeting.scheduled_start_at)}</p><span className="text-xs capitalize mt-2 inline-block rounded-full bg-slate-100 px-2 py-1">{meeting.status}</span></div></Link>)}</div> : <div className="card text-center text-slate-500"><CalendarDays className="mx-auto mb-2" />Your class schedule is optional. Add a course first if you want to schedule class times.</div>}</div>}

    {tab === 'Courses' && <div className="space-y-4"><div className="flex justify-between items-center"><div><h2 className="text-xl font-bold">Courses</h2><p className="text-sm text-slate-500">Your courses and their shared memory. Terms are optional organization.</p></div><button className="btn-primary flex gap-2 items-center" onClick={() => setComposer(composer === 'course' ? null : 'course')}><Plus size={17} /> Add course</button></div><button className="text-sm text-indigo-700" onClick={() => setComposer('term')}>Add a term (optional)</button>{composer === 'term' && <TermForm onClose={() => setComposer(null)} onDone={() => { client.invalidateQueries({ queryKey: ['school-terms'] }); setComposer(null); }} />}{composer === 'course' && <AddCourse terms={terms.data || []} onClose={() => setComposer(null)} />}<div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">{courses.data?.map((course) => <Link to={`/school/courses/${course.id}`} key={course.id} className="card border border-slate-200 shadow-sm hover:border-indigo-300"><span className="block w-12 h-2 rounded-full mb-5" style={{ background: course.color || '#6366f1' }} /><h3 className="font-bold text-lg">{course.display_name}</h3><p className="text-sm text-slate-500 mt-1">{[course.code, course.section, course.room].filter(Boolean).join(' · ') || 'Details not set'}</p><div className="flex items-center gap-2 text-sm text-indigo-700 font-medium mt-5"><BookOpen size={16} /> Open course memory</div></Link>)}</div></div>}

    {tab === 'Review' && <section className="card border border-amber-200 bg-amber-50/50">
      <h2 className="text-xl font-bold">School review</h2>
      <p className="text-slate-600 mt-2">Course ambiguity, changed deadlines, extracted assignments, grades, and progress questions all use LifeLog’s one review Inbox.</p>
      <Link className="btn-primary inline-flex mt-5" to="/inbox">Open review Inbox</Link>
    </section>}
  </div>;
}
