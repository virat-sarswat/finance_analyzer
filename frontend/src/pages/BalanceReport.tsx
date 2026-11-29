import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer } from "recharts";
import { getBalanceReport, getSummary, type PeriodBalances } from "../api/client";
import { money, CHART_COLORS } from "../utils";

function BalanceSection({ data, valueNoun, movedToInvestments }: { data: PeriodBalances; valueNoun: string; movedToInvestments?: number }) {
  const institutions = [...Object.keys(data.daily_balances).filter((i) => i !== "Collective"), "Collective"];
  const dates = Object.keys(data.daily_balances["Collective"] ?? {}).sort();

  if (institutions.length === 0 || Object.keys(data.anchors).length === 0) {
    return <p className="empty">No balance data found for this window.</p>;
  }

  const collectiveStart = data.period_opening_balance["Collective"];
  const collectiveEnd = dates.length ? data.daily_balances["Collective"][dates[dates.length - 1]] : null;
  const netChange = collectiveStart != null && collectiveEnd != null ? collectiveEnd - collectiveStart : null;
  const isGood = netChange == null ? true : valueNoun === "Balance" ? netChange >= 0 : netChange <= 0;

  const chartData = dates.map((d) => {
    const row: Record<string, number | string> = { date: d };
    institutions.forEach((inst) => {
      row[inst] = data.daily_balances[inst]?.[d] ?? null;
    });
    return row;
  });

  const months = [...new Set(Object.keys(data.monthly_summary["Collective"] ?? {}))].sort();

  return (
    <>
      <div className="cards">
        <div className="card">
          <div className="label">Collective Starting {valueNoun}</div>
          <div className="value">{money(collectiveStart)}</div>
        </div>
        <div className="card">
          <div className="label">Collective Ending {valueNoun}</div>
          <div className="value">{money(collectiveEnd)}</div>
        </div>
        <div className="card">
          <div className="label">Net Change</div>
          <div className={`value ${isGood ? "good" : "bad"}`}>{money(netChange)}</div>
          {valueNoun === "Balance" && movedToInvestments !== undefined && movedToInvestments !== 0 && (
            <div className="empty" style={{ fontSize: "0.78rem", marginTop: "0.25rem" }}>
              {movedToInvestments > 0
                ? `${money(movedToInvestments)} moved to Investments`
                : `${money(Math.abs(movedToInvestments))} transferred from Investments`}
            </div>
          )}
        </div>
      </div>

      <h3>{valueNoun} Anchors</h3>
      <div className="panel">
        <table>
          <thead>
            <tr>
              <th>Institution</th>
              <th>Anchor Date</th>
              <th>Type</th>
              <th>Anchor {valueNoun}</th>
              <th>Extrapolated?</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(data.anchors).map(([inst, a]) => (
              <tr key={inst}>
                <td>{inst}</td>
                <td>{a.anchor_date}</td>
                <td>{a.anchor_type}</td>
                <td>{money(a.anchor_balance)}</td>
                <td>{a.extrapolated_backward ? "Yes" : "No"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h3>Month-by-Month {valueNoun}</h3>
      <div className="panel">
        {months.map((m) => (
          <div key={m} style={{ marginBottom: "1rem" }}>
            <div style={{ color: "var(--muted)", fontSize: "0.85rem", marginBottom: "0.4rem" }}>{m}</div>
            <table>
              <thead>
                <tr>
                  <th>Institution</th>
                  <th>Start</th>
                  <th>End</th>
                  <th>Change</th>
                </tr>
              </thead>
              <tbody>
                {institutions.map((inst) => {
                  const row = data.monthly_summary[inst]?.[m];
                  if (!row || row.start_balance == null || row.end_balance == null) return null;
                  return (
                    <tr key={inst}>
                      <td>{inst}</td>
                      <td>{money(row.start_balance)}</td>
                      <td>{money(row.end_balance)}</td>
                      <td>{money(row.end_balance - row.start_balance)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ))}
      </div>

      <h3>Day-by-Day {valueNoun}</h3>
      <div className="panel" style={{ height: 320 }}>
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={chartData}>
            <CartesianGrid stroke="#232838" />
            <XAxis dataKey="date" stroke="#8b93a7" fontSize={11} minTickGap={30} />
            <YAxis stroke="#8b93a7" fontSize={12} tickFormatter={(v) => money(v)} width={90} />
            <Tooltip formatter={(v: number) => money(v)} contentStyle={{ background: "#131722", border: "1px solid #232838" }} />
            <Legend />
            {institutions.map((inst, i) => (
              <Line key={inst} type="monotone" dataKey={inst} stroke={CHART_COLORS[i % CHART_COLORS.length]} dot={false} connectNulls />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </>
  );
}

export default function BalanceReport() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const initialStart = searchParams.get("start") ?? "";
  const initialEnd = searchParams.get("end") ?? "";
  const [start, setStart] = useState(initialStart);
  const [end, setEnd] = useState(initialEnd);
  const [range, setRange] = useState<{ start: string; end: string } | null>(
    initialStart && initialEnd ? { start: initialStart, end: initialEnd } : null,
  );
  const [showInvTransfers, setShowInvTransfers] = useState(false);
  const [habitsScope, setHabitsScope] = useState<"all" | "credit">("all");
  const { data: summary } = useQuery({ queryKey: ["summary"], queryFn: getSummary, retry: false });

  const now = new Date();
  const currentYear = now.getFullYear();
  const isoToday = `${currentYear}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  const availableYears = summary
    ? [...new Set(Object.keys(summary.monthly_cash_flow).map((m) => Number(m.slice(0, 4))))].sort((a, b) => b - a)
    : Array.from({ length: 8 }, (_, i) => currentYear - i);
  const [selectedYear, setSelectedYear] = useState<number>(
    initialStart ? Number(initialStart.slice(0, 4)) : currentYear,
  );
  const [selectedMonth, setSelectedMonth] = useState<string>("");

  function applyRange(s: string, e: string) {
    setStart(s);
    setEnd(e);
    setRange({ start: s, end: e });
  }

  function applyYearMonth(year: number, month: string) {
    setSelectedYear(year);
    setSelectedMonth(month);
    if (!month) {
      applyRange(`${year}-01-01`, year === currentYear ? isoToday : `${year}-12-31`);
      return;
    }
    const mNum = Number(month);
    const lastDay = new Date(year, mNum, 0).getDate();
    applyRange(`${year}-${month}-01`, `${year}-${month}-${String(lastDay).padStart(2, "0")}`);
  }

  const minYear = availableYears[availableYears.length - 1] ?? currentYear;
  const maxYear = availableYears[0] ?? currentYear;

  function stepYear(delta: -1 | 1) {
    const nextYear = selectedYear + delta;
    if (nextYear < minYear || nextYear > maxYear) return;
    applyYearMonth(nextYear, selectedMonth);
  }

  function stepMonth(delta: -1 | 1) {
    if (!selectedMonth) {
      applyYearMonth(selectedYear, delta === 1 ? "01" : "12");
      return;
    }
    const cur = Number(selectedMonth) + delta;
    if (cur < 1) {
      if (selectedYear - 1 >= minYear) applyYearMonth(selectedYear - 1, "12");
    } else if (cur > 12) {
      if (selectedYear + 1 <= maxYear) applyYearMonth(selectedYear + 1, "01");
    } else {
      applyYearMonth(selectedYear, String(cur).padStart(2, "0"));
    }
  }

  function applyPreset(preset: "this_month" | "last_month" | "last_3m" | "last_6m" | "ytd") {
    setSelectedMonth("");
    const y = now.getFullYear();
    const m = now.getMonth();
    const pad = (n: number) => String(n).padStart(2, "0");
    if (preset === "this_month") {
      applyRange(`${y}-${pad(m + 1)}-01`, isoToday);
    } else if (preset === "last_month") {
      const d = new Date(y, m - 1, 1);
      const last = new Date(d.getFullYear(), d.getMonth() + 1, 0).getDate();
      applyRange(`${d.getFullYear()}-${pad(d.getMonth() + 1)}-01`, `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(last)}`);
    } else if (preset === "last_3m" || preset === "last_6m") {
      const d = new Date(y, m - (preset === "last_3m" ? 2 : 5), 1);
      applyRange(`${d.getFullYear()}-${pad(d.getMonth() + 1)}-01`, isoToday);
    } else {
      applyRange(`${y}-01-01`, isoToday);
    }
  }

  function goToCategory(category: string) {
    navigate(`/transactions?category=${encodeURIComponent(category)}&start=${range?.start ?? ""}&end=${range?.end ?? ""}`);
  }
  function goToMerchant(merchant: string) {
    navigate(`/transactions?search=${encodeURIComponent(merchant)}&start=${range?.start ?? ""}&end=${range?.end ?? ""}`);
  }

  const { data, isLoading, error } = useQuery({
    queryKey: ["balance-report", range],
    queryFn: () => getBalanceReport(range!.start, range!.end),
    enabled: !!range,
  });

  return (
    <div>
      <h1>Balance Report</h1>
      <p className="empty">Pick a date window to see collective starting balance, month-by-month totals, and a day-by-day running balance.</p>

      <div
        className="panel"
        style={{
          display: "flex",
          flexDirection: "column",
          gap: "0.85rem",
          position: "sticky",
          top: "0.75rem",
          zIndex: 20,
          boxShadow: "0 6px 20px rgba(0, 0, 0, 0.45)",
        }}
      >
        <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
          <span className="empty" style={{ fontSize: "0.8rem", marginRight: "0.25rem" }}>Quick:</span>
          <button className="secondary" style={{ fontSize: "0.78rem", padding: "0.3rem 0.65rem" }} onClick={() => applyPreset("this_month")}>
            This Month
          </button>
          <button className="secondary" style={{ fontSize: "0.78rem", padding: "0.3rem 0.65rem" }} onClick={() => applyPreset("last_month")}>
            Last Month
          </button>
          <button className="secondary" style={{ fontSize: "0.78rem", padding: "0.3rem 0.65rem" }} onClick={() => applyPreset("last_3m")}>
            Last 3M
          </button>
          <button className="secondary" style={{ fontSize: "0.78rem", padding: "0.3rem 0.65rem" }} onClick={() => applyPreset("last_6m")}>
            Last 6M
          </button>
          <button className="secondary" style={{ fontSize: "0.78rem", padding: "0.3rem 0.65rem" }} onClick={() => applyPreset("ytd")}>
            YTD
          </button>
          <span style={{ borderLeft: "1px solid var(--border)", height: "1.2rem", margin: "0 0.25rem" }} />
          {availableYears.map((yr) => (
            <button
              key={yr}
              className={selectedYear === yr && !selectedMonth && range?.start === `${yr}-01-01` ? "" : "secondary"}
              style={{ fontSize: "0.78rem", padding: "0.3rem 0.65rem" }}
              onClick={() => applyYearMonth(yr, "")}
            >
              {yr}
            </button>
          ))}
        </div>

        <div style={{ display: "flex", gap: "1rem", alignItems: "flex-end", flexWrap: "wrap" }}>
          <div>
            <div className="empty" style={{ marginBottom: "0.25rem" }}>Year</div>
            <div style={{ display: "flex", gap: "0.25rem", alignItems: "center" }}>
              <button
                className="secondary"
                style={{ padding: "0.45rem 0.6rem" }}
                disabled={selectedYear <= minYear}
                onClick={() => stepYear(-1)}
                title="Previous year"
                aria-label="Previous year"
              >
                &lsaquo;
              </button>
              <select value={selectedYear} onChange={(e) => applyYearMonth(Number(e.target.value), selectedMonth)}>
                {availableYears.map((yr) => (
                  <option key={yr} value={yr}>{yr}</option>
                ))}
              </select>
              <button
                className="secondary"
                style={{ padding: "0.45rem 0.6rem" }}
                disabled={selectedYear >= maxYear}
                onClick={() => stepYear(1)}
                title="Next year"
                aria-label="Next year"
              >
                &rsaquo;
              </button>
            </div>
          </div>
          <div>
            <div className="empty" style={{ marginBottom: "0.25rem" }}>Month</div>
            <div style={{ display: "flex", gap: "0.25rem", alignItems: "center" }}>
              <button
                className="secondary"
                style={{ padding: "0.45rem 0.6rem" }}
                disabled={selectedMonth === "01" && selectedYear <= minYear}
                onClick={() => stepMonth(-1)}
                title="Previous month"
                aria-label="Previous month"
              >
                &lsaquo;
              </button>
              <select value={selectedMonth} onChange={(e) => applyYearMonth(selectedYear, e.target.value)}>
                <option value="">All Year</option>
                {["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"].map((label, idx) => (
                  <option key={label} value={String(idx + 1).padStart(2, "0")}>{label}</option>
                ))}
              </select>
              <button
                className="secondary"
                style={{ padding: "0.45rem 0.6rem" }}
                disabled={selectedMonth === "12" && selectedYear >= maxYear}
                onClick={() => stepMonth(1)}
                title="Next month"
                aria-label="Next month"
              >
                &rsaquo;
              </button>
            </div>
          </div>
          <div>
            <div className="empty" style={{ marginBottom: "0.25rem" }}>Start</div>
            <input type="date" value={start} onChange={(e) => setStart(e.target.value)} />
          </div>
          <div>
            <div className="empty" style={{ marginBottom: "0.25rem" }}>End</div>
            <input type="date" value={end} onChange={(e) => setEnd(e.target.value)} />
          </div>
          <button disabled={!start || !end} onClick={() => setRange({ start, end })}>
            Generate
          </button>
        </div>
      </div>

      {isLoading && <p className="empty" style={{ marginTop: "1rem" }}>Loading balance report...</p>}
      {error && <p className="empty" style={{ marginTop: "1rem" }}>Could not load this range.</p>}

      {data && (() => {
        const cashDates = Object.keys(data.period.daily_balances["Collective"] ?? {}).sort();
        const cashStart = data.period.period_opening_balance["Collective"] ?? null;
        const cashEnd = cashDates.length ? (data.period.daily_balances["Collective"][cashDates[cashDates.length - 1]] ?? null) : null;
        const ccDates = Object.keys(data.credit_period.daily_balances["Collective"] ?? {}).sort();
        const ccStart = data.credit_period.period_opening_balance["Collective"] ?? 0;
        const ccEnd = ccDates.length ? (data.credit_period.daily_balances["Collective"][ccDates[ccDates.length - 1]] ?? 0) : 0;
        const invStart = data.investments?.total_start ?? 0;
        const invEnd = data.investments?.total_end ?? 0;
        const nwStart = cashStart != null ? cashStart + invStart - ccStart : null;
        const nwEnd = cashEnd != null ? cashEnd + invEnd - ccEnd : null;
        const nwChange = nwStart != null && nwEnd != null ? nwEnd - nwStart : null;
        const cashChange = cashStart != null && cashEnd != null ? cashEnd - cashStart : null;
        const invChange = data.investments?.net_change ?? 0;
        const ccChange = ccEnd - ccStart;
        const moved = data.moved_to_investments ?? 0;
        const invAccounts = Object.entries(data.investments?.accounts ?? {});

        return (
          <>
            <h2>Total Net Worth <span className="empty">checking/savings + investments &minus; credit card debt</span></h2>
            <div className="cards">
              <div className="card stale-badge-wrap" tabIndex={0} style={{ cursor: "help" }}>
                <div className="label">Starting Net Worth</div>
                <div className="value">{money(nwStart)}</div>
                <div className="stale-tooltip" style={{ borderColor: "var(--accent)", minWidth: 280 }}>
                  <strong>Starting Net Worth Breakdown</strong>
                  <ul className="stale-tooltip-list">
                    <li>
                      <span>Checking / Savings</span>
                      <span className="good">+{money(cashStart)}</span>
                    </li>
                    <li>
                      <span>Investments / Brokerage</span>
                      <span className="good">+{money(invStart)}</span>
                    </li>
                    <li>
                      <span>Credit Card Debt</span>
                      <span className="bad">&minus;{money(ccStart)}</span>
                    </li>
                    <li style={{ fontWeight: 700 }}>
                      <span>Total</span>
                      <span>{money(nwStart)}</span>
                    </li>
                  </ul>
                </div>
              </div>
              <div className="card stale-badge-wrap" tabIndex={0} style={{ cursor: "help" }}>
                <div className="label">Ending Net Worth</div>
                <div className="value">{money(nwEnd)}</div>
                <div className="stale-tooltip" style={{ borderColor: "var(--accent)", minWidth: 280 }}>
                  <strong>Ending Net Worth Breakdown</strong>
                  <ul className="stale-tooltip-list">
                    <li>
                      <span>Checking / Savings</span>
                      <span className="good">+{money(cashEnd)}</span>
                    </li>
                    <li>
                      <span>Investments / Brokerage</span>
                      <span className="good">+{money(invEnd)}</span>
                    </li>
                    <li>
                      <span>Credit Card Debt</span>
                      <span className="bad">&minus;{money(ccEnd)}</span>
                    </li>
                    <li style={{ fontWeight: 700 }}>
                      <span>Total</span>
                      <span>{money(nwEnd)}</span>
                    </li>
                  </ul>
                </div>
              </div>
              <div className="card stale-badge-wrap" tabIndex={0} style={{ cursor: "help" }}>
                <div className="label">Net Worth Change</div>
                <div className={`value ${nwChange == null || nwChange >= 0 ? "good" : "bad"}`}>{money(nwChange)}</div>
                <div className="stale-tooltip" style={{ borderColor: "var(--accent)", minWidth: 280 }}>
                  <strong>Net Worth Change Breakdown</strong>
                  <ul className="stale-tooltip-list">
                    <li>
                      <span>Checking / Savings</span>
                      <span className={(cashChange ?? 0) >= 0 ? "good" : "bad"}>{money(cashChange)}</span>
                    </li>
                    <li>
                      <span>Investments / Brokerage</span>
                      <span className={invChange >= 0 ? "good" : "bad"}>{money(invChange)}</span>
                    </li>
                    <li>
                      <span>Credit Card Debt Change</span>
                      <span className={ccChange <= 0 ? "good" : "bad"}>{money(-ccChange)}</span>
                    </li>
                    <li style={{ fontWeight: 700 }}>
                      <span>Total Change</span>
                      <span className={(nwChange ?? 0) >= 0 ? "good" : "bad"}>{money(nwChange)}</span>
                    </li>
                  </ul>
                </div>
              </div>
              {moved !== 0 && (
                <div
                  className="card"
                  role="button"
                  tabIndex={0}
                  style={{ cursor: "pointer" }}
                  onClick={() => setShowInvTransfers((v) => !v)}
                  onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setShowInvTransfers((v) => !v); } }}
                  title="Click to inspect individual transfers"
                >
                  <div className="label">{moved > 0 ? "Moved to Investments" : "From Investments"}</div>
                  <div className="value">{money(Math.abs(moved))}</div>
                  <div className="empty" style={{ fontSize: "0.75rem", marginTop: "0.2rem" }}>
                    {showInvTransfers ? "Hide transfers" : `Show ${data.investment_transfers?.length ?? 0} transfers`}
                  </div>
                </div>
              )}
            </div>

            {showInvTransfers && (data.investment_transfers?.length ?? 0) > 0 && (
              <div className="panel" style={{ marginTop: "1rem" }}>
                <div className="empty" style={{ marginBottom: "0.5rem", fontSize: "0.82rem" }}>
                  Bank &harr; Brokerage Transfers ({data.investment_transfers!.length} transactions; negative = moved to investment, positive = withdrawn to bank)
                </div>
                <table>
                  <thead>
                    <tr>
                      <th>Date</th>
                      <th>Bank Account</th>
                      <th>Description</th>
                      <th style={{ textAlign: "right" }}>Amount</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.investment_transfers!.map((t, idx) => (
                      <tr key={`${t.date}-${idx}`}>
                        <td>{t.date}</td>
                        <td>{t.institution}</td>
                        <td>{t.merchant}</td>
                        <td style={{ textAlign: "right" }} className={t.amount < 0 ? "warn" : "good"}>
                          {money(t.amount)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <h2>Checking / Savings</h2>
            <BalanceSection data={data.period} valueNoun="Balance" movedToInvestments={moved} />

            {invAccounts.length > 0 && (
              <>
                <h2>Investments / Brokerage</h2>
                <div className="cards" style={{ marginBottom: "1rem" }}>
                  <div className="card">
                    <div className="label">Starting Investments</div>
                    <div className="value">{money(data.investments?.total_start)}</div>
                  </div>
                  <div className="card">
                    <div className="label">Ending Investments</div>
                    <div className="value">{money(data.investments?.total_end)}</div>
                  </div>
                  <div className="card">
                    <div className="label">Net Change</div>
                    <div className={`value ${(data.investments?.net_change ?? 0) >= 0 ? "good" : "bad"}`}>
                      {money(data.investments?.net_change)}
                    </div>
                  </div>
                </div>
                <div className="panel">
                  <table>
                    <thead>
                      <tr>
                        <th>Account</th>
                        <th>Start Value</th>
                        <th>End Value</th>
                        <th>Net Change</th>
                      </tr>
                    </thead>
                    <tbody>
                      {invAccounts.map(([alias, acct]) => (
                        <tr key={alias}>
                          <td>{alias}</td>
                          <td>
                            {money(acct.start_value)}
                            {acct.start_as_of && <span className="empty"> ({acct.start_as_of})</span>}
                          </td>
                          <td>
                            {money(acct.end_value)}
                            {acct.end_as_of && <span className="empty"> ({acct.end_as_of})</span>}
                          </td>
                          <td className={(acct.net_change ?? 0) >= 0 ? "good" : "bad"}>{money(acct.net_change)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}

            <h2>Credit Card Balance Owed</h2>
            <BalanceSection data={data.credit_period} valueNoun="Balance Owed" />

            {(() => {
              const habits = habitsScope === "all" && data.all_habits ? data.all_habits : data.credit_habits;
              return (
                <>
                  <h2 style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: "0.75rem" }}>
                    <span>
                      {habitsScope === "all" ? "Spending Habits (All Accounts)" : "Credit Card Spending Habits"}{" "}
                      <span className="empty">click a row to drill down</span>
                    </span>
                    {data.all_habits && (
                      <div style={{ display: "flex", gap: "0.4rem" }}>
                        <button
                          className={habitsScope === "all" ? "" : "secondary"}
                          style={{ fontSize: "0.78rem" }}
                          onClick={() => setHabitsScope("all")}
                        >
                          All Accounts (Bank + Cards)
                        </button>
                        <button
                          className={habitsScope === "credit" ? "" : "secondary"}
                          style={{ fontSize: "0.78rem" }}
                          onClick={() => setHabitsScope("credit")}
                        >
                          Credit Cards Only
                        </button>
                      </div>
                    )}
                  </h2>
                  <div className="panel">
                    <p>
                      <strong>Total spent in this window:</strong> {money(habits.total_spend)}
                    </p>
                  </div>
                  <div className="grid-2" style={{ marginTop: "1rem" }}>
                    <div className="panel">
                      <table>
                        <thead>
                          <tr>
                            <th>Category</th>
                            <th>Total</th>
                          </tr>
                        </thead>
                        <tbody>
                          {Object.entries(habits.category_totals).map(([cat, val]) => (
                            <tr key={cat} onClick={() => goToCategory(cat)} style={{ cursor: "pointer" }}>
                              <td>{cat}</td>
                              <td>{money(val)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    <div className="panel">
                      <table>
                        <thead>
                          <tr>
                            <th>Merchant</th>
                            <th>Total</th>
                          </tr>
                        </thead>
                        <tbody>
                          {Object.entries(habits.top_merchants).map(([m, val]) => (
                            <tr key={m} onClick={() => goToMerchant(m)} style={{ cursor: "pointer" }}>
                              <td>{m}</td>
                              <td>{money(val)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </>
              );
            })()}
        </>
          );
        })()}
    </div>
  );
}
