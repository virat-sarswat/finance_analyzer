# Finance Analyzer

Turns raw bank/credit-card/mortgage statements (CSV exports and PDF
statements) into a categorized, redacted financial-health report, without
ever handing an AI assistant your raw account numbers or names.

## Setup

```bash
python -m venv venv
venv\Scripts\activate        # Windows
pip install -r requirements.txt
```

## Usage

Drop statements into `raw_csvs/` (CSV exports) and `pdf_statements/` (PDF
statements), then run:

```bash
python process_finances.py
```

Optional flags: `--raw-csv-dir`, `--pdf-dir`, `--output-dir`, `--log-dir`,
`--private-dir`. Run `python process_finances.py --help` for details.

### Output

- `output/redacted_ledger.csv` — the transaction-level ledger. Names and
  account numbers are stripped/aliased before this is written; this is the
  only ledger the pipeline produces.
- `output/financial_summary.json` — monthly cash flow, category spending,
  savings rate, top merchants, likely recurring charges, and reconciliation
  checks.
- `logs/finance_run_<timestamp>.log` — run log.
- `private/pii_alias_map.json` — the mapping from redacted aliases back to
  real names/accounts. Stays local; never read by an AI assistant.

### Bootstrapping a new dataset

The first time you point this at a new set of statements, `private/known_names.txt`,
`known_code_prefixes.txt`, `account_filename_overrides.txt`, and
`known_transfer_keywords.txt` (see below) don't exist yet, and the pipeline
runs fine without them -- it just falls back to generic aliases
("Checking 2", "Secondary Checking") anywhere it can't confidently identify
a name, code, or account. To bootstrap those files instead of writing them
from scratch:

```bash
python process_finances.py --discover
```

This scans `raw_csvs/`/`pdf_statements/`/`private/` with the same
deterministic code as a normal run (no AI, nothing sent anywhere) and
writes candidate entries to `private/*.suggested.txt` siblings -- e.g.
`known_names.suggested.txt`, `account_filename_overrides.suggested.txt`.
**Nothing is auto-applied.** Open each suggestion file yourself, keep only
the entries you confirm are correct, and copy them into the real file
(dropping the `.suggested.txt` suffix). Then run
`python process_finances.py --clear-cache` once, so files already parsed
under the old (incomplete) config get re-identified with your new entries.

Re-run `--discover` any time after adding new statements -- it always
diffs against whatever the real config files already have, so it only
surfaces genuinely new gaps, not things you've already resolved.

### Improving redaction / categorization over time

- `private/known_names.txt` — one real name per line; always redacted on
  sight regardless of surrounding context. `#` starts a comment.
- `private/known_code_prefixes.txt` — one confirmation/reference-code prefix
  per line (e.g. a bank's fixed Zelle confirmation-code prefix), so those
  codes aren't mistaken for short surnames.
- `private/account_filename_overrides.txt` — `token | institution |
  account_type | discriminator` per line, for a file whose content alone
  isn't enough to identify it (see the `--discover` section above for how
  to find candidates).
- `private/known_transfer_keywords.txt` — one extra self-transfer phrase
  per line, for a memo pattern that only reads as a transfer because it
  embeds your own name or account.
- `process_finances.py`'s `CATEGORY_RULES` — add a regex there when a
  recurring merchant keeps landing in "Other Discretionary".

## Testing

```bash
pip install pytest
python -m pytest tests/ -v
```

Every test fixture is synthetic (fabricated names/merchants/amounts) — the
suite never reads `raw_csvs/`, `pdf_statements/`, or `private/`.

## Optional: AI-assisted categorization (Gemini)

`process_finances.py`'s `CATEGORY_RULES` is a finite keyword list — anything
it doesn't recognize lands in "Other Discretionary." `categorize_ai.py` is an
**opt-in**, separate script that re-evaluates every transaction's category
with Gemini, sending only the already-redacted Merchant/Memo text from
`output/redacted_ledger.csv` (never raw statement content). It writes
parallel artifacts and never touches the deterministic baseline.

```bash
pip install -r requirements.txt   # includes google-genai, python-dotenv
# put GEMINI_API_KEY=... in a .env file (gitignored)
python process_finances.py        # must run first
python categorize_ai.py
```

Writes `output/redacted_ledger_ai.csv`, `output/financial_summary_ai.json`,
`output/financial_report_ai.html`, and caches merchant→category lookups in
`output/ai_category_cache.json` so repeat runs only call the API for new
merchants.

## Optional: web UI (FastAPI + React)

A local web UI over the same pipeline — upload statements, trigger runs, and
browse the dashboard/balance report/transactions/AI categorization in the
browser instead of the CLI. Two dev servers, no production build in this
pass:

```bash
# terminal 1 -- backend
pip install -r requirements.txt   # includes fastapi, uvicorn
uvicorn backend.main:app --reload --port 8010

# terminal 2 -- frontend
cd frontend
npm install
npm run dev
```

Open the Vite dev URL (typically `http://localhost:5173`); it proxies
`/api/*` to the backend. The first Balance Report query (or any request
after a fresh `/api/run`) re-parses every statement (~2-3 min); subsequent
queries in the same backend process are served from an in-memory cache.

Clicking a category or merchant anywhere in the UI (Dashboard charts, AI
Categorization, Balance Report) drills down into the Transactions page,
pre-filtered. A floating chat widget (bottom-right, on every page) answers
natural-language questions ("what did I spend on X in March?") via Gemini
function calling over the same redacted ledger/summary data -- see
`backend/chat.py`.

## Privacy boundary

See [CLAUDE.md](CLAUDE.md). In short: an AI assistant working in this repo
may read the parser code and the aggregate/redacted outputs
(`output/redacted_ledger.csv`, `output/financial_summary.json`), but never
`raw_csvs/`, `pdf_statements/`, or `private/`. All statement parsing is
deterministic code (regex/pandas/pdfplumber) — no LLM is ever in the
extraction path. The one deliberate exception is `categorize_ai.py` above,
which only ever sees text already redacted into `redacted_ledger.csv`.
