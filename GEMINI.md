# Project Rules

## File Reading Constraints
- Do not read files inside the `raw_csvs` directory.
- Do not read files inside the `pdf_statements` directory.
- Do not read files inside the `private` directory (holds `pii_alias_map.json`, the mapping from redacted aliases back to real accounts/names).
- `output/redacted_ledger.csv` is the only ledger safe to read; the old unredacted `transactions_ledger.csv` no longer exists.

## AI-assisted categorization (Gemini API)
- `finance_analyzer/ai_categorize.py` (via `python categorize_ai.py`) is one of two places this project deliberately calls an AI (Gemini) -- and only on the Merchant/Memo text already redacted into `output/redacted_ledger.csv`. It never reads `raw_csvs/`, `pdf_statements/`, or `private/`, and never runs as part of the default `python process_finances.py` pipeline.
- `backend/chat.py` (the web UI's chat widget) is the other: Gemini function calling over tools that only ever read `output/redacted_ledger.csv` / `output/financial_summary*.json`.

See [CLAUDE.md](CLAUDE.md) for the full rationale.
