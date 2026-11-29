"""
Aggregate metrics computed over the already-parsed, already-filtered
transaction ledger: category totals, recurring-charge detection, credit
card balance alerts, and cross-source deduplication.
"""

from datetime import datetime, timedelta

import pandas as pd

def mtimes_look_bulk_copied(mtimes: list, cluster_window_hours: float = 24, cluster_fraction: float = 0.5) -> bool:
    """True if a large fraction of the given file mtimes (epoch seconds)
    sit within one short time window of each other -- the signature of an
    entire folder being copied/restored/re-downloaded in one sitting,
    rather than each statement being saved individually as it became
    available over months or years.

    Exists because compute_stale_accounts' statement_observations fallback
    (see its own docstring) treats a source file's mtime as evidence the
    account was "current" as of roughly that date. That's a reasonable
    proxy when files accumulate naturally, but a bulk copy resets every
    file's mtime to the same day regardless of what period it actually
    covers -- e.g. re-downloading a whole statement history onto a new
    machine makes a checking account's LAST REAL activity being months ago
    invisible, because some zero-transaction statement file from years
    back now has a mtime of "today" too. When this returns True, callers
    should not trust mtime as a currentness signal for this run.
    """
    if len(mtimes) < 4:
        return False
    mtimes = sorted(mtimes)
    window_seconds = cluster_window_hours * 3600
    best_cluster_size = 0
    left = 0
    for right in range(len(mtimes)):
        while mtimes[right] - mtimes[left] > window_seconds:
            left += 1
        best_cluster_size = max(best_cluster_size, right - left + 1)
    return (best_cluster_size / len(mtimes)) >= cluster_fraction

def compute_stale_accounts(dedup_master: pd.DataFrame, investment_value_observations: list, thresholds: dict, as_of=None, statement_observations: list = None) -> list:
    """Flags every account whose most recent KNOWN activity is older than
    its account-type threshold (STALE_ACCOUNT_THRESHOLD_DAYS in config.py)
    -- the "did I forget to drop in a statement" check.

    "Known activity" is the later of two signals, not just transaction
    dates: a transfer-only recent statement still counts (dedup_master's
    last row Date), AND a statement that was found and had its
    opening/closing balance read but produced zero transaction ROWS --
    e.g. a real statement covering a period with no activity at all --
    also counts, via `statement_observations` (each a dict with
    account_alias/account_type/statement_date, built by cli.py from
    opening_balance_observations/closing_balance_observations using the
    source file's own mtime as the as-of date). Without folding that
    second signal in, an account that's genuinely current but simply had
    a quiet month gets falsely flagged just because no transaction row
    exists to read a recent Date off of -- this was flagged as a false
    positive on real data (a checking account with a real statement on
    file but a zero-transaction period).

    Investment accounts have no transaction rows at all (see parse.py),
    so they're judged by the latest as_of_date across
    investment_value_observations instead -- unaffected by any of the
    above.

    Returns a list of dicts sorted by days_stale descending (worst
    first), each: account_alias, account_type, last_activity_date,
    days_stale, threshold_days."""
    as_of = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.now().normalize()
    stale = []

    last_activity = {}
    if not dedup_master.empty:
        txn_last = dedup_master.groupby(['Account_Alias', 'Account_Type'])['Date'].max()
        for (alias, acct_type), last_date in txn_last.items():
            if pd.isna(last_date):
                continue
            last_activity[(alias, acct_type)] = pd.Timestamp(last_date).normalize()

    for obs in (statement_observations or []):
        alias = obs.get("account_alias")
        acct_type = obs.get("account_type")
        stmt_date = obs.get("statement_date")
        if alias is None or acct_type is None or stmt_date is None:
            continue
        stmt_ts = pd.Timestamp(stmt_date).normalize()
        key = (alias, acct_type)
        if key not in last_activity or stmt_ts > last_activity[key]:
            last_activity[key] = stmt_ts

    for (alias, acct_type), last_date in last_activity.items():
        threshold = thresholds.get(acct_type)
        if threshold is None:
            continue
        days_stale = (as_of - last_date).days
        if days_stale > threshold:
            stale.append({
                "account_alias": alias,
                "account_type": acct_type,
                "last_activity_date": last_date.date().isoformat(),
                "days_stale": int(days_stale),
                "threshold_days": threshold,
            })

    investment_threshold = thresholds.get("investment")
    if investment_threshold is not None:
        latest_by_alias = {}
        for obs in (investment_value_observations or []):
            alias = obs.get("account_alias")
            as_of_date = obs.get("as_of_date")
            if alias is None or as_of_date is None:
                continue
            if alias not in latest_by_alias or as_of_date > latest_by_alias[alias]:
                latest_by_alias[alias] = as_of_date
        for alias, last_date_str in latest_by_alias.items():
            days_stale = (as_of - pd.Timestamp(last_date_str)).days
            if days_stale > investment_threshold:
                stale.append({
                    "account_alias": alias,
                    "account_type": "investment",
                    "last_activity_date": last_date_str,
                    "days_stale": int(days_stale),
                    "threshold_days": investment_threshold,
                })

    return sorted(stale, key=lambda r: r["days_stale"], reverse=True)

def compute_category_totals_all_time(filtered: pd.DataFrame) -> dict:
    """category_spending_by_month has this per month already; this is the
    same data summed across the whole date range, since "which categories
    dominate overall" otherwise requires manually summing every month."""
    totals = filtered[filtered['Amount'] < 0].groupby('Category')['Amount'].sum().abs().sort_values(ascending=False)
    return {k: round(v, 2) for k, v in totals.items()}

def get_statement_anchor_dates(cash: pd.DataFrame, closing_balance_observations: list) -> list:
    """Real statement-close dates for the accounts in `cash`, drawn from
    closing_balance_observations and matched to each Source_File's last
    transaction date -- the exact same anchor points
    compute_reconciled_balance_series snaps its own running balance to.
    Used so a "how much of the current balance is normal, not-yet-due
    float" check can compare against the account's real billing-cycle
    boundary instead of assuming statements close on the calendar
    month's last day (they usually don't)."""
    if cash.empty:
        return []
    file_bounds = cash.groupby(['Institution', 'Source_File'])['Date'].agg(['min', 'max'])
    dates = []
    for obs in (closing_balance_observations or []):
        key = (obs['institution'], obs['source_file'])
        if key not in file_bounds.index:
            continue
        dates.append(pd.Timestamp(file_bounds.loc[key, 'max']).normalize())
    return sorted(set(dates))

