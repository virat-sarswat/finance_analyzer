"""
JSON-safety helper and the self-contained HTML report renderer.
"""

import html
import itertools
import math
from datetime import datetime

_chart_id_counter = itertools.count()

def _json_safe(value):
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return value

def _money(x) -> str:
    if x is None:
        return "-"
    sign = "-" if x < 0 else ""
    return f"{sign}${abs(x):,.2f}"

def _esc(x) -> str:
    return html.escape(str(x))

def _html_table(headers: list, rows: list) -> str:
    if not rows:
        return "<p class='empty'>No data.</p>"
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"

def _bar_table(items: list, max_items: int = 12) -> str:
    """items: list of (label, amount) sorted descending by amount already."""
    items = items[:max_items]
    if not items:
        return "<p class='empty'>No data.</p>"
    max_val = max(abs(v) for _, v in items) or 1
    rows = []
    for label, val in items:
        pct = round(100 * abs(val) / max_val, 1)
        rows.append(
            "<div class='bar-row'>"
            f"<div class='bar-label'>{_esc(label)}</div>"
            "<div class='bar-track'>"
            f"<div class='bar-fill' style='width:{pct}%'></div>"
            "</div>"
            f"<div class='bar-value'>{_money(val)}</div>"
            "</div>"
        )
    return "<div class='bar-chart'>" + "".join(rows) + "</div>"

_CHART_PALETTE = [
    "#5b8cff", "#3ecf8e", "#f4b740", "#ff6b6b",
    "#c792ea", "#4fd1c5", "#f78fb3", "#a3e635",
]

def _fmt_month(m: str) -> str:
    try:
        return datetime.strptime(m, "%Y-%m").strftime("%b %Y")
    except ValueError:
        return m

