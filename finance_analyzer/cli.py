"""
Entry point: argument parsing, logging setup, and the end-to-end pipeline
that ties parsing, redaction, metrics, diagnostics, and reporting together.
"""

import argparse
import functools
import glob
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime

import pandas as pd

from . import db
from .config import DEFAULT_LOG_DIR, DEFAULT_OUTPUT_DIR, DEFAULT_PDF_DIR, DEFAULT_PRIVATE_DIR, DEFAULT_RAW_CSV_DIR, HEALTH_SCORE_EXCLUDED_CATEGORIES, MERCHANT_CANONICALIZATION_FILENAME, STALE_ACCOUNT_THRESHOLD_DAYS, compile_extra_category_patterns, compile_extra_merchant_canonicalization, load_extra_amount_category_rules, load_extra_transfer_patterns
from .diagnostics import diagnose_credit_card_sign_conventions, diagnose_institution_identity
from .discover import run_discovery
from .identify import ACCOUNT_OVERRIDES_FILENAME, load_account_overrides
from .metrics import compute_category_totals_all_time, compute_credit_card_balance_alerts, compute_financial_health_score, compute_investment_balance_series, compute_investment_balances, compute_period_balances, compute_reconciled_balance_series, compute_stale_accounts, compute_starting_balances, deduplicate_transactions, detect_recurring_charges, get_statement_anchor_dates, mtimes_look_bulk_copied, resolve_cross_file_duplicate_accounts
from .parse import assign_category, is_income, is_internal_transfer, is_interest_charge, parse_csv_file, parse_pdf_file
from .redact import build_known_name_lookup, get_account_alias, load_alias_map, load_code_prefixes, load_known_names, redact_memo, reset_generic_account_aliases, save_alias_map, shorten_merchant
from .report import _json_safe, generate_html_report, generate_period_balance_report

logger = logging.getLogger(__name__)

def compute_parse_config_fingerprint(private_dir: str) -> str:
    """Hashes the content of every private/ config file that identify_account
    or clean_merchant actually reads AT PARSE TIME (account_filename_overrides.txt,
    known_merchant_canonicalization.txt) -- NOT the ones applied later during
    redaction/classification (known_names.txt, known_code_prefixes.txt,
    known_transfer_keywords.txt, known_category_keywords.txt), which run
    against Raw_Desc regardless of whether that row came from cache or a
    fresh parse and so are never affected by cache staleness.

    Folded into the Mongo raw_parse_cache key (see db.get_cached_parse) so
    editing either file invalidates every cached file's parse automatically
    -- without this, a user who adds a new account_filename_overrides.txt
    entry would keep seeing the OLD (mis)identification for any file whose
    (size, mtime) hasn't changed, with no error and no obvious reason why,
    until they happened to run --clear-cache. A missing file contributes an
    empty string, same as "file doesn't exist" is treated everywhere else
    in this project -- so a user with neither file gets a stable, constant
    fingerprint and normal caching behavior."""
    hasher = hashlib.sha256()
    for fname in (ACCOUNT_OVERRIDES_FILENAME, MERCHANT_CANONICALIZATION_FILENAME):
        path = os.path.join(private_dir, fname)
        try:
            with open(path, "rb") as f:
                hasher.update(f.read())
        except OSError:
            pass
        hasher.update(b"\0")
    return hasher.hexdigest()

def _mongo_available() -> bool:
    try:
        db._get_db()
        return True
    except db.MongoUnavailable as e:
        logger.warning(f"MongoDB unreachable ({e}) -- parse cache disabled for this run, parsing every file from scratch.")
        return False


def _parse_one_file(f: str, parse_fn, mongo_ok: bool, config_fingerprint: str = ""):
    """Parses a single file via `parse_fn` (parse_csv_file/parse_pdf_file),
    or reconstructs it from the Mongo raw_parse_cache when the file's
    (size, mtime) fingerprint hasn't changed since it was last cached --
    the actual fix for "reprocessing files already processed": the
    expensive step (pdfplumber/regex parsing) is skipped entirely for any
    unchanged file, while a changed or brand-new file is parsed fresh and
    then cached for next time. Returns (df, openings, closings,
    investments, was_cache_hit) scoped to just this file, for the caller to
    fold into its shared accumulator lists (was_cache_hit feeds the
    content-free pipeline_runs telemetry -- see run_pipeline).

    config_fingerprint (see compute_parse_config_fingerprint) also has to
    match for a cache hit -- a private config file edit invalidates the
    cache the same way a code change (PARSER_VERSION) already does."""
    filename = os.path.basename(f)
    fingerprint = None
    if mongo_ok:
        try:
            fingerprint = (os.path.getsize(f), os.path.getmtime(f))
            cached = db.get_cached_parse(filename, *fingerprint, config_fingerprint)
        except (db.MongoUnavailable, OSError):
            cached = None
        if cached is not None:
            logger.info(f"[CACHE HIT] {filename} -- unchanged since last parse, skipping re-parse.")
            return db.dataframe_from_cache(cached), cached["openings"], cached["closings"], cached["investments"], True

    openings, closings, investments = [], [], []
    parsed_df = parse_fn(f, openings, closings, investments)
    if mongo_ok and fingerprint is not None:
        try:
            db.store_parsed_file(filename, *fingerprint, parsed_df, openings, closings, investments, config_fingerprint)
        except db.MongoUnavailable as e:
            logger.warning(f"Could not cache parse of {filename} ({e}) -- will re-parse next run.")
    return parsed_df, openings, closings, investments, False


