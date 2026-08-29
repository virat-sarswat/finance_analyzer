"""
MongoDB-backed storage for two things, kept in separate collections because
they have different sensitivity (see CLAUDE.md):

  raw_parse_cache -- unredacted per-file parse results (real account
    numbers, real names in memos). Same privacy class as raw_csvs/,
    pdf_statements/, private/ -- must never be read by Claude. Exists
    purely so _parse_all_sources (cli.py) can skip re-parsing a file whose
    (size, mtime) hasn't changed since the last run.

  transactions -- the redacted ledger, i.e. the Mongo analog of
    output/redacted_ledger.csv. Already safe; this is what the backend API
    queries directly instead of re-reading that CSV on every request.

  pipeline_runs -- content-free run telemetry (timestamps, durations,
    file/cache counts). Never a filename, merchant, or amount -- see
    record_pipeline_run.

  manual_assets -- user-entered net-worth assets (house, car, etc.) that
    aren't derived from any statement at all, so they sit outside the
    parser/redaction pipeline entirely. Not privacy-sensitive the way the
    other collections are; just user-owned data.

Local-only MongoDB is assumed throughout (DEFAULT_MONGO_URI in config.py) --
never a remote/hosted connection.
"""

import logging
import re

import pandas as pd
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from .config import (
    DEFAULT_MONGO_URI,
    MANUAL_ASSETS_COLLECTION,
    MONGO_DB_NAME,
    PARSER_VERSION,
    PIPELINE_RUNS_COLLECTION,
    RAW_PARSE_CACHE_COLLECTION,
    TRANSACTIONS_COLLECTION,
)

logger = logging.getLogger(__name__)

_client: MongoClient | None = None


class MongoUnavailable(Exception):
    """Raised when the local MongoDB instance can't be reached. Callers
    decide per-call whether that's a hard failure (backend API reads, which
    have no other data source) or something to gracefully degrade from (the
    pipeline's parse cache and transactions-collection write, both of which
    have a fully-working fallback: parse from scratch / keep the CSV)."""


def _get_client() -> MongoClient:
    global _client
    if _client is None:
        _client = MongoClient(DEFAULT_MONGO_URI, serverSelectionTimeoutMS=2000)
    return _client


def _get_db(uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME):
    client = _get_client() if uri == DEFAULT_MONGO_URI else MongoClient(uri, serverSelectionTimeoutMS=2000)
    try:
        client.admin.command("ping")
    except PyMongoError as e:
        raise MongoUnavailable(f"Could not reach MongoDB at {uri}: {e}") from e
    return client[db_name]


# ---------------------------------------------------------------------------
# raw_parse_cache -- see module docstring. Never read by Claude.
# ---------------------------------------------------------------------------