def compute_credit_card_balance_alerts(daily_liabilities: dict, daily_charges: dict, anchor_dates: list, daily_interest_charged: dict = None, tolerance: float = 50.0) -> list:
    """Flags months where a card carried a balance into a new billing
    cycle, evaluated anchor-to-anchor at real statement-close dates
    (anchor_dates) instead of calendar months.

    Primary signal: `daily_interest_charged` -- the statement's OWN
    "Interest Charged On ..." line, when present for a cycle. This is
    the bank's own authoritative disclosure of whether a balance was
    carried; it isn't an estimate. Interest charged > $0 this cycle is
    definitive proof of carried debt; exactly $0 (the line was present
    AND read as zero) is definitive proof there wasn't any, and settles
    the question outright regardless of what the balance arithmetic
    below might otherwise suggest.

    Fallback signal, only for a cycle where no interest-charged line
    was found at all (e.g. a CSV-only export that doesn't carry
    statement summary lines): `balance_at_anchor - charges_made_since_
    the_PRIOR_anchor` is the portion of that closing balance NOT
    explained by that cycle's own spending. This is only an estimate --
    it has no visibility into the few days between a file's last listed
    transaction (this function's proxy for the statement's true closing
    date) and the real close -- so it's marked `"confirmed": False` and
    labeled "(Unconfirmed)", distinct from the interest-charged branch's
    `"confirmed": True`. Measured against this dataset's own BofA Credit
    Card history, where the interest-charged line is available for 82
    of 84 evaluated cycles and reads exactly $0.00 every time, this
    fallback produced false positives the confirmed branch doesn't --
    it's kept only because SOME signal is better than none for cycles
    the confirmed branch can't reach, not because it's trusted equally.

    The first anchor reached has no prior anchor to measure against and
    is skipped -- there's no history yet to judge it against. Calendar
    months are just the reporting granularity carried over from the
    rest of the dashboard: each month-end snapshot is judged against
    whichever real anchor was most recently reached as of that
    snapshot. `tolerance` (fallback branch only) absorbs small pending
    fees/rounding so those alone don't trip the alert.

    This replaces the old BofA-only running `charges - payments` tally,
    which never re-anchored to a real statement balance so a missed or
    misclassified payment would drift the estimate further off every
    month it went unnoticed, and disagreed with the reconciled Liabilities
    chart it sat right next to on the dashboard. It also replaces an
    earlier calendar-month-multiple version, and then a pure balance-
    arithmetic anchor-to-anchor version, both of which over-flagged
    relative to what this dataset's own interest-charged disclosures
    prove actually happened."""
    if not daily_liabilities:
        return []

    anchors = sorted(set(pd.Timestamp(a).normalize() for a in anchor_dates or []))
    if len(anchors) < 2:
        return []
    daily_interest_charged = daily_interest_charged or {}

    # For every real anchor after the first: None (confirmed clean, or
    # nothing to flag) or (status, confirmed, amount).
    anchor_verdict = {}
    for prev_anchor, this_anchor in zip(anchors, anchors[1:]):
        this_anchor_str = this_anchor.date().isoformat()
        if this_anchor_str not in daily_liabilities:
            continue

        if this_anchor_str in daily_interest_charged:
            interest = daily_interest_charged[this_anchor_str]
            anchor_verdict[this_anchor] = (
                ("Possible Unpaid Balance", True, round(interest, 2)) if interest > 0.01 else None
            )
            continue

        balance_at_anchor = daily_liabilities[this_anchor_str]
        charges_this_cycle = sum(
            v for d_str, v in daily_charges.items()
            if prev_anchor < pd.Timestamp(d_str) <= this_anchor
        )
        carried_over = balance_at_anchor - charges_this_cycle
        anchor_verdict[this_anchor] = (
            ("Possible Unpaid Balance (Unconfirmed)", False, round(carried_over, 2))
            if carried_over > tolerance else None
        )

    if not anchor_verdict:
        return []
    evaluated_anchors = sorted(anchor_verdict.keys())

    # Month-end snapshot: the last date with any data in each calendar
    # month, same granularity the dashboard/report table already uses.
    month_end_dates = {}
    for d in sorted(daily_liabilities.keys()):
        month_end_dates[d[:7]] = d

    alerts = []
    for month, snap_date_str in sorted(month_end_dates.items()):
        snap_date = pd.Timestamp(snap_date_str)
        applicable = [a for a in evaluated_anchors if a <= snap_date]
        if not applicable:
            # No real statement has closed and been evaluated yet as of
            # this snapshot -- nothing to judge the balance against.
            continue
        verdict = anchor_verdict[applicable[-1]]
        if verdict is None:
            continue
        status, confirmed, amount = verdict
        entry = {
            "month": month,
            "status": status,
            "confirmed": confirmed,
            "cumulative_unpaid_balance": round(daily_liabilities[snap_date_str], 2),
            "interest_charged": amount if confirmed else None,
            "carried_over_from_prior_cycle": None if confirmed else amount,
        }
        alerts.append(entry)
    return alerts