def _parse_all_sources(raw_csv_dir: str, pdf_dir: str, account_overrides: dict = None, discriminator_overrides: dict = None, extra_merchant_canonicalization: list = None, private_dir: str = None):
    """Shared by main() and generate_period_report(): parse every CSV/PDF
    into one `master` frame plus the opening/closing balance and
    investment-value observations collected along the way, dropping any
    future-dated rows as a defense-in-depth guard. Deliberately does NOT
    compute Is_Transfer or deduplicate -- main() needs the bofa_cc
    reconciliation step to see the raw (pre-dedup) master exactly as
    before this helper was extracted, so those steps stay with each
    caller instead of being baked in here.

    account_overrides/discriminator_overrides come from
    identify.load_account_overrides(private_dir) and are bound into
    parse_csv_file/parse_pdf_file via functools.partial, so
    _parse_one_file's own `parse_fn(f, openings, closings, investments)`
    call doesn't need to know about them.

    private_dir feeds compute_parse_config_fingerprint so the Mongo parse
    cache invalidates itself when account_filename_overrides.txt or
    known_merchant_canonicalization.txt changes, not just on a file's own
    (size, mtime) or a PARSER_VERSION bump -- see that function's
    docstring and db.get_cached_parse. None (the default) yields an empty
    fingerprint, same as "no private config" everywhere else.
    """
    frames = []
    opening_balance_observations = []
    closing_balance_observations = []
    investment_value_observations = []
    csv_list = glob.glob(os.path.join(raw_csv_dir, "*.csv"))
    pdf_list = glob.glob(os.path.join(pdf_dir, "*.pdf"))

    logger.info(f"Discovered {len(csv_list)} CSV files and {len(pdf_list)} PDF files.")

    mongo_ok = _mongo_available()
    cache_stats = {"cache_hits": 0, "cache_misses": 0}
    config_fingerprint = compute_parse_config_fingerprint(private_dir) if private_dir else ""

    csv_parse_fn = functools.partial(parse_csv_file, account_overrides=account_overrides, discriminator_overrides=discriminator_overrides, extra_merchant_canonicalization=extra_merchant_canonicalization)
    pdf_parse_fn = functools.partial(parse_pdf_file, account_overrides=account_overrides, extra_merchant_canonicalization=extra_merchant_canonicalization)

    for f, parse_fn in [(f, csv_parse_fn) for f in csv_list] + [(f, pdf_parse_fn) for f in pdf_list]:
        df, openings, closings, investments, was_cache_hit = _parse_one_file(f, parse_fn, mongo_ok, config_fingerprint)
        cache_stats["cache_hits" if was_cache_hit else "cache_misses"] += 1
        opening_balance_observations.extend(openings)
        closing_balance_observations.extend(closings)
        investment_value_observations.extend(investments)
        if not df.empty:
            frames.append(df)

    if not frames:
        return None, opening_balance_observations, closing_balance_observations, investment_value_observations, 0, cache_stats

    master = pd.concat(frames, ignore_index=True)

    future_mask = master['Date'] > pd.Timestamp.now()
    future_dated_count = int(future_mask.sum())
    if future_dated_count:
        logger.warning(
            f"Dropping {future_dated_count} transaction(s) dated after today (likely a PDF "
            f"year-inference issue -- check the log for [YEAR FALLBACK] entries)."
        )
        master = master[~future_mask].copy()

    return master, opening_balance_observations, closing_balance_observations, investment_value_observations, future_dated_count, cache_stats

def _summarize_investments_for_window(investment_obs: list | None, start_ts: pd.Timestamp, end_ts: pd.Timestamp) -> dict:
    """For each investment account, pick the latest value observation <= start_ts
    (or earliest available if none <= start_ts) and <= end_ts."""
    if not investment_obs:
        return {"accounts": {}, "total_start": None, "total_end": None, "net_change": None}
    by_alias: dict[str, list[tuple[str, float]]] = {}
    for obs in investment_obs:
        alias = obs.get("account_alias")
        if not alias:
            inst = obs.get("institution")
            disc = obs.get("discriminator")
            alias = f"{inst} ...{disc}" if (inst and disc) else inst
        as_of = obs.get("as_of_date")
        val = obs.get("value") if obs.get("value") is not None else obs.get("balance")
        if alias and as_of and val is not None:
            by_alias.setdefault(alias, []).append((str(as_of)[:10], float(val)))

    start_iso = start_ts.date().isoformat()
    end_iso = end_ts.date().isoformat()
    accounts = {}
    total_start = 0.0
    total_end = 0.0
    has_start = False
    has_end = False

    for alias in sorted(by_alias):
        pts = sorted(by_alias[alias], key=lambda x: x[0])
        before_start = [p for p in pts if p[0] <= start_iso]
        before_end = [p for p in pts if p[0] <= end_iso]
        start_pt = before_start[-1] if before_start else None
        end_pt = before_end[-1] if before_end else None
        if start_pt is None and end_pt is None:
            continue
        sv = start_pt[1] if start_pt else None
        ev = end_pt[1] if end_pt else None
        if sv is not None:
            total_start += sv
            has_start = True
        if ev is not None:
            total_end += ev
            has_end = True
        accounts[alias] = {
            "start_value": round(sv, 2) if sv is not None else None,
            "start_as_of": start_pt[0] if start_pt else None,
            "end_value": round(ev, 2) if ev is not None else None,
            "end_as_of": end_pt[0] if end_pt else None,
            "net_change": round(ev - sv, 2) if (sv is not None and ev is not None) else None,
        }

    return {
        "accounts": accounts,
        "total_start": round(total_start, 2) if has_start else None,
        "total_end": round(total_end, 2) if has_end else None,
        "net_change": round(total_end - total_start, 2) if (has_start and has_end) else None,
    }


def _build_spending_habits(
    df: pd.DataFrame,
    start_ts: pd.Timestamp,
    end_ts: pd.Timestamp,
    extra_transfer_patterns: tuple,
    extra_category_patterns: dict | None,
    ai_category_cache: dict | None,
) -> dict:
    window = df[(df['Date'] >= start_ts) & (df['Date'] <= end_ts)].copy()
    window['Is_Transfer'] = window['Raw_Desc'].apply(lambda d: is_internal_transfer(d, extra_transfer_patterns, extra_category_patterns))
    filtered = window[~window['Is_Transfer']].copy()
    filtered['Category'] = filtered['Raw_Desc'].apply(lambda d: assign_category(d, extra_category_patterns))
    for cat, pat, amt in load_extra_amount_category_rules(DEFAULT_PRIVATE_DIR):
        amt_mask = filtered['Raw_Desc'].astype(str).apply(lambda d: bool(pat.search(d))) & (filtered['Amount'].round(2) == round(amt, 2))
        filtered.loc[amt_mask, 'Category'] = cat
    if ai_category_cache:
        def _norm_merchant(s: str) -> str:
            s = re.sub(r'\bindn:.*$', '', s, flags=re.IGNORECASE)
            s = re.sub(r'\bperson_\d+\b|\d+', '', s, flags=re.IGNORECASE)
            return re.sub(r'\s+', ' ', s).strip().lower()

        by_merchant = {}
        by_norm = {}
        for k, cat in ai_category_cache.items():
            m_name = k.split("|", 1)[0].strip()
            if m_name not in by_merchant or by_merchant[m_name] == "Other Discretionary":
                by_merchant[m_name] = cat
            nm = _norm_merchant(m_name)
            if nm and (nm not in by_norm or by_norm[nm] == "Other Discretionary"):
                by_norm[nm] = cat
        spend_mask = filtered['Amount'] < 0
        def _resolve_ai_cat(r):
            cm = str(r['Clean_Merchant']).strip()
            rd = str(r['Raw_Desc']).strip()
            ai_cat = ai_category_cache.get(
                f"{cm}|{rd}",
                by_merchant.get(cm) or by_norm.get(_norm_merchant(cm)),
            )
            if ai_cat and (ai_cat != "Other Discretionary" or r['Category'] == "Other Discretionary"):
                return ai_cat
            return r['Category']
        filtered.loc[spend_mask, 'Category'] = filtered.loc[spend_mask].apply(_resolve_ai_cat, axis=1)
    filtered = filtered[filtered['Category'] != 'Investments & Savings'].copy()
    filtered['Month_Year'] = filtered['Date'].dt.to_period('M').astype(str)

    is_inc_mask = filtered['Raw_Desc'].apply(is_income)
    spend_df = filtered[(filtered['Amount'] < 0) & (~is_inc_mask) & (filtered['Clean_Merchant'] != "Unknown")]
    monthly_spend = {
        k: round(v, 2) for k, v in
        filtered[filtered['Amount'] < 0].groupby('Month_Year')['Amount'].sum().abs().to_dict().items()
    }
    return {
        "total_spend": round(sum(monthly_spend.values()), 2),
        "category_totals": compute_category_totals_all_time(filtered),
        "top_merchants": {k: round(v, 2) for k, v in spend_df.groupby('Clean_Merchant')['Amount'].sum().abs().sort_values(ascending=False).head(20).to_dict().items()},
        "monthly_spend": monthly_spend,
        "recurring_charges": detect_recurring_charges(filtered),
    }


