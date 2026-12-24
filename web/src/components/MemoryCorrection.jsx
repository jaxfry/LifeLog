import { useMutation, useQueryClient } from '@tanstack/react-query';
import { personalAPI } from '../services/api';

export default function MemoryCorrection({ id }) {
  const client = useQueryClient();
  const correction = useMutation({
    mutationFn: () => personalAPI.keepMemory(id),
    onSuccess: async record => {
      client.setQueryData(['commitment', id], record);
      await Promise.all(['capture-understanding', 'current-work', 'threads', 'inbox', 'school-workload',
        'school-today', 'school-work', 'notifications', 'plan'].map(key => client.invalidateQueries({ queryKey: [key] })));
    },
  });
  if (correction.isSuccess) return <span role="status">Kept as a memory. Task and pending reminders removed.</span>;
  return <div className="text-sm">
    <button className="text-teal-800 underline underline-offset-4 disabled:opacity-50" disabled={correction.isPending}
      onClick={() => correction.mutate()}>{correction.isPending ? 'Removing task…' : 'Keep as memory only'}</button>
    {correction.isError && <p role="alert" className="text-rose-800 mt-2">
      {correction.error.response?.data?.detail || 'Couldn’t remove this task. Try again.'}
    </p>}
  </div>;
}
