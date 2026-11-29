"""
Transaction-level parsing: CSV/PDF statement ingestion, merchant cleanup,
and the classification predicates (income/transfer/refund/category) used
to normalize a raw statement row into the ledger schema.
"""

import logging
import os
import re
from datetime import datetime

import pandas as pd
import pdfplumber

from .config import _ACCOUNT_DISCRIMINATOR_RE, _CATEGORY_RE, _CC_REFUND_RE, _CLOSING_BALANCE_RE, _FORCE_TRANSFER_RE, _INCOME_RE, _INTEREST_CHARGE_RE, _INVESTMENT_OPENING_VALUE_RE, _INVESTMENT_PERIOD_RE, _INVESTMENT_VALUE_RE, _INVESTMENT_VALUE_SPECIFIC_RE, _MERCHANT_CANONICALIZATION_RE, _OPENING_BALANCE_RE, _STATEMENT_PERIOD_RE, _SUMMARY_RE, _TRANSFER_RE, BALANCE_ALIASES, DATE_ALIASES, DESC_ALIASES, MONTH_MAP
from .identify import get_bank_family, get_filename_discriminator_override, identify_account

logger = logging.getLogger(__name__)

def fix_cross_year_pdf_dates(df: pd.DataFrame) -> pd.DataFrame:
    """Corrects a specific PDF year-inference gap: parse_pdf_file assigns
    ONE default_year (from the filename or statement text -- almost
    always reflecting the statement's CLOSING date) to every dateless
    transaction line in the file. That's correct for a statement that
    falls entirely within one calendar year, but wrong for one spanning
    a December/January boundary -- its December transactions get the
    SAME (wrong, one-year-too-late) year as its January ones, e.g. a
    statement titled "eStmt_2024-01-27.pdf" mislabeling real December
    2023 charges as December 2024. Confirmed in this dataset via date
    clustering alone (Institution/Source_File groups containing both
    month 12 and month 1 rows sharing one year) -- never by opening the
    PDF.

    Fixed content-blind, purely from date ordering within each
    (Source_File, Institution) group: bank/CC statements list
    transactions in ascending calendar order, so walking a group
    BACKWARD from its most recent (correctly-dated, since default_year
    anchors to the statement's close) row, any earlier row whose month
    jumps up by more than one relative to the nearest later row it
    precedes must actually belong to the year before -- the year-boundary
    wrap this file's single default_year missed. This mislabeling was
    also silently deleting the affected December transactions outright:
    tagged a year later than they should be, they landed ~11 months from
    the rest of the file's dates, which tripped the existing >60-day
    outlier-gap rejection below and dropped them as if they were
    boilerplate -- so this needs to run BEFORE that rejection, not just
    to fix the label but to stop it from being triggered at all."""
    if df.empty or 'Date' not in df.columns:
        return df
    for _, group in df.groupby(['Source_File', 'Institution'], sort=False):
        year_shift = 0
        prev_month = None
        for i in reversed(list(group.index)):
            d = df.at[i, 'Date']
            if pd.isna(d):
                continue
            orig_month = d.month
            if prev_month is not None and orig_month > prev_month + 1:
                year_shift -= 1
            if year_shift != 0:
                df.at[i, 'Date'] = d.replace(year=d.year + year_shift)
            prev_month = orig_month
    return df

def clean_merchant(desc: str, extra_canonicalization: list = None) -> str:
    if not isinstance(desc, str):
        return "Unknown"
    for pattern, canonical in _MERCHANT_CANONICALIZATION_RE:
        if pattern.search(desc):
            return canonical
    for pattern, canonical in (extra_canonicalization or ()):
        if pattern.search(desc):
            return canonical
    desc = re.sub(r"^\s*[\d,]+\.\d{2}\s+\d{1,2}/\d{1,2}(?:/\d{2,4})?\s*", "", desc)
    desc = re.sub(r"[#*]\S+", "", desc)
    desc = re.sub(r"\b\d{4,}\b", "", desc)
    desc = re.sub(r"\s+", " ", desc).strip().title()
    return desc[:30] if len(desc) > 1 else "Unknown"

def is_summary_line(desc: str) -> bool:
    text = str(desc)
    return any(p.search(text) for p in _SUMMARY_RE)

def _parse_balance_amount(raw: str):
    raw = raw.replace('$', '').replace(',', '').strip()
    try:
        return -float(raw[:-1]) if raw.endswith('-') else float(raw)
    except ValueError:
        return None

def extract_opening_balance(desc: str):
    """Pulls the dollar figure off a "Beginning Balance"/"Previous Balance"
    line, if `desc` is one. Returns None for anything else (including a
    line that matches is_summary_line for a different reason)."""
    m = _OPENING_BALANCE_RE.search(str(desc))
    return _parse_balance_amount(m.group(1)) if m else None