def detect_recurring_charges(filtered: pd.DataFrame, min_months: int = 3, max_coeff_variation: float = 0.10) -> list:
    """Flags merchants billed on a regular cadence across several
    distinct months as likely subscriptions/recurring bills, so they show
    up directly in the summary instead of requiring a manual scan of the
    ledger. Purely additive -- does not change Category.

    Two distinct patterns both count as "recurring," distinguished by
    `amount_pattern`:
      "fixed"    -- amount stays near-constant (coefficient of variation
                    <= max_coeff_variation), like most subscriptions.
      "variable" -- amount genuinely varies (fails that CV check) but the
                    merchant still bills on a real monthly/annual cadence
                    -- utility bills, HOA dues, anything usage-based or
                    subject to periodic rate increases/special
                    assessments. A CV-only check silently drops these:
                    they're just as "recurring" as a subscription in the
                    everyday sense (a real bill arriving on a real
                    schedule), the amount just isn't constant. Requiring
                    a genuine monthly/annual cadence here (not "irregular")
                    keeps this from also catching merchants that are
                    simply visited often at random amounts and intervals
                    (e.g. a coffee shop), which have no real cadence to
                    detect.

    Each entry also carries a month-by-month amount breakdown and a
    first-vs-latest comparison, so a subscription quietly creeping up in
    price is visible instead of hidden inside a single averaged
    total_amount.

    Also classifies billing cadence (monthly/annual/irregular, from the
    median gap in days between occurrences) and whether the merchant is
    still `is_active` -- monthly cadence within the last 6 months, annual
    within the last 2 years, irregular treated like monthly (conservative:
    nothing in that bucket should silently disappear). The returned list
    is sorted active-first, then by total_amount descending within each
    group, so a merchant that's stopped recurring sinks to the bottom
    instead of crowding out ones still actually costing money."""
    recurring = []
    spend = filtered[(filtered['Amount'] < 0) & (filtered['Clean_Merchant'] != "Unknown")]
    now = pd.Timestamp.now()
    for merchant, grp in spend.groupby('Clean_Merchant'):
        months_seen = grp['Month_Year'].nunique()
        if months_seen < min_months:
            continue
        amounts = grp['Amount'].abs()
        mean_amt = amounts.mean()
        if mean_amt <= 0:
            continue

        dates_sorted = grp['Date'].sort_values()
        last_occurrence_date = dates_sorted.iloc[-1]
        gaps = dates_sorted.diff().dt.days.dropna()
        median_gap = gaps.median() if not gaps.empty else None
        if median_gap is not None and 25 <= median_gap <= 35:
            cadence = "monthly"
        elif median_gap is not None and 350 <= median_gap <= 380:
            cadence = "annual"
        else:
            cadence = "irregular"

        coeff_of_variation = amounts.std(ddof=0) / mean_amt if mean_amt else 0
        if coeff_of_variation <= max_coeff_variation:
            amount_pattern = "fixed"
        elif cadence in ("monthly", "annual"):
            amount_pattern = "variable"
        else:
            continue

        monthly = grp.groupby('Month_Year')['Amount'].sum().abs().sort_index()
        first_amount = round(float(monthly.iloc[0]), 2)
        latest_amount = round(float(monthly.iloc[-1]), 2)
        pct_change = round(100 * (latest_amount - first_amount) / first_amount, 1) if first_amount else 0.0

        days_since_last = (now - last_occurrence_date).days
        # irregular is treated like monthly (6-month window) --
        # conservative default, nothing in that bucket should silently
        # disappear just because its cadence couldn't be classified.
        is_active = days_since_last <= 730 if cadence == "annual" else days_since_last <= 183

        recurring.append({
            "merchant": merchant,
            "months_seen": int(months_seen),
            "average_amount": round(mean_amt, 2),
            "total_amount": round(amounts.sum(), 2),
            "first_amount": first_amount,
            "latest_amount": latest_amount,
            "pct_change_first_to_latest": pct_change,
            "monthly_amounts": {m: round(float(v), 2) for m, v in monthly.items()},
            "cadence": cadence,
            "amount_pattern": amount_pattern,
            "last_occurrence_date": last_occurrence_date.date().isoformat(),
            "is_active": is_active,
        })
    recurring.sort(key=lambda r: (not r["is_active"], -r["total_amount"]))
    return recurring

