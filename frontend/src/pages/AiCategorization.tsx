import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { getSummaryAi, triggerCategorizeAi } from "../api/client";
import { useJobPolling } from "../hooks/useJobPolling";
import JobStatusBadge from "../components/JobStatusBadge";
import { money } from "../utils";

export default function AiCategorization() {
  const navigate = useNavigate();
  const [jobId, setJobId] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const { data: job } = useJobPolling(jobId);

  const { data, isLoading, error } = useQuery({ queryKey: ["summary-ai"], queryFn: getSummaryAi });

  const running = job?.status === "running";

  async function handleRun() {
    const { job_id } = await triggerCategorizeAi();
    setJobId(job_id);
  }

  if (job?.status === "completed" && jobId) {
    // one-shot refetch once the job lands
    queryClient.invalidateQueries({ queryKey: ["summary-ai"] });
    setJobId(null);
  }

  const categoryItems = data ? Object.entries(data.category_totals_all_time).sort((a, b) => b[1] - a[1]) : [];

  function goToCategory(category: string) {
    navigate(`/transactions?source=ai&category=${encodeURIComponent(category)}`);
  }
  function goToMerchant(merchant: string) {
    navigate(`/transactions?source=ai&search=${encodeURIComponent(merchant)}`);
  }

  return (
    <div>
      <h1>AI Categorization</h1>
      <p className="empty">
        Re-evaluates every transaction's category with Gemini, over already-redacted merchant/memo text only -- never raw statement content.
        Opt-in: your deterministic report is never touched by this.
      </p>

      <div className="panel" style={{ display: "flex", alignItems: "center", gap: "1rem" }}>
        <button onClick={handleRun} disabled={running}>
          {running ? "Running..." : "Re-categorize with Gemini"}
        </button>
        {job && <JobStatusBadge status={job.status} />}
        {job?.status === "failed" && <span className="bad">{job.error}</span>}
      </div>

      {isLoading && <p className="empty" style={{ marginTop: "1rem" }}>Loading...</p>}
      {error && <p className="empty" style={{ marginTop: "1rem" }}>No AI categorization run yet -- click the button above.</p>}

      {data && (
        <>
          <h2>Spending by Category (AI-assigned) <span className="empty">click a row to drill down</span></h2>
          <div className="panel">
            <table>
              <thead>
                <tr>
                  <th>Category</th>
                  <th>Total</th>
                </tr>
              </thead>
              <tbody>
                {categoryItems.map(([cat, val]) => (
                  <tr key={cat} onClick={() => goToCategory(cat)} style={{ cursor: "pointer" }}>
                    <td>{cat}</td>
                    <td>{money(val)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <h2>What Changed <span className="empty">(vs. deterministic category rules) -- click a row to drill down</span></h2>
          <div className="panel">
            <table>
              <thead>
                <tr>
                  <th>Merchant</th>
                  <th>Deterministic</th>
                  <th>AI</th>
                  <th>Transactions</th>
                  <th>Total</th>
                </tr>
              </thead>
              <tbody>
                {data.category_changes.slice(0, 100).map((c, i) => (
                  <tr key={i} onClick={() => goToMerchant(c.merchant)} style={{ cursor: "pointer" }}>
                    <td>{c.merchant}</td>
                    <td>{c.old_category}</td>
                    <td>{c.new_category}</td>
                    <td>{c.transaction_count}</td>
                    <td>{money(c.total_amount)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {data.category_changes.length > 100 && (
              <p className="empty" style={{ marginTop: "0.5rem" }}>
                Showing top 100 of {data.category_changes.length} changes.
              </p>
            )}
          </div>
        </>
      )}
    </div>
  );
}