def compute_period_report_data(
    master: pd.DataFrame,
    opening_obs: list,
    closing_obs: list,
    start_date,
    end_date,
    extra_transfer_patterns: tuple = (),
    extra_category_patterns: dict = None,
    investment_obs: list | None = None,
    ai_category_cache: dict | None = None,
) -> dict:
    """The compute-only half of generate_period_report(): given an
    already-parsed-and-deduplicated `master` (internal transfers included --
    see compute_starting_balances' docstring for why), returns
    {"period", "credit_period", "credit_habits", "all_habits", ...} as plain
    dicts, no file I/O. Split out so a caller that already has `master` in
    memory (e.g. the backend API, via pipeline_cache) doesn't have to
    re-parse every PDF (~150s) just to answer a different date range.
    """
    cash = master[master['Account_Type'].isin(['checking', 'savings'])]
    period = compute_period_balances(cash, opening_obs, closing_obs, start_date, end_date)

    # invert_sign=True: a charge is a negative Amount (same convention as a
    # checking-account debit), but a charge should INCREASE a card's
    # balance owed, not decrease it -- see compute_period_balances'
    # docstring.
    credit = master[master['Account_Type'] == 'credit_card']
    credit_period = compute_period_balances(credit, opening_obs, closing_obs, start_date, end_date, invert_sign=True)

    start_ts, end_ts = pd.Timestamp(start_date), pd.Timestamp(end_date)
    credit_habits = _build_spending_habits(credit, start_ts, end_ts, extra_transfer_patterns, extra_category_patterns, ai_category_cache)
    all_spend_accounts = master[master['Account_Type'].isin(['checking', 'savings', 'credit_card'])]
    all_habits = _build_spending_habits(all_spend_accounts, start_ts, end_ts, extra_transfer_patterns, extra_category_patterns, ai_category_cache)

    cash_window = cash[(cash['Date'] >= start_ts) & (cash['Date'] <= end_ts)]
    inv_mask = cash_window['Raw_Desc'].str.contains(
        r"fidelity|fid\s*bkg\s*svc|fidbkgsvc|robinhood|vanguard|schwab|etrade",
        case=False,
        na=False,
        regex=True,
    )
    # Net cash moved from checking/savings into investment/brokerage accounts
    # (outflows are negative, inflows back to checking are positive -> negate sum).
    moved_to_investments = round(float(-cash_window.loc[inv_mask, 'Amount'].sum()), 2) if not cash_window.empty else 0.0
    investment_transfers = [
        {
            "date": row.Date.date().isoformat() if pd.notna(row.Date) else "",
            "institution": str(row.Institution),
            "merchant": str(row.Clean_Merchant),
            "amount": round(float(row.Amount), 2),
        }
        for row in cash_window.loc[inv_mask, ['Date', 'Institution', 'Clean_Merchant', 'Amount']].sort_values('Date').itertuples()
    ] if not cash_window.empty else []
    investments = _summarize_investments_for_window(investment_obs, start_ts, end_ts)

    return {
        "period": period,
        "credit_period": credit_period,
        "credit_habits": credit_habits,
        "all_habits": all_habits,
        "investments": investments,
        "moved_to_investments": moved_to_investments,
        "investment_transfers": investment_transfers,
    }

def generate_period_report(
    start_date, end_date,
    raw_csv_dir: str = DEFAULT_RAW_CSV_DIR, pdf_dir: str = DEFAULT_PDF_DIR, output_dir: str = DEFAULT_OUTPUT_DIR,
    private_dir: str = DEFAULT_PRIVATE_DIR,
) -> str:
    """Parses every source (same deterministic parsing as main()) and
    writes a small standalone HTML report scoped to [start_date, end_date]
    -- see compute_period_report_data() for what's actually computed.

    Returns the path to the written HTML file.
    """
    os.makedirs(output_dir, exist_ok=True)
    account_overrides, discriminator_overrides = load_account_overrides(private_dir)
    extra_merchant_canonicalization = compile_extra_merchant_canonicalization(private_dir)
    master, opening_obs, closing_obs, _, _, _ = _parse_all_sources(raw_csv_dir, pdf_dir, account_overrides, discriminator_overrides, extra_merchant_canonicalization, private_dir)
    if master is None:
        raise RuntimeError("No valid transactions could be extracted.")

    # Balance math needs internal transfers included (paying a credit card
    # still changes the checking account's real balance) and deduplicated
    # (a transaction seen in both a CSV export and a PDF statement
    # shouldn't move the balance twice) -- same requirement as
    # compute_starting_balances in main().
    master = deduplicate_transactions(master)
    extra_transfer_patterns = load_extra_transfer_patterns(private_dir)
    extra_category_patterns = compile_extra_category_patterns(private_dir)
    data = compute_period_report_data(master, opening_obs, closing_obs, start_date, end_date, extra_transfer_patterns, extra_category_patterns)
    period, credit_period, credit_habits = data["period"], data["credit_period"], data["credit_habits"]

    out_file = os.path.join(output_dir, f"balance_report_{period['start_date']}_to_{period['end_date']}.html")
    with open(out_file, "w", encoding="utf-8") as f:
        f.write(generate_period_balance_report(_json_safe(period), _json_safe(credit_period), _json_safe(credit_habits)))
    logger.info(f"Period balance report saved to: {out_file}")
    return out_file

