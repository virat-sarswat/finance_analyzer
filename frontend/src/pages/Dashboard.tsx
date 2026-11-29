import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer, BarChart, Bar, Brush, ReferenceLine } from "recharts";
import { getSummary, getSummaryAi, getManualAssets } from "../api/client";
import { money, fmtMonth, CHART_COLORS, formatDurationDays } from "../utils";

const CASH_FLOW_LINES = [
  { key: "Income", color: "#3ecf8e" },
  { key: "Expense", color: "#ff6b6b" },
  { key: "Balance", color: "#5b8cff" },
  { key: "Liabilities", color: "#f4b740" },
  { key: "Net Worth (Cash)", color: "#a78bfa" },
  { key: "Investments", color: "#2dd4bf" },
  { key: "Net Worth (Total)", color: "#e879f9" },
];

const HEALTH_LABELS: Record<string, string> = {
  savings_rate: "Savings Rate",
  emergency_fund: "Emergency Fund",
  debt_load: "Debt Load",
  spend_stability: "Spend Stability",
};

function healthColor(score: number): string {
  if (score >= 80) return "#3ecf8e";
  if (score >= 60) return "#a3e635";
  if (score >= 40) return "#f4b740";
  return "#ff6b6b";
}

// A month still in progress (today falls inside it) makes for a misleading
// "this month" comparison -- spend looks artificially low simply because
// the month isn't over, not because anything actually changed. Anchoring
// month-over-month/anomaly comparisons to the last FULLY COMPLETE month
// avoids that false signal.
function lastCompleteMonth(months: string[]): string {
  const now = new Date();
  const current = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  if (months.length > 1 && months[months.length - 1] === current) {
    return months[months.length - 2];
  }
  return months[months.length - 1];
}