def extract_closing_balance(desc: str):
    """Pulls the dollar figure off an "Ending Balance"/"New Balance" line,
    if `desc` is one -- the account's actual balance as of that statement,
    straight from the statement itself rather than approximated by summing
    every transaction since the starting balance."""
    m = _CLOSING_BALANCE_RE.search(str(desc))
    return _parse_balance_amount(m.group(1)) if m else None

def extract_investment_value(desc: str):
    """Pulls the dollar figure off an investment/brokerage statement's own
    "Account Value"/"Portfolio Value"/"Net Worth" summary line -- the
    investment-account analog of extract_closing_balance. Tries each
    pattern in turn since brokerage statement phrasing varies far more than
    a bank's fairly fixed "Ending Balance"/"New Balance" wording; if none
    of these match a given statement, the value just silently isn't
    captured (same graceful-miss behavior as every other balance regex
    here) rather than raising or guessing."""
    text = str(desc)
    for pattern in _INVESTMENT_VALUE_RE:
        m = pattern.search(text)
        if m:
            return _parse_balance_amount(m.group(1))
    return None

def extract_investment_value_specific(desc: str):
    """Like extract_investment_value, but only the well-anchored "Ending/
    Total/Net Portfolio/Account Value" phrasing -- never the broader
    "account value"/"net worth alone" fallback patterns. Used by
    parse_pdf_file to decide whether a page's match is trustworthy enough
    to overwrite an already-captured closing value: a later holdings-
    detail page's own smaller per-position "Account Value" figure must
    never be allowed to clobber an already-found front-page total (see
    _INVESTMENT_VALUE_SPECIFIC_RE in config.py for why)."""
    m = _INVESTMENT_VALUE_SPECIFIC_RE.search(str(desc))
    return _parse_balance_amount(m.group(1)) if m else None

def extract_investment_opening_value(desc: str):
    """Pulls the dollar figure off an investment/brokerage statement's own
    "Beginning Portfolio Value" line -- the investment-account analog of
    extract_opening_balance."""
    text = str(desc)
    for pattern in _INVESTMENT_OPENING_VALUE_RE:
        m = pattern.search(text)
        if m:
            return _parse_balance_amount(m.group(1))
    return None

def extract_investment_period(text: str):
    """Pulls the (start_date, end_date) ISO-string pair off an investment
    statement's own printed reporting period (e.g. "INVESTMENT REPORT
    July 1, 2026 - July 31, 2026"). Returns (None, None) when the
    statement doesn't carry this line -- callers fall back to the file's
    mtime as a rough as-of-date proxy, same graceful-miss behavior as
    every other balance regex here."""
    m = _INVESTMENT_PERIOD_RE.search(str(text))
    if not m:
        return None, None
    try:
        start = datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat()
        end = datetime.strptime(m.group(2), "%B %d, %Y").date().isoformat()
        return start, end
    except ValueError:
        return None, None

def extract_statement_period_end(text: str):
    """Pulls a checking/savings/credit-card statement's own printed
    period-end or closing date (e.g. "Statement Period 07/01/2026 -
    07/31/2026", "Closing Date: 07/31/2026") -- the bank-statement analog
    of extract_investment_period's period_end, giving the account-balances
    table a real "which statement was this" date that doesn't depend on
    that statement having any transactions near its own closing date (see
    _STATEMENT_PERIOD_RE in config.py). Tries each pattern in turn, most
    specific label first; returns None (graceful miss, same convention as
    every other extract_* function here) if nothing matches, in which case
    the caller falls back to the file's mtime same as investment statements
    without a printed period."""
    text = str(text)
    for pattern, fmt in _STATEMENT_PERIOD_RE:
        m = pattern.search(text)
        if not m:
            continue
        try:
            return datetime.strptime(m.group(1), fmt).date().isoformat()
        except ValueError:
            continue
    return None

def extract_account_discriminator(text: str):
    """Pulls the last 4 digits of an account/routing number off statement
    text, if present -- used only to tell two accounts of the same
    institution+type apart (see get_account_alias in redact.py). Tries
    each pattern in turn; returns None (graceful miss, same convention as
    every other extract_* function here) if nothing matches, in which case
    the caller falls back to plain sequential numbering instead of a
    real-digit-based alias."""
    text = str(text)
    for pattern in _ACCOUNT_DISCRIMINATOR_RE:
        m = pattern.search(text)
        if m:
            return m.group(1)
    return None

def is_internal_transfer(desc: str, extra_patterns: tuple = (), extra_category_patterns: dict = None) -> bool:
    text = str(desc)
    if extra_category_patterns and any(p.search(text) for pats in extra_category_patterns.values() for p in pats):
        return False
    if any(p.search(text) for p in _FORCE_TRANSFER_RE):
        return True
    if is_income(text):
        return False
    return any(p.search(text) for p in _TRANSFER_RE) or any(p.search(text) for p in extra_patterns)

def is_income(desc: str) -> bool:
    text = str(desc)
    return any(p.search(text) for p in _INCOME_RE)

def is_credit_card_refund(desc: str) -> bool:
    text = str(desc)
    return any(p.search(text) for p in _CC_REFUND_RE)