def compute_financial_health_score(monthly_cash_flow: dict, collective_balance_by_month: dict, collective_liabilities_by_month: dict, cc_charges_by_month: dict, investment_value_total: float = 0.0, trailing_months: int = 6) -> dict:
    """A single composite health score (0-100) built entirely from data
    already computed elsewhere in this pipeline -- no budget or manual
    input required. Four equally-weighted components, each independently
    exposed alongside the overall score so it's auditable rather than a
    black box:

      savings_rate    -- average savings_rate_pct over the trailing
                          window. A 0% average (breakeven) maps to 50, a
                          steady +50% maps to 100, -50% maps to 0.
      emergency_fund   -- months the latest collective checking/savings
                          balance PLUS investment_value_total would cover
                          at the trailing average monthly expense. 6+
                          months (the common rule-of-thumb target) maps
                          to 100. Investment balances (Fidelity/
                          Robinhood/etc, see compute_investment_balances)
                          are included here deliberately -- a brokerage
                          balance typically settles to cash within a
                          couple of days, which is liquid enough to count
                          as real emergency-fund coverage, unlike a
                          retirement account with withdrawal penalties.
      debt_load        -- credit card balance owed, expressed in months
                          of typical recent card spending (a coarser,
                          calendar-month-based approximation of the same
                          idea compute_credit_card_balance_alerts checks
                          precisely against real statement-anchor dates).
                          ~1 month is normal statement float and maps to
                          100; 5+ months maps to 0.
      spend_stability  -- coefficient of variation of monthly expense
                          over the trailing window. A household whose
                          spending swings wildly month to month is harder
                          to plan around than one with steady outflow,
                          even at the same average level.

    Only months with actual data contribute -- a dataset with less than
    `trailing_months` of history still scores off whatever's there rather
    than requiring a full window or padding with zeros.
    """
    months = sorted(monthly_cash_flow.keys())
    if not months:
        return {"overall_score": None, "label": "Not enough data", "components": {}, "trailing_months": []}
    trailing = months[-trailing_months:]

    savings_rates = [monthly_cash_flow[m]["savings_rate_pct"] for m in trailing if monthly_cash_flow[m]["savings_rate_pct"] is not None]
    avg_savings_rate = sum(savings_rates) / len(savings_rates) if savings_rates else 0.0
    savings_rate_score = max(0.0, min(100.0, avg_savings_rate + 50))

    outflows = [monthly_cash_flow[m]["outflow"] for m in trailing]
    avg_monthly_expense = sum(outflows) / len(outflows) if outflows else 0.0
    latest_balance = collective_balance_by_month[max(collective_balance_by_month)] if collective_balance_by_month else 0.0
    liquid_assets = latest_balance + investment_value_total
    months_covered = (liquid_assets / avg_monthly_expense) if avg_monthly_expense > 0 else 0.0
    emergency_fund_score = max(0.0, min(100.0, (months_covered / 6.0) * 100))

    if collective_liabilities_by_month:
        latest_liab_month = max(collective_liabilities_by_month)
        latest_liability = collective_liabilities_by_month[latest_liab_month]
        recent_charges = [cc_charges_by_month.get(m, 0.0) for m in sorted(collective_liabilities_by_month)[-3:]]
        typical_charge = sum(recent_charges) / len(recent_charges) if recent_charges else 0.0
        months_of_debt = (latest_liability / typical_charge) if typical_charge > 0 else 0.0
    else:
        months_of_debt = 0.0
    # 1 month of float is normal (100); each additional month above that
    # costs 25 points, reaching 0 by ~5 months owed.
    debt_load_score = max(0.0, min(100.0, 100 - max(0.0, months_of_debt - 1) * 25))

    mean_outflow = sum(outflows) / len(outflows) if outflows else 0.0
    if len(outflows) >= 2 and mean_outflow > 0:
        variance = sum((x - mean_outflow) ** 2 for x in outflows) / len(outflows)
        coeff_of_variation = (variance ** 0.5) / mean_outflow
    else:
        coeff_of_variation = 0.0
    spend_stability_score = max(0.0, min(100.0, 100 - coeff_of_variation * 100))

    components = {
        "savings_rate": {"score": round(savings_rate_score, 1), "avg_savings_rate_pct": round(avg_savings_rate, 1)},
        "emergency_fund": {"score": round(emergency_fund_score, 1), "months_covered": round(months_covered, 2)},
        "debt_load": {"score": round(debt_load_score, 1), "months_of_typical_charges_owed": round(months_of_debt, 2)},
        "spend_stability": {"score": round(spend_stability_score, 1), "coefficient_of_variation": round(coeff_of_variation, 3)},
    }
    overall = round(sum(c["score"] for c in components.values()) / len(components), 1)

    if overall >= 80:
        label = "Excellent"
    elif overall >= 60:
        label = "Good"
    elif overall >= 40:
        label = "Fair"
    else:
        label = "Needs Attention"

    return {"overall_score": overall, "label": label, "components": components, "trailing_months": trailing}

def compute_starting_balances(master: pd.DataFrame, opening_balance_observations: list, closing_balance_observations: list = None) -> dict:
    """For each checking/savings institution: the account balance just
    before its earliest kept transaction, and the account's actual balance
    as of its latest kept transaction -- both taken from "Beginning
    Balance"/"Previous Balance" and "Ending Balance"/"New Balance"
    statement summary lines captured during parsing (see
    extract_opening_balance/extract_closing_balance in parse.py; this is
    text that was already being discarded as non-transactional, just not
    read for its number before now), matched to whichever source file
    contains that institution's chronologically-earliest/latest
    transaction respectively.

    The current balance is reported two ways when both are available:
    `actual_current_balance`, read directly off the latest statement, and
    `estimated_current_balance`, computed by summing every transaction
    since the starting balance. They should roughly agree; a large gap
    between them is itself a useful signal that a transaction is missing
    or miscategorized somewhere in between, rather than something to
    silently average away.

    An institution with neither a captured starting nor ending balance is
    left out of the result entirely -- there's no reliable way to guess
    either otherwise, and treating "no data" as "started at $0" is exactly
    the wrong assumption this exists to avoid.

    `master` should include internal transfers (unlike the `filtered`
    frame used for income/expense analysis) since a transfer still moves
    real money into or out of the account and has to count toward its
    balance; pass a deduplicated frame to avoid double-counting a
    transaction that was captured in both a CSV export and a PDF statement.
    """
    cash = master[master['Account_Type'].isin(['checking', 'savings'])]
    if cash.empty:
        return {}

    # Grouped by Account_Alias, not Institution -- two accounts of the same
    # institution+type (e.g. two Chase Checking accounts) would otherwise
    # silently collapse into one balance here. `master` must already carry
    # Account_Alias (minted in cli.py's run_pipeline before this is called)
    # for this to disambiguate correctly.
    by_inst = cash.sort_values('Date').groupby('Account_Alias')
    earliest = by_inst.first()
    latest = by_inst.last()

    # opening/closing_balance_observations are still keyed by (institution,
    # source_file) -- Account_Alias isn't known at parse time, only after
    # cli.py mints it -- but source_file uniquely identifies which real
    # account an observation belongs to regardless, so matching srow/erow's
    # own Source_File (looked up via the alias-grouped frame) against the
    # observation's (institution, source_file) still resolves to the right
    # observation even when two accounts share an institution name.
    opening_by_key = {}
    for obs in (opening_balance_observations or []):
        key = (obs['institution'], obs['source_file'])
        opening_by_key.setdefault(key, obs['balance'])

    closing_by_key = {}
    for obs in (closing_balance_observations or []):
        closing_by_key[(obs['institution'], obs['source_file'])] = obs['balance']

    result = {}
    for inst in earliest.index:
        srow = earliest.loc[inst]
        erow = latest.loc[inst]
        starting_balance = opening_by_key.get((srow['Institution'], srow['Source_File']))
        actual_current = closing_by_key.get((erow['Institution'], erow['Source_File']))
        if starting_balance is None and actual_current is None:
            continue

        entry = {}
        if starting_balance is not None:
            net_flow_since = cash[(cash['Account_Alias'] == inst) & (cash['Date'] >= srow['Date'])]['Amount'].sum()
            entry.update({
                "starting_balance": round(starting_balance, 2),
                "as_of_date": srow['Date'].date().isoformat(),
                "source_file": srow['Source_File'],
                "estimated_current_balance": round(starting_balance + net_flow_since, 2),
            })
        if actual_current is not None:
            entry.update({
                "actual_current_balance": round(actual_current, 2),
                "actual_current_balance_as_of": erow['Date'].date().isoformat(),
            })
        result[inst] = entry
    return result

