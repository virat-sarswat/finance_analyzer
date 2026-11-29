import { useSearchParams } from "react-router-dom";
import { useQuery, keepPreviousData } from "@tanstack/react-query";
import { getSummaryAi, getTransactions } from "../api/client";
import { money } from "../utils";

const PAGE_SIZE = 50;

export default function Transactions() {
  const [params, setParams] = useSearchParams();
  const page = Number(params.get("page") || "1");
  const search = params.get("search") || "";
  const category = params.get("category") || "";
  const start = params.get("start") || "";
  const end = params.get("end") || "";
  const { data: aiData } = useQuery({ queryKey: ["summary-ai"], queryFn: getSummaryAi, retry: false });
  const explicitSource = params.get("source");
  const source: "ai" | "deterministic" =
    explicitSource === "ai" || explicitSource === "deterministic"
      ? explicitSource
      : aiData
        ? "ai"
        : "deterministic";

  function updateParam(key: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    if (key !== "page") next.set("page", "1");
    setParams(next);
  }

  const { data, isLoading, error } = useQuery({
    queryKey: ["transactions", page, search, category, start, end, source],
    queryFn: () =>
      getTransactions({
        page,
        page_size: PAGE_SIZE,
        search: search || undefined,
        category: category || undefined,
        start: start || undefined,
        end: end || undefined,
        source,
      }),
    placeholderData: keepPreviousData,
  });

  const totalPages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;
  const hasFilters = search || category || start || end;

  return (
    <div>
      <h1>Transactions</h1>
      <p className="empty">
        Reads output/redacted_ledger{source === "ai" ? "_ai" : ""}.csv -- names/account numbers already stripped before this ever reaches the browser.
        {source === "ai" ? (
          <>
            {" "}
            <a href="#" onClick={(e) => { e.preventDefault(); updateParam("source", "deterministic"); }}>
              Switch to deterministic categories
            </a>
          </>
        ) : aiData ? (
          <>
            {" "}
            <a href="#" onClick={(e) => { e.preventDefault(); updateParam("source", "ai"); }}>
              Switch to AI categories
            </a>
          </>
        ) : null}
      </p>

      <div className="panel" style={{ display: "flex", gap: "1rem", flexWrap: "wrap", alignItems: "flex-end" }}>
        <div style={{ flex: 1, minWidth: 180 }}>
          <div className="empty" style={{ marginBottom: "0.25rem" }}>Search</div>
          <input placeholder="Merchant/memo..." value={search} onChange={(e) => updateParam("search", e.target.value)} style={{ width: "100%" }} />
        </div>
        <div>
          <div className="empty" style={{ marginBottom: "0.25rem" }}>Category</div>
          <input placeholder="Category..." value={category} onChange={(e) => updateParam("category", e.target.value)} />
        </div>
        <div>
          <div className="empty" style={{ marginBottom: "0.25rem" }}>Start</div>
          <input type="date" value={start} onChange={(e) => updateParam("start", e.target.value)} />
        </div>
        <div>
          <div className="empty" style={{ marginBottom: "0.25rem" }}>End</div>
          <input type="date" value={end} onChange={(e) => updateParam("end", e.target.value)} />
        </div>
        {hasFilters && (
          <button className="secondary" onClick={() => setParams({})}>
            Clear filters
          </button>
        )}
      </div>

      {isLoading && <p className="empty">Loading...</p>}
      {error && <p className="empty">No ledger yet -- run the pipeline from Upload &amp; Run first.</p>}

      {data && (
        <div className="panel" style={{ marginTop: "1rem" }}>
          <table>
            <thead>
              <tr>
                <th>Date</th>
                <th>Account</th>
                <th>Category</th>
                <th>Merchant</th>
                <th>Amount</th>
              </tr>
            </thead>
            <tbody>
              {data.rows.map((r, i) => (
                <tr key={i}>
                  <td>{r.Date}</td>
                  <td>{r.Account_Alias}</td>
                  <td>
                    <a href="#" onClick={(e) => { e.preventDefault(); updateParam("category", r.Category); }}>
                      {r.Category}
                    </a>
                  </td>
                  <td>{r.Merchant}</td>
                  <td className={r.Amount < 0 ? "bad" : "good"}>{money(r.Amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>

          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: "1rem" }}>
            <span className="empty">
              {data.total.toLocaleString()} total &middot; page {page} of {totalPages}
            </span>
            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button className="secondary" disabled={page <= 1} onClick={() => updateParam("page", String(page - 1))}>
                Previous
              </button>
              <button className="secondary" disabled={page >= totalPages} onClick={() => updateParam("page", String(page + 1))}>
                Next
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