def get_cached_parse(filename: str, size: int, mtime: float, config_fingerprint: str = "", uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> dict | None:
    """Returns the cached parse doc for `filename` only if its stored
    (size, mtime) fingerprint still matches -- any change to the file
    (including a re-download that only touches mtime) is treated as a
    cache miss, never a stale hit. Also misses if the doc was cached under
    a different PARSER_VERSION than the one running now (including a doc
    cached before this field existed at all, where .get returns None) --
    otherwise a code change to parse.py/redact.py/identify.py's extraction
    logic would never take effect for a file whose (size, mtime) hasn't
    changed, since the file itself hasn't changed even though what we'd
    extract from it now has.

    `config_fingerprint` (see cli.compute_parse_config_fingerprint) covers
    the same gap for private/ config that identify_account/clean_merchant
    read at parse time (account_filename_overrides.txt,
    known_merchant_canonicalization.txt) -- those aren't code changes, so
    PARSER_VERSION alone wouldn't catch them, and unlike code changes a
    user can't be expected to remember to bump a version number after
    editing a text file. A mismatch here is treated exactly like a
    PARSER_VERSION mismatch: cache miss, re-parse."""
    db = _get_db(uri, db_name)
    doc = db[RAW_PARSE_CACHE_COLLECTION].find_one({"_id": filename})
    if (
        doc is None or doc.get("size") != size or doc.get("mtime") != mtime
        or doc.get("parser_version") != PARSER_VERSION or doc.get("config_fingerprint", "") != config_fingerprint
    ):
        return None
    return doc


def store_parsed_file(
    filename: str, size: int, mtime: float, df: pd.DataFrame,
    openings: list, closings: list, investments: list,
    config_fingerprint: str = "", uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME,
) -> None:
    """Caches one file's already-parsed DataFrame plus whatever balance/
    investment observations were captured from it, keyed by filename with
    a (size, mtime) fingerprint plus the PARSER_VERSION and
    config_fingerprint this parse was produced under (see
    get_cached_parse). `df` may be empty (e.g. an investment statement,
    which never yields transaction rows) -- still cached, so a file that
    legitimately parses to zero rows doesn't get re-parsed every run just
    because an empty cache doc looks indistinguishable from "not
    cached"."""
    rows = df.assign(Date=df["Date"].dt.to_pydatetime()).to_dict("records") if not df.empty else []
    db = _get_db(uri, db_name)
    db[RAW_PARSE_CACHE_COLLECTION].replace_one(
        {"_id": filename},
        {
            "_id": filename, "size": size, "mtime": mtime, "parser_version": PARSER_VERSION,
            "config_fingerprint": config_fingerprint,
            "rows": rows, "openings": openings, "closings": closings, "investments": investments,
        },
        upsert=True,
    )


def clear_parse_cache(uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> int:
    """Manual escape hatch: wipes every cached parse, forcing every file to
    be re-parsed on the next run without needing to bump PARSER_VERSION.
    Returns the number of cache docs removed."""
    db = _get_db(uri, db_name)
    return db[RAW_PARSE_CACHE_COLLECTION].delete_many({}).deleted_count


def dataframe_from_cache(doc: dict) -> pd.DataFrame:
    """Reconstructs the DataFrame store_parsed_file cached -- the exact
    shape parse_csv_file/parse_pdf_file would have returned for this file.

    Re-applies the same dropna(subset=['Date', 'Amount']) that
    parse_csv_file/parse_pdf_file run before ever handing rows to the
    caller. store_parsed_file only ever writes already-dropna'd rows
    today, but this collection is keyed purely by the source file's
    (size, mtime) fingerprint with no dependency on the parser code
    itself -- a doc cached by an older, less defensive version of the
    parser (from before some since-fixed date-handling edge case) keeps
    being replayed verbatim on every run, forever, since an unchanged raw
    file never invalidates it. pd.to_datetime (even without
    errors='coerce') silently turns a stored `Date: None` into NaT rather
    than raising, so without this, a stale cached row with no date but a
    real Amount slips back into the ledger on every cache hit with no
    warning -- exactly how a handful of real transactions ended up with a
    silently blank Date in the ledger despite parse_csv_file/parse_pdf_file
    themselves being airtight against it."""
    if not doc["rows"]:
        return pd.DataFrame()
    df = pd.DataFrame(doc["rows"])
    df["Date"] = pd.to_datetime(df["Date"])
    return df.dropna(subset=["Date", "Amount"])


# ---------------------------------------------------------------------------
# transactions -- the redacted ledger. Safe; this is what the backend reads.
# ---------------------------------------------------------------------------

def replace_transactions(records: list[dict], uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> None:
    """Wholesale-replaces the transactions collection with `records` (the
    already-deduplicated, already-redacted ledger for this run). Not an
    upsert-by-key -- dedup identity is decided once, upstream, by
    deduplicate_transactions (see metrics.py); re-deriving that as a Mongo
    key here would risk silently diverging from the already-tested pandas
    logic for no real benefit, since replacing ~10-20k small documents is
    already sub-second."""
    db = _get_db(uri, db_name)
    coll = db[TRANSACTIONS_COLLECTION]
    coll.delete_many({})
    if records:
        coll.insert_many(records)
    coll.create_index("Date")
    coll.create_index("Category")


def query_transactions(
    category: str | None = None, search: str | None = None, start: str | None = None, end: str | None = None,
    page: int = 1, page_size: int = 50, use_ai_category: bool = False,
    uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME,
) -> tuple[list[dict], int]:
    """Server-side filter/sort/paginate over the transactions collection --
    same filter semantics as backend/ledger.py's filter_ledger (exact
    Category match, case-insensitive Merchant-OR-Memo substring search,
    inclusive Date range), but pushed down to Mongo instead of loading the
    whole ledger into pandas on every request.

    `use_ai_category=True` (the /api/transactions?source=ai path) filters
    and displays on `ai_category` where a row has one (set by
    bulk_update_ai_categories), falling back to the deterministic
    `Category` for any row AI categorization hasn't touched (income rows
    are never sent to Gemini -- see ai_categorize.py). This deliberately
    reuses this function's existing filter/sort/paginate logic rather than
    duplicating it in a separate query path."""
    # Built as a list of top-level clauses ANDed together, rather than
    # mutating a shared $or key in place -- category and search each need
    # their own $or (ai_category-or-fallback for category, Merchant-or-Memo
    # for search) and combining two separate $or keys into one dict would
    # silently overwrite one with the other instead of requiring both.
    clauses = []
    if category:
        if use_ai_category:
            clauses.append({"$or": [{"ai_category": category}, {"ai_category": {"$exists": False}, "Category": category}]})
        else:
            clauses.append({"Category": category})
    if search:
        pattern = re.compile(re.escape(search), re.IGNORECASE)
        clauses.append({"$or": [{"Merchant": pattern}, {"Memo": pattern}]})
    date_range = {}
    if start:
        date_range["$gte"] = pd.Timestamp(start).to_pydatetime()
    if end:
        date_range["$lte"] = pd.Timestamp(end).to_pydatetime()
    if date_range:
        clauses.append({"Date": date_range})

    query: dict = {"$and": clauses} if len(clauses) > 1 else (clauses[0] if clauses else {})

    db = _get_db(uri, db_name)
    coll = db[TRANSACTIONS_COLLECTION]
    total = coll.count_documents(query)
    skip = (page - 1) * page_size
    rows = list(coll.find(query, {"_id": False}).sort("Date", -1).skip(skip).limit(page_size))
    for row in rows:
        # A small number of transactions have a null Date -- see the
        # missing_date_count handling in cli.py's run_pipeline -- kept in
        # the collection rather than dropped, so this must tolerate it.
        row["Date"] = row["Date"].strftime("%Y-%m-%d") if row["Date"] is not None else None
        if use_ai_category and "ai_category" in row:
            row["Category"] = row.pop("ai_category")
        else:
            row.pop("ai_category", None)
    return rows, total


def fetch_all_transactions_df(uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> pd.DataFrame:
    """The whole transactions collection as a DataFrame, for callers that
    need to do their own filtering/aggregation in pandas (chat.py's tools,
    the balance-report path)."""
    db = _get_db(uri, db_name)
    docs = list(db[TRANSACTIONS_COLLECTION].find({}, {"_id": False}))
    if not docs:
        return pd.DataFrame()
    df = pd.DataFrame(docs)
    df["Date"] = pd.to_datetime(df["Date"])
    return df


def bulk_update_ai_categories(pairs_with_category: list[tuple[str, str, str]], uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> int:
    """Sets `ai_category` on every transactions doc matching each
    (Merchant, Memo) pair -- the Mongo mirror of what
    ai_categorize.categorize_with_ai already computes and caches in
    output/ai_category_cache.json. One bulk_write of UpdateMany operations
    rather than N individual round-trips, same performance bar
    replace_transactions already sets (sub-second for ~10-20k docs).
    Leaves every non-matching doc untouched. Returns the total modified
    count across all pairs."""
    if not pairs_with_category:
        return 0
    from pymongo import UpdateMany

    db = _get_db(uri, db_name)
    ops = [
        UpdateMany({"Merchant": merchant, "Memo": memo}, {"$set": {"ai_category": category}})
        for merchant, memo, category in pairs_with_category
    ]
    result = db[TRANSACTIONS_COLLECTION].bulk_write(ops)
    return result.modified_count


# ---------------------------------------------------------------------------
# pipeline_runs -- content-free telemetry. Never a filename/merchant/amount.
# ---------------------------------------------------------------------------

def record_pipeline_run(doc: dict, uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> None:
    """Records one pipeline run's timing/count telemetry (timestamp,
    duration, files parsed, cache hits/misses, error count) -- deliberately
    never a filename, merchant, amount, or any other content field. Exists
    so a future "run history" view is possible without an external APM
    tool. Callers should wrap this in try/except MongoUnavailable -- a run
    must still succeed even if this write fails."""
    db = _get_db(uri, db_name)
    db[PIPELINE_RUNS_COLLECTION].insert_one(doc)


# ---------------------------------------------------------------------------
# manual_assets -- user-entered net-worth assets, not statement-derived.
# ---------------------------------------------------------------------------

def list_manual_assets(uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> list[dict]:
    db = _get_db(uri, db_name)
    docs = list(db[MANUAL_ASSETS_COLLECTION].find({}))
    for doc in docs:
        doc["id"] = str(doc.pop("_id"))
    return docs


def create_manual_asset(name: str, value: float, as_of_date: str, notes: str = "", uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> dict:
    db = _get_db(uri, db_name)
    doc = {"name": name, "value": value, "as_of_date": as_of_date, "notes": notes}
    result = db[MANUAL_ASSETS_COLLECTION].insert_one(doc)
    doc["id"] = str(result.inserted_id)
    doc.pop("_id", None)
    return doc


def update_manual_asset(asset_id: str, updates: dict, uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> dict | None:
    """Overwrites the given fields in place -- no history retained, just a
    current snapshot per asset (this collection tracks net-worth totals,
    not a time series; see Dashboard.tsx's manual-assets handling)."""
    from bson import ObjectId
    from bson.errors import InvalidId

    db = _get_db(uri, db_name)
    try:
        oid = ObjectId(asset_id)
    except InvalidId:
        return None
    db[MANUAL_ASSETS_COLLECTION].update_one({"_id": oid}, {"$set": updates})
    doc = db[MANUAL_ASSETS_COLLECTION].find_one({"_id": oid})
    if doc is None:
        return None
    doc["id"] = str(doc.pop("_id"))
    return doc


def delete_manual_asset(asset_id: str, uri: str = DEFAULT_MONGO_URI, db_name: str = MONGO_DB_NAME) -> bool:
    from bson import ObjectId
    from bson.errors import InvalidId

    db = _get_db(uri, db_name)
    try:
        oid = ObjectId(asset_id)
    except InvalidId:
        return False
    return db[MANUAL_ASSETS_COLLECTION].delete_one({"_id": oid}).deleted_count > 0