def setup_logging(log_dir: str) -> str:
    os.makedirs(log_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_filename = os.path.join(log_dir, f"finance_run_{timestamp}.log")

    root_logger = logging.getLogger()
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler(log_filename, encoding="utf-8"),
            logging.StreamHandler()
        ]
    )
    return log_filename

def run_pipeline(
    raw_csv_dir: str = DEFAULT_RAW_CSV_DIR, pdf_dir: str = DEFAULT_PDF_DIR,
    output_dir: str = DEFAULT_OUTPUT_DIR, log_dir: str = DEFAULT_LOG_DIR, private_dir: str = DEFAULT_PRIVATE_DIR,
    clear_cache: bool = False, reset_generic_aliases: bool = False,
):
    """The end-to-end deterministic pipeline: parse every CSV/PDF, redact,
    compute metrics, and write redacted_ledger.csv + financial_summary.json
    + financial_report.html into `output_dir`. Extracted out of main() so
    it's directly callable (e.g. from a backend API) without going through
    argparse/sys.argv -- main() is now just an argparse wrapper around this.

    clear_cache/reset_generic_aliases run here, AFTER setup_logging() below,
    rather than in main() before run_pipeline() is even called -- main()
    used to run them first and log their own outcome immediately, but at
    that point the root logger has no file handler yet (setup_logging()
    hasn't run), so that confirmation line went to the console only and was
    silently absent from the run's own log file, with no indication either
    action actually happened. Doing them here means both, like everything
    else in this run, land in the same timestamped log file.

    Returns the summary_payload dict written to financial_summary.json
    (already _json_safe'd), or None if nothing could be extracted.
    """
    os.makedirs(output_dir, exist_ok=True)
    log_filename = setup_logging(log_dir)

    if clear_cache:
        try:
            cleared = db.clear_parse_cache()
            logger.info(f"--clear-cache: removed {cleared} cached parse doc(s).")
        except db.MongoUnavailable as e:
            logger.warning(f"--clear-cache requested but MongoDB unreachable ({e}) -- nothing to clear.")
    if reset_generic_aliases:
        alias_map = load_alias_map(private_dir)
        removed = reset_generic_account_aliases(alias_map)
        save_alias_map(private_dir, alias_map)
        logger.info(f"--reset-generic-aliases: removed {removed} stale generic alias entry(ies).")

    start_time = time.time()
    logger.info("=== Starting Financial Statement Processing Pipeline ===")

    account_overrides, discriminator_overrides = load_account_overrides(private_dir)
    extra_merchant_canonicalization = compile_extra_merchant_canonicalization(private_dir)
    master, opening_balance_observations, closing_balance_observations, investment_value_observations, future_dated_count, cache_stats = _parse_all_sources(
        raw_csv_dir, pdf_dir, account_overrides, discriminator_overrides, extra_merchant_canonicalization, private_dir
    )
    if master is None:
        logger.error("No valid transactions could be extracted.")
        return None

    total_raw = len(master)
    master['Month_Year'] = master['Date'].dt.to_period('M').astype(str)

    # Fix up any Source_File that's really the same real account as an
    # already-identified, discriminator-bearing one before anything else
    # touches `master` -- Is_Transfer/dedup/Account_Alias all key off
    # Discriminator downstream, so this has to run first. See
    # resolve_cross_file_duplicate_accounts's docstring (metrics.py) for
    # why this exists: a CSV export without a printed account number
    # otherwise mints a brand new generic alias for an account that
    # already has a real one, double-counting it everywhere.
    master, account_merge_log = resolve_cross_file_duplicate_accounts(master)
    if account_merge_log:
        account_merge_log_file = os.path.join(output_dir, "cross_file_account_merge_diagnostics.json")
        with open(account_merge_log_file, "w") as f:
            json.dump(_json_safe(account_merge_log), f, indent=2)
        merged = [e for e in account_merge_log if e.get("merged_into_discriminator")]
        if merged:
            logger.info(f"Merged {len(merged)} Source_File(s) into an existing account (see {account_merge_log_file}): " + ", ".join(f"{e['source_file']} -> discriminator {e['merged_into_discriminator']} ({e['duplicate_rows_dropped']} duplicate row(s) dropped)" for e in merged))
        logger.info(f"Cross-file account merge diagnostics saved to: {account_merge_log_file}")

    extra_transfer_patterns = load_extra_transfer_patterns(private_dir)
    extra_category_patterns = compile_extra_category_patterns(private_dir)
    master['Is_Transfer'] = master['Raw_Desc'].apply(lambda d: is_internal_transfer(d, extra_transfer_patterns, extra_category_patterns))
    filtered = master[~master['Is_Transfer']].copy()
    transfers_count = int(master['Is_Transfer'].sum())

    sign_diagnostics = diagnose_credit_card_sign_conventions(master)
    sign_diagnostics_file = os.path.join(output_dir, "sign_diagnostics.json")
    with open(sign_diagnostics_file, "w") as f:
        json.dump(_json_safe(sign_diagnostics), f, indent=2)
    logger.info(f"Credit card sign-convention diagnostics saved to: {sign_diagnostics_file}")

    identity_diagnostics = {
        inst: diagnose_institution_identity(master, inst)
        for inst in master['Institution'].unique()
    }
    identity_diagnostics_file = os.path.join(output_dir, "institution_identity_diagnostics.json")
    with open(identity_diagnostics_file, "w") as f:
        json.dump(_json_safe(identity_diagnostics), f, indent=2)
    logger.info(f"Institution identity diagnostics saved to: {identity_diagnostics_file}")

    initial_clean_count = len(filtered)
    filtered = deduplicate_transactions(filtered)
    exact_duplicates_count = initial_clean_count - len(filtered)

    if filtered.empty:
        logger.error("All parsed transactions were excluded as transfers/duplicates. Nothing left to summarize.")
        return None

    # Balance math needs internal transfers included (moving money to pay a
    # credit card still changes the checking account's real balance) and
    # deduplicated (a transaction seen in both a CSV export and a PDF
    # statement shouldn't be counted twice), so this runs against `master`
    # rather than the income/expense-oriented `filtered` frame.
    dedup_master = deduplicate_transactions(master)

    # Account_Alias has to be minted here, BEFORE compute_starting_balances,
    # rather than down at the "Redaction pass" further below (its original
    # location) -- compute_starting_balances needs to group by alias (see
    # its own change, in metrics.py) so two accounts of the same
    # institution+type don't collapse into one balance. `alias_map` is
    # loaded once here and threaded through the rest of the pipeline
    # (memo redaction below, investment-account aliasing below, `filtered`'s
    # own Account_Alias further down) rather than reloaded, and saved once
    # at the very end so every minting this run makes lands in one write.
    alias_map = load_alias_map(private_dir)
    dedup_master['Account_Alias'] = dedup_master.apply(
        lambda r: get_account_alias(
            r['Institution'], r['Account_Type'], alias_map,
            r['Discriminator'] if pd.notna(r.get('Discriminator')) else None,
        ), axis=1,
    )

    # Diagnostic: an Account_Alias that's just an account-type word (with an
    # optional trailing disambiguating number) -- "Checking 3", "Credit Card
    # 2" -- rather than a real bank name means THIS row's current
    # Institution+Discriminator happen to key into an alias_map entry
    # minted under some earlier version of get_account_alias's fallback
    # logic. Institution/Account_Type/Source_File are already routine,
    # aggregate-only fields (same as diagnose_institution_identity above);
    # this just surfaces which Source_File(s) map to which generic alias so
    # a human can trace one back to an actual raw file without Claude ever
    # opening it.
    generic_alias_mask = dedup_master['Account_Alias'].str.match(r'^(Checking|Savings|Credit Card)( \d+)?$')
    if generic_alias_mask.any():
        generic_alias_diagnostics = {
            alias: sorted(grp[['Source_File', 'Institution', 'Account_Type']].drop_duplicates().to_dict('records'), key=lambda r: r['Source_File'])
            for alias, grp in dedup_master[generic_alias_mask].groupby('Account_Alias')
        }
        generic_alias_diagnostics_file = os.path.join(output_dir, "generic_alias_diagnostics.json")
        with open(generic_alias_diagnostics_file, "w") as f:
            json.dump(generic_alias_diagnostics, f, indent=2)
        logger.info(f"Generic-alias diagnostics saved to: {generic_alias_diagnostics_file}")

    # Feeds compute_stale_accounts (metrics.py): a real opening/closing
    # balance was found and read for this account+file (see parse.py),
    # regardless of whether that file yielded any transaction ROWS -- a
    # statement covering a quiet period (zero activity) still proves the
    # account is current as of roughly that file's own mtime, and without
    # this signal such an account is falsely flagged stale purely for
    # lacking a recent transaction Date. Neither observation list carries a
    # printed statement date (only investment_value_observations does, via
    # extract_investment_period), so the source file's own last-modified
    # time is the same fallback proxy already used for investment
    # statements without a printed period and for PDF year-inference.
    def _source_path(obs):
        return next(
            (p for p in (os.path.join(raw_csv_dir, obs['source_file']), os.path.join(pdf_dir, obs['source_file'])) if os.path.exists(p)),
            None,
        )

    def _statement_observations_from(observations, trust_mtime):
        out = []
        for obs in observations:
            if not trust_mtime or obs.get('account_type') is None:
                continue
            alias = get_account_alias(
                obs['institution'], obs.get('account_type') or '', alias_map, obs.get('discriminator'),
            )
            src_path = _source_path(obs)
            try:
                mtime_date = datetime.fromtimestamp(os.path.getmtime(src_path)).date().isoformat() if src_path else None
            except OSError:
                mtime_date = None
            if mtime_date is None:
                continue
            out.append({"account_alias": alias, "account_type": obs['account_type'], "statement_date": mtime_date})
        return out

    # A bulk file copy/restore (all mtimes reset to the same day regardless
    # of the period each statement actually covers) would otherwise make
    # every account -- even one genuinely months stale -- look current to
    # compute_stale_accounts. See mtimes_look_bulk_copied's own docstring.
    _all_mtimes = []
    for obs in opening_balance_observations + closing_balance_observations:
        src_path = _source_path(obs)
        if src_path:
            try:
                _all_mtimes.append(os.path.getmtime(src_path))
            except OSError:
                pass
    trust_mtime = not mtimes_look_bulk_copied(_all_mtimes)
    if not trust_mtime:
        logger.warning(
            "Source statement files' modified-times cluster together (looks like a bulk "
            "copy/re-download rather than files saved individually over time) -- ignoring "
            "file mtime as a signal of account currentness for the stale-account check this "
            "run. Only actual transaction/investment dates will be used, so a real recent "
            "statement with zero transactions may not prevent that account from being "
            "flagged stale."
        )

    statement_observations = (
        _statement_observations_from(opening_balance_observations, trust_mtime)
        + _statement_observations_from(closing_balance_observations, trust_mtime)
    )

    # For the balances table: which statement (by the statement's OWN
    # printed period-end/closing date) was most recently processed per
    # account -- distinct from starting_balances' actual_current_balance_
    # as_of, which is only ever the latest KEPT TRANSACTION's date and so
    # silently lags whenever the newest uploaded statement covers a quiet
    # period near its own closing date. Built from closing_balance_
    # observations only (an ending-balance line is unique per statement;
    # folding in opening_balance_observations too would double-count the
    # same file under a different balance). Prefers each statement's own
    # parsed date (extract_statement_period_end in parse.py) over the
    # source file's mtime -- mtime is only used as a last-resort
    # tiebreaker, and only when it's trustworthy (see
    # mtimes_look_bulk_copied above), since a bulk copy/restore's mtime
    # reflects "when the file was copied", not the period it covers.
    latest_statement_by_account = {}
    for obs in closing_balance_observations:
        if obs.get('account_type') is None:
            continue
        alias = get_account_alias(obs['institution'], obs['account_type'], alias_map, obs.get('discriminator'))
        stmt_date = obs.get('statement_date')
        if stmt_date is None and trust_mtime:
            src_path = _source_path(obs)
            try:
                stmt_date = datetime.fromtimestamp(os.path.getmtime(src_path)).date().isoformat() if src_path else None
            except OSError:
                stmt_date = None
        if stmt_date is None:
            continue
        existing = latest_statement_by_account.get(alias)
        if existing is None or stmt_date > existing['date']:
            latest_statement_by_account[alias] = {"date": stmt_date, "source_file": obs['source_file']}

    # Investment accounts never appear in master/filtered at all -- their
    # rows are dropped during parsing itself (see parse.py, investment
    # statements never yield transaction rows) -- so they need their own
    # aliasing pass over investment_value_observations, using the same
    # shared alias_map. Per-account, since compute_investment_balances/
    # compute_investment_balance_series (metrics.py) key their output by
    # this alias to stop two same-institution accounts from silently
    # collapsing into one (the actual bug this item fixes -- investment
    # accounts had ZERO aliasing before this).
    for obs in investment_value_observations:
        obs['account_alias'] = get_account_alias(obs['institution'], 'investment', alias_map, obs.get('discriminator'))

    starting_balances = compute_starting_balances(dedup_master, opening_balance_observations, closing_balance_observations)
    for alias, entry in starting_balances.items():
        latest_stmt = latest_statement_by_account.get(alias)
        if latest_stmt is not None:
            entry["latest_statement_date"] = latest_stmt["date"]
            entry["latest_statement_source_file"] = latest_stmt["source_file"]

    # Collective checking/savings balance at the end of each calendar month
    # across the WHOLE dataset, for charting a running total next to
    # income/expense. Uses compute_reconciled_balance_series, NOT
    # compute_period_balances -- the latter anchors once at the start of
    # its window and projects forward for the rest, which is fine for a
    # short Balance Report query but would mean a single starting-balance
    # estimate compounding error across this account's entire multi-year
    # history. The reconciled series re-anchors to every real captured
    # statement balance as its date is reached, so error never compounds
    # past one statement-to-statement gap.
    cash_for_chart = dedup_master[dedup_master['Account_Type'].isin(['checking', 'savings'])]
    collective_balance_by_month = {}
    if not cash_for_chart.empty:
        reconciled = compute_reconciled_balance_series(cash_for_chart, opening_balance_observations, closing_balance_observations)
        for date_str in sorted(reconciled.get('Collective', {}).keys()):
            collective_balance_by_month[date_str[:7]] = reconciled['Collective'][date_str]

    # Same reconciled methodology, for credit card balance OWED (a
    # liability) instead of cash on hand -- invert_sign=True since a
    # charge should increase debt, not decrease it. Charted alongside
    # Balance so "what do I have" and "what do I owe" sit on the same
    # axis as Income/Expense.
    credit_for_chart = dedup_master[dedup_master['Account_Type'] == 'credit_card']
    collective_liabilities_by_month = {}
    daily_collective_liabilities = {}
    credit_card_anchor_dates = []
    if not credit_for_chart.empty:
        reconciled_liabilities = compute_reconciled_balance_series(
            credit_for_chart, opening_balance_observations, closing_balance_observations, invert_sign=True
        )
        daily_collective_liabilities = reconciled_liabilities.get('Collective', {})
        for date_str in sorted(daily_collective_liabilities.keys()):
            collective_liabilities_by_month[date_str[:7]] = daily_collective_liabilities[date_str]
        # Real statement-close dates, so the balance alert below can
        # compare owed balance to charges since the account's own last
        # billing cycle boundary instead of assuming one at calendar
        # month-end (see compute_credit_card_balance_alerts, metrics.py).
        credit_card_anchor_dates = get_statement_anchor_dates(credit_for_chart, closing_balance_observations)

    filtered['Category'] = filtered['Raw_Desc'].apply(lambda d: assign_category(d, extra_category_patterns))
    for cat, pat, amt in load_extra_amount_category_rules(private_dir):
        amt_mask = filtered['Raw_Desc'].astype(str).apply(lambda d: bool(pat.search(d))) & (filtered['Amount'].round(2) == round(amt, 2))
        filtered.loc[amt_mask, 'Category'] = cat
    filtered['Is_Income'] = (
        filtered['Account_Type'].isin(['checking', 'savings'])
        & (filtered['Amount'] > 0)
        & filtered['Raw_Desc'].apply(is_income)
    )
    filtered.loc[filtered['Is_Income'], 'Category'] = 'Income'
    filtered.loc[(filtered['Account_Type'] == 'credit_card') & (filtered['Amount'] > 0), 'Category'] = 'Card Credit / Refund'

    filtered['Suspicious_Positive_Expense'] = (
        (filtered['Amount'] > 0) & (filtered['Category'] != 'Other Discretionary')
    )

    # --- Redaction pass: this is the only ledger ever written to output/,
    # so no full account number or personal name ever lands anywhere an
    # AI/agent might read it (institution name and a truncated last-4
    # account fragment are fine in Account_Alias -- see CLAUDE.md). Reuses
    # the `alias_map` already loaded and minted into above for
    # dedup_master/investment accounts, rather than reloading -- every row
    # here hits an already-registered key, so this is just a lookup.
    known_name_lookup = build_known_name_lookup(load_known_names(private_dir), alias_map)
    code_prefixes = load_code_prefixes(private_dir)
    filtered['Account_Alias'] = filtered.apply(
        lambda r: get_account_alias(
            r['Institution'], r['Account_Type'], alias_map,
            r['Discriminator'] if pd.notna(r.get('Discriminator')) else None,
        ), axis=1,
    )
    filtered['Memo_Redacted'] = filtered['Raw_Desc'].apply(
        lambda t: redact_memo(t, alias_map, known_name_lookup, code_prefixes)
    )
    filtered['Merchant_Redacted'] = filtered['Memo_Redacted'].apply(shorten_merchant)
    alias_map_file = save_alias_map(private_dir, alias_map)

    ledger_file = os.path.join(output_dir, "redacted_ledger.csv")
    ledger_export_cols = [
        'Date', 'Account_Alias', 'Account_Type', 'Category',
        'Merchant_Redacted', 'Memo_Redacted', 'Amount', 'Month_Year',
        'Is_Income', 'Is_Transfer'
    ]
    ledger_df = (
        filtered.sort_values('Date')[ledger_export_cols]
        .rename(columns={'Merchant_Redacted': 'Merchant', 'Memo_Redacted': 'Memo'})
    )
    ledger_df.to_csv(ledger_file, index=False)

    # Mirrors the CSV above into MongoDB's `transactions` collection --
    # what the backend API queries directly (see backend/ledger.py,
    # backend/main.py's /api/transactions) instead of re-reading this CSV
    # on every request. The CSV itself is kept regardless (cheap, already
    # in memory, a portable backup) -- Mongo being unreachable here just
    # means the backend serves stale data until the next successful run,
    # not that this run fails.
    missing_date_count = int(ledger_df['Date'].isna().sum())
    if missing_date_count:
        # A pre-existing gap, not introduced by the Mongo write: a handful
        # of parsed rows have never had a real Date (silently written as a
        # blank CSV cell today). BSON has no concept of a missing/NaT
        # datetime -- pandas' NaT fails to encode outright -- so this is
        # normalized to an explicit null here rather than crashing the
        # whole run over rows that were already being kept, dateless, in
        # the CSV.
        logger.warning(
            f"{missing_date_count} transaction(s) have no Date (kept in the ledger regardless) -- "
            f"stored as a null Date in MongoDB, same as they already appear blank in {ledger_file}."
        )
    mongo_records = ledger_df.astype(object).where(ledger_df.notna(), None).to_dict('records')
    run_error_count = 0
    try:
        db.replace_transactions(mongo_records)
    except db.MongoUnavailable as e:
        logger.warning(f"Could not write transactions to MongoDB ({e}) -- backend API will serve stale/no data until this succeeds.")
        run_error_count += 1

    deposit_flow = filtered[filtered['Account_Type'].isin(['checking', 'savings'])]
    positive_deposits = deposit_flow[deposit_flow['Amount'] > 0]

    income_only = positive_deposits[positive_deposits['Is_Income']]
    other_credits = positive_deposits[~positive_deposits['Is_Income']]

    income_by_month = income_only.groupby('Month_Year')['Amount'].sum().to_dict()
    other_credit_by_month = other_credits.groupby('Month_Year')['Amount'].sum().to_dict()
    outflows = filtered[filtered['Amount'] < 0].groupby('Month_Year')['Amount'].sum().abs().to_dict()
    category_summary = filtered[filtered['Amount'] < 0].groupby(['Month_Year', 'Category'])['Amount'].sum().abs().unstack(fill_value=0).to_dict(orient='index')

    source_totals = {}
    for inst, grp in filtered.groupby('Account_Alias'):
        inst_acct_type = grp['Account_Type'].iloc[0]
        inst_inflow = 0.0 if inst_acct_type == 'credit_card' else grp[grp['Amount'] > 0]['Amount'].sum()
        inst_outflow = grp[grp['Amount'] < 0]['Amount'].sum().__abs__()
        cat_breakdown = grp[grp['Amount'] < 0].groupby('Category')['Amount'].sum().abs().to_dict()
        source_totals[inst] = {
            "account_type": inst_acct_type,
            "total_transactions": len(grp),
            "total_inflow": round(inst_inflow, 2),
            "total_outflow": round(inst_outflow, 2),
            "spending_by_category": {k: round(v, 2) for k, v in cat_breakdown.items()}
        }

    is_inc_mask = filtered['Raw_Desc'].apply(is_income)
    spend_df = filtered[(filtered['Amount'] < 0) & (~is_inc_mask) & (filtered['Clean_Merchant'] != "Unknown")]
    top_merchants = spend_df.groupby('Clean_Merchant')['Amount'].sum().abs().sort_values(ascending=False).head(20).to_dict()

    other_credit_merchants = other_credits.groupby('Clean_Merchant')['Amount'].sum().sort_values(ascending=False).head(20).to_dict()

    suspicious_df = filtered[filtered['Suspicious_Positive_Expense']]
    suspicious_total = round(suspicious_df['Amount'].sum(), 2)
    suspicious_merchants = suspicious_df.groupby('Clean_Merchant')['Amount'].sum().sort_values(ascending=False).head(20).to_dict()

    category_totals_all_time = compute_category_totals_all_time(filtered)
    # Same reconciled balance the Liabilities chart line uses (real
    # statement balances across every card), compared against recent
    # actual card spending -- so this alert can never disagree with what
    # the chart shows, unlike the old BofA-only charges-minus-payments
    # estimate it replaced.
    cc_charges_by_month = (
        filtered[(filtered['Account_Type'] == 'credit_card') & (filtered['Amount'] < 0)]
        .groupby('Month_Year')['Amount'].sum().abs().to_dict()
    )
    # Day-level charges (not the calendar-month bucketing above) so the
    # alert can sum exactly the charges made since the account's own
    # real statement-close date, not since the calendar month started.
    cc_charges_by_day = (
        filtered[(filtered['Account_Type'] == 'credit_card') & (filtered['Amount'] < 0)]
        .groupby(filtered['Date'].dt.date.astype(str))['Amount'].sum().abs().to_dict()
    )
    # The statement's own "Interest Charged On ..." line(s), by the date
    # they're printed on (always the statement's closing date, i.e. the
    # anchor itself) -- the authoritative "was a balance carried" signal
    # compute_credit_card_balance_alerts prefers over reconstructed
    # balance arithmetic. A date NOT present here means no such line was
    # found for that cycle (e.g. a CSV-only export), not that it read $0.
    interest_charge_df = filtered[
        (filtered['Account_Type'] == 'credit_card') & filtered['Raw_Desc'].apply(is_interest_charge)
    ]
    cc_interest_charged_by_day = (
        interest_charge_df.groupby(interest_charge_df['Date'].dt.date.astype(str))['Amount'].sum().abs().to_dict()
    )
    credit_card_balance_alerts = compute_credit_card_balance_alerts(
        daily_collective_liabilities, cc_charges_by_day, credit_card_anchor_dates, cc_interest_charged_by_day
    )
    recurring_candidates = detect_recurring_charges(filtered)
    investment_balances = compute_investment_balances(investment_value_observations)
    investment_value_total = round(sum(v["value"] for v in investment_balances.values()), 2)
    investment_balance_by_month = compute_investment_balance_series(investment_value_observations)

    stale_accounts = compute_stale_accounts(
        dedup_master, investment_value_observations, STALE_ACCOUNT_THRESHOLD_DAYS,
        statement_observations=statement_observations,
    )
    if stale_accounts:
        logger.warning(
            f"{len(stale_accounts)} account(s) have no activity within their staleness threshold -- "
            f"you may be missing a recent statement: "
            + ", ".join(f"{a['account_alias']} (last seen {a['last_activity_date']}, {a['days_stale']}d ago)" for a in stale_accounts)
        )

    monthly_cash_flow = {
        m: {
            "income": round(income_by_month.get(m, 0), 2),
            "other_inflow_unclassified": round(other_credit_by_month.get(m, 0), 2),
            "total_inflow": round(income_by_month.get(m, 0) + other_credit_by_month.get(m, 0), 2),
            "outflow": round(outflows.get(m, 0), 2),
            "net_surplus": round(income_by_month.get(m, 0) + other_credit_by_month.get(m, 0) - outflows.get(m, 0), 2),
            "savings_rate_pct": (
                round(100 * (income_by_month.get(m, 0) + other_credit_by_month.get(m, 0) - outflows.get(m, 0))
                      / (income_by_month.get(m, 0) + other_credit_by_month.get(m, 0)), 2)
                if (income_by_month.get(m, 0) + other_credit_by_month.get(m, 0)) > 0 else None
            ),
        } for m in sorted(set(income_by_month.keys()) | set(other_credit_by_month.keys()) | set(outflows.keys()))
    }
    # The health score gets its own outflow/savings-rate figures, excluding
    # voluntary investment contributions and tax payments (see
    # HEALTH_SCORE_EXCLUDED_CATEGORIES) -- those aren't "unstable spending,"
    # so counting them here would misrepresent both the savings-rate and
    # spend-stability components. monthly_cash_flow itself (used for the
    # Income vs Expense chart, category totals, etc.) stays the accurate,
    # unfiltered figure.
    health_outflows = (
        filtered[(filtered['Amount'] < 0) & (~filtered['Category'].isin(HEALTH_SCORE_EXCLUDED_CATEGORIES))]
        .groupby('Month_Year')['Amount'].sum().abs().to_dict()
    )
    health_cash_flow = {
        m: {
            "outflow": round(health_outflows.get(m, 0), 2),
            "savings_rate_pct": (
                round(100 * (income_by_month.get(m, 0) + other_credit_by_month.get(m, 0) - health_outflows.get(m, 0))
                      / (income_by_month.get(m, 0) + other_credit_by_month.get(m, 0)), 2)
                if (income_by_month.get(m, 0) + other_credit_by_month.get(m, 0)) > 0 else None
            ),
        } for m in sorted(set(income_by_month.keys()) | set(other_credit_by_month.keys()) | set(health_outflows.keys()))
    }
    financial_health_score = compute_financial_health_score(
        health_cash_flow, collective_balance_by_month, collective_liabilities_by_month, cc_charges_by_month,
        investment_value_total
    )

    elapsed_time = round(time.time() - start_time, 2)

    summary_payload = {
        "metadata": {
            "execution_time_seconds": elapsed_time,
            "total_raw_transactions": total_raw,
            "total_analyzed_transactions": len(filtered),
            "future_dated_transactions_dropped": future_dated_count,
            "internal_transfers_excluded": transfers_count,
            "exact_duplicates_removed": exact_duplicates_count,
            "date_range": f"{filtered['Date'].min().date()} to {filtered['Date'].max().date()}",
            "institutions_detected": list(filtered['Account_Alias'].unique()),
            "log_file": log_filename,
            "ledger_file": ledger_file
        },
        "breakdown_by_institution": source_totals,
        "starting_balances": starting_balances,
        "investment_balances": investment_balances,
        "investment_balance_by_month": investment_balance_by_month,
        "collective_balance_by_month": collective_balance_by_month,
        "collective_liabilities_by_month": collective_liabilities_by_month,
        "monthly_cash_flow": monthly_cash_flow,
        "financial_health_score": financial_health_score,
        "category_spending_by_month": category_summary,
        "category_totals_all_time": category_totals_all_time,
        "top_spending_merchants": {k: round(v, 2) for k, v in top_merchants.items()},
        "unclassified_inflow_merchants_REVIEW_ME": {k: round(v, 2) for k, v in other_credit_merchants.items()},
        "suspicious_positive_expense_merchants_REVIEW_ME": {
            "total_amount": suspicious_total,
            "transaction_count": int(len(suspicious_df)),
            "merchants": {k: round(v, 2) for k, v in suspicious_merchants.items()}
        },
        "credit_card_balance_alerts": credit_card_balance_alerts,
        "likely_recurring_charges": recurring_candidates,
        "stale_accounts": stale_accounts,
    }

    summary_payload = _json_safe(summary_payload)
    out_file = os.path.join(output_dir, "financial_summary.json")
    with open(out_file, "w") as f:
        json.dump(summary_payload, f, indent=2)

    report_file = os.path.join(output_dir, "financial_report.html")
    with open(report_file, "w", encoding="utf-8") as f:
        f.write(generate_html_report(summary_payload))

    # Content-free run telemetry -- timestamps/durations/counts only, never
    # a filename/merchant/amount (see db.record_pipeline_run's docstring).
    # Never allowed to fail the run: Mongo being briefly down just means
    # this run's telemetry doesn't get recorded, same graceful-degrade
    # treatment as the transactions-collection write above.
    try:
        db.record_pipeline_run({
            "timestamp": datetime.now().isoformat(),
            "duration_seconds": elapsed_time,
            "files_parsed": cache_stats["cache_hits"] + cache_stats["cache_misses"],
            "cache_hits": cache_stats["cache_hits"],
            "cache_misses": cache_stats["cache_misses"],
            "error_count": run_error_count,
        })
    except db.MongoUnavailable as e:
        logger.warning(f"Could not record pipeline_runs telemetry ({e}).")

    logger.info(f"=== Extraction Complete in {elapsed_time}s ===")
    logger.info(f"Institutions Identified: {summary_payload['metadata']['institutions_detected']}")
    logger.info(f"Credit Card Balance Alerts: {len(credit_card_balance_alerts)} month(s) flagged out of {len(collective_liabilities_by_month)} reconciled.")
    logger.info(f"Redacted transaction ledger saved to: {ledger_file}")
    logger.info(f"Alias map (private, never read by AI) saved to: {alias_map_file}")
    logger.info(f"Summary JSON saved to: {out_file}")
    logger.info(f"HTML report saved to: {report_file}")
    logger.info(f"Log file saved to: {log_filename}")
    return summary_payload