def is_interest_charge(desc: str) -> bool:
    """A statement-printed "Interest Charged On ..." line -- see
    INTEREST_CHARGE_KEYWORDS (config.py) for why this is the
    authoritative "was a balance carried" signal compute_credit_card_
    balance_alerts (metrics.py) prefers over reconstructed arithmetic."""
    text = str(desc)
    return any(p.search(text) for p in _INTEREST_CHARGE_RE)

def assign_category(desc: str, extra_category_patterns: dict = None) -> str:
    text = str(desc)
    extra_category_patterns = extra_category_patterns or {}
    for category, patterns in extra_category_patterns.items():
        if any(p.search(text) for p in patterns):
            return category
    for category, patterns in _CATEGORY_RE.items():
        if any(p.search(text) for p in patterns):
            return category
    return "Other Discretionary"

def compute_polarity(raw_desc: pd.Series, raw_amount: pd.Series, acct_type: str, institution: str = "") -> pd.Series:
    if acct_type == "credit_card":
        is_refund = raw_desc.apply(is_credit_card_refund)
        positive_count = int((raw_amount > 0).sum())
        negative_count = int((raw_amount < 0).sum())

        # A per-institution "trust"/"invert" convention assumes every source
        # file for that institution agrees on which sign means a charge --
        # false in practice: BofA's PDF-extracted statements render a charge
        # as positive while BofA's own CSV export renders it negative, and
        # Amex's two different CSV exports (activity.csv vs stmt.csv)
        # disagree with EACH OTHER the same way. A boolean "does this file
        # contain any of both signs" can't tell a genuinely-mixed file from
        # a systematically-inverted one, since real statements always have
        # a handful of payments/credits mixed into mostly-one-sign charges.
        #
        # The reliable per-file signal is which sign is the STRONG
        # MAJORITY: any real statement has far more ordinary charges than
        # payments/credits, so majority = charges (should end up negative)
        # and minority = payments/credits (should end up positive) --
        # regardless of which raw sign the source happened to use. This
        # self-calibrates per file without needing a static institution-level
        # guess at all.
        if positive_count == 0 or negative_count == 0:
            # No minority-sign rows in this file to calibrate the majority
            # rule against. Every source file actually observed in this
            # project has at least one minority-sign row (see
            # diagnose_credit_card_sign_conventions output), so this is an
            # unobserved edge case -- default to the same
            # debit-negative-unless-refund treatment used everywhere else in
            # this function, rather than trusting a static per-institution
            # guess that's already been shown wrong for the bulk of the real
            # data (a whole institution can't be assumed to use one sign
            # convention -- see the class comment above).
            amount = -raw_amount.abs()
        elif positive_count > negative_count:
            amount = -raw_amount.copy()
        else:
            amount = raw_amount.copy()

        amount = amount.mask(is_refund & (amount < 0), amount.abs())
        return amount

    is_inc = raw_desc.apply(is_income)
    has_mixed_signs = (raw_amount > 0).any() and (raw_amount < 0).any()
    if has_mixed_signs:
        amount = raw_amount.copy()
        amount.loc[is_inc] = amount.loc[is_inc].abs()
        return amount
    amount = -raw_amount.abs()
    return amount.mask(is_inc, raw_amount.abs())

