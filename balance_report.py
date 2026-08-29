"""
balance_report.py

Standalone report: collective starting balance, month-by-month
start/end balances, and a day-by-day running balance across all
checking/savings accounts for one date window.

Usage:
    python balance_report.py --start 2022-09-09 --end 2022-11-30
"""

import argparse

from finance_analyzer.cli import generate_period_report, setup_logging
from finance_analyzer.config import DEFAULT_LOG_DIR, DEFAULT_OUTPUT_DIR, DEFAULT_PDF_DIR, DEFAULT_RAW_CSV_DIR

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate a day-by-day running balance report for a date window.")
    parser.add_argument("--start", required=True, help="Window start date, e.g. 2022-09-09")
    parser.add_argument("--end", required=True, help="Window end date, e.g. 2022-11-30")
    parser.add_argument("--raw-csv-dir", default=DEFAULT_RAW_CSV_DIR)
    parser.add_argument("--pdf-dir", default=DEFAULT_PDF_DIR)
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--log-dir", default=DEFAULT_LOG_DIR)
    args = parser.parse_args()

    setup_logging(args.log_dir)
    out_file = generate_period_report(
        args.start, args.end,
        raw_csv_dir=args.raw_csv_dir, pdf_dir=args.pdf_dir, output_dir=args.output_dir,
    )
    print(f"Report written to: {out_file}")
