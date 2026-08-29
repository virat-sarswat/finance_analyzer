import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ResponsiveContainer } from "recharts";
import { getBalanceReport, type PeriodBalances } from "../api/client";
import { money, CHART_COLORS } from "../utils";

function BalanceSection({ data, valueNoun }: { data: PeriodBalances; valueNoun: string }) {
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
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [range, setRange] = useState<{ start: string; end: string } | null>(null);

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

      <div className="panel" style={{ display: "flex", gap: "1rem", alignItems: "flex-end" }}>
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

      {isLoading && <p className="empty" style={{ marginTop: "1rem" }}>Loading (first request for a new range re-parses everything, ~2-3 min)...</p>}
      {error && <p className="empty" style={{ marginTop: "1rem" }}>Could not load this range.</p>}

      {data && (
        <>
          <h2>Checking / Savings</h2>
          <BalanceSection data={data.period} valueNoun="Balance" />

          <h2>Credit Card Balance Owed</h2>
          <BalanceSection data={data.credit_period} valueNoun="Balance Owed" />

          <h2>Credit Card Spending Habits <span className="empty">click a row to drill down</span></h2>
          <div className="panel">
            <p>
              <strong>Total charged in this window:</strong> {money(data.credit_habits.total_spend)}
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
                  {Object.entries(data.credit_habits.category_totals).map(([cat, val]) => (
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
                  {Object.entries(data.credit_habits.top_merchants).map(([m, val]) => (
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
      )}
    </div>
  );
}