def compute_investment_balances(investment_value_observations: list) -> dict:
    """Latest captured value per investment/brokerage institution, PLUS
    (when available) a starting value/date -- the account-balances table's
    investment rows analog of compute_starting_balances' starting_balance/
    as_of_date for bank accounts. Unlike compute_starting_balances, this
    never reconstructs or estimates anything from transaction activity --
    individual buy/sell/dividend line items are deliberately never parsed
    for this account type (see parse.py), so each entry here is simply
    whatever total value a statement itself reported, kept as-is. Only the
    most recent `as_of_date` per institution is kept for `value` (when
    more than one statement was uploaded for the same account); the
    starting value/date use the OPPOSITE (earliest) direction, and are
    only present when at least one observation carries an
    opening_balance/period_start_date (i.e. came from a PDF whose own
    "Beginning Portfolio Value" line matched -- see
    extract_investment_opening_value in parse.py; a CSV-export investment
    observation never has these, so an institution with only CSV data
    simply won't get a starting value)."""
    result = {}
    for obs in (investment_value_observations or []):
        # Account_Alias, not raw institution -- two accounts of the same
        # institution (e.g. two Fidelity Brokerage accounts) would
        # otherwise silently collapse into one entry here. Minted in
        # cli.py's run_pipeline before this is called.
        inst = obs['account_alias']
        entry = result.setdefault(inst, {})
        if 'as_of_date' not in entry or obs['as_of_date'] > entry['as_of_date']:
            entry['value'] = round(obs['balance'], 2)
            entry['as_of_date'] = obs['as_of_date']
        opening = obs.get('opening_balance')
        period_start = obs.get('period_start_date')
        if opening is not None and period_start is not None:
            if 'starting_as_of_date' not in entry or period_start < entry['starting_as_of_date']:
                entry['starting_value'] = round(opening, 2)
                entry['starting_as_of_date'] = period_start
    return result

def compute_investment_balance_series(investment_value_observations: list) -> dict:
    """Per-institution, per-month investment value, built directly from
    each statement's own printed Ending Portfolio Value (and, for the
    earliest statement seen, its Beginning Portfolio Value) -- never
    estimated or interpolated, same "trust the statement" principle as
    compute_investment_balances. Unlike that function (which only keeps
    the single latest value per institution, for today's net worth), this
    keeps every month a statement was captured for, so the caller can
    chart investment value over time the same way collective_balance_by_
    month already does for cash.

    Keyed {institution: {"YYYY-MM": value}} rather than pre-summed into a
    collective total -- the caller (the Dashboard chart) already forward-
    fills gaps between statements per line the same way it does for the
    cash Balance/Liabilities lines, and forward-filling must happen PER
    INSTITUTION before summing, or a gap in just one account would
    understate the collective total for that month instead of carrying
    its last known value forward."""
    by_institution: dict = {}
    for obs in (investment_value_observations or []):
        as_of = obs.get('as_of_date')
        if not as_of:
            continue
        inst = obs['account_alias']
        series = by_institution.setdefault(inst, {})
        series[as_of[:7]] = round(obs['balance'], 2)
        # A statement's own "Beginning Portfolio Value" is really the
        # PRIOR month's closing value (the period starts on the 1st, so
        # the day before it -- the prior month's last day -- is what that
        # figure describes). Backfilling it there, only when that month
        # isn't already captured by its own statement, fills exactly the
        # gap months you'd otherwise be missing when you don't have every
        # month's statement.
        period_start = obs.get('period_start_date')
        opening = obs.get('opening_balance')
        if period_start and opening is not None:
            try:
                prior_month = (datetime.fromisoformat(period_start) - timedelta(days=1)).date().isoformat()[:7]
            except ValueError:
                prior_month = None
            if prior_month and prior_month not in series:
                series[prior_month] = round(opening, 2)
    return by_institution

