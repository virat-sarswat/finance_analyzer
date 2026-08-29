import { useQuery } from "@tanstack/react-query";
import { getJob } from "../api/client";

/** Polls /api/jobs/{jobId} every 2s while running; stops once terminal. */
export function useJobPolling(jobId: string | null) {
  return useQuery({
    queryKey: ["job", jobId],
    queryFn: () => getJob(jobId as string),
    enabled: !!jobId,
    refetchInterval: (query) => (query.state.data?.status === "running" ? 2000 : false),
  });
}