def _line_chart_svg(months: list, series: dict, colors: list = None, height: int = 280, toggle: bool = False) -> str:
    """Self-contained, dependency-free inline SVG multi-line chart --
    no charting library, so it survives as a static file with no external
    requests. `series` is an ordered {label: [value, ...]} dict, each list
    aligned 1:1 with `months`. A `None` entry is a genuine gap (e.g. a
    month before any balance was captured) -- it renders as a break in
    that line, never as $0. Point markers carry a native <title> tooltip
    (hover, no JS) with the exact month/value.

    `toggle=True` makes each legend item clickable to show/hide its line
    -- useful when series share one axis at very different scales (e.g.
    Balance/Liabilities next to Income/Expense) and a reader wants to
    isolate one or two at a time. Implemented with a few lines of inline
    vanilla JS (toggling a CSS class) -- no charting library, consistent
    with the rest of this function.
    """
    if not months or not series or not any(v is not None for vals in series.values() for v in vals):
        return "<p class='empty'>No data.</p>"

    colors = colors or _CHART_PALETTE
    width = 900
    pad_left, pad_right, pad_top, pad_bottom = 64, 20, 16, 36
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom
    n = len(months)

    all_vals = [v for vals in series.values() for v in vals if v is not None] + [0]
    max_v, min_v = max(all_vals), min(all_vals)
    span = (max_v - min_v) or (abs(max_v) or 1)
    max_v += span * 0.1
    min_v -= span * 0.1 if min_v < 0 else 0
    val_span = (max_v - min_v) or 1

    def x_at(i):
        return pad_left + (plot_w * i / (n - 1) if n > 1 else plot_w / 2)

    def y_at(v):
        return pad_top + plot_h - plot_h * (v - min_v) / val_span

    grid = []
    for i in range(5):
        frac = i / 4
        v = min_v + val_span * frac
        y = pad_top + plot_h - plot_h * frac
        grid.append(f"<line x1='{pad_left}' y1='{y:.1f}' x2='{width - pad_right}' y2='{y:.1f}' class='chart-grid'/>")
        grid.append(f"<text x='{pad_left - 8}' y='{y + 4:.1f}' class='chart-axis-label' text-anchor='end'>{_esc(_money(v))}</text>")

    zero_line = ""
    if min_v < 0 < max_v:
        y0 = y_at(0)
        zero_line = f"<line x1='{pad_left}' y1='{y0:.1f}' x2='{width - pad_right}' y2='{y0:.1f}' class='chart-zero'/>"

    # Thin out x-axis labels once there are more than ~12 months so they
    # don't overlap; always keep the last one so the range's end is visible.
    step = max(1, -(-n // 12))
    x_labels = [
        f"<text x='{x_at(i):.1f}' y='{height - pad_bottom + 18}' class='chart-axis-label' text-anchor='middle'>{_esc(_fmt_month(m))}</text>"
        for i, m in enumerate(months)
        if i % step == 0 or i == n - 1
    ]

    chart_id = f"chart-{next(_chart_id_counter)}"
    lines = []
    legend = []
    for idx, (label, values) in enumerate(series.items()):
        color = colors[idx % len(colors)]
        series_id = f"{chart_id}-s{idx}"
        group = []
        # A None value is a gap, not $0 -- split into contiguous runs of
        # real values and draw one polyline per run, so a gap breaks the
        # line instead of interpolating through (or crashing on) a missing
        # month.
        run = []
        for i, v in enumerate(values):
            if v is None:
                if len(run) > 1:
                    points = " ".join(f"{x_at(j):.1f},{y_at(vv):.1f}" for j, vv in run)
                    group.append(f"<polyline points='{points}' fill='none' stroke='{color}' stroke-width='2'/>")
                run = []
                continue
            run.append((i, v))
        if len(run) > 1:
            points = " ".join(f"{x_at(j):.1f},{y_at(vv):.1f}" for j, vv in run)
            group.append(f"<polyline points='{points}' fill='none' stroke='{color}' stroke-width='2'/>")

        group.append("".join(
            f"<circle cx='{x_at(i):.1f}' cy='{y_at(v):.1f}' r='3' fill='{color}'>"
            f"<title>{_esc(_fmt_month(months[i]))}: {_esc(_money(v))}</title></circle>"
            for i, v in enumerate(values) if v is not None
        ))
        lines.append(f"<g class='chart-series' data-series-id='{series_id}'>{''.join(group)}</g>")

        onclick = (
            f" onclick=\"this.classList.toggle('chart-legend-dim');"
            f"document.querySelector(&quot;[data-series-id='{series_id}']&quot;).classList.toggle('chart-series-hidden')\""
            if toggle else ""
        )
        legend.append(
            f"<span class='chart-legend-item{' chart-legend-clickable' if toggle else ''}'{onclick}>"
            f"<span class='chart-legend-swatch' style='background:{color}'></span>{_esc(label)}</span>"
        )

    svg = (
        f"<svg viewBox='0 0 {width} {height}' class='line-chart' preserveAspectRatio='xMidYMid meet'>"
        + "".join(grid) + zero_line + "".join(x_labels) + "".join(lines)
        + "</svg>"
    )
    return f"<div class='chart-legend'>{''.join(legend)}</div>{svg}"

def generate_html_report(summary: dict) -> str:
    """Builds a single self-contained HTML file (inline CSS, no external
    requests, no JS dependencies) from the already-computed summary_payload
    -- the same aggregate/redacted data written to financial_summary.json.
    Nothing here reads raw_csvs/pdf_statements/private; it only reformats
    numbers and category/merchant labels that are already in that dict.
    """
    meta = summary["metadata"]
    monthly = summary["monthly_cash_flow"]
    months_sorted = sorted(monthly.keys())

    total_income = sum(m["income"] + m["other_inflow_unclassified"] for m in monthly.values())
    total_outflow = sum(m["outflow"] for m in monthly.values())
    net_surplus = total_income - total_outflow
    avg_savings_rate = (
        round(100 * net_surplus / total_income, 1) if total_income > 0 else None
    )

    monthly_rows = [
        [
            _esc(m),
            _money(monthly[m]["total_inflow"]),
            _money(monthly[m]["outflow"]),
            _money(monthly[m]["net_surplus"]),
            f"{monthly[m]['savings_rate_pct']}%" if monthly[m]["savings_rate_pct"] is not None else "-",
        ]
        for m in months_sorted
    ]

    category_items = list(summary.get("category_totals_all_time", {}).items())
    merchant_items = list(summary.get("top_spending_merchants", {}).items())

    recurring_rows = [
        [_esc(r["merchant"]), r["months_seen"], _money(r["average_amount"]), _money(r["total_amount"]), _esc("Fixed" if r.get("amount_pattern") == "fixed" else "Variable")]
        for r in summary.get("likely_recurring_charges", [])[:20]
    ]

    alert_rows = [
        [
            _esc(a["month"]), _esc(a["status"]), _money(a["cumulative_unpaid_balance"]),
            _money(a["interest_charged"]) if a.get("confirmed") else _money(a["carried_over_from_prior_cycle"]),
            _esc("Confirmed (Interest Charged)" if a.get("confirmed") else "Unconfirmed (Estimated)"),
        ]
        for a in summary.get("credit_card_balance_alerts", [])
    ]

    _ACCOUNT_TYPE_DISPLAY = {
        "checking": "Checking", "savings": "Savings",
        "credit_card": "Credit Card", "investment": "Investment",
    }

    stale_accounts = summary.get("stale_accounts", [])
    stale_rows = [
        [_esc(s["account_alias"]), _esc(_ACCOUNT_TYPE_DISPLAY.get(s["account_type"], s["account_type"])), _esc(s["last_activity_date"]), f"{s['days_stale']}d", f"{s['threshold_days']}d"]
        for s in stale_accounts
    ]

    inst_rows = []
    has_credit_card_row = False
    for inst, b in summary.get("breakdown_by_institution", {}).items():
        acct_type = b.get("account_type", "")
        has_credit_card_row = has_credit_card_row or acct_type == "credit_card"
        inst_rows.append([
            _esc(inst), _esc(_ACCOUNT_TYPE_DISPLAY.get(acct_type, "-")),
            b["total_transactions"], _money(b["total_inflow"]), _money(b["total_outflow"]),
        ])

    suspicious = summary.get("suspicious_positive_expense_merchants_REVIEW_ME", {})
    unclassified_inflow = summary.get("unclassified_inflow_merchants_REVIEW_ME", {})

    # Forward-filled, not zero-filled: a running balance persists between
    # data points (no transaction that month doesn't mean the balance reset
    # to $0), and any month before the first captured balance has no known
    # value at all -- None there is a gap in the line, not a claim of $0.
    def _forward_fill(by_month: dict) -> list:
        series, last_known = [], None
        for m in months_sorted:
            if m in by_month:
                last_known = by_month[m]
            series.append(last_known)
        return series

    balance_series = _forward_fill(summary.get("collective_balance_by_month", {}))
    liabilities_series = _forward_fill(summary.get("collective_liabilities_by_month", {}))

    income_expense_chart = _line_chart_svg(
        months_sorted,
        {
            "Income": [monthly[m]["total_inflow"] for m in months_sorted],
            "Expense": [monthly[m]["outflow"] for m in months_sorted],
            "Collective Balance": balance_series,
            "Liabilities (Credit Cards)": liabilities_series,
        },
        colors=["#3ecf8e", "#ff6b6b", "#5b8cff", "#f4b740"],
        toggle=True,
    )

    # Top N categories by all-time spend, not all of them -- a line per
    # category beyond ~7-8 turns the chart into unreadable spaghetti.
    category_by_month = summary.get("category_spending_by_month", {})
    top_categories = [c for c, _ in category_items[:7]]
    category_trend_chart = _line_chart_svg(
        months_sorted,
        {
            cat: [round(category_by_month.get(m, {}).get(cat, 0.0), 2) for m in months_sorted]
            for cat in top_categories
        },
    )

    balances = summary.get("starting_balances", {})
    balance_rows = []
    total_current_cash = 0.0
    have_total = False
    for inst, b in sorted(balances.items()):
        if "starting_balance" in b:
            starting_cell = f"{_money(b['starting_balance'])} <span class='empty'>(as of {_esc(b['as_of_date'])})</span>"
        else:
            starting_cell = "-"
        if "actual_current_balance" in b:
            current_cell = f"{_money(b['actual_current_balance'])} <span class='empty'>(as of {_esc(b['actual_current_balance_as_of'])})</span>"
            best_current = b["actual_current_balance"]
        elif "estimated_current_balance" in b:
            current_cell = f"{_money(b['estimated_current_balance'])} <span class='empty'>(estimated)</span>"
            best_current = b["estimated_current_balance"]
        else:
            current_cell = "-"
            best_current = None
        if best_current is not None:
            total_current_cash += best_current
            have_total = True
        latest_statement_cell = _esc(b["latest_statement_date"]) if "latest_statement_date" in b else "<span class='empty'>unknown</span>"
        balance_rows.append([_esc(inst), starting_cell, current_cell, latest_statement_cell])
    total_current_cash = total_current_cash if have_total else None

    checking_savings_institutions = {
        inst for inst, b in summary.get("breakdown_by_institution", {}).items()
        if b.get("account_type") in ("checking", "savings")
    }
    missing_balance_institutions = sorted(checking_savings_institutions - set(balances.keys()))

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    return f"""<title>Financial Health Report</title>
<style>
  :root {{
    --bg: #0b0e14; --panel: #131722; --border: #232838; --text: #e6e9f0; --muted: #8b93a7;
    --accent: #5b8cff; --good: #3ecf8e; --bad: #ff6b6b; --warn: #f4b740;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    background: var(--bg); color: var(--text); font-family: -apple-system, Segoe UI, Roboto, sans-serif;
    margin: 0; padding: 2rem; line-height: 1.5;
  }}
  h1 {{ font-size: 1.6rem; margin-bottom: 0.25rem; }}
  h2 {{ font-size: 1.1rem; margin: 2.5rem 0 0.75rem; color: var(--accent); }}
  .subtitle {{ color: var(--muted); margin-bottom: 2rem; font-size: 0.9rem; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 1rem; }}
  .card {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 1rem 1.25rem;
  }}
  .card .label {{ color: var(--muted); font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.04em; }}
  .card .value {{ font-size: 1.5rem; font-weight: 600; margin-top: 0.25rem; }}
  .good {{ color: var(--good); }} .bad {{ color: var(--bad); }} .warn {{ color: var(--warn); }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
  th, td {{ text-align: left; padding: 0.5rem 0.75rem; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-weight: 500; font-size: 0.78rem; text-transform: uppercase; }}
  td:not(:first-child), th:not(:first-child) {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .panel {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 1.25rem; overflow-x: auto; }}
  .empty {{ color: var(--muted); font-style: italic; }}
  .bar-chart {{ display: flex; flex-direction: column; gap: 0.5rem; }}
  .bar-row {{ display: grid; grid-template-columns: 160px 1fr 100px; align-items: center; gap: 0.75rem; font-size: 0.85rem; }}
  .bar-label {{ color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .bar-track {{ background: var(--border); border-radius: 4px; height: 10px; overflow: hidden; }}
  .bar-fill {{ background: var(--accent); height: 100%; border-radius: 4px; }}
  .bar-value {{ text-align: right; font-variant-numeric: tabular-nums; color: var(--muted); }}
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1.5rem; }}
  @media (max-width: 800px) {{ .grid-2 {{ grid-template-columns: 1fr; }} }}
  .line-chart {{ width: 100%; height: auto; display: block; }}
  .chart-grid {{ stroke: var(--border); stroke-width: 1; }}
  .chart-zero {{ stroke: var(--muted); stroke-width: 1; stroke-dasharray: 3 3; }}
  .chart-axis-label {{ fill: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }}
  .chart-legend {{ display: flex; flex-wrap: wrap; gap: 0.25rem 1rem; margin-bottom: 0.75rem; font-size: 0.82rem; color: var(--muted); }}
  .chart-legend-item {{ display: inline-flex; align-items: center; gap: 0.4rem; }}
  .chart-legend-swatch {{ width: 10px; height: 10px; border-radius: 2px; display: inline-block; }}
  .chart-legend-clickable {{ cursor: pointer; user-select: none; }}
  .chart-legend-dim {{ opacity: 0.4; }}
  .chart-series-hidden {{ display: none; }}
</style>
<body>
  <h1>Financial Health Report</h1>
  <div class="subtitle">
    {_esc(meta['date_range'])} &middot; {meta['total_analyzed_transactions']:,} transactions analyzed &middot;
    generated {generated_at}
  </div>

  {f'''<div class="panel" style="border-color:var(--warn);margin-bottom:1.5rem">
    <strong class="warn">⚠ {len(stale_accounts)} account(s) may be missing a recent statement</strong>
    <div style="margin-top:0.75rem">{_html_table(["Account", "Type", "Last Activity", "Days Since", "Threshold"], stale_rows)}</div>
  </div>''' if stale_rows else ''}

  <div class="cards">
    <div class="card"><div class="label">Total Income</div><div class="value good">{_money(total_income)}</div></div>
    <div class="card"><div class="label">Total Spend</div><div class="value bad">{_money(total_outflow)}</div></div>
    <div class="card"><div class="label">Net Surplus</div><div class="value {'good' if net_surplus >= 0 else 'bad'}">{_money(net_surplus)}</div></div>
    <div class="card"><div class="label">Avg Savings Rate</div><div class="value">{f'{avg_savings_rate}%' if avg_savings_rate is not None else '-'}</div></div>
  </div>

  <h2>Account Balances <span class="empty">(from Beginning/Ending Balance lines on each statement)</span></h2>
  <div class="panel">
    {_html_table(["Institution", "Starting Balance", "Current Balance", "Latest Statement Processed"], balance_rows)}
    {f"<p class='empty' style='margin-top:0.75rem'>Total cash position across accounts with a known balance: <strong>{_money(total_current_cash)}</strong> <span class='empty'>(actual where the latest statement's own Ending Balance was found; estimated -- starting balance plus every transaction since -- otherwise)</span></p>" if total_current_cash is not None else ""}
    {f"<p class='empty' style='margin-top:0.5rem'>No balance data found for: {_esc(', '.join(missing_balance_institutions))} -- their Net Surplus above still reflects real income/spend, it just isn't anchored to an actual account balance.</p>" if missing_balance_institutions else ""}
  </div>

  <h2>Income vs Expense <span class="empty">with collective balance and credit card liabilities -- click a legend item to show/hide it</span></h2>
  <div class="panel">{income_expense_chart}</div>

  <h2>Spending by Category (all time)</h2>
  <div class="panel">{_bar_table(category_items, max_items=len(category_items) or 1)}</div>

  <h2>Category Spend Trend <span class="empty">(top {len(top_categories)} categories, month over month)</span></h2>
  <div class="panel">{category_trend_chart}</div>

  <div class="grid-2">
    <div>
      <h2>Top Merchants</h2>
      <div class="panel">{_bar_table(merchant_items)}</div>
    </div>
    <div>
      <h2>Likely Recurring Charges</h2>
      <div class="panel">{_html_table(["Merchant", "Months Seen", "Avg", "Total", "Amount"], recurring_rows)}</div>
    </div>
  </div>

  <h2>Monthly Cash Flow</h2>
  <div class="panel">{_html_table(["Month", "Inflow", "Outflow", "Net", "Savings Rate"], monthly_rows)}</div>

  <h2>By Institution</h2>
  <div class="panel">
    {_html_table(["Institution", "Type", "Transactions", "Inflow", "Outflow"], inst_rows)}
    {"<p class='empty' style='margin-top:0.75rem'>For Credit Card rows, Inflow is refunds/credits received, not income -- monthly payments toward the balance are already excluded elsewhere as internal transfers (see Credit Card Balance Alerts below for whether those payments are keeping up with charges).</p>" if has_credit_card_row else ""}
  </div>

  <h2>Credit Card Balance Alerts <span class="empty">(cumulative unpaid balance well beyond normal statement-cycle float)</span></h2>
  <div class="panel">{_html_table(["Month", "Status", "Cumulative Unpaid", "Amount", "Basis"], alert_rows)}</div>

  <h2>Needs Review</h2>
  <div class="panel">
    <p><strong>Unexplained positive-amount transactions:</strong>
       {suspicious.get('transaction_count', 0):,} rows, {_money(suspicious.get('total_amount', 0))} total.</p>
    <p><strong>Unclassified inflow (deposits not recognized as income):</strong>
       {len(unclassified_inflow)} distinct merchants, {_money(sum(unclassified_inflow.values()))} total.</p>
  </div>
</body>
"""

def _render_balance_section(period: dict, value_noun: str = "Balance") -> str:
    """Renders the cards + anchor table + monthly tables + daily
    chart/table for one compute_period_balances() result. `value_noun`
    relabels everything ("Balance" for cash accounts, "Balance Owed" for
    credit cards) since a credit card's number means the opposite thing --
    an increase is bad, a decrease is good, unlike a checking balance.
    """
    has_data = bool(period.get("anchors"))
    if not has_data:
        return "<p class='empty'>No balance data found for this window.</p>"

    daily = period["daily_balances"]
    institutions = [i for i in sorted(daily.keys()) if i != "Collective"] + ["Collective"]
    dates = sorted(daily.get("Collective", {}).keys())

    opening = period["period_opening_balance"]
    collective_start = opening.get("Collective")
    collective_end = daily["Collective"][dates[-1]] if dates else None
    net_change = (
        round(collective_end - collective_start, 2)
        if collective_start is not None and collective_end is not None else None
    )
    if net_change is None:
        change_class = ""
    else:
        is_good = net_change >= 0 if value_noun == "Balance" else net_change <= 0
        change_class = "good" if is_good else "bad"

    anchor_rows = [
        [
            _esc(inst),
            _esc(a["anchor_date"]), _esc(a["anchor_type"]), _money(a["anchor_balance"]),
            "Yes -- window starts before any captured balance for this account" if a["extrapolated_backward"] else "No",
        ]
        for inst, a in sorted(period["anchors"].items())
    ]

    monthly_tables = ""
    months = sorted(period["monthly_summary"].get("Collective", {}).keys())
    for month in months:
        rows = []
        for inst in institutions:
            m = period["monthly_summary"].get(inst, {}).get(month)
            if not m or m["start_balance"] is None or m["end_balance"] is None:
                continue
            rows.append([_esc(inst), _money(m["start_balance"]), _money(m["end_balance"]),
                         _money(round(m["end_balance"] - m["start_balance"], 2))])
        monthly_tables += f"<h4>{_esc(_fmt_month(month))}</h4>{_html_table(['Institution', f'Start {value_noun}', f'End {value_noun}', 'Change'], rows)}"

    daily_chart = _line_chart_svg(dates, {inst: [daily[inst][d] for d in dates] for inst in institutions if inst in daily})

    daily_rows = [
        [_esc(d)] + [_money(daily.get(inst, {}).get(d)) for inst in institutions]
        for d in dates
    ]

    return f"""
    <div class="cards">
      <div class="card"><div class="label">Collective Starting {value_noun}</div><div class="value">{_money(collective_start)}</div></div>
      <div class="card"><div class="label">Collective Ending {value_noun}</div><div class="value">{_money(collective_end)}</div></div>
      <div class="card"><div class="label">Net Change</div><div class="value {change_class}">{_money(net_change)}</div></div>
    </div>

    <h3>{value_noun} Anchors <span class="empty">(the real captured statement figure each account's running total is built from)</span></h3>
    <div class="panel">
      {_html_table(["Institution", "Anchor Date", "Anchor Type", f"Anchor {value_noun}", "Extrapolated Backward?"], anchor_rows)}
      <p class="empty" style="margin-top:0.75rem">Anchor date is chosen as the real captured figure closest to (and at or before) the window's start date, so estimation error only covers the gap between that statement and the start date -- not the account's whole history.</p>
    </div>

    <h3>Month-by-Month {value_noun}</h3>
    <div class="panel">{monthly_tables}</div>

    <h3>Day-by-Day {value_noun}</h3>
    <div class="panel">{daily_chart}</div>
    <div class="panel" style="margin-top:1rem">
      {_html_table(["Date"] + institutions, daily_rows)}
    </div>
    """

def generate_period_balance_report(period: dict, credit_period: dict = None, credit_habits: dict = None) -> str:
    """Small standalone report scoped to one caller-chosen date window:
    checking/savings balances (compute_period_balances' output), plus --
    if given -- the same day-by-day treatment for credit card balance owed
    and a spending-habits breakdown (category mix, top merchants, monthly
    totals, recurring charges) for whatever was charged in that window.
    Kept as its own page (not a section bolted onto generate_html_report)
    since it's a different shape of question -- "what happened in this
    specific window" rather than "how does the account look overall."
    """
    start_date, end_date = period["start_date"], period["end_date"]
    cash_section = _render_balance_section(period, "Balance")
    credit_balance_section = _render_balance_section(credit_period, "Balance Owed") if credit_period else None

    habits_section = ""
    if credit_habits:
        cat_items = list(credit_habits.get("category_totals", {}).items())
        merchant_items = list(credit_habits.get("top_merchants", {}).items())
        monthly_spend = credit_habits.get("monthly_spend", {})
        monthly_rows = [[_esc(_fmt_month(m)), _money(monthly_spend[m])] for m in sorted(monthly_spend)]
        recurring_rows = [
            [_esc(r["merchant"]), r["months_seen"], _money(r["average_amount"]), _money(r["total_amount"])]
            for r in credit_habits.get("recurring_charges", [])[:20]
        ]
        habits_section = f"""
        <h2>Credit Card Spending Habits <span class="empty">(charges only -- payments toward the balance are excluded as transfers)</span></h2>
        <div class="panel">
          <p><strong>Total charged in this window:</strong> {_money(credit_habits.get('total_spend'))}</p>
        </div>
        <div class="grid-2" style="margin-top:1rem">
          <div>
            <h3>Spending by Category</h3>
            <div class="panel">{_bar_table(cat_items, max_items=len(cat_items) or 1)}</div>
          </div>
          <div>
            <h3>Top Merchants</h3>
            <div class="panel">{_bar_table(merchant_items)}</div>
          </div>
        </div>
        <div class="grid-2" style="margin-top:1rem">
          <div>
            <h3>Monthly Spend</h3>
            <div class="panel">{_html_table(["Month", "Spend"], monthly_rows)}</div>
          </div>
          <div>
            <h3>Likely Recurring Charges</h3>
            <div class="panel">{_html_table(["Merchant", "Months Seen", "Avg", "Total"], recurring_rows)}</div>
          </div>
        </div>
        """

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    return f"""<title>Balance Report: {_esc(start_date)} to {_esc(end_date)}</title>
<style>
  :root {{
    --bg: #0b0e14; --panel: #131722; --border: #232838; --text: #e6e9f0; --muted: #8b93a7;
    --accent: #5b8cff; --good: #3ecf8e; --bad: #ff6b6b; --warn: #f4b740;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    background: var(--bg); color: var(--text); font-family: -apple-system, Segoe UI, Roboto, sans-serif;
    margin: 0; padding: 2rem; line-height: 1.5;
  }}
  h1 {{ font-size: 1.6rem; margin-bottom: 0.25rem; }}
  h2 {{ font-size: 1.1rem; margin: 2.5rem 0 0.75rem; color: var(--accent); }}
  h3 {{ font-size: 0.95rem; margin: 1.5rem 0 0.5rem; color: var(--text); }}
  h4 {{ font-size: 0.85rem; margin: 1rem 0 0.4rem; color: var(--muted); }}
  .subtitle {{ color: var(--muted); margin-bottom: 2rem; font-size: 0.9rem; }}
  .cards {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 1rem; }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 1rem 1.25rem; }}
  .card .label {{ color: var(--muted); font-size: 0.8rem; text-transform: uppercase; letter-spacing: 0.04em; }}
  .card .value {{ font-size: 1.5rem; font-weight: 600; margin-top: 0.25rem; }}
  .good {{ color: var(--good); }} .bad {{ color: var(--bad); }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
  th, td {{ text-align: left; padding: 0.5rem 0.75rem; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-weight: 500; font-size: 0.78rem; text-transform: uppercase; }}
  td:not(:first-child), th:not(:first-child) {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .panel {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 1.25rem; overflow-x: auto; }}
  .empty {{ color: var(--muted); font-style: italic; }}
  .bar-chart {{ display: flex; flex-direction: column; gap: 0.5rem; }}
  .bar-row {{ display: grid; grid-template-columns: 160px 1fr 100px; align-items: center; gap: 0.75rem; font-size: 0.85rem; }}
  .bar-label {{ color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .bar-track {{ background: var(--border); border-radius: 4px; height: 10px; overflow: hidden; }}
  .bar-fill {{ background: var(--accent); height: 100%; border-radius: 4px; }}
  .bar-value {{ text-align: right; font-variant-numeric: tabular-nums; color: var(--muted); }}
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1.5rem; }}
  @media (max-width: 800px) {{ .grid-2 {{ grid-template-columns: 1fr; }} }}
  .line-chart {{ width: 100%; height: auto; display: block; }}
  .chart-grid {{ stroke: var(--border); stroke-width: 1; }}
  .chart-zero {{ stroke: var(--muted); stroke-width: 1; stroke-dasharray: 3 3; }}
  .chart-axis-label {{ fill: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }}
  .chart-legend {{ display: flex; flex-wrap: wrap; gap: 0.25rem 1rem; margin-bottom: 0.75rem; font-size: 0.82rem; color: var(--muted); }}
  .chart-legend-item {{ display: inline-flex; align-items: center; gap: 0.4rem; }}
  .chart-legend-swatch {{ width: 10px; height: 10px; border-radius: 2px; display: inline-block; }}
</style>
<body>
  <h1>Balance Report</h1>
  <div class="subtitle">{_esc(start_date)} to {_esc(end_date)} &middot; generated {generated_at}</div>

  <h2>Checking / Savings</h2>
  {cash_section}

  {f'<h2>Credit Card Balance Owed</h2>{credit_balance_section}' if credit_balance_section else ''}

  {habits_section}
</body>
"""

def generate_ai_category_report(ai_summary: dict) -> str:
    """Small standalone report for the opt-in Gemini categorization script
    (finance_analyzer/ai_categorize.py): category totals/trend and top
    merchants under the AI-assigned categories, plus a "what changed" table
    against the deterministic categories. `ai_summary` is the dict shape
    built by categorize_ai.py (see that script) -- already _json_safe'd.
    """
    months = sorted(ai_summary.get("category_spending_by_month", {}).keys())
    category_by_month = ai_summary["category_spending_by_month"]
    category_items = list(ai_summary.get("category_totals_all_time", {}).items())
    top_categories = [c for c, _ in category_items[:7]]
    category_trend_chart = _line_chart_svg(
        months,
        {cat: [round(category_by_month.get(m, {}).get(cat, 0.0), 2) for m in months] for cat in top_categories},
    )

    merchant_items = list(ai_summary.get("top_spending_merchants", {}).items())
    recurring_rows = [
        [_esc(r["merchant"]), r["months_seen"], _money(r["average_amount"]), _money(r["total_amount"])]
        for r in ai_summary.get("likely_recurring_charges", [])[:20]
    ]

    changes = ai_summary.get("category_changes", [])
    change_rows = [
        [_esc(c["merchant"]), _esc(c["old_category"]), _esc(c["new_category"]), c["transaction_count"], _money(c["total_amount"])]
        for c in changes
    ]

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    return f"""<title>AI-Assisted Category Report</title>
<style>
  :root {{
    --bg: #0b0e14; --panel: #131722; --border: #232838; --text: #e6e9f0; --muted: #8b93a7;
    --accent: #5b8cff; --good: #3ecf8e; --bad: #ff6b6b; --warn: #f4b740;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    background: var(--bg); color: var(--text); font-family: -apple-system, Segoe UI, Roboto, sans-serif;
    margin: 0; padding: 2rem; line-height: 1.5;
  }}
  h1 {{ font-size: 1.6rem; margin-bottom: 0.25rem; }}
  h2 {{ font-size: 1.1rem; margin: 2.5rem 0 0.75rem; color: var(--accent); }}
  .subtitle {{ color: var(--muted); margin-bottom: 2rem; font-size: 0.9rem; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
  th, td {{ text-align: left; padding: 0.5rem 0.75rem; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-weight: 500; font-size: 0.78rem; text-transform: uppercase; }}
  td:not(:first-child), th:not(:first-child) {{ text-align: right; font-variant-numeric: tabular-nums; }}
  td:nth-child(2), th:nth-child(2), td:nth-child(3), th:nth-child(3) {{ text-align: left; }}
  .panel {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 1.25rem; overflow-x: auto; }}
  .empty {{ color: var(--muted); font-style: italic; }}
  .bar-chart {{ display: flex; flex-direction: column; gap: 0.5rem; }}
  .bar-row {{ display: grid; grid-template-columns: 160px 1fr 100px; align-items: center; gap: 0.75rem; font-size: 0.85rem; }}
  .bar-label {{ color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .bar-track {{ background: var(--border); border-radius: 4px; height: 10px; overflow: hidden; }}
  .bar-fill {{ background: var(--accent); height: 100%; border-radius: 4px; }}
  .bar-value {{ text-align: right; font-variant-numeric: tabular-nums; color: var(--muted); }}
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1.5rem; }}
  @media (max-width: 800px) {{ .grid-2 {{ grid-template-columns: 1fr; }} }}
  .line-chart {{ width: 100%; height: auto; display: block; }}
  .chart-grid {{ stroke: var(--border); stroke-width: 1; }}
  .chart-axis-label {{ fill: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }}
  .chart-legend {{ display: flex; flex-wrap: wrap; gap: 0.25rem 1rem; margin-bottom: 0.75rem; font-size: 0.82rem; color: var(--muted); }}
  .chart-legend-item {{ display: inline-flex; align-items: center; gap: 0.4rem; }}
  .chart-legend-swatch {{ width: 10px; height: 10px; border-radius: 2px; display: inline-block; }}
</style>
<body>
  <h1>AI-Assisted Category Report</h1>
  <div class="subtitle">
    Categories re-evaluated by Gemini over already-redacted merchant/memo text &middot; generated {generated_at}
  </div>

  <h2>Spending by Category (all time, AI-assigned)</h2>
  <div class="panel">{_bar_table(category_items, max_items=len(category_items) or 1)}</div>

  <h2>Category Spend Trend <span class="empty">(top {len(top_categories)} categories, month over month)</span></h2>
  <div class="panel">{category_trend_chart}</div>

  <h2>Top Merchants</h2>
  <div class="panel">{_bar_table(merchant_items)}</div>

  <h2>Likely Recurring Charges</h2>
  <div class="panel">{_html_table(["Merchant", "Months Seen", "Avg", "Total"], recurring_rows)}</div>

  <h2>What Changed <span class="empty">(merchants where AI disagreed with the deterministic category rules)</span></h2>
  <div class="panel">{_html_table(["Merchant", "Deterministic Category", "AI Category", "Transactions", "Total Amount"], change_rows)}</div>
</body>
"""