def compute_period_balances(cash: pd.DataFrame, opening_balance_observations: list, closing_balance_observations: list, start_date, end_date, invert_sign: bool = False) -> dict:
    """Day-by-day (and month-start/month-end) running balance for every
    institution in `cash` plus their sum ("Collective"), restricted to a
    caller-chosen [start_date, end_date] window.

    `invert_sign=True` is for credit cards: a charge is a NEGATIVE Amount
    in this codebase's convention (same as a checking-account debit), but
    a charge should INCREASE a credit card's balance owed, not decrease
    it -- the opposite of what a checking account's running balance does
    with the same signed delta. The captured opening/closing balance
    observations don't need inverting themselves (a card statement's
    "Previous/New Balance" is already printed as a positive amount owed),
    only the day-to-day transaction deltas applied on top of that anchor.

    Each institution is anchored to whichever REAL captured balance
    (opening or closing, from any statement) sits at-or-before start_date
    and is closest to it -- not the account's very first known balance --
    so estimation error only has to cover the gap between that nearby
    statement and start_date, instead of accumulating over the account's
    entire history. An opening balance is the balance immediately BEFORE
    that statement's first transaction; a closing balance is the balance
    immediately AFTER its last transaction -- both are attached to the
    real transaction-boundary date of the statement they came from (not
    the statement's own filename date) so "closest to start_date" is
    measured against when the money actually moved.

    If an institution has no anchor at or before start_date (the window
    starts before any captured balance for that account), the earliest
    available anchor is used instead and the result is flagged
    `extrapolated_backward` -- still shown, but the caller should treat it
    as a rougher estimate than the normal case.

    `cash` should be `master` filtered to Account_Type in
    ('checking', 'savings') -- internal transfers must stay IN (a transfer
    still moves real money) and the frame should already be deduplicated
    across CSV/PDF overlap, same requirements as compute_starting_balances.
    """
    start_date = pd.Timestamp(start_date).normalize()
    end_date = pd.Timestamp(end_date).normalize()

    file_bounds = cash.groupby(['Institution', 'Source_File'])['Date'].agg(['min', 'max'])

    anchors_by_inst = {}
    for obs in (opening_balance_observations or []):
        key = (obs['institution'], obs['source_file'])
        if key not in file_bounds.index:
            continue
        anchor_date = file_bounds.loc[key, 'min'] - pd.Timedelta(days=1)
        anchors_by_inst.setdefault(obs['institution'], []).append((anchor_date, obs['balance'], False))
    for obs in (closing_balance_observations or []):
        key = (obs['institution'], obs['source_file'])
        if key not in file_bounds.index:
            continue
        anchor_date = file_bounds.loc[key, 'max']
        anchors_by_inst.setdefault(obs['institution'], []).append((anchor_date, obs['balance'], True))

    window_dates = pd.date_range(start_date, end_date, freq='D')
    daily_balances = {}
    period_opening_balance = {}
    anchor_meta = {}

    for inst in sorted(cash['Institution'].unique()):
        inst_anchors = anchors_by_inst.get(inst, [])
        if not inst_anchors:
            continue
        candidates = [a for a in inst_anchors if a[0] <= start_date]
        extrapolated = not candidates
        anchor_date, anchor_balance, is_closing = (
            max(candidates, key=lambda a: a[0]) if candidates
            else min(inst_anchors, key=lambda a: a[0])
        )

        inst_txns = cash[cash['Institution'] == inst]
        daily_net = inst_txns.groupby(inst_txns['Date'].dt.normalize())['Amount'].sum()
        if invert_sign:
            daily_net = -daily_net

        events_by_date = {}
        for a_d, a_bal, a_is_closing in inst_anchors:
            if a_d > anchor_date:
                events_by_date.setdefault(a_d, []).append(('closing' if a_is_closing else 'opening', a_bal))

        cursor = anchor_date + pd.Timedelta(days=1) if is_closing else anchor_date
        running = anchor_balance
        d = cursor
        while d < start_date:
            for typ, bal in events_by_date.get(d, []):
                if typ == 'opening':
                    running = bal
            running += daily_net.get(d, 0.0)
            for typ, bal in events_by_date.get(d, []):
                if typ == 'closing':
                    running = bal
            d += pd.Timedelta(days=1)
        period_opening_balance[inst] = round(running, 2)

        series = {}
        for d in window_dates:
            for typ, bal in events_by_date.get(d, []):
                if typ == 'opening':
                    running = bal
            running += daily_net.get(d, 0.0)
            for typ, bal in events_by_date.get(d, []):
                if typ == 'closing':
                    running = bal
            series[d.date().isoformat()] = round(running, 2)
        daily_balances[inst] = series

        anchor_meta[inst] = {
            "anchor_date": anchor_date.date().isoformat(),
            "anchor_balance": round(anchor_balance, 2),
            "anchor_type": "closing" if is_closing else "opening",
            "extrapolated_backward": extrapolated,
        }

    # Distinguish "no institution had any captured balance at all" from a
    # genuine $0 collective total -- otherwise an empty result (e.g. a
    # dataset with no credit card statements) would render as a misleading
    # $0.00 instead of showing there's simply no data.
    has_data = bool(period_opening_balance)
    collective_opening = round(sum(period_opening_balance.values()), 2) if has_data else None
    period_opening_balance["Collective"] = collective_opening

    collective_daily = {}
    for d in window_dates:
        key = d.date().isoformat()
        collective_daily[key] = (
            round(sum(series[key] for series in daily_balances.values() if key in series), 2)
            if has_data else None
        )
    daily_balances["Collective"] = collective_daily

    # Each month's start_balance is carried forward from the PREVIOUS
    # month's end_balance, not read off the first date's own daily figure
    # -- that daily figure is already the END-of-day balance (after that
    # day's own transactions have posted), so using it as "start_balance"
    # silently double-counts the first day's activity into both the
    # previous month's end and the new month's start. Only the very first
    # month in the window has no previous month to inherit from, so it
    # alone uses period_opening_balance (the balance before start_date's
    # own transactions).
    monthly_summary = {}
    for inst, series in daily_balances.items():
        dates_sorted = sorted(series.keys())
        months_sorted = sorted({d[:7] for d in dates_sorted})
        by_month = {}
        prev_end = period_opening_balance.get(inst)
        for month in months_sorted:
            month_dates = [d for d in dates_sorted if d[:7] == month]
            end_balance = series[month_dates[-1]]
            start_balance = prev_end if prev_end is not None else series[month_dates[0]]
            by_month[month] = {"start_balance": start_balance, "end_balance": end_balance}
            prev_end = end_balance
        monthly_summary[inst] = by_month

    return {
        "start_date": start_date.date().isoformat(),
        "end_date": end_date.date().isoformat(),
        "anchors": anchor_meta,
        "period_opening_balance": period_opening_balance,
        "monthly_summary": monthly_summary,
        "daily_balances": daily_balances,
    }

