"""
finance_analyzer

Parses bank/credit-card statements (CSV exports and PDF statements),
normalizes them into a single redacted transaction ledger, categorizes
spending, performs credit-card-to-checking payment cross-checks, and emits
output/redacted_ledger.csv, output/financial_summary.json, and
output/financial_report.html.

See process_finances.py (repo root) for the CLI entry point.
"""
