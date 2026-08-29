import { useCallback, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { uploadFiles, triggerRun } from "../api/client";
import { useJobPolling } from "../hooks/useJobPolling";
import JobStatusBadge from "../components/JobStatusBadge";

export default function UploadRun() {
  const [dragActive, setDragActive] = useState(false);
  const [uploaded, setUploaded] = useState<string[]>([]);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const { data: job } = useJobPolling(jobId);

  const handleFiles = useCallback(async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    setUploadError(null);
    try {
      const { saved } = await uploadFiles(Array.from(fileList));
      setUploaded((prev) => [...prev, ...saved]);
    } catch (e: unknown) {
      const message = e && typeof e === "object" && "response" in e ? String((e as { response?: { data?: { detail?: string } } }).response?.data?.detail) : "Upload failed";
      setUploadError(message);
    }
  }, []);

  async function handleRun() {
    const { job_id } = await triggerRun();
    setJobId(job_id);
  }

  if (job?.status === "completed" && jobId) {
    queryClient.invalidateQueries({ queryKey: ["summary"] });
    queryClient.invalidateQueries({ queryKey: ["transactions"] });
    setJobId(null);
  }

  const running = job?.status === "running";

  return (
    <div>
      <h1>Upload &amp; Run</h1>
      <p className="empty">
        Statements are written to raw_csvs/ or pdf_statements/ by extension, then parsed by the same deterministic pipeline as the CLI --
        nothing here changes how extraction works.
      </p>

      <h2>Upload Statements</h2>
      <div
        className={`dropzone ${dragActive ? "active" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragActive(true);
        }}
        onDragLeave={() => setDragActive(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragActive(false);
          handleFiles(e.dataTransfer.files);
        }}
        onClick={() => document.getElementById("file-input")?.click()}
      >
        Drop CSV/PDF statements here, or click to browse
        <input id="file-input" type="file" multiple accept=".csv,.pdf" hidden onChange={(e) => handleFiles(e.target.files)} />
      </div>

      {uploadError && <p className="bad" style={{ marginTop: "0.5rem" }}>{uploadError}</p>}

      {uploaded.length > 0 && (
        <div className="panel" style={{ marginTop: "1rem" }}>
          <div className="empty" style={{ marginBottom: "0.5rem" }}>Uploaded this session:</div>
          <ul>
            {uploaded.map((f) => (
              <li key={f}>{f}</li>
            ))}
          </ul>
        </div>
      )}

      <h2>Run Pipeline</h2>
      <div className="panel" style={{ display: "flex", alignItems: "center", gap: "1rem" }}>
        <button onClick={handleRun} disabled={running}>
          {running ? "Running..." : "Run Pipeline"}
        </button>
        {job && <JobStatusBadge status={job.status} />}
        {job?.status === "failed" && <span className="bad">{job.error}</span>}
        {job?.status === "completed" && <span className="good">Done -- Dashboard/Transactions refreshed.</span>}
      </div>
    </div>
  );
}