def compute_reconciled_balance_series(cash: pd.DataFrame, opening_balance_observations: list, closing_balance_observations: list, invert_sign: bool = False) -> dict:
    """Day-by-day balance for every institution in `cash`, plus their sum
    ("Collective"), covering an account's ENTIRE history -- unlike
    compute_period_balances (anchored once, at the start of one bounded
    window, which is fine for a short query but lets estimation error
    compound over a multi-year span), this re-anchors to EVERY real
    captured statement balance as its date is reached, not just the
    first one.

    Concretely: the running total is overridden to the real captured
    value at each statement's own boundary date (an opening anchor sets
    the balance right BEFORE that date's transactions; a closing anchor
    sets it right AFTER), and only the gap between two consecutive real
    anchors -- days to a few weeks, not years -- is ever estimated by
    summing transactions. This is the same self-correcting behavior a
    real bank reconciliation has: your own running tally only ever has to
    be trusted until the next statement arrives, at which point you snap
    back to the bank's own number.

    `invert_sign=True` is for credit cards -- same reasoning as
    compute_period_balances: a charge is a negative Amount in this
    codebase's convention, but should INCREASE a card's balance owed, not
    decrease it. Only the day-to-day transaction deltas need inverting;
    the anchor values themselves are already printed as positive amounts
    owed on the statement.
    """
    file_bounds = cash.groupby(['Institution', 'Source_File'])['Date'].agg(['min', 'max'])

    events_by_inst = {}
    for obs in (opening_balance_observations or []):
        key = (obs['institution'], obs['source_file'])
        if key not in file_bounds.index:
            continue
        d = file_bounds.loc[key, 'min'] - pd.Timedelta(days=1)
        events_by_inst.setdefault(obs['institution'], []).append((d, 'opening', obs['balance']))
    for obs in (closing_balance_observations or []):
        key = (obs['institution'], obs['source_file'])
        if key not in file_bounds.index:
            continue
        d = file_bounds.loc[key, 'max']
        events_by_inst.setdefault(obs['institution'], []).append((d, 'closing', obs['balance']))

    # Shared across every institution -- NOT each institution's own last
    # transaction date. Different accounts naturally go quiet on different
    # days (no charge posted today isn't "this account stopped existing"),
    # so ending each institution's own series on its own last activity
    # date would silently drop it from "Collective" on every later day
    # instead of correctly carrying its last known balance forward.
    global_last_date = cash['Date'].max()

    daily_balances = {}
    for inst in sorted(cash['Institution'].unique()):
        events = sorted(events_by_inst.get(inst, []), key=lambda e: e[0])
        if not events:
            continue

        inst_txns = cash[cash['Institution'] == inst]
        daily_net = inst_txns.groupby(inst_txns['Date'].dt.normalize())['Amount'].sum()
        if invert_sign:
            daily_net = -daily_net

        events_by_date = {}
        for d, typ, bal in events:
            events_by_date.setdefault(d, []).append((typ, bal))

        first_date = events[0][0]
        last_date = max(global_last_date, events[-1][0])

        running = 0.0
        series = {}
        for d in pd.date_range(first_date, last_date, freq='D'):
            for typ, bal in events_by_date.get(d, []):
                if typ == 'opening':
                    running = bal
            running += daily_net.get(d, 0.0)
            for typ, bal in events_by_date.get(d, []):
                if typ == 'closing':
                    running = bal
            series[d.date().isoformat()] = round(running, 2)

        daily_balances[inst] = series

    all_dates = sorted({d for series in daily_balances.values() for d in series})
    daily_balances["Collective"] = {
        d: round(sum(series[d] for series in daily_balances.values() if d in series), 2)
        for d in all_dates
    }
    return daily_balances

def deduplicate_transactions(df: pd.DataFrame) -> pd.DataFrame:
    """Collapses a transaction reported more than once across DIFFERENT
    source files (the same real-world charge/deposit appearing in both a
    CSV export and a PDF statement covering overlapping dates for the same
    account) while still letting genuinely repeated transactions (two
    separate same-day charges of the same amount at the same merchant)
    survive as distinct rows, and never collapsing across two different
    accounts that coincidentally share a date/merchant/amount.

    This relies on an asymmetric key on purpose: _occurrence_idx is ranked
    WITHIN each Source_File (so two real repeats in the same file still get
    distinct ranks 0, 1, 2...), but the final duplicate check drops
    Source_File from the comparison (so file A's rank-0 occurrence and file
    B's rank-0 occurrence of the same Date/Merchant/Amount/Institution are
    recognized as the same real transaction and collapse to one). Ranking
    and de-duplicating on the exact same column set would make
    _occurrence_idx unique by construction and the whole step a no-op --
    which is what an earlier version of this function did after removing
    Source_File from BOTH steps instead of just the second one; a test
    against a synthetic CSV+PDF duplicate caught it before it shipped.
    """
    df = df.copy()
    df['_occurrence_idx'] = df.groupby(['Date', 'Clean_Merchant', 'Amount', 'Institution', 'Source_File']).cumcount()
    df = df.drop_duplicates(subset=['Date', 'Clean_Merchant', 'Amount', 'Institution', '_occurrence_idx'])
    return df.drop(columns=['_occurrence_idx'])