def parse_csv_file(filepath: str, opening_balances: list = None, closing_balances: list = None, investment_values: list = None, account_overrides: dict = None, discriminator_overrides: dict = None, extra_merchant_canonicalization: list = None) -> pd.DataFrame:
    df = None
    filename = os.path.basename(filepath)
    sample_text = ""
    lines = []

    try:
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()
            sample_text = " ".join(lines[:100])
    except Exception as e:
        logger.warning(f"[SKIPPED] {filename}: could not read file ({e}).")
        return pd.DataFrame()

    try:
        df = pd.read_csv(filepath)
    except Exception:
        df = None

    if df is not None and df.shape[1] >= 3:
        first_col_header = str(df.columns[0]).strip()
        if re.match(r"^\d{1,2}/\d{1,2}/\d{2,4}$", first_col_header):
            if df.shape[1] == 5:
                df = pd.read_csv(filepath, header=None, names=['Date', 'Description', 'Debit', 'Credit', 'Balance'])
            elif df.shape[1] == 4:
                df = pd.read_csv(filepath, header=None, names=['Date', 'Description', 'Amount', 'Balance'])
            elif df.shape[1] == 3:
                df = pd.read_csv(filepath, header=None, names=['Date', 'Description', 'Amount'])

    if df is None or not any(c.lower().strip() in DATE_ALIASES for c in df.columns):
        try:
            header_idx = None
            for idx, line in enumerate(lines[:25]):
                l_low = line.lower()
                if any(alias in l_low for alias in DATE_ALIASES) and ('amount' in l_low or 'payee' in l_low or 'description' in l_low):
                    header_idx = idx
                    break
            if header_idx is not None:
                df = pd.read_csv(filepath, skiprows=header_idx, on_bad_lines='skip')
        except Exception:
            pass

    if df is None or df.empty:
        logger.warning(f"[SKIPPED] {filename}: No readable tabular data found.")
        return pd.DataFrame()

    cols = {str(c).lower().strip(): c for c in df.columns}
    normalized = pd.DataFrame()

    date_col = next((cols[k] for k in DATE_ALIASES if k in cols), None)
    if not date_col:
        logger.warning(f"[SKIPPED] {filename}: Date column missing.")
        return pd.DataFrame()
    normalized['Date'] = pd.to_datetime(df[date_col], errors='coerce')

    desc_col = next((cols[k] for k in DESC_ALIASES if k in cols), None)
    raw_desc = df[desc_col].astype(str) if desc_col else pd.Series(["Unknown"] * len(df))
    normalized['Raw_Desc'] = raw_desc
    normalized['Clean_Merchant'] = raw_desc.apply(lambda d: clean_merchant(d, extra_merchant_canonicalization))

    inst_name, acct_type = identify_account(filename, " ".join(cols.keys()), sample_text, account_overrides)
    normalized['Institution'] = inst_name
    normalized['Account_Type'] = acct_type
    normalized['Source_File'] = filename

    # Last 4 digits of the account number, if this CSV's own text (header
    # rows, disclosures) prints one -- used only to disambiguate two
    # accounts of the same institution+type (see get_account_alias in
    # redact.py). None when not found; graceful miss, same as every other
    # extract_* call in this function. A filename-literal override (see
    # get_filename_discriminator_override) takes precedence when present --
    # a specific, human-confirmed "this file is the same real account as
    # ...XXXX" fact beats a content-based guess.
    discriminator = get_filename_discriminator_override(filename, discriminator_overrides) or extract_account_discriminator(sample_text)
    normalized['Discriminator'] = discriminator

    # This file's own printed statement period-end/closing date, if any
    # (see extract_statement_period_end) -- most CSV exports never print
    # one at all (graceful miss -> None), but some banks' CSVs do carry a
    # header/disclosure line with it.
    statement_date = extract_statement_period_end(sample_text)

    if opening_balances is not None:
        for desc in raw_desc:
            bal = extract_opening_balance(desc)
            if bal is not None:
                opening_balances.append({
                    "institution": inst_name, "account_type": acct_type,
                    "balance": bal, "source_file": filename, "discriminator": discriminator,
                })
                break

    if closing_balances is not None:
        # Last match wins, not first -- a closing/ending balance is more
        # likely to be restated later in the document (e.g. a final
        # account summary) than a beginning balance is.
        last_closing = None
        for desc in raw_desc:
            bal = extract_closing_balance(desc)
            if bal is not None:
                last_closing = bal
        if last_closing is not None:
            closing_balances.append({
                "institution": inst_name, "account_type": acct_type,
                "balance": last_closing, "source_file": filename, "discriminator": discriminator,
                "statement_date": statement_date,
            })

    if ('debit' in cols or 'withdrawals' in cols) and ('credit' in cols or 'deposits' in cols):
        deb_col = cols.get('debit', cols.get('withdrawals'))
        crd_col = cols.get('credit', cols.get('deposits'))
        debit = pd.to_numeric(df[deb_col].astype(str).str.replace(r'[\$,]', '', regex=True), errors='coerce').fillna(0).abs()
        credit = pd.to_numeric(df[crd_col].astype(str).str.replace(r'[\$,]', '', regex=True), errors='coerce').fillna(0).abs()
        normalized['Raw_Amount'] = credit - debit
    elif 'amount' in cols:
        amt = pd.to_numeric(df[cols['amount']].astype(str).str.replace(r'[\$,]', '', regex=True), errors='coerce')
        normalized['Raw_Amount'] = amt
    elif 'amount ($)' in cols:
        amt = pd.to_numeric(df[cols['amount ($)']].astype(str).str.replace(r'[\$,]', '', regex=True), errors='coerce')
        normalized['Raw_Amount'] = amt
    else:
        logger.warning(f"[SKIPPED] {filename}: Amount column missing.")
        return pd.DataFrame()

    normalized['Amount'] = compute_polarity(normalized['Raw_Desc'], normalized['Raw_Amount'], acct_type, inst_name)
    normalized = normalized[~normalized['Raw_Desc'].apply(is_summary_line)]
    valid = normalized.dropna(subset=['Date', 'Amount'])

    # Some CSV exports carry their own running-balance column -- if this
    # file has one, the balance on its chronologically-latest row is a
    # direct, actual current balance (not summed/estimated), the same role
    # extract_closing_balance plays for a PDF's narrative "Ending Balance"
    # line. No PDF statement can ever cover a CSV export's own most recent
    # rows, so without this, an account whose latest activity lives only in
    # a CSV never gets anything but an estimated current balance.
    if acct_type == 'investment':
        # A CSV export's own balance/value column (when present) is the
        # investment-account analog of the block below -- routed to
        # investment_values instead of closing_balances (compute_starting_
        # balances only ever looks at checking/savings) and keyed by the
        # CSV's own latest transaction date, a real as-of date rather than
        # the file-mtime approximation the PDF path has to fall back to.
        # No transaction rows are ever kept for this account type -- see
        # the matching comment in parse_pdf_file for why.
        if investment_values is not None and not valid.empty:
            bal_col = next((cols[k] for k in BALANCE_ALIASES if k in cols), None)
            if bal_col is not None:
                bal_series = pd.to_numeric(
                    df.loc[valid.index, bal_col].astype(str).str.replace(r'[\$,]', '', regex=True), errors='coerce'
                ).dropna()
                if not bal_series.empty:
                    last_idx = valid.loc[bal_series.index, 'Date'].idxmax()
                    investment_values.append({
                        "institution": inst_name,
                        "balance": round(float(bal_series.loc[last_idx]), 2),
                        "as_of_date": valid.loc[last_idx, 'Date'].date().isoformat(),
                        "source_file": filename,
                        "discriminator": discriminator,
                    })
        logger.info(f"[PARSED] {filename} -> {inst_name} (investment snapshot only, 0 transaction rows kept)")
        return pd.DataFrame()

    if closing_balances is not None and not valid.empty:
        bal_col = next((cols[k] for k in BALANCE_ALIASES if k in cols), None)
        if bal_col is not None:
            bal_series = pd.to_numeric(
                df.loc[valid.index, bal_col].astype(str).str.replace(r'[\$,]', '', regex=True), errors='coerce'
            ).dropna()
            if not bal_series.empty:
                last_idx = valid.loc[bal_series.index, 'Date'].idxmax()
                closing_balances.append({
                    "institution": inst_name, "account_type": acct_type,
                    "balance": round(float(bal_series.loc[last_idx]), 2), "source_file": filename,
                    "discriminator": discriminator, "statement_date": statement_date,
                })

    logger.info(f"[PARSED] {filename} -> {inst_name} ({len(valid)} transactions)")
    return valid

