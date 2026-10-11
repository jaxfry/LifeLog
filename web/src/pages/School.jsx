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
import { schoolAPI } from '../services/api';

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

function Setup({ onDone }) {
  const [form, setForm] = useState({
    name: 'Grade 12 - 2026/27',
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    starts_on: '2026-09-08',
    ends_on: '2027-06-25',
    weekday_capacity_minutes: 90,
    quiet_start: '21:30',
    quiet_end: '07:00',
    recording_permission_acknowledged: false,
  });
  const [error, setError] = useState('');
  const setup = useMutation({
    mutationFn: async (value) => {
      const term = await schoolAPI.setup({
        name: value.name,
        timezone: value.timezone,
        starts_on: value.starts_on,
        ends_on: value.ends_on,
        data: { recording_permission_acknowledged: value.recording_permission_acknowledged },
      });
      const capacity = Object.fromEntries(
        ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'].map((day) => [day, Number(value.weekday_capacity_minutes)])
      );
      await schoolAPI.savePlanningProfile({
        timezone: value.timezone,
        daily_capacity_minutes: capacity,
        preferred_block_minutes: [5, 15, 25],
        buffer_days: 1,
        quiet_hours: { start: value.quiet_start, end: value.quiet_end },
      });
      return term;
    },
    onSuccess: onDone,
    onError: (cause) => setError(cause.response?.data?.detail || cause.message),
  });
  return <section className="max-w-2xl mx-auto card border border-indigo-100 shadow-sm">
    <div className="w-12 h-12 rounded-2xl bg-indigo-100 text-indigo-700 flex items-center justify-center mb-4"><GraduationCap /></div>
    <p className="text-sm font-semibold uppercase tracking-wider text-indigo-600">School setup</p>
    <h1 className="text-3xl font-bold mt-1">Make school easier to hold in your head.</h1>
    <p className="text-gray-600 mt-3">LifeLog will put classes, captures, assignments, study sessions, and grounded answers in one School view. Start with your school year; add courses next.</p>
    <form className="grid sm:grid-cols-2 gap-4 mt-7" onSubmit={(event) => { event.preventDefault(); setup.mutate(form); }}>
      <label className="sm:col-span-2 text-sm font-medium">School year name<input className="input-field mt-1" value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} required /></label>
      <label className="text-sm font-medium">First day<input type="date" className="input-field mt-1" value={form.starts_on} onChange={(event) => setForm({ ...form, starts_on: event.target.value })} required /></label>
      <label className="text-sm font-medium">Last day<input type="date" className="input-field mt-1" value={form.ends_on} onChange={(event) => setForm({ ...form, ends_on: event.target.value })} required /></label>
      <label className="text-sm font-medium">Homework capacity on school days<input type="number" min="15" max="480" className="input-field mt-1" value={form.weekday_capacity_minutes} onChange={(event) => setForm({ ...form, weekday_capacity_minutes: event.target.value })} required /></label>
      <label className="text-sm font-medium">Quiet hours<input type="time" className="input-field mt-1" value={form.quiet_start} onChange={(event) => setForm({ ...form, quiet_start: event.target.value })} /><input type="time" className="input-field mt-2" value={form.quiet_end} onChange={(event) => setForm({ ...form, quiet_end: event.target.value })} /></label>
      <label className="sm:col-span-2 flex gap-3 rounded-xl bg-amber-50 border border-amber-200 p-4 text-sm"><input type="checkbox" checked={form.recording_permission_acknowledged} onChange={(event) => setForm({ ...form, recording_permission_acknowledged: event.target.checked })} required /><span>I understand I must have permission to record in my classes and will follow my school’s rules.</span></label>
      <button className="btn-primary sm:col-span-2 flex justify-center items-center gap-2" disabled={setup.isPending}>{setup.isPending && <Loader2 size={17} className="animate-spin" />} Start School</button>
      {error && <p className="sm:col-span-2 text-red-600 text-sm">{error}</p>}
    </form>
  </section>;
}

