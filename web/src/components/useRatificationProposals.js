import { useQuery } from '@tanstack/react-query';
import { ratificationAPI } from '../services/api';

// Shared by Today (one card), Inbox (all cards + empty-state honesty),
// so both read the same cached ask list.
export function useRatificationProposals() {
  return useQuery({
    queryKey: ['ratification-proposals'],
    queryFn: () => ratificationAPI.list(),
    retry: false,
  });
}