function shiftMonth(m: string, delta: number): string {
  const [y, mo] = m.split("-").map(Number);
  const d = new Date(y, mo - 1 + delta, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function monthDateWindow(ym: string): { start: string; end: string } {
  const [y, m] = ym.split("-").map(Number);
  const lastDay = new Date(y, m, 0).getDate();
  const mm = String(m).padStart(2, "0");
  return {
    start: `${y}-${mm}-01`,
    end: `${y}-${mm}-${String(lastDay).padStart(2, "0")}`,
  };
}

type CashFlowPoint = {
  month: string;
  rawMonth: string;
  Income?: number;
  Expense?: number;
  Balance?: number;
  Liabilities?: number;
  "Net Worth (Cash)"?: number;
  Investments?: number;
  "Net Worth (Total)"?: number;
};

export default function Dashboard() {
  const navigate = useNavigate();
  const [yZoomed, setYZoomed] = useState(false);
  const [hiddenLines, setHiddenLines] = useState<Set<string>>(new Set());
  const [selectedPoint, setSelectedPoint] = useState<CashFlowPoint | null>(null);
  const { data, isLoading, error } = useQuery({ queryKey: ["summary"], queryFn: getSummary });
  // AI categorization is opt-in (see AiCategorization.tsx) -- a 404 here just
  // means it hasn't been run yet, not an error worth surfacing or retrying.
  const { data: aiData } = useQuery({ queryKey: ["summary-ai"], queryFn: getSummaryAi, retry: false });
  const usingAi = Boolean(aiData);
  const { data: manualAssets } = useQuery({ queryKey: ["manual-assets"], queryFn: getManualAssets, retry: false });

  function toggleLine(key: string) {
    setHiddenLines((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  // Health-score drill-down: jump to the chart that already carries the
  // component's underlying series, isolating just that line where relevant
  // (Balance/Liabilities/Expense all share one chart, so show only the one
  // the user clicked rather than the full tangle of seven lines).
  function drillIntoHealthComponent(key: string) {
    if (key === "savings_rate") {
      document.getElementById("chart-savings-rate")?.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    const isolateKey = key === "emergency_fund" ? "Balance" : key === "debt_load" ? "Liabilities" : key === "spend_stability" ? "Expense" : null;
    if (isolateKey) {
      setHiddenLines(new Set(CASH_FLOW_LINES.map((l) => l.key).filter((k) => k !== isolateKey)));
    }
    document.getElementById("chart-income-expense")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // useMemo (not a plain const) so this array keeps a STABLE identity
  // across re-renders triggered by toggleLine/setYZoomed (which only
  // change local UI state, not `data`) -- recharts' Brush keeps its own
  // internal index-based cache, and a fresh array on every render was the
  // root cause of a rapid-click race that briefly crashed the chart's
  // render (self-recovered, but a real bug, not just cosmetic).
  const cashFlowSeries = useMemo(() => {
    if (!data) return [];
    const months = Object.keys(data.monthly_cash_flow).sort();
    // Forward-filled, not zero-filled: the balance/liability persists
    // between data points. A month before the first captured value stays
    // undefined (a real gap in the line), never a false $0.
    let lastKnownBalance: number | undefined;
    let lastKnownLiabilities: number | undefined;
    // Investment value is only known as of each statement's own printed
    // period -- forward-filled PER INSTITUTION (not as a single combined
    // number) so a gap in one account's statements doesn't drag the
    // collective total down to what the other accounts alone are worth.
    // Falls back to {} for a financial_summary.json generated before this
    // field existed, so re-opening a stale summary doesn't crash the page.
    const investmentByMonth = data.investment_balance_by_month ?? {};
    const institutions = Object.keys(investmentByMonth);
    const lastKnownInvestment: Record<string, number> = {};
    return months.map((m) => {
      if (data.collective_balance_by_month[m] !== undefined) {
        lastKnownBalance = data.collective_balance_by_month[m];
      }
      if (data.collective_liabilities_by_month[m] !== undefined) {
        lastKnownLiabilities = data.collective_liabilities_by_month[m];
      }
      // No investment accounts at all -> treat as $0 investments (still
      // known), not "unknown" -- otherwise Net Worth (Total) below can
      // never be computed and the line never plots for a cash-only user.
      // A gap for a month before any investment statement covers it (when
      // investment accounts DO exist) is still preserved by the loop below.
      let investmentTotal: number | undefined = institutions.length === 0 ? 0 : undefined;
      for (const inst of institutions) {
        const value = investmentByMonth[inst][m];
        if (value !== undefined) lastKnownInvestment[inst] = value;
        if (lastKnownInvestment[inst] !== undefined) {
          investmentTotal = (investmentTotal ?? 0) + lastKnownInvestment[inst];
        }
      }
      const netWorthCash = lastKnownBalance !== undefined && lastKnownLiabilities !== undefined ? lastKnownBalance - lastKnownLiabilities : undefined;
      return {
        month: fmtMonth(m),
        rawMonth: m,
        Income: data.monthly_cash_flow[m].total_inflow,
        Expense: data.monthly_cash_flow[m].outflow,
        Balance: lastKnownBalance,
        Liabilities: lastKnownLiabilities,
        // Cash-only (checking/savings minus credit card debt).
        "Net Worth (Cash)": netWorthCash,
        Investments: investmentTotal,
        // Stays undefined (a real gap, not a false $0) until investment
        // statements actually cover a month -- never silently falls back
        // to the cash-only figure as if investments were worth nothing.
        "Net Worth (Total)": netWorthCash !== undefined && investmentTotal !== undefined ? netWorthCash + investmentTotal : undefined,
      };
    });
  }, [data]);

  if (isLoading) return <p className="empty">Loading...</p>;
  if (error) return <p className="empty">No summary yet -- run the pipeline from Upload &amp; Run first.</p>;
  if (!data) return null;

  const months = Object.keys(data.monthly_cash_flow).sort();

  // Balance (a running total) structurally sits well above any single
  // month's Income/Expense (a monthly flow) almost everywhere in the
  // history, so a single shared axis sized to fit Balance flattens
  // Income/Expense into an unreadable band near the bottom. Rather than a
  // second axis (misleading -- lines can visually cross without their
  // values being equal), "Zoom to Income/Expense" caps the shared axis to
  // just those two series' own range; Balance simply runs off the top of
  // the chart while zoomed, which is fine since the point of zooming is
  // to inspect Income/Expense, not Balance.
  const maxIncomeExpense = Math.max(...cashFlowSeries.flatMap((r) => [r.Income, r.Expense]));
  const yDomain: [number, number | "auto"] = yZoomed ? [0, Math.ceil(maxIncomeExpense * 1.15)] : [0, "auto"];

  const totalIncome = months.reduce((s, m) => s + data.monthly_cash_flow[m].total_inflow, 0);
  const totalOutflow = months.reduce((s, m) => s + data.monthly_cash_flow[m].outflow, 0);
  const netSurplus = totalIncome - totalOutflow;

  // Total Net Worth = cash + investments - credit card debt, as of right
  // now -- always the very latest known balance for each account, which
  // can be more current than the chart's "Net Worth (Total)" line if
  // this month's investment statement hasn't posted yet.
  const investmentEntries = Object.entries(data.investment_balances);
  const investmentValueTotal = investmentEntries.reduce((s, [, v]) => s + v.value, 0);
  const balanceMonthsForNetWorth = Object.keys(data.collective_balance_by_month).sort();
  const liabilityMonthsForNetWorth = Object.keys(data.collective_liabilities_by_month).sort();
  const latestCashBalance = balanceMonthsForNetWorth.length ? data.collective_balance_by_month[balanceMonthsForNetWorth[balanceMonthsForNetWorth.length - 1]] : 0;
  const latestLiabilities = liabilityMonthsForNetWorth.length ? data.collective_liabilities_by_month[liabilityMonthsForNetWorth[liabilityMonthsForNetWorth.length - 1]] : 0;
  // Manually-entered assets (house, car, etc. -- see Manage Assets) are a
  // snapshot only, not statement-derived, so they're added straight into
  // the current total and never plotted on the historical chart above.
  const manualAssetsTotal = (manualAssets ?? []).reduce((s, a) => s + a.value, 0);
  const totalNetWorth = latestCashBalance + investmentValueTotal - latestLiabilities + manualAssetsTotal;

  // Category/merchant breakdowns use AI-assigned categories when available
  // (Gemini re-evaluates every transaction over already-redacted text --
  // see AiCategorization.tsx) since they're materially more accurate than
  // the deterministic keyword rules; balances, cash flow, and credit card
  // alerts are unaffected by categorization and always come from the
  // deterministic summary.
  const categoryTotalsSource = aiData?.category_totals_all_time ?? data.category_totals_all_time;
  const categorySpendingSource = aiData?.category_spending_by_month ?? data.category_spending_by_month;
  const topMerchantsSource = aiData?.top_spending_merchants ?? data.top_spending_merchants;

  const categoryItems = Object.entries(categoryTotalsSource)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 10);

  const topCategories = categoryItems.slice(0, 7).map(([c]) => c);
  const categoryTrend = months.map((m) => {
    const row: Record<string, number | string> = { month: fmtMonth(m) };
    topCategories.forEach((c) => {
      row[c] = categorySpendingSource[m]?.[c] ?? 0;
    });
    return row;
  });

  const balances = Object.entries(data.starting_balances);
  const merchantItems = Object.entries(topMerchantsSource).slice(0, 10);

  const health = data.financial_health_score;

  const savingsRateSeries = months.map((m) => ({
    month: fmtMonth(m),
    "Savings Rate": data.monthly_cash_flow[m].savings_rate_pct,
  }));

  // Cash flow runway: at the trailing 6-month average net surplus/deficit,
  // how long does the current liquid balance last? A positive average
  // means net worth is growing, not shrinking, so "runway" doesn't apply.
  const trailingSurplusMonths = months.slice(-6);
  const avgNetSurplus = trailingSurplusMonths.length
    ? trailingSurplusMonths.reduce((s, m) => s + data.monthly_cash_flow[m].net_surplus, 0) / trailingSurplusMonths.length
    : 0;
  const balanceMonths = Object.keys(data.collective_balance_by_month).sort();
  const latestBalance = balanceMonths.length ? data.collective_balance_by_month[balanceMonths[balanceMonths.length - 1]] : undefined;
  const runwayMonths = avgNetSurplus < 0 && latestBalance !== undefined && latestBalance > 0 ? latestBalance / Math.abs(avgNetSurplus) : null;

  // Month-over-month / year-over-year category comparison, anchored to the
  // last COMPLETE month (see lastCompleteMonth) so a partial in-progress
  // month never masquerades as "spending dropped."
  const anchorMonth = months.length ? lastCompleteMonth(months) : "";
  const priorMonth = anchorMonth ? shiftMonth(anchorMonth, -1) : "";
  const yoyMonth = anchorMonth ? shiftMonth(anchorMonth, -12) : "";
  const momYoyRows = topCategories.map((c) => {
    const latest = categorySpendingSource[anchorMonth]?.[c] ?? 0;
    const prior = categorySpendingSource[priorMonth]?.[c] ?? 0;
    const yoy = categorySpendingSource[yoyMonth]?.[c] ?? 0;
    return {
      category: c,
      latest,
      momPct: prior > 0 ? ((latest - prior) / prior) * 100 : null,
      yoyPct: yoy > 0 ? ((latest - yoy) / yoy) * 100 : null,
    };
  });

  // Spend anomalies: a category running well above (2x+) its own trailing
  // 6-month average in the anchor month, with a floor on both the average
  // and the dollar amount so a category that's normally near-zero doesn't
  // register a "300% increase" alert over a trivial few dollars.
  const anchorIdx = months.indexOf(anchorMonth);
  const trailingWindow = anchorIdx > 0 ? months.slice(Math.max(0, anchorIdx - 6), anchorIdx) : [];
  const anomalies = anchorMonth && trailingWindow.length >= 3
    ? Object.keys(categoryTotalsSource)
        .map((c) => {
          const anchorSpend = categorySpendingSource[anchorMonth]?.[c] ?? 0;
          const trailingAvg = trailingWindow.reduce((s, m) => s + (categorySpendingSource[m]?.[c] ?? 0), 0) / trailingWindow.length;
          return { category: c, anchorSpend, trailingAvg, excess: anchorSpend - trailingAvg };
        })
        .filter((a) => a.trailingAvg > 20 && a.anchorSpend > 50 && a.anchorSpend > a.trailingAvg * 2)
        .sort((a, b) => b.excess - a.excess)
        .slice(0, 8)
    : [];

  // Recurring/subscription charges, flagging the ones whose per-occurrence
  // amount has crept up from its first appearance to its most recent one.
  // Sorting (active first, then highest amount) already happens backend-side
  // in detect_recurring_charges -- just cap the list here.
  const recurringSorted = data.likely_recurring_charges.slice(0, 20);

  function goToCategory(category: string) {
    navigate(`/transactions?${usingAi ? "source=ai&" : ""}category=${encodeURIComponent(category)}`);
  }
  function goToMerchant(merchant: string) {
    navigate(`/transactions?${usingAi ? "source=ai&" : ""}search=${encodeURIComponent(merchant)}`);
  }

  const staleAccounts = data.stale_accounts ?? [];
  const maxDaysStale = staleAccounts.length > 0 ? Math.max(...staleAccounts.map((s) => s.days_stale)) : 0;

  return (
    <div>
      <h1>Dashboard</h1>
      <div className="empty" style={{ marginBottom: "1.5rem" }}>
        {String(data.metadata.date_range)}
        {staleAccounts.length > 0 && (
          <span className="stale-badge-wrap">
            <span
              className="badge-warn stale-badge-trigger"
              tabIndex={0}
              aria-describedby="dashboard-stale-tooltip"
            >
              Stale by {formatDurationDays(maxDaysStale)}
            </span>
            <div id="dashboard-stale-tooltip" role="tooltip" className="stale-tooltip">
              <strong className="warn">
                Missing statements ({staleAccounts.length} {staleAccounts.length === 1 ? "account" : "accounts"})
              </strong>
              <div style={{ color: "var(--muted)", marginTop: "0.2rem" }}>
                Upload newer statements for all listed accounts to clear this badge:
              </div>
              <ul className="stale-tooltip-list">
                {staleAccounts.map((s) => (
                  <li key={s.account_alias}>
                    <div>
                      <div style={{ fontWeight: 600 }}>{s.account_alias}</div>
                      <div style={{ color: "var(--muted)", fontSize: "0.74rem" }}>
                        {s.account_type.replace(/_/g, " ")} &middot; upload after {s.last_activity_date}
                      </div>
                    </div>
                    <span className="warn" style={{ whiteSpace: "nowrap", fontWeight: 600 }}>
                      {formatDurationDays(s.days_stale)}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          </span>
        )}{" "}
        &middot; {Number(data.metadata.total_analyzed_transactions).toLocaleString()} transactions
      </div>

      {data.stale_accounts.length > 0 && (
        <div className="panel" style={{ borderColor: "var(--warn)", marginBottom: "1.5rem" }}>
          <strong className="warn">&#9888; {data.stale_accounts.length} account(s) may be missing a recent statement</strong>
          <table style={{ marginTop: "0.75rem" }}>
            <thead>
              <tr>
                <th>Account</th>
                <th>Type</th>
                <th>Last Activity</th>
                <th>Days Since</th>
                <th>Threshold</th>
              </tr>
            </thead>
            <tbody>
              {data.stale_accounts.map((s) => (
                <tr key={s.account_alias}>
                  <td>{s.account_alias}</td>
                  <td>{s.account_type}</td>
                  <td>{s.last_activity_date}</td>
                  <td>{s.days_stale}d</td>
                  <td>{s.threshold_days}d</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="cards">
        <div className="card">
          <div className="label">Total Income</div>
          <div className="value good">{money(totalIncome)}</div>
        </div>
        <div className="card">
          <div className="label">Total Spend</div>
          <div className="value bad">{money(totalOutflow)}</div>
        </div>
        <div className="card">
          <div className="label">Net Surplus</div>
          <div className={`value ${netSurplus >= 0 ? "good" : "bad"}`}>{money(netSurplus)}</div>
        </div>
      </div>

      <h2>Financial Health Score <span className="empty">composite of savings rate, emergency fund coverage, debt load, and spend stability -- last {health.trailing_months.length} month(s)</span></h2>
      <div className="panel">
        {health.overall_score === null ? (
          <p className="empty">Not enough data yet.</p>
        ) : (
          <div style={{ display: "flex", gap: "2rem", flexWrap: "wrap", alignItems: "center" }}>
            <div style={{ textAlign: "center", minWidth: 100 }}>
              <div style={{ fontSize: "2.5rem", fontWeight: 700, color: healthColor(health.overall_score) }}>
                {health.overall_score.toFixed(0)}
              </div>
              <div style={{ color: healthColor(health.overall_score), fontWeight: 600 }}>{health.label}</div>
            </div>
            <div style={{ flex: 1, minWidth: 320, display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: "1rem" }}>
              {Object.entries(health.components).map(([key, comp]) => (
                <div
                  key={key}
                  role="button"
                  tabIndex={0}
                  onClick={() => drillIntoHealthComponent(key)}
                  onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); drillIntoHealthComponent(key); } }}
                  style={{ cursor: "pointer" }}
                  title="Click to see the chart behind this number"
                >
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.85rem" }}>
                    <span>{HEALTH_LABELS[key] ?? key}</span>
                    <span style={{ color: healthColor(comp.score) }}>{comp.score.toFixed(0)}</span>
                  </div>
                  <div className="health-bar-track">
                    <div className="health-bar-fill" style={{ width: `${comp.score}%`, background: healthColor(comp.score) }} />
                  </div>
                  <div className="empty" style={{ fontSize: "0.78rem", marginTop: "0.2rem" }}>
                    {key === "savings_rate" && `avg ${(comp as { avg_savings_rate_pct: number }).avg_savings_rate_pct.toFixed(1)}% saved`}
                    {key === "emergency_fund" && `${(comp as { months_covered: number }).months_covered.toFixed(1)} months covered`}
                    {key === "debt_load" && `${(comp as { months_of_typical_charges_owed: number }).months_of_typical_charges_owed.toFixed(1)} months of charges owed`}
                    {key === "spend_stability" && `${((comp as { coefficient_of_variation: number }).coefficient_of_variation * 100).toFixed(0)}% month-to-month variation`}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      <h2 style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <span>Account Balances</span>
        <span className="empty" style={{ fontSize: "0.9rem" }}>
          Total Net Worth (cash + investments - credit card debt{manualAssets && manualAssets.length > 0 ? " + manual assets" : ""}): <span className={totalNetWorth >= 0 ? "good" : "bad"} style={{ fontWeight: 600 }}>{money(totalNetWorth)}</span>
          {manualAssets && manualAssets.length > 0 && (
            <> (includes {manualAssets.length} manual asset{manualAssets.length > 1 ? "s" : ""} totaling {money(manualAssetsTotal)} -- <a href="#" onClick={(e) => { e.preventDefault(); navigate("/manage-assets"); }}>manage</a>)</>
          )}
        </span>
      </h2>
      <div className="panel">
        <table>
          <thead>
            <tr>
              <th>Institution</th>
              <th>Starting Balance</th>
              <th>Current Balance</th>
              <th>Latest Statement Processed</th>
            </tr>
          </thead>
          <tbody>
            {investmentEntries.map(([inst, v]) => (
              <tr key={inst}>
                <td>{inst}</td>
                <td>
                  {v.starting_value !== undefined ? (
                    <>
                      {money(v.starting_value)} <span className="empty">(as of {v.starting_as_of_date})</span>
                    </>
                  ) : (
                    "-"
                  )}
                </td>
                <td>
                  {money(v.value)} <span className="empty">(as of {v.as_of_date}, investment snapshot)</span>
                </td>
                <td>{v.as_of_date}</td>
              </tr>
            ))}
            {balances.map(([inst, b]) => (
              <tr key={inst}>
                <td>{inst}</td>
                <td>
                  {b.starting_balance !== undefined ? (
                    <>
                      {money(b.starting_balance)} <span className="empty">(as of {b.as_of_date})</span>
                    </>
                  ) : (
                    "-"
                  )}
                </td>
                <td>
                  {b.actual_current_balance !== undefined ? (
                    <>
                      {money(b.actual_current_balance)} <span className="empty">(as of {b.actual_current_balance_as_of})</span>
                    </>
                  ) : b.estimated_current_balance !== undefined ? (
                    <>
                      {money(b.estimated_current_balance)} <span className="empty">(estimated)</span>
                    </>
                  ) : (
                    "-"
                  )}
                </td>
                <td>
                  {b.latest_statement_date ? (
                    b.latest_statement_date
                  ) : (
                    <span className="empty">unknown</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2 style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
        <span>
          Income vs Expense <span className="empty">with collective balance and credit card liabilities -- single scale; click a legend item to show/hide it; drag the strip below to zoom into a date range</span>
        </span>
        <button className="secondary" onClick={() => setYZoomed((z) => !z)} style={{ fontSize: "0.8rem" }}>
          {yZoomed ? "Show full range" : "Zoom to Income/Expense"}
        </button>
      </h2>
      <div id="chart-income-expense" className="panel" style={{ height: 340 }}>
        <ResponsiveContainer width="100%" height="100%">
          {/* key forces a full remount on toggle -- recharts' ResponsiveContainer
              doesn't reliably re-layout an axis-domain-only change without an
              actual resize event, and this chart's toggle is exactly that. */}
          <LineChart
            key={yZoomed ? "zoomed" : "full"}
            data={cashFlowSeries}
            style={{ cursor: "pointer" }}
            onClick={(state) => {
              const idx = state?.activeTooltipIndex != null ? Number(state.activeTooltipIndex) : -1;
              const point =
                (Number.isInteger(idx) && idx >= 0 ? cashFlowSeries[idx] : undefined) ??
                (state?.activeLabel != null ? cashFlowSeries.find((p) => p.month === String(state.activeLabel)) : undefined);
              if (!point) return;
              setSelectedPoint((prev) => (prev?.rawMonth === point.rawMonth ? null : point));
            }}
          >
            <CartesianGrid stroke="#232838" />
            <XAxis dataKey="month" stroke="#8b93a7" fontSize={12} />
            <YAxis domain={yDomain} stroke="#8b93a7" fontSize={12} tickFormatter={(v) => money(v)} width={90} allowDataOverflow />
            <Tooltip
              content={({ active, payload, label }) => {
                if (!active || !payload || payload.length === 0) return null;
                return (
                  <div style={{ background: "#131722", border: "1px solid #232838", borderRadius: 8, padding: "0.65rem 0.85rem", fontSize: "0.85rem" }}>
                    <div style={{ fontWeight: 600, marginBottom: "0.35rem" }}>{label}</div>
                    {payload.map((entry) => (
                      <div key={String(entry.dataKey)} style={{ color: entry.color, margin: "0.15rem 0" }}>
                        {entry.name} : {money(typeof entry.value === "number" ? entry.value : Number(entry.value))}
                      </div>
                    ))}
                    <div className="empty" style={{ fontSize: "0.75rem", marginTop: "0.4rem" }}>
                      Click anywhere on this month to drill down
                    </div>
                  </div>
                );
              }}
            />
            <Legend
              onClick={(e) => toggleLine(e.dataKey as string)}
              wrapperStyle={{ cursor: "pointer" }}
              formatter={(value) => <span style={{ opacity: hiddenLines.has(value as string) ? 0.4 : 1 }}>{value}</span>}
            />
            {CASH_FLOW_LINES.map(({ key, color }) => (
              <Line
                key={key}
                type="monotone"
                dataKey={key}
                stroke={color}
                dot={false}
                strokeWidth={key === "Balance" || key === "Liabilities" ? 2 : 1.5}
                connectNulls={false}
                hide={hiddenLines.has(key)}
                isAnimationActive={false}
              />
            ))}
            <Brush dataKey="month" height={24} stroke="#5b8cff" fill="#131722" travellerWidth={8} />
          </LineChart>
        </ResponsiveContainer>
      </div>
      {yZoomed && (
        <p className="empty" style={{ marginTop: "0.4rem" }}>
          Balance/Liabilities run off the top of the chart at this scale -- that's expected, it's zoomed to Income/Expense's own range.
        </p>
      )}
      {selectedPoint && (() => {
        const { start, end } = monthDateWindow(selectedPoint.rawMonth);
        const txnQuery = `${usingAi ? "source=ai&" : ""}start=${start}&end=${end}`;
        const balanceUrl = `/balance-report?start=${start}&end=${end}`;
        const monthCats = Object.entries(categorySpendingSource[selectedPoint.rawMonth] ?? {}).sort((a, b) => b[1] - a[1]);
        const invByInst = Object.entries(data.investment_balance_by_month ?? {})
          .map(([inst, byMonth]) => {
            const mKey = Object.keys(byMonth).filter((m) => m <= selectedPoint.rawMonth).sort().pop();
            return mKey ? { inst, value: byMonth[mKey], month: mKey } : null;
          })
          .filter((x): x is { inst: string; value: number; month: string } => x !== null);
        const metricTarget = (key: string) =>
          key === "Income" || key === "Expense" ? `/transactions?${txnQuery}` : balanceUrl;

        return (
          <div className="panel" style={{ marginTop: "1rem", borderColor: "var(--accent)" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "1rem", flexWrap: "wrap", marginBottom: "0.85rem" }}>
              <div>
                <strong>{selectedPoint.month}</strong>{" "}
                <span className="empty">&middot; click any metric to open its report, or a category below to view transactions</span>
              </div>
              <div style={{ display: "flex", gap: "0.5rem" }}>
                <button className="secondary" style={{ fontSize: "0.8rem" }} onClick={() => navigate(`/transactions?${txnQuery}`)}>
                  All Transactions
                </button>
                <button className="secondary" style={{ fontSize: "0.8rem" }} onClick={() => navigate(balanceUrl)}>
                  Balance Report
                </button>
                <button className="secondary" style={{ fontSize: "0.8rem" }} onClick={() => setSelectedPoint(null)}>
                  Close
                </button>
              </div>
            </div>

            <div className="cards" style={{ marginBottom: monthCats.length > 0 || invByInst.length > 0 ? "1rem" : 0 }}>
              {CASH_FLOW_LINES.map(({ key, color }) => {
                const val = selectedPoint[key as keyof CashFlowPoint];
                if (typeof val !== "number") return null;
                return (
                  <div
                    key={key}
                    className="card"
                    role="button"
                    tabIndex={0}
                    style={{ cursor: "pointer" }}
                    onClick={() => navigate(metricTarget(key))}
                    onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); navigate(metricTarget(key)); } }}
                    title={key === "Income" || key === "Expense" ? `View ${selectedPoint.month} transactions` : `Open ${selectedPoint.month} balance report`}
                  >
                    <div className="label" style={{ color }}>{key}</div>
                    <div className="value" style={{ fontSize: "1.2rem" }}>{money(val)}</div>
                  </div>
                );
              })}
            </div>

            {(monthCats.length > 0 || invByInst.length > 0) && (
              <div className="grid-2">
                {monthCats.length > 0 && (
                  <div>
                    <div className="empty" style={{ marginBottom: "0.4rem", fontSize: "0.82rem" }}>
                      Expense by Category ({selectedPoint.month})
                    </div>
                    <table>
                      <tbody>
                        {monthCats.map(([cat, amt]) => (
                          <tr
                            key={cat}
                            style={{ cursor: "pointer" }}
                            onClick={() => navigate(`/transactions?${txnQuery}&category=${encodeURIComponent(cat)}`)}
                            title={`View ${cat} transactions in ${selectedPoint.month}`}
                          >
                            <td>{cat}</td>
                            <td style={{ textAlign: "right" }}>{money(amt)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                {invByInst.length > 0 && (
                  <div>
                    <div className="empty" style={{ marginBottom: "0.4rem", fontSize: "0.82rem" }}>
                      Investments Breakdown ({selectedPoint.month})
                    </div>
                    <table>
                      <tbody>
                        {invByInst.map((item) => (
                          <tr key={item.inst}>
                            <td>
                              {item.inst}
                              {item.month !== selectedPoint.rawMonth && (
                                <span className="empty"> (as of {fmtMonth(item.month)})</span>
                              )}
                            </td>
                            <td style={{ textAlign: "right" }}>{money(item.value)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })()}

      <div className="grid-2">
        <div>
          <h2 id="chart-savings-rate">Savings Rate</h2>
          <div className="panel" style={{ height: 220 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={savingsRateSeries}>
                <CartesianGrid stroke="#232838" />
                <XAxis dataKey="month" stroke="#8b93a7" fontSize={12} />
                <YAxis stroke="#8b93a7" fontSize={12} tickFormatter={(v) => `${v}%`} width={50} />
                <Tooltip formatter={(v: number) => `${v.toFixed(1)}%`} contentStyle={{ background: "#131722", border: "1px solid #232838" }} />
                <ReferenceLine y={0} stroke="#ff6b6b" strokeDasharray="4 4" />
                <ReferenceLine y={20} stroke="#3ecf8e" strokeDasharray="4 4" label={{ value: "20% target", position: "insideTopRight", fill: "#3ecf8e", fontSize: 11 }} />
                <Line type="monotone" dataKey="Savings Rate" stroke="#5b8cff" dot={false} connectNulls={false} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>
        <div>
          <h2>Cash Flow Runway</h2>
          <div className="panel" style={{ height: 220, display: "flex", flexDirection: "column", justifyContent: "center" }}>
            {avgNetSurplus >= 0 ? (
              <p>
                <span className="good" style={{ fontWeight: 600 }}>Net worth is growing</span> at roughly{" "}
                <span className="good">{money(avgNetSurplus)}/month</span>, averaged over the last {trailingSurplusMonths.length} month(s).
                No runway concern at the current pace.
              </p>
            ) : runwayMonths !== null ? (
              <p>
                At the current burn rate of <span className="bad">{money(avgNetSurplus)}/month</span> (avg. of the last {trailingSurplusMonths.length} month(s)),
                the current balance of {money(latestBalance)} covers about{" "}
                <span className="bad" style={{ fontWeight: 600 }}>{runwayMonths.toFixed(1)} more months</span>.
              </p>
            ) : (
              <p className="empty">Not enough balance/cash-flow data yet to estimate runway.</p>
            )}
          </div>
        </div>
      </div>

      <p className="empty">
        {usingAi ? (
          <>Categories below are AI-assigned (Gemini, over already-redacted text). <a href="#" onClick={(e) => { e.preventDefault(); navigate("/ai-categorization"); }}>View changes vs. deterministic</a></>
        ) : (
          <>Categories below use the deterministic keyword rules. <a href="#" onClick={(e) => { e.preventDefault(); navigate("/ai-categorization"); }}>Run AI categorization</a> for better accuracy.</>
        )}
      </p>

      <div className="grid-2">
        <div>
          <h2>Spending by Category (all time) <span className="empty">click a bar to drill down</span></h2>
          <div className="panel" style={{ height: 320 }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={categoryItems.map(([name, value]) => ({ name, value }))} layout="vertical" margin={{ left: 40 }}>
                <CartesianGrid stroke="#232838" />
                <XAxis type="number" stroke="#8b93a7" fontSize={12} tickFormatter={(v) => money(v)} />
                <YAxis dataKey="name" type="category" stroke="#8b93a7" fontSize={11} width={140} />
                <Tooltip formatter={(v: number) => money(v)} contentStyle={{ background: "#131722", border: "1px solid #232838" }} />
                <Bar dataKey="value" fill="#5b8cff" cursor="pointer" onClick={(d) => goToCategory(d.name as string)} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
        <div>
          <h2>Category Trend (top {topCategories.length}) <span className="empty">click a legend item to drill down</span></h2>
          <div className="panel" style={{ height: 320 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={categoryTrend}>
                <CartesianGrid stroke="#232838" />
                <XAxis dataKey="month" stroke="#8b93a7" fontSize={12} />
                <YAxis stroke="#8b93a7" fontSize={12} tickFormatter={(v) => money(v)} width={90} />
                <Tooltip formatter={(v: number) => money(v)} contentStyle={{ background: "#131722", border: "1px solid #232838" }} />
                <Legend onClick={(e) => goToCategory(e.dataKey as string)} wrapperStyle={{ cursor: "pointer" }} />
                {topCategories.map((c, i) => (
                  <Line key={c} type="monotone" dataKey={c} stroke={CHART_COLORS[i % CHART_COLORS.length]} dot={false} />
                ))}
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>

      <div className="grid-2">
        <div>
          <h2>Month-over-Month / Year-over-Year <span className="empty">{anchorMonth ? fmtMonth(anchorMonth) : ""}, top categories -- excludes the current in-progress month</span></h2>
          <div className="panel">
            <table>
              <thead>
                <tr>
                  <th>Category</th>
                  <th>This Month</th>
                  <th>vs Last Month</th>
                  <th>vs Last Year</th>
                </tr>
              </thead>
              <tbody>
                {momYoyRows.map((r) => (
                  <tr key={r.category}>
                    <td>{r.category}</td>
                    <td>{money(r.latest)}</td>
                    <td className={r.momPct === null ? "empty" : r.momPct > 0 ? "bad" : "good"}>
                      {r.momPct === null ? "-" : `${r.momPct > 0 ? "+" : ""}${r.momPct.toFixed(0)}%`}
                    </td>
                    <td className={r.yoyPct === null ? "empty" : r.yoyPct > 0 ? "bad" : "good"}>
                      {r.yoyPct === null ? "-" : `${r.yoyPct > 0 ? "+" : ""}${r.yoyPct.toFixed(0)}%`}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <div>
          <h2>Spend Anomalies <span className="empty">categories running 2x+ their trailing average</span></h2>
          <div className="panel">
            {anomalies.length === 0 ? (
              <p className="empty">Nothing unusual in {anchorMonth ? fmtMonth(anchorMonth) : "the latest month"} -- every category is within its normal range.</p>
            ) : (
              <table>
                <thead>
                  <tr>
                    <th>Category</th>
                    <th>This Month</th>
                    <th>Typical</th>
                    <th>Over Typical</th>
                  </tr>
                </thead>
                <tbody>
                  {anomalies.map((a) => (
                    <tr key={a.category} style={{ cursor: "pointer" }} onClick={() => goToCategory(a.category)}>
                      <td>{a.category}</td>
                      <td className="bad">{money(a.anchorSpend)}</td>
                      <td className="empty">{money(a.trailingAvg)}</td>
                      <td className="bad">+{money(a.excess)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      </div>

      <h2>Top Merchants <span className="empty">click a bar to drill down</span></h2>
      <div className="panel" style={{ height: 320 }}>
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={merchantItems.map(([name, value]) => ({ name, value }))} layout="vertical" margin={{ left: 40 }}>
            <CartesianGrid stroke="#232838" />
            <XAxis type="number" stroke="#8b93a7" fontSize={12} tickFormatter={(v) => money(v)} />
            <YAxis dataKey="name" type="category" stroke="#8b93a7" fontSize={11} width={160} />
            <Tooltip formatter={(v: number) => money(v)} contentStyle={{ background: "#131722", border: "1px solid #232838" }} />
            <Bar dataKey="value" fill="#3ecf8e" cursor="pointer" onClick={(d) => goToMerchant(d.name as string)} />
          </BarChart>
        </ResponsiveContainer>
      </div>

      <h2>Recurring Charges <span className="empty">regular monthly/annual merchants -- click to drill down</span></h2>
      <div className="panel">
        {recurringSorted.length === 0 ? (
          <p className="empty">No recurring charges detected yet.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Merchant</th>
                <th>Status</th>
                <th>Amount</th>
                <th>Months Seen</th>
                <th>First Amount</th>
                <th>Latest Amount</th>
                <th>Change</th>
                <th>Total</th>
              </tr>
            </thead>
            <tbody>
              {recurringSorted.map((r) => (
                <tr key={r.merchant} style={{ cursor: "pointer", opacity: r.is_active ? 1 : 0.6 }} onClick={() => goToMerchant(r.merchant)}>
                  <td>{r.merchant}</td>
                  <td>{r.is_active ? <span className="empty">{r.cadence}</span> : <span className="badge-warn">Lapsed</span>}</td>
                  <td>{r.amount_pattern === "fixed" ? <span className="empty">Fixed</span> : <span className="badge-warn">Variable</span>}</td>
                  <td>{r.months_seen}</td>
                  <td>{money(r.first_amount)}</td>
                  <td>{money(r.latest_amount)}</td>
                  <td className={r.pct_change_first_to_latest > 5 ? "bad" : r.pct_change_first_to_latest < -5 ? "good" : "empty"}>
                    {r.pct_change_first_to_latest > 0 ? "+" : ""}{r.pct_change_first_to_latest.toFixed(1)}%
                    {r.pct_change_first_to_latest > 5 && <span className="badge-warn">Price up</span>}
                  </td>
                  <td>{money(r.total_amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <h2>Credit Card Balance Alerts</h2>
      <div className="panel">
        {data.credit_card_balance_alerts.length === 0 ? (
          <p className="empty">No alerts -- no month shows a balance carried into a new billing cycle.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Month</th>
                <th>Status</th>
                <th>Cumulative Unpaid</th>
                <th>Amount</th>
                <th>Basis</th>
              </tr>
            </thead>
            <tbody>
              {data.credit_card_balance_alerts.map((a) => (
                <tr key={a.month}>
                  <td>{a.month}</td>
                  <td>{a.status}</td>
                  <td>{money(a.cumulative_unpaid_balance)}</td>
                  <td>{money(a.confirmed ? a.interest_charged : a.carried_over_from_prior_cycle)}</td>
                  <td>{a.confirmed ? <span className="empty">Confirmed (Interest Charged)</span> : <span className="badge-warn">Unconfirmed (Estimated)</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