function WorkCard({ item, onComplete, onFocus }) {
  const { academic_work: work, commitment, course, is_overdue: overdue } = item;
  return <article className={`bg-white rounded-2xl border p-4 flex gap-4 ${overdue ? 'border-rose-200' : 'border-slate-200'}`}>
    <button aria-label={`Complete ${commitment.title}`} onClick={() => onComplete(commitment.id)} className="mt-0.5 text-slate-400 hover:text-emerald-600"><Circle size={22} /></button>
    <div className="min-w-0 flex-1">
      <div className="flex flex-wrap gap-2 items-center">
        <span className="h-2.5 w-2.5 rounded-full" style={{ background: course.color || '#6366f1' }} />
        <span className="text-xs font-semibold uppercase tracking-wide text-slate-500">{course.display_name}</span>
        <span className="text-xs rounded-full bg-slate-100 px-2 py-0.5 capitalize">{work.kind}</span>
      </div>
      <h3 className="font-semibold text-slate-900 mt-1">{commitment.title}</h3>
      {commitment.description && <p className="text-sm text-slate-600 mt-1 line-clamp-2">{commitment.description}</p>}
      <div className={`flex flex-wrap gap-x-4 gap-y-1 mt-3 text-sm ${overdue ? 'text-rose-700 font-medium' : 'text-slate-500'}`}>
        <span className="flex items-center gap-1"><CalendarDays size={15} />{formatDateTime(commitment.due_at)}</span>
        <span className="flex items-center gap-1"><Clock3 size={15} />{minutesLabel(work.estimate_min_minutes, work.estimate_max_minutes)}</span>
      </div>
      <button onClick={() => onFocus(item)} className="mt-3 text-sm font-semibold text-indigo-700 flex items-center gap-1"><Target size={15} /> Focus now</button>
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
  const addStep = useMutation({
    mutationFn: () => schoolAPI.addBreakdown(detail.data.commitment.id, { title: step, estimated_minutes: 15 }),
    onSuccess: () => { setStep(''); client.invalidateQueries({ queryKey: ['school-work-detail', id] }); },
  });
  const complete = useMutation({
    mutationFn: () => schoolAPI.updateCommitment(detail.data.commitment.id, { status: 'completed' }),
    onSuccess: () => client.invalidateQueries({ queryKey: ['school-work-detail', id] }),
  });
  if (detail.isLoading) return <Loader2 className="animate-spin text-indigo-600" />;
  if (detail.error) return <DetailShell title="Schoolwork unavailable" eyebrow="School work"><p className="card text-rose-700">{detail.error.response?.data?.detail || detail.error.message}</p></DetailShell>;
  const item = detail.data;
  return <DetailShell title={item.commitment.title} eyebrow={`${item.course.display_name} · ${item.academic_work.kind}`}>
    <section className="card border border-slate-200 grid sm:grid-cols-3 gap-5">
      <div><p className="text-xs uppercase font-semibold text-slate-500">Due</p><p className="font-semibold mt-1">{formatDateTime(item.commitment.due_at)}</p></div>
      <div><p className="text-xs uppercase font-semibold text-slate-500">Effort</p><p className="font-semibold mt-1">{minutesLabel(item.academic_work.estimate_min_minutes, item.academic_work.estimate_max_minutes)}</p></div>
      <div><p className="text-xs uppercase font-semibold text-slate-500">State</p><p className="font-semibold mt-1 capitalize">{item.commitment.status.replace('_', ' ')}</p></div>
      {item.commitment.description && <p className="sm:col-span-3 text-slate-700">{item.commitment.description}</p>}
      {item.commitment.status !== 'completed' && <button className="btn-primary sm:col-span-3" onClick={() => complete.mutate()}>Mark finished</button>}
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

function AddCourse({ termId, onClose }) {
  const client = useQueryClient();
  const [form, setForm] = useState({ term_id: termId, display_name: '', code: '', room: '', color: '#6366f1' });
  const mutation = useMutation({
    mutationFn: schoolAPI.createCourse,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['school-courses'] });
      onClose();
    },
  });
  return <form className="card border border-slate-200 grid sm:grid-cols-2 gap-3" onSubmit={(event) => { event.preventDefault(); mutation.mutate(form); }}>
    <h2 className="font-semibold text-lg sm:col-span-2">Add a course</h2>
    <label className="text-sm font-medium sm:col-span-2">Course name<input className="input-field mt-1" placeholder="Calculus 12" value={form.display_name} onChange={(event) => setForm({ ...form, display_name: event.target.value })} required /></label>
    <label className="text-sm font-medium">Code<input className="input-field mt-1" placeholder="CALC12" value={form.code} onChange={(event) => setForm({ ...form, code: event.target.value })} /></label>
    <label className="text-sm font-medium">Room<input className="input-field mt-1" placeholder="204" value={form.room} onChange={(event) => setForm({ ...form, room: event.target.value })} /></label>
    <button className="btn-primary">Add course</button><button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
  </form>;
}