def parse_pdf_file(filepath: str, opening_balances: list = None, closing_balances: list = None, investment_values: list = None, account_overrides: dict = None, extra_merchant_canonicalization: list = None) -> pd.DataFrame:
    filename = os.path.basename(filepath)
    records = []
    all_text = ""

    try:
        with pdfplumber.open(filepath) as pdf:
            # Search the WHOLE document for a year token, not just the first
            # page -- a statement's date only appearing in a header further
            # in (or on a continuation page) was previously invisible here.
            page_texts = [page.extract_text() or "" for page in pdf.pages]
            first_page_text = page_texts[0] if page_texts else ""
            all_text = " ".join(page_texts)

            year_match = re.search(r"\b(20[0-3]\d)\b", filename) or re.search(r"\b(20[0-3]\d)\b", all_text)
            if year_match:
                default_year = year_match.group(1)
            else:
                # No year printed anywhere on the statement (generic
                # filename, a 2-digit-year-only header, etc.). Falling back
                # to "today's year" is actively wrong for a historical
                # statement -- it drifts every time the pipeline is re-run,
                # and for anything processed near year-end it silently
                # mislabels transactions into the future (this is exactly
                # how a handful of real transactions ended up dated
                # Aug-Dec 2026 while the pipeline was run in Aug 2026). The
                # file's own saved-on/downloaded-on timestamp is a much
                # closer proxy for the real statement year than the
                # processing date, so use that instead -- but always warn,
                # since it's still a best-effort guess.
                try:
                    default_year = str(datetime.fromtimestamp(os.path.getmtime(filepath)).year)
                except OSError:
                    default_year = str(datetime.now().year)
                logger.warning(
                    f"[YEAR FALLBACK] {filename}: no year found in filename or statement text; "
                    f"using the file's saved-on year ({default_year}) as a best guess -- verify manually."
                )

            chase_regex = re.compile(r"^(\d{1,2}/\d{1,2}(?:/\d{2,4})?)\s+\d{1,2}/\d{1,2}(?:/\d{2,4})?\s+(.*?)\s+(-?\$?[\d,]+\.\d{2}-?)(?:\s+[\d,]+\.\d{2})?$")
            std_regex = re.compile(r"^(\d{1,2}/\d{1,2}(?:/\d{2,4})?)\s+(.*?)\s+(-?\$?[\d,]+\.\d{2}-?)(?:\s+[\d,]+\.\d{2})?$")
            td_regex = re.compile(r"^([A-Za-z]{3})\s+(\d{1,2})\s+(.*?)\s+(-?\$?[\d,]+\.\d{2}-?)(?:\s+[\d,]+\.\d{2})?$")

            # Determine initial family and account type from first page or filename fallback
            init_inst, init_acct_type = identify_account(filename, "", first_page_text, account_overrides)
            file_family = get_bank_family(init_inst)
            file_acct_type = init_acct_type

            current_inst = init_inst
            current_acct_type = init_acct_type

            # Keyed by whichever institution is "current" on the page a
            # balance line is found on, not the file's single primary
            # identified account -- a combined statement (a BofA "Adv Plus
            # Banking" checking + linked savings statement, in this
            # dataset) carries a beginning/ending balance line for EACH
            # linked account on its own section/page, and tying every
            # balance found anywhere in the file to just one institution
            # either drops the other account's balance entirely or
            # attaches the wrong number to it. First opening balance seen
            # per institution wins; last closing balance seen wins (a
            # closing/ending balance is more likely to be restated later,
            # e.g. in a final account summary, than a beginning balance is).
            file_opening = {}
            file_closing = {}
            # Account_Type at the moment each balance was captured for a
            # given institution -- needed downstream (compute_stale_accounts)
            # to pick the right staleness threshold for an account that has
            # a real captured balance but zero transaction rows in this file
            # (a statement covering a period with no activity), where there's
            # no transaction row to read Account_Type off of otherwise. The
            # CSV path already carries this on every closing_balances entry;
            # this brings the PDF path to parity.
            file_opening_type = {}
            file_closing_type = {}
            file_investment_value = {}
            # Last 4 digits of the account number, per current_inst -- same
            # "first match wins" convention as file_opening (an account
            # number is stable across a statement, so whichever page prints
            # it first is as good as any other). Used only to disambiguate
            # two accounts of the same institution+type (see
            # get_account_alias in redact.py).
            file_discriminator = {}

            for text in page_texts:
                if not text:
                    continue
                text_lower = text.lower()

                # Detect strong header shifts on this page, restricted strictly to active family and account category
                if file_family == "chase" and file_acct_type in ["checking", "savings"]:
                    if "total checking" in text_lower or "checking summary" in text_lower or "chase checking" in text_lower:
                        current_inst = "Chase Checking"
                        current_acct_type = "checking"
                    elif "chase savings" in text_lower or "savings summary" in text_lower:
                        current_inst = "Chase Savings"
                        current_acct_type = "savings"
                elif file_family == "bofa" and file_acct_type in ["checking", "savings"]:
                    if "regular savings" in text_lower or "interest earned" in text_lower or "percentage yield earned" in text_lower:
                        current_inst = "BofA Savings"
                        current_acct_type = "savings"
                    elif "bank of america checking" in text_lower or "bofa checking" in text_lower or "adv plus banking" in text_lower or "withdrawals and other subtractions" in text_lower or "deposits and other additions" in text_lower:
                        current_inst = "BofA Checking"
                        current_acct_type = "checking"
                elif file_family == "td" and file_acct_type in ["checking", "savings"]:
                    if "td convenience checking" in text_lower or "td checking" in text_lower:
                        current_inst = "TD Bank Checking"
                        current_acct_type = "checking"
                elif current_inst is None:
                    current_inst, current_acct_type = identify_account(filename, "", text, account_overrides)

                if current_inst not in file_discriminator:
                    disc = extract_account_discriminator(text)
                    if disc is not None:
                        file_discriminator[current_inst] = disc

                if opening_balances is not None and current_inst not in file_opening:
                    bal = extract_opening_balance(text)
                    if bal is not None:
                        file_opening[current_inst] = bal
                        file_opening_type[current_inst] = current_acct_type
                if closing_balances is not None:
                    bal = extract_closing_balance(text)
                    if bal is not None:
                        file_closing[current_inst] = bal
                        file_closing_type[current_inst] = current_acct_type
                if investment_values is not None and current_acct_type == 'investment':
                    entry = file_investment_value.setdefault(current_inst, {})
                    # Once a SPECIFIC match (the well-anchored "Ending
                    # Portfolio Value" phrasing) has been found anywhere in
                    # this file, it's locked in for good -- neither a later
                    # specific match nor any broad-pattern match is allowed
                    # to overwrite it. Only while no specific match has
                    # been found yet does a broad match (account value/net
                    # worth alone) get used, as a fallback for statements
                    # that never print the specific phrasing at all.
                    if not entry.get('closing_is_specific'):
                        specific_val = extract_investment_value_specific(text)
                        if specific_val is not None:
                            entry['closing'] = specific_val
                            entry['closing_is_specific'] = True
                        else:
                            broad_val = extract_investment_value(text)
                            if broad_val is not None:
                                entry['closing'] = broad_val
                    opening_val = extract_investment_opening_value(text)
                    if opening_val is not None:
                        entry['opening'] = opening_val
                    period_start, period_end = extract_investment_period(text)
                    if period_end is not None:
                        entry['period_start'] = period_start
                        entry['period_end'] = period_end

                for raw_line in text.split("\n"):
                    line = raw_line.strip()
                    if is_summary_line(line):
                        continue

                    dt_str = None
                    desc = None
                    amt_str = None

                    m = chase_regex.match(line)
                    if m:
                        dt_str, desc, amt_str = m.groups()
                    else:
                        m_td = td_regex.match(line)
                        if m_td:
                            mon_str, day_str, desc, amt_str = m_td.groups()
                            mon_num = MONTH_MAP.get(mon_str.lower()[:3], "01")
                            dt_str = f"{mon_num}/{day_str.zfill(2)}/{default_year}"
                        else:
                            m_std = std_regex.match(line)
                            if m_std:
                                dt_str, desc, amt_str = m_std.groups()

                    if dt_str and desc and amt_str:
                        if re.match(r"^[\d,.\s/]+$", desc.strip()):
                            continue

                        amt_str = amt_str.replace('$', '').replace(',', '').strip()
                        try:
                            clean_amt = -float(amt_str[:-1]) if amt_str.endswith('-') else float(amt_str)
                        except ValueError:
                            continue

                        parts = dt_str.split('/')
                        if len(parts) == 2:
                            dt_str = f"{parts[0]}/{parts[1]}/{default_year}"
                        elif len(parts) == 3 and len(parts[2]) == 2:
                            dt_str = f"{parts[0]}/{parts[1]}/20{parts[2]}"

                        records.append({
                            "Date": dt_str,
                            "Raw_Desc": desc,
                            "Clean_Merchant": clean_merchant(desc, extra_merchant_canonicalization),
                            "Raw_Amount": clean_amt,
                            "Institution": current_inst,
                            "Account_Type": current_acct_type,
                            "Source_File": filename,
                            "Discriminator": file_discriminator.get(current_inst),
                        })

            if opening_balances is not None:
                for inst, bal in file_opening.items():
                    opening_balances.append({"institution": inst, "account_type": file_opening_type.get(inst), "balance": bal, "source_file": filename, "discriminator": file_discriminator.get(inst)})
            if closing_balances is not None:
                # Whole-document period-end/closing date, if printed (see
                # extract_statement_period_end) -- searched across all
                # pages same as the year token above, since which page
                # carries it varies by bank. Shared across every
                # institution found in this file: a combined statement's
                # linked accounts (e.g. BofA checking + savings) are
                # always reported for the same single period.
                statement_date = extract_statement_period_end(all_text)
                if statement_date is None and file_closing:
                    logger.warning(
                        f"[STATEMENT PERIOD MISSING] {filename}: no statement-period/closing-date "
                        f"pattern matched despite a closing balance being found -- latest_statement_date "
                        f"falls back to unknown for this file."
                    )
                for inst, bal in file_closing.items():
                    closing_balances.append({
                        "institution": inst, "account_type": file_closing_type.get(inst), "balance": bal,
                        "source_file": filename, "discriminator": file_discriminator.get(inst),
                        "statement_date": statement_date,
                    })
            if investment_values is not None and file_investment_value:
                # No transaction rows are ever kept for this account type
                # (see the filter below), so there's no per-file
                # transaction-boundary date to anchor this to the way
                # opening/closing balances anchor to a statement's first/
                # last transaction. The statement's own printed reporting
                # period (extract_investment_period) is the real as-of
                # date when present; the file's last-modified time is only
                # a fallback proxy for statements that don't carry one --
                # the same fallback already used for year inference above.
                try:
                    mtime_as_of = datetime.fromtimestamp(os.path.getmtime(filepath)).date().isoformat()
                except OSError:
                    mtime_as_of = datetime.now().date().isoformat()
                for inst, entry in file_investment_value.items():
                    if 'closing' not in entry:
                        continue
                    if entry.get('period_end') is None:
                        # A silent miss here (mtime fallback, not the
                        # statement's own date) is exactly the kind of gap
                        # that can make the WRONG file win "latest" in
                        # compute_investment_balances if its mtime happens
                        # to sort later than a file whose period actually
                        # was captured -- worth a loud warning rather than
                        # the usual graceful-miss silence.
                        logger.warning(
                            f"[INVESTMENT PERIOD MISSING] {filename} ({inst}): no \"INVESTMENT REPORT\" "
                            f"period line matched -- using this file's mtime ({mtime_as_of}) as as_of_date "
                            f"instead of the statement's own printed date."
                        )
                    investment_values.append({
                        "institution": inst,
                        "balance": entry['closing'],
                        "opening_balance": entry.get('opening'),
                        "as_of_date": entry.get('period_end') or mtime_as_of,
                        "period_start_date": entry.get('period_start'),
                        "source_file": filename,
                        "discriminator": file_discriminator.get(inst),
                    })
                logger.info(
                    f"[PARSED PDF] {filename} -> investment snapshot(s) for {list(file_investment_value.keys())} "
                    f"(0 transaction rows kept)"
                )
    except Exception as e:
        logger.error(f"[ERROR] PDF {filename}: {e}")

    df = pd.DataFrame(records)
    if df.empty:
        inst_name, _ = identify_account(filename, "", all_text[:5000], account_overrides)
        logger.info(f"[PARSED PDF] {filename} -> {inst_name} (0 transactions / Summary Only)")
        return pd.DataFrame()

    # Investment/brokerage statements are never parsed for individual
    # buy/sell/dividend line items -- their activity format doesn't
    # resemble a bank statement's Date/Description/Amount lines, and even
    # a line that happens to superficially match would represent a
    # portfolio move, not real income or spending. Only the account's
    # total value (captured above via extract_investment_value) is used
    # for this account type; anything that DID accidentally match a
    # transaction-line pattern here is noise, not real data.
    df = df[df['Account_Type'] != 'investment']
    if df.empty:
        return pd.DataFrame()

    df['Date'] = pd.to_datetime(df['Date'], errors='coerce')
    df = fix_cross_year_pdf_dates(df)

    # Reject parsed rows whose date lands far outside the rest of this
    # file's own transactions. A single monthly statement covers one
    # ~30-day billing cycle; a "transaction" dated many months away from
    # everything else parsed from the same file is essentially always a
    # false positive from some marketing/disclosure line that happens to
    # match the "date + description + dollar amount" shape but isn't a
    # transaction at all -- confirmed in this dataset, where every single
    # Chase January statement (2019-2022) prints one such line on its
    # first page: a bare "12/31" date next to a suspiciously round dollar
    # figure ($500/$800/$1,000), same description length every year,
    # never caught by SUMMARY_HEADER_BLACKLIST because its wording isn't
    # a balance line. This check is content-blind on purpose -- it never
    # inspects the description text, only date clustering, per the "never
    # read raw statement content" rule -- so it generalizes to any other
    # institution's boilerplate with the same shape.
    if len(df) > 1:
        keep_mask = pd.Series(True, index=df.index)
        for inst, group in df.groupby('Institution'):
            if len(group) < 2:
                continue
            # Gap-based clustering rather than distance-from-median: with
            # only two rows in a group, the median sits between them, so
            # BOTH rows read as ">60 days from the median" and a
            # median-distance check can never isolate the real outlier.
            # Splitting at the single largest gap and comparing cluster
            # sizes instead correctly isolates a lone stray row even in a
            # 2-row group.
            sorted_dates = group['Date'].sort_values()
            gaps = sorted_dates.diff()
            max_gap = gaps.max()
            if pd.isna(max_gap) or max_gap <= pd.Timedelta(days=60):
                continue
            split_date = sorted_dates[gaps.idxmax()]
            before = sorted_dates[sorted_dates < split_date]
            after = sorted_dates[sorted_dates >= split_date]
            if len(after) < len(before):
                minority_idx, majority_size = after.index, len(before)
            elif len(before) < len(after):
                minority_idx, majority_size = before.index, len(after)
            else:
                # Tied cluster sizes (most commonly two single rows):
                # every boilerplate false-positive observed in this
                # dataset landed AFTER the real transaction cluster (a
                # bare quarter/year-end reference date trailing the
                # statement's actual dated transaction listing), never
                # before it, so break the tie by treating the later
                # cluster as the suspect one.
                minority_idx, majority_size = after.index, len(before)
            # Safety net: only drop outliers when they're a minority of
            # this institution's rows in this file -- a statement that
            # legitimately spans a wider window shouldn't have most of its
            # real transactions discarded by this heuristic. A single
            # boilerplate box can print more than one such line (observed:
            # a Chase January statement with both a "12/29 ... $30.00" fee
            # disclosure and a "12/31 ... $1,000.00" balance-requirement
            # disclosure, both dated months away from the same statement's
            # real transactions), so this allows dropping up to half of
            # the majority cluster's size, not just one row.
            if len(minority_idx) <= max(1, majority_size // 2):
                for idx in minority_idx:
                    logger.warning(
                        f"[OUTLIER DATE DROPPED] {filename}: a parsed row dated "
                        f"{df.loc[idx, 'Date'].date()} is >60 days from the rest "
                        f"of this file's {inst} transactions -- likely a "
                        f"mis-parsed boilerplate/disclosure line, not a real "
                        f"transaction."
                    )
                keep_mask.loc[minority_idx] = False
        df = df[keep_mask]

    # Run compute_polarity group by group for row-level correct sign conventions
    df['Amount'] = 0.0
    for (inst, acct), group in df.groupby(['Institution', 'Account_Type']):
        df.loc[group.index, 'Amount'] = compute_polarity(group['Raw_Desc'], group['Raw_Amount'], acct, inst)

    valid = df.dropna(subset=['Date', 'Amount'])
    # Upper bound is relative to "now", not a hardcoded year -- a fixed
    # cutoff goes stale (and starts silently dropping real transactions)
    # every year it isn't bumped.
    valid = valid[(valid['Date'].dt.year >= 2018) & (valid['Date'].dt.year <= datetime.now().year + 1)]
    logger.info(f"[PARSED PDF] {filename} -> {valid['Institution'].unique().tolist()} ({len(valid)} transactions)")
    return valid