def resolve_cross_file_duplicate_accounts(df: pd.DataFrame, overlap_threshold: float = 0.15, near_date_tolerance_days: int = 5) -> tuple[pd.DataFrame, list]:
    """Generic fix for one real account getting split into two different
    Account_Aliases because get_account_alias (redact.py) keys purely on
    Institution+Discriminator: a Source_File that doesn't print a
    recognizable account number mints a brand new generic alias ("BofA
    Checking 2") instead of attaching to that same real account's existing
    discriminator-bearing alias ("BofA Checking ...4830") -- silently
    double-counting that account's balance/spend everywhere downstream.
    Applies uniformly to every Institution+Account_Type pair, so a credit
    card statement with the same problem (one file, of several for the
    same card, missing its discriminator) is caught the same way a
    checking account is.

    deduplicate_transactions (above) already removes a transaction
    reported twice across two Source_Files of the same real account, but
    only when Clean_Merchant text matches exactly -- which fails across
    export formats (a PDF's "Checkcard X" vs a CSV's "X MM/DD Pur" for the
    identical real transaction). This catches that gap at the ACCOUNT
    level instead: for every Institution+Account_Type, each
    Discriminator-less Source_File is compared against every
    Discriminator-bearing group of the same Institution+Account_Type by
    (Date, Amount) overlap -- deliberately ignoring Merchant text for the
    same cross-format-formatting reason. When a candidate file's shared
    (Date, Amount) count reaches `overlap_threshold` of its own row count
    against some Discriminator, the candidate is treated as the SAME real
    account: its rows are relabeled to that Discriminator (so
    get_account_alias naturally resolves both to one alias) and the subset
    of its rows whose (Date, Amount) already exist in the reference
    account are dropped -- occurrence-ranked the same way
    deduplicate_transactions is, so genuine repeated same-day/same-amount
    transactions beyond what the reference actually has aren't
    over-collapsed. Whatever's left after that exact-date pass is then
    checked again allowing a `near_date_tolerance_days` gap: confirmed in
    this dataset via a recurring HOA payment that one export (a rolling
    CSV, "date initiated") consistently posts a few days later than the
    other (the monthly PDF, "date posted") for the identical real
    transfer -- an exact-date match alone missed every one of these,
    letting the same payment double-count every single month. Matched
    one-to-one against the reference (each reference row usable by at
    most one candidate, closest date wins) so two genuinely separate
    same-amount transactions within the window are never both collapsed
    onto one reference row. The reference's copy is kept as the source of
    truth since it carries real bank-verified digits.

    Deliberately does NOT attempt to merge two Discriminator-less
    Source_Files against EACH OTHER -- there'd be no real digits to anchor
    the resulting alias on, and silently collapsing two genuinely
    different unidentified accounts into one is a worse failure mode than
    leaving them separate. Those cases, and any candidate whose best
    overlap fell short of the threshold, are still recorded in the
    returned log for a human to review deliberately.

    Returns (resolved_df, merge_log). merge_log is a list of
    aggregate-only dicts -- Source_File names, Institution, Account_Type,
    row counts, overlap fractions, the SAME class of fields
    diagnose_institution_identity (diagnostics.py) already treats as safe
    to surface -- never Merchant text or Amount values themselves.
    """
    df = df.copy()
    merge_log = []

    for (inst, acct_type), grp_index in df.groupby(['Institution', 'Account_Type']).groups.items():
        grp = df.loc[grp_index]
        has_disc = grp[grp['Discriminator'].notna()].copy()
        no_disc = grp[grp['Discriminator'].isna()]
        if no_disc.empty:
            continue
        if has_disc.empty:
            # No account of this institution+type has a discriminator at
            # all -- normal and expected for e.g. a single real account
            # whose many monthly statement files each cover a different,
            # non-overlapping date range (Chase Checking's ~89 files never
            # share a Date, so there's nothing to actually check them
            # against). Only worth flagging when two files genuinely
            # OVERLAP in (Date, Amount) -- that's the actual signal that
            # they might be duplicate exports of the same account -- so
            # this checks real pairwise overlap instead of blindly listing
            # every file against every sibling (which, for an institution
            # with N same-account monthly files, is an O(N^2) diagnostics
            # blowup that says nothing: every file "conflicts" with every
            # other purely by sharing an institution, not because their
            # dates/amounts actually collide).
            file_groups = {f: sub for f, sub in no_disc.groupby('Source_File')}
            files = sorted(file_groups)
            for i, f1 in enumerate(files):
                keys1 = list(zip(file_groups[f1]['Date'], file_groups[f1]['Amount']))
                if not keys1:
                    continue
                for f2 in files[i + 1:]:
                    keys2 = set(zip(file_groups[f2]['Date'], file_groups[f2]['Amount']))
                    shared = sum(1 for k in keys1 if k in keys2)
                    frac = shared / len(keys1)
                    if frac >= overlap_threshold:
                        merge_log.append({
                            "institution": inst, "account_type": acct_type,
                            "source_file": f1, "possible_duplicate_of_source_file": f2,
                            "merged_into_discriminator": None, "overlap_fraction": round(frac, 3),
                            "note": "Both files lack a discriminator, so this can't be auto-merged (no real digits to anchor the alias on), but their (Date, Amount) overlap suggests they may be the same real account. Needs manual review.",
                        })
            continue

        for src_file, cand in no_disc.groupby('Source_File'):
            cand_keys = list(zip(cand['Date'], cand['Amount']))
            best_disc, best_frac = None, 0.0
            for disc, ref in has_disc.groupby('Discriminator'):
                ref_keys = set(zip(ref['Date'], ref['Amount']))
                shared = sum(1 for k in cand_keys if k in ref_keys)
                frac = shared / len(cand_keys) if cand_keys else 0.0
                if frac > best_frac:
                    best_disc, best_frac = disc, frac

            if best_disc is not None and best_frac >= overlap_threshold:
                df.loc[cand.index, 'Discriminator'] = best_disc
                ref = has_disc[has_disc['Discriminator'] == best_disc]

                ref_key_counts = ref.groupby(['Date', 'Amount']).size().to_dict()
                cand_ranked = cand.assign(_rank=cand.groupby(['Date', 'Amount']).cumcount())
                exact_drop_idx = [
                    i for i, row in cand_ranked.iterrows()
                    if ref_key_counts.get((row['Date'], row['Amount']), 0) > row['_rank']
                ]

                # Second pass, near-date tolerance, one-to-one against
                # whichever reference rows the exact pass didn't already
                # claim -- see docstring for why this exists.
                remaining_cand = cand_ranked.drop(index=exact_drop_idx)
                ref_available = ref.assign(_used=False)
                near_drop_idx = []
                for i, row in remaining_cand.sort_values('Date').iterrows():
                    window = ref_available[
                        (~ref_available['_used'])
                        & (ref_available['Amount'] == row['Amount'])
                        & ((ref_available['Date'] - row['Date']).abs() <= pd.Timedelta(days=near_date_tolerance_days))
                    ]
                    if window.empty:
                        continue
                    closest_idx = (window['Date'] - row['Date']).abs().idxmin()
                    ref_available.loc[closest_idx, '_used'] = True
                    near_drop_idx.append(i)

                drop_idx = exact_drop_idx + near_drop_idx
                df = df.drop(index=drop_idx)
                merge_log.append({
                    "institution": inst, "account_type": acct_type, "source_file": src_file,
                    "merged_into_discriminator": best_disc,
                    "source_file_row_count": len(cand), "overlap_fraction": round(best_frac, 3),
                    "duplicate_rows_dropped": len(drop_idx),
                    "near_date_duplicate_rows_dropped": len(near_drop_idx),
                })
            else:
                merge_log.append({
                    "institution": inst, "account_type": acct_type, "source_file": src_file,
                    "merged_into_discriminator": None, "best_overlap_fraction_seen": round(best_frac, 3),
                    "note": "No discriminator-bearing account of this institution+type overlapped enough to auto-merge.",
                })

    return df, merge_log
