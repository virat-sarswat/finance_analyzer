import type { JobStatus } from "../api/client";

export default function JobStatusBadge({ status }: { status: JobStatus["status"] }) {
  return <span className={`status-badge status-${status}`}>{status}</span>;
}