def main():
    parser = argparse.ArgumentParser(description="Parse bank/credit-card statements into a categorized summary.")
    parser.add_argument("--raw-csv-dir", default=DEFAULT_RAW_CSV_DIR, help="Directory containing CSV statement exports.")
    parser.add_argument("--pdf-dir", default=DEFAULT_PDF_DIR, help="Directory containing PDF statements.")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR, help="Directory to write output files to.")
    parser.add_argument("--log-dir", default=DEFAULT_LOG_DIR, help="Directory to write log files to.")
    parser.add_argument("--private-dir", default=DEFAULT_PRIVATE_DIR, help="Directory holding the alias map (name/account -> alias). Never read by AI.")
    parser.add_argument(
        "--clear-cache", action="store_true",
        help="Wipe the Mongo raw_parse_cache before running, forcing every file to be re-parsed. "
             "Use this to force a reparse without bumping PARSER_VERSION in config.py.",
    )
    parser.add_argument(
        "--reset-generic-aliases", action="store_true",
        help="Strip any cached alias-map entry whose value is a bare account-type label "
             "(\"Checking 3\", \"Credit Card 2\") rather than a real bank name, so it gets "
             "re-minted under the current per-institution aliasing logic on this run. Only "
             "touches the alias map (private/pii_alias_map.json) -- does not require "
             "--clear-cache and never exposes the map's contents.",
    )
    parser.add_argument(
        "--discover", action="store_true",
        help="Instead of running the pipeline, scan raw_csv_dir/pdf_dir/private_dir and write "
             "candidate entries for known_names.txt, known_code_prefixes.txt, "
             "account_filename_overrides.txt, and known_transfer_keywords.txt to sibling "
             "*.suggested.txt files in private_dir, for you to review and merge yourself -- "
             "nothing here is auto-applied, and the live config files are never touched.",
    )
    args = parser.parse_args()
    if args.discover:
        counts = run_discovery(args.raw_csv_dir, args.pdf_dir, args.private_dir)
        print("Discovery complete -- review each *.suggested.txt file yourself before merging:")
        for filename, count in counts.items():
            print(f"  {os.path.join(args.private_dir, filename)}: {count} candidate(s)")
        return
    run_pipeline(
        args.raw_csv_dir, args.pdf_dir, args.output_dir, args.log_dir, args.private_dir,
        clear_cache=args.clear_cache, reset_generic_aliases=args.reset_generic_aliases,
    )
