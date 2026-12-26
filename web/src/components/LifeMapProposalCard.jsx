import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Check, X } from 'lucide-react';
import { lifemapAPI } from '../services/api';

// One ratification card on Today (REAUDIT-c3 items 7/16): the life map's
// proposals used to live only in a side room. At most one proposal is
// shown here, in words, with its evidence; silence is a valid answer and
// an empty or failed load renders nothing rather than assigning homework.
export default function LifeMapProposalCard() {
  const client = useQueryClient();
  const [answered, setAnswered] = useState({});
  const map = useQuery({
    queryKey: ['lifemap'],
    queryFn: () => lifemapAPI.get(),
    retry: false,
  });
  const decide = useMutation({
    mutationFn: ({ id, decision }) => lifemapAPI.decide(id, decision),
    onSuccess: (_data, { id, decision }) => {
      setAnswered(current => ({ ...current, [id]: decision }));
      client.invalidateQueries({ queryKey: ['lifemap'] });
      client.invalidateQueries({ queryKey: ['user-context'] });
    },
  });
  const proposal = (map.data?.proposals || []).find(item => !answered[item.structure_id]);
  if (!proposal) return null;
  return <section aria-label="Worth a quick check" className="rounded-2xl border border-teal-200 bg-teal-50/40 p-5 space-y-2">
    <p className="text-xs font-medium uppercase tracking-wider text-teal-800">
      Worth a quick check{proposal.confidence_words ? ` · ${proposal.confidence_words}` : ''}
    </p>
    <p className="font-medium text-stone-900">{proposal.sentence}</p>
    {proposal.evidence_summary && <p className="text-sm text-stone-600">{proposal.evidence_summary}</p>}
    <div className="flex flex-wrap items-center gap-2 pt-1">
      <button type="button" disabled={decide.isPending}
        onClick={() => decide.mutate({ id: proposal.structure_id, decision: 'ratify' })}
        className="btn-primary text-sm inline-flex items-center gap-1"><Check size={15} /> Right</button>
      <button type="button" disabled={decide.isPending}
        onClick={() => decide.mutate({ id: proposal.structure_id, decision: 'reject' })}
        className="btn-secondary text-sm inline-flex items-center gap-1"><X size={15} /> Wrong</button>
      <button type="button" disabled={decide.isPending}
        onClick={() => decide.mutate({ id: proposal.structure_id, decision: 'defer' })}
        className="quiet-button text-sm">Not now</button>
      <Link className="text-sm text-teal-800 hover:underline ml-auto" to="/life-map">Your life map →</Link>
    </div>
    {decide.isError && <p role="alert" className="text-sm text-rose-700">That answer didn't save. Try again.</p>}
  </section>;
}
