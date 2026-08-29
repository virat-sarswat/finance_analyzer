"""
process_finances.py

Thin wrapper around the finance_analyzer package, kept so
`python process_finances.py` continues to work as the entry point and so
existing callers can keep doing `import process_finances`.

See finance_analyzer/ for the actual implementation:
  config.py       # keyword lists, CATEGORY_RULES, constants
  identify.py     # identify_account, get_bank_family
  redact.py       # PII redaction + alias map I/O
  parse.py        # parse_csv_file, parse_pdf_file, clean_merchant, compute_polarity
  metrics.py      # category totals, recurring charges, CC alerts, dedup
  diagnostics.py  # the two diagnose_* functions
  report.py       # generate_html_report
  cli.py          # main() + argparse
"""

from finance_analyzer.config import *  # noqa: F401,F403
from finance_analyzer.identify import get_bank_family, get_filename_discriminator_override, identify_account, load_account_overrides
from finance_analyzer.redact import (
    build_known_name_lookup,
    get_account_alias,
    get_person_alias,
    load_alias_map,
    load_code_prefixes,
    load_known_names,
    redact_memo,
    save_alias_map,
    shorten_merchant,
)
from finance_analyzer.parse import (
    assign_category,
    clean_merchant,
    compute_polarity,
    extract_investment_opening_value,
    extract_investment_period,
    extract_investment_value,
    fix_cross_year_pdf_dates,
    is_credit_card_refund,
    is_income,
    is_internal_transfer,
    is_summary_line,
    parse_csv_file,
    parse_pdf_file,
)
from finance_analyzer.metrics import (
    compute_category_totals_all_time,
    compute_credit_card_balance_alerts,
    compute_financial_health_score,
    compute_investment_balance_series,
    compute_investment_balances,
    compute_stale_accounts,
    deduplicate_transactions,
    detect_recurring_charges,
    mtimes_look_bulk_copied,
    resolve_cross_file_duplicate_accounts,
)
from finance_analyzer.diagnostics import (
    diagnose_credit_card_sign_conventions,
    diagnose_institution_identity,
)
from finance_analyzer.discover import (
    discover_account_overrides,
    discover_code_prefixes,
    discover_known_names,
    discover_transfer_keywords,
    run_discovery,
)
from finance_analyzer.report import generate_html_report
from finance_analyzer.cli import compute_parse_config_fingerprint, main, setup_logging

if __name__ == "__main__":
    main()
