"""
Shared redacted-ledger loading/filtering for the API and the chat tools.
The "deterministic" source reads MongoDB's transactions collection (see
finance_analyzer/db.py) -- already-redacted, same data output/
redacted_ledger.csv used to hold before the Mongo migration. "ai" still
reads output/redacted_ledger_ai.csv, a separate opt-in artifact from
categorize_ai.py. Never touches raw_csvs/, pdf_statements/, or private/,
and the Mongo collection this reads is the redacted one -- never
raw_parse_cache.
"""

import os

import pandas as pd

from finance_analyzer import db
from finance_analyzer.config import DEFAULT_OUTPUT_DIR

_LEDGER_FILENAMES = {
    "ai": "redacted_ledger_ai.csv",
}


def load_ledger(source: str = "deterministic", output_dir: str = DEFAULT_OUTPUT_DIR) -> pd.DataFrame:
    if source == "deterministic":
        try:
            ledger_df = db.fetch_all_transactions_df()
        except db.MongoUnavailable as e:
            raise FileNotFoundError(f"MongoDB unreachable ({e}) -- run the pipeline first, or check MongoDB is running.") from e
        if ledger_df.empty:
            raise FileNotFoundError("No transactions in MongoDB -- run the pipeline first.")
        return ledger_df

    filename = _LEDGER_FILENAMES.get(source)
    if filename is None:
        raise ValueError(f"Unknown ledger source: {source!r} (expected 'deterministic' or 'ai')")
    path = os.path.join(output_dir, filename)
    if not os.path.exists(path):
        raise FileNotFoundError(f"{path} not found -- run the pipeline first.")
    df = pd.read_csv(path)
    df["Date"] = pd.to_datetime(df["Date"])
    return df


def filter_ledger(df: pd.DataFrame, category: str = None, search: str = None, start: str = None, end: str = None) -> pd.DataFrame:
    if category:
        df = df[df["Category"] == category]
    if search:
        df = df[df["Merchant"].str.contains(search, case=False, na=False) | df["Memo"].str.contains(search, case=False, na=False)]
    if start:
        df = df[df["Date"] >= pd.Timestamp(start)]
    if end:
        df = df[df["Date"] <= pd.Timestamp(end)]
    return df
