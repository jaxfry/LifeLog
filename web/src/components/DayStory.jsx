import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { summariesAPI } from '../services/api';
import { formatTime } from '../utils/dateUtils';

export default function DayStory({ day, compact = false }) {
  const story = useQuery({
    queryKey: ['day-story', day],
    queryFn: async () => {
      try { return await summariesAPI.getSummaryByDate(day); }
      catch (error) { if (error.response?.status === 404) return null; throw error; }
    },
    refetchInterval: 30000,
  });
  if (story.isError) return <p className="text-sm text-stone-500">The day’s account is temporarily unavailable. <button className="underline" onClick={() => story.refetch()}>Try again</button></p>;
  if (!story.data || !story.data.summary_text?.trim() || story.data.summary_text === 'No activities recorded.') return null;
  const data = story.data;
  return <section className="memory-card mb-6 space-y-4">
    <div><p className="eyebrow">The day taking shape</p><p className="mt-3 text-stone-700 leading-relaxed whitespace-pre-wrap">{data.summary_text}</p></div>
    {!compact && data.episodes?.map((episode, index) => <article key={`${episode.entry_ids.join(':')}:${index}`} className="border-t border-stone-100 pt-4">
      <p className="text-xs text-stone-500">{formatTime(episode.start_time)}–{formatTime(episode.end_time)} · observed span</p>
      <h3 className="font-medium mt-1">{episode.title}</h3>
      <p className="text-sm text-stone-600 mt-2">{episode.description}</p>
      <Link className="text-xs text-teal-800 inline-block mt-2" to={`/ai-insights?draft=${encodeURIComponent(`Explain this part of ${day}: ${episode.title}. Inspect its supporting timeline entries: ${episode.entry_ids.join(', ')}. What is known and what is uncertain?`)}`}>Explore the evidence →</Link>
    </article>)}
    {!compact && !!data.open_loops?.length && <div className="border-t border-stone-100 pt-4"><p className="text-sm font-medium">Left open in the day’s account</p><ul className="list-disc pl-5 text-sm text-stone-600 mt-2 space-y-1">{data.open_loops.map((item, index) => <li key={index}>{item}</li>)}</ul></div>}
    <p className="text-xs text-stone-400">Based on available evidence. Gaps between observations are not continuous activity.</p>
  </section>;
}