function AddWork({ courses, onClose }) {
  const client = useQueryClient();
  const [form, setForm] = useState({ course_section_id: courses[0]?.id || '', title: '', kind: 'assignment', due_at: '', estimate_min_minutes: 25, estimate_max_minutes: 50 });
  const mutation = useMutation({
    mutationFn: schoolAPI.createWork,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['school-work'] });
      client.invalidateQueries({ queryKey: ['school-today'] });
      onClose();
    },
  });
  return <form className="card border border-slate-200 grid sm:grid-cols-2 gap-3" onSubmit={(event) => { event.preventDefault(); mutation.mutate({ ...form, due_at: form.due_at ? new Date(form.due_at).toISOString() : null }); }}>
    <h2 className="font-semibold text-lg sm:col-span-2">Add schoolwork</h2>
    <label className="text-sm font-medium">Course<select className="input-field mt-1" value={form.course_section_id} onChange={(event) => setForm({ ...form, course_section_id: event.target.value })}>{courses.map((course) => <option key={course.id} value={course.id}>{course.display_name}</option>)}</select></label>
    <label className="text-sm font-medium">Type<select className="input-field mt-1" value={form.kind} onChange={(event) => setForm({ ...form, kind: event.target.value })}>{['assignment', 'test', 'quiz', 'project', 'reading', 'practice', 'other'].map((kind) => <option key={kind}>{kind}</option>)}</select></label>
    <label className="text-sm font-medium sm:col-span-2">What needs doing?<input className="input-field mt-1" placeholder="Limits worksheet, questions 1-20" value={form.title} onChange={(event) => setForm({ ...form, title: event.target.value })} required /></label>
    <label className="text-sm font-medium sm:col-span-2">Due<input type="datetime-local" className="input-field mt-1" value={form.due_at} onChange={(event) => setForm({ ...form, due_at: event.target.value })} /></label>
    <button className="btn-primary">Save schoolwork</button><button type="button" className="btn-secondary" onClick={onClose}>Cancel</button>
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
  const [composer, setComposer] = useState(null);
  const [focus, setFocus] = useState(null);
  const terms = useQuery({ queryKey: ['school-terms'], queryFn: schoolAPI.terms });
  const courses = useQuery({ queryKey: ['school-courses'], queryFn: () => schoolAPI.courses(), enabled: (terms.data?.length || 0) > 0 });
  const today = useQuery({ queryKey: ['school-today'], queryFn: schoolAPI.dashboard, enabled: (terms.data?.length || 0) > 0 });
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
    mutationFn: (id) => schoolAPI.updateCommitment(id, { status: 'completed' }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['school-work'] });
      client.invalidateQueries({ queryKey: ['school-today'] });
    },
  });
  const startFocus = useMutation({
    mutationFn: (item) => schoolAPI.startFocus({ commitment_id: item.commitment.id, planned_minutes: 25 }),
    onSuccess: (session, item) => setFocus({ session, item, startedAt: Date.now() }),
  });
  const finishFocus = useMutation({
    mutationFn: (result = { status: 'completed' }) => schoolAPI.finishFocus(focus.session.id, result),
    onSuccess: () => {
      setFocus(null);
      client.invalidateQueries({ queryKey: ['school-work'] });
      client.invalidateQueries({ queryKey: ['school-today'] });
    },
  });
  const courseById = useMemo(() => Object.fromEntries((courses.data || []).map((course) => [course.id, course])), [courses.data]);
  const detailMatch = location.pathname.match(/^\/school\/(work|classes|courses)\/([0-9a-f-]+)$/i);
  if (detailMatch?.[1] === 'work') return <WorkDetail id={detailMatch[2]} />;
  if (detailMatch?.[1] === 'classes') return <ClassDetail id={detailMatch[2]} />;
  if (detailMatch?.[1] === 'courses') return <CourseDetail id={detailMatch[2]} />;
  if (terms.isLoading) return <Loader2 className="animate-spin text-indigo-600" />;
  if (!terms.data?.length) return <Setup onDone={() => client.invalidateQueries({ queryKey: ['school-terms'] })} />;
  const next = today.data?.next_meeting;

  return <div className="max-w-6xl mx-auto space-y-6">
    {focus && <section className="sticky top-20 z-20 rounded-2xl bg-slate-950 text-white p-4 shadow-xl flex flex-col sm:flex-row sm:items-center gap-4">
      <div className="w-11 h-11 rounded-full bg-indigo-500 flex items-center justify-center"><Target /></div>
      <div className="flex-1"><p className="text-xs font-semibold text-indigo-300">FOCUS SESSION</p><p className="font-semibold">{focus.item.commitment.title}</p><p className="text-xs text-slate-400">25 minute intention · progress is recorded when you finish</p></div>
      <div className="flex flex-wrap gap-2"><button className="bg-white text-slate-950 rounded-xl font-semibold px-4 py-2" onClick={() => finishFocus.mutate({ status: 'completed' })} disabled={finishFocus.isPending}>Done block</button><button className="bg-emerald-400 text-slate-950 rounded-xl font-semibold px-4 py-2" onClick={() => finishFocus.mutate({ status: 'completed', complete_commitment: true })} disabled={finishFocus.isPending}>Finished assignment</button><button className="border border-slate-600 rounded-xl px-4 py-2" onClick={() => finishFocus.mutate({ status: 'blocked' })} disabled={finishFocus.isPending}>Blocked</button><button className="border border-slate-600 rounded-xl px-4 py-2" onClick={() => finishFocus.mutate({ status: 'abandoned' })} disabled={finishFocus.isPending}>Skip</button></div>
    </section>}
    <header className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-4">
      <div><p className="text-sm font-semibold uppercase tracking-wider text-indigo-600">Grade 12 copilot</p><h1 className="text-3xl font-bold text-slate-950">School</h1><p className="text-slate-600 mt-1">One calm place for what happened, what is due, and what to do next.</p></div>
      <div className="flex gap-2"><Link className="btn-secondary flex items-center gap-2" to="/captures"><Camera size={17} /> Add photo</Link><Link className="btn-primary flex items-center gap-2" to="/captures"><Mic size={17} /> Record class</Link></div>
    </header>
    <nav className="flex gap-1 bg-slate-100 p-1 rounded-xl overflow-x-auto">{tabs.map((name) => <button key={name} onClick={() => setTab(name)} className={`px-4 py-2 rounded-lg font-medium whitespace-nowrap ${tab === name ? 'bg-white text-indigo-700 shadow-sm' : 'text-slate-600'}`}>{name}</button>)}</nav>

    {tab === 'Today' && <div className="space-y-5">
      {next ? <section className="rounded-2xl bg-gradient-to-br from-indigo-600 to-violet-700 text-white p-6 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div><p className="text-indigo-100 text-sm font-semibold">NEXT CLASS</p><h2 className="text-2xl font-bold mt-1">{courseById[next.course_section_id]?.display_name || 'Upcoming class'}</h2><p className="text-indigo-100 mt-1">{formatDateTime(next.scheduled_start_at)} · {courseById[next.course_section_id]?.room || 'Room not set'}</p></div>
        <Link to="/captures" className="bg-white text-indigo-700 font-semibold rounded-xl px-5 py-3 flex items-center justify-center gap-2"><Mic size={18} /> Start class capture</Link>
      </section> : <section className="rounded-2xl bg-indigo-50 border border-indigo-100 p-5"><p className="font-semibold text-indigo-900">No class scheduled next.</p><p className="text-indigo-700 text-sm mt-1">Add your timetable under Classes. You can still record or capture anything.</p></section>}
      <div className="grid md:grid-cols-3 gap-4">
        <div className="card border border-slate-200 shadow-sm"><Target className="text-indigo-600" /><p className="text-sm text-slate-500 mt-3">Open work</p><p className="text-3xl font-bold">{today.data?.open_work.length || 0}</p></div>
        <div className="card border border-slate-200 shadow-sm"><AlertTriangle className={today.data?.overdue_count ? 'text-rose-600' : 'text-emerald-600'} /><p className="text-sm text-slate-500 mt-3">Overdue</p><p className="text-3xl font-bold">{today.data?.overdue_count || 0}</p></div>
        <div className="card border border-slate-200 shadow-sm"><Sparkles className="text-amber-500" /><p className="text-sm text-slate-500 mt-3">Best next step</p><p className="font-semibold mt-1 line-clamp-2">{today.data?.open_work[0]?.commitment.title || 'You are caught up'}</p></div>
      </div>
      <section className="card border border-slate-200"><div className="flex items-center justify-between gap-3"><div><h2 className="text-xl font-bold">School readiness</h2><p className="text-sm text-slate-500">Each part fails independently, so a provider outage never hides your originals.</p></div><span className={`rounded-full px-3 py-1 text-sm font-semibold ${readiness.data?.status === 'ready' ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}`}>{readiness.data?.status === 'ready' ? 'Core ready' : 'Needs setup'}</span></div><div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-2 mt-4">{readiness.data?.capabilities.map((capability) => <div key={capability.key} className="rounded-xl bg-slate-50 p-3"><div className="flex items-center gap-2"><span className={`w-2.5 h-2.5 rounded-full ${capability.status === 'ready' ? 'bg-emerald-500' : capability.status === 'limited' || capability.status === 'device_check' ? 'bg-amber-500' : 'bg-rose-500'}`} /><p className="font-semibold text-sm">{capability.label}</p></div><p className="text-xs text-slate-500 mt-1">{capability.detail}</p></div>)}</div></section>
      <section><div className="flex justify-between items-center mb-3"><h2 className="text-xl font-bold">What needs attention</h2><button className="text-indigo-700 font-medium flex gap-1 items-center" onClick={() => { setTab('Work'); setComposer('work'); }}><Plus size={17} /> Add</button></div><div className="space-y-3">{today.isLoading ? <Loader2 className="animate-spin" /> : today.data?.open_work.length ? today.data.open_work.slice(0, 5).map((item) => <WorkCard key={item.academic_work.id} item={item} onComplete={(id) => complete.mutate(id)} onFocus={(value) => startFocus.mutate(value)} />) : <div className="card text-center text-slate-500"><CheckCircle2 className="mx-auto text-emerald-500 mb-2" />Nothing urgent right now.</div>}</div></section>
      <section className="card border border-slate-200"><div className="flex flex-wrap justify-between items-center gap-3"><div><h2 className="text-xl font-bold">Study plan</h2><p className="text-sm text-slate-500">Suggested blocks respect deadlines, availability, capacity, and your protected buffer.</p></div><button className="btn-secondary" onClick={() => generatePlan.mutate()} disabled={generatePlan.isPending}>{generatePlan.isPending ? 'Planning…' : 'Plan the next 7 days'}</button></div>{generatePlan.error && <p className="mt-3 text-sm text-amber-700">{generatePlan.error.response?.data?.detail || generatePlan.error.message}</p>}<div className="mt-4 space-y-2">{plan.data?.slice(0, 8).map((block) => <div key={block.id} className="rounded-xl bg-slate-50 p-3 flex flex-col sm:flex-row sm:items-center gap-3"><div className="flex-1"><p className="font-semibold">{(work.data || []).find((entry) => entry.commitment.id === block.commitment_id)?.commitment.title || 'Study block'}</p><p className="text-sm text-slate-500">{formatDateTime(block.start_at)} · {Math.round((new Date(`${block.end_at}Z`) - new Date(`${block.start_at}Z`)) / 60000)} min</p><p className="text-xs text-slate-500 mt-1">{block.rationale || 'Scheduled before the deadline'}</p></div>{block.status === 'suggested' ? <button className="btn-secondary" onClick={() => acceptBlock.mutate(block.id)}>Keep this block</button> : <span className="text-sm font-semibold text-emerald-700 capitalize">{block.status}</span>}</div>)}{!plan.data?.length && <p className="text-slate-500">Generate a plan after adding estimates and availability. If it cannot fit, LifeLog explains why instead of making an impossible schedule.</p>}</div></section>
    </div>}

    {tab === 'Work' && <div className="space-y-4"><div className="flex items-center justify-between"><div><h2 className="text-xl font-bold">Schoolwork</h2><p className="text-sm text-slate-500">Assignments, tests, readings, and projects in due-date order.</p></div><button className="btn-primary flex gap-2 items-center" onClick={() => setComposer(composer === 'work' ? null : 'work')}><Plus size={17} /> Add work</button></div>{composer === 'work' && <AddWork courses={courses.data || []} onClose={() => setComposer(null)} />}<div className="space-y-3">{work.data?.map((item) => <WorkCard key={item.academic_work.id} item={item} onComplete={(id) => complete.mutate(id)} onFocus={(value) => startFocus.mutate(value)} />)}</div></div>}

    {tab === 'Classes' && <div className="space-y-4"><div className="flex items-center justify-between gap-4"><div><h2 className="text-xl font-bold">Class timeline</h2><p className="text-sm text-slate-500">Scheduled and captured lessons. Processed recordings become grounded class memory.</p></div><button className="btn-primary flex gap-2 items-center" onClick={() => setComposer(composer === 'timetable' ? null : 'timetable')}><Plus size={17} /> Class time</button></div>{composer === 'timetable' && <AddTimetable courses={courses.data || []} term={terms.data[0]} onClose={() => setComposer(null)} />}{meetings.data?.length ? <div className="space-y-3">{meetings.data.map((meeting) => <Link to={`/school/classes/${meeting.id}`} key={meeting.id} className="card border border-slate-200 shadow-sm flex gap-4 hover:border-indigo-300"><div className="rounded-xl bg-indigo-50 text-indigo-700 p-3 h-fit"><BookOpen /></div><div><h3 className="font-semibold">{courseById[meeting.course_section_id]?.display_name || 'Class'}</h3><p className="text-sm text-slate-500">{formatDateTime(meeting.scheduled_start_at)}</p><span className="text-xs capitalize mt-2 inline-block rounded-full bg-slate-100 px-2 py-1">{meeting.status}</span></div></Link>)}</div> : <div className="card text-center text-slate-500"><CalendarDays className="mx-auto mb-2" />Your class schedule will appear here.</div>}</div>}

    {tab === 'Courses' && <div className="space-y-4"><div className="flex justify-between items-center"><div><h2 className="text-xl font-bold">Courses</h2><p className="text-sm text-slate-500">Your Grade 12 subjects and their shared memory.</p></div><button className="btn-primary flex gap-2 items-center" onClick={() => setComposer(composer === 'course' ? null : 'course')}><Plus size={17} /> Add course</button></div>{composer === 'course' && <AddCourse termId={terms.data[0].id} onClose={() => setComposer(null)} />}<div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">{courses.data?.map((course) => <Link to={`/school/courses/${course.id}`} key={course.id} className="card border border-slate-200 shadow-sm hover:border-indigo-300"><span className="block w-12 h-2 rounded-full mb-5" style={{ background: course.color || '#6366f1' }} /><h3 className="font-bold text-lg">{course.display_name}</h3><p className="text-sm text-slate-500 mt-1">{[course.code, course.section, course.room].filter(Boolean).join(' · ') || 'Details not set'}</p><div className="flex items-center gap-2 text-sm text-indigo-700 font-medium mt-5"><BookOpen size={16} /> Open course memory</div></Link>)}</div></div>}

    {tab === 'Review' && <section className="card border border-amber-200 bg-amber-50/50">
      <h2 className="text-xl font-bold">School review</h2>
      <p className="text-slate-600 mt-2">Course ambiguity, changed deadlines, extracted assignments, grades, and progress questions all use LifeLog’s one review Inbox.</p>
      <Link className="btn-primary inline-flex mt-5" to="/inbox">Open review Inbox</Link>
    </section>}
  </div>;
}
