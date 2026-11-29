"""
categorize_ai.py

Opt-in Gemini-assisted category re-evaluation. Reads ONLY
output/redacted_ledger.csv (the already-redacted, safe-to-read ledger the
main pipeline writes) and sends its Merchant/Memo text -- never raw
statement content -- to Gemini to re-evaluate every transaction's
Category. Writes parallel artifacts; never touches the deterministic
baseline (financial_summary.json / financial_report.html / redacted_ledger.csv).

Requires GEMINI_API_KEY in the environment (e.g. via a .env file loaded
with python-dotenv) and `python process_finances.py` to have been run at
least once already.

Usage:
    python categorize_ai.py
"""

import argparse

from finance_analyzer.ai_categorize import run_categorization
from finance_analyzer.cli import setup_logging
from finance_analyzer.config import DEFAULT_LOG_DIR, DEFAULT_OUTPUT_DIR

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Re-evaluate transaction categories with Gemini (opt-in, redacted data only).")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--log-dir", default=DEFAULT_LOG_DIR)
    parser.add_argument("--refresh", action="store_true", help="Ignore cached AI categories and re-evaluate all merchants.")
    args = parser.parse_args()

    setup_logging(args.log_dir)
    run_categorization(args.output_dir, refresh=args.refresh)
