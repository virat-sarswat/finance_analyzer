"""
Tests for finance_analyzer/db.py, run against a REAL local MongoDB instance
(the user has one running at mongodb://localhost:27017) using a dedicated
`finance_analyzer_test` database that's dropped before and after every test
-- never the real `finance_analyzer` database. Every fixture here is
synthetic (fabricated institution/dates/amounts), same as every other test
file in this project; nothing here touches raw_csvs/, pdf_statements/, or
private/.

If MongoDB isn't reachable, every test in this file is skipped rather than
failed -- this suite verifies db.py's own behavior, not that MongoDB is
installed.
"""
import os
import sys

import pandas as pd
import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from finance_analyzer import db

TEST_DB = "finance_analyzer_test"


def _mongo_reachable() -> bool:
    try:
        MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=500).admin.command("ping")
        return True
    except PyMongoError:
        return False


pytestmark = pytest.mark.skipif(not _mongo_reachable(), reason="MongoDB not reachable at localhost:27017")


@pytest.fixture(autouse=True)
def clean_test_database():
    client = MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=2000)
    client.drop_database(TEST_DB)
    yield
    client.drop_database(TEST_DB)


def _sample_df():
    return pd.DataFrame({
        "Date": pd.to_datetime(["2024-01-05", "2024-01-10"]),
        "Raw_Desc": ["Test Merchant One", "Test Merchant Two"],
        "Clean_Merchant": ["Test Merchant One", "Test Merchant Two"],
        "Raw_Amount": [-50.0, 20.0],
        "Amount": [-50.0, 20.0],
        "Institution": ["Test Checking", "Test Checking"],
        "Account_Type": ["checking", "checking"],
        "Source_File": ["fileA.pdf", "fileA.pdf"],
    })


# ---------------------------------------------------------------------------
# raw_parse_cache
# ---------------------------------------------------------------------------

def test_store_and_get_cached_parse_round_trips_dataframe():
    df = _sample_df()
    db.store_parsed_file(
        "fileA.pdf", 1234, 1700000000.0, df,
        openings=[{"institution": "Test Checking", "balance": 1000.0, "source_file": "fileA.pdf"}],
        closings=[{"institution": "Test Checking", "balance": 970.0, "source_file": "fileA.pdf"}],
        investments=[], uri="mongodb://localhost:27017", db_name=TEST_DB,
    )
    cached = db.get_cached_parse("fileA.pdf", 1234, 1700000000.0, uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert cached is not None
    assert cached["openings"] == [{"institution": "Test Checking", "balance": 1000.0, "source_file": "fileA.pdf"}]

    rebuilt = db.dataframe_from_cache(cached)
    assert len(rebuilt) == 2
    assert list(rebuilt["Clean_Merchant"]) == ["Test Merchant One", "Test Merchant Two"]
    assert rebuilt["Date"].iloc[0] == pd.Timestamp("2024-01-05")


def test_get_cached_parse_returns_none_on_fingerprint_mismatch():
    df = _sample_df()
    db.store_parsed_file("fileA.pdf", 1234, 1700000000.0, df, [], [], [], uri="mongodb://localhost:27017", db_name=TEST_DB)

    # Same filename, different size -- must be treated as a cache miss, not
    # a stale hit (a file that's been re-downloaded/edited since caching).
    assert db.get_cached_parse("fileA.pdf", 9999, 1700000000.0, uri="mongodb://localhost:27017", db_name=TEST_DB) is None
    assert db.get_cached_parse("fileA.pdf", 1234, 1234567.0, uri="mongodb://localhost:27017", db_name=TEST_DB) is None
    assert db.get_cached_parse("never_cached.pdf", 1234, 1700000000.0, uri="mongodb://localhost:27017", db_name=TEST_DB) is None


def test_get_cached_parse_returns_none_on_config_fingerprint_mismatch():
    # Regression test: a private config file (account_filename_overrides.txt,
    # known_merchant_canonicalization.txt) changing must invalidate the
    # cache the same way a (size, mtime) or PARSER_VERSION change already
    # does -- otherwise editing one silently has no effect on any file
    # whose (size, mtime) hasn't changed, with no error and no visible
    # reason why.
    df = _sample_df()
    db.store_parsed_file(
        "fileA.pdf", 1234, 1700000000.0, df, [], [], [],
        config_fingerprint="fingerprint-v1", uri="mongodb://localhost:27017", db_name=TEST_DB,
    )
    assert db.get_cached_parse(
        "fileA.pdf", 1234, 1700000000.0, config_fingerprint="fingerprint-v1",
        uri="mongodb://localhost:27017", db_name=TEST_DB,
    ) is not None
    assert db.get_cached_parse(
        "fileA.pdf", 1234, 1700000000.0, config_fingerprint="fingerprint-v2",
        uri="mongodb://localhost:27017", db_name=TEST_DB,
    ) is None


def test_get_cached_parse_default_empty_fingerprint_matches_doc_cached_before_field_existed():
    # A doc cached before config_fingerprint existed at all has no such key
    # -- .get(..., "") must treat that the same as an explicit "", so a
    # user who has never touched either private config file keeps getting
    # cache hits after upgrading, rather than every file silently
    # re-parsing once for no visible reason.
    db.store_parsed_file("fileA.pdf", 1234, 1700000000.0, _sample_df(), [], [], [], uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert db.get_cached_parse("fileA.pdf", 1234, 1700000000.0, uri="mongodb://localhost:27017", db_name=TEST_DB) is not None


def test_store_parsed_file_caches_empty_dataframe_too():
    """An investment statement parses to 0 transaction rows by design (see
    parse.py) -- that must still register as a cache HIT next run, not be
    indistinguishable from "never cached" and re-parsed every time."""
    db.store_parsed_file(
        "fidelity.pdf", 500, 1700000000.0, pd.DataFrame(),
        openings=[], closings=[], investments=[{"institution": "Fidelity Brokerage", "balance": 10000.0, "as_of_date": "2024-01-31", "source_file": "fidelity.pdf"}],
        uri="mongodb://localhost:27017", db_name=TEST_DB,
    )
    cached = db.get_cached_parse("fidelity.pdf", 500, 1700000000.0, uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert cached is not None
    assert db.dataframe_from_cache(cached).empty
    assert cached["investments"][0]["balance"] == 10000.0


def test_dataframe_from_cache_drops_stale_rows_with_no_date():
    """Regression test for a real bug: raw_parse_cache is keyed purely on a
    source file's (size, mtime) fingerprint, with no dependency on the
    parser code -- so a doc written by an older, less defensive version of
    the parser (from before some since-fixed date-handling edge case) gets
    replayed forever on an unchanged file. store_parsed_file always writes
    already-dropna'd rows today, but a stale doc from before that
    protection existed can still have `Date: None` for a row that
    otherwise has a real Amount (inserting `None` succeeds in Mongo --
    only a raw pd.NaT fails to encode, which is why this could get cached
    in the first place without the write itself ever crashing). Writing
    that doc directly here (bypassing store_parsed_file) simulates exactly
    that stale-cache shape. dataframe_from_cache must filter it out the
    same way parse_csv_file/parse_pdf_file already do for a fresh parse,
    instead of silently reconstructing it as a NaT-dated ledger row."""
    client = MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=2000)
    client[TEST_DB]["raw_parse_cache"].replace_one(
        {"_id": "stale_file.csv"},
        {
            "_id": "stale_file.csv", "size": 100, "mtime": 12345.0, "parser_version": db.PARSER_VERSION,
            "rows": [
                {"Date": None, "Raw_Desc": "WEB XFER ID: 123456789012", "Clean_Merchant": "Web Xfer Id",
                 "Institution": "Test Checking", "Account_Type": "checking", "Source_File": "stale_file.csv",
                 "Raw_Amount": -20000.0, "Amount": -20000.0},
                {"Date": pd.Timestamp("2024-01-15").to_pydatetime(), "Raw_Desc": "COFFEE SHOP",
                 "Clean_Merchant": "Coffee Shop", "Institution": "Test Checking", "Account_Type": "checking",
                 "Source_File": "stale_file.csv", "Raw_Amount": -5.75, "Amount": -5.75},
            ],
            "openings": [], "closings": [], "investments": [],
        },
        upsert=True,
    )

    cached = db.get_cached_parse("stale_file.csv", 100, 12345.0, uri="mongodb://localhost:27017", db_name=TEST_DB)
    rebuilt = db.dataframe_from_cache(cached)

    assert len(rebuilt) == 1
    assert rebuilt["Raw_Desc"].iloc[0] == "COFFEE SHOP"
    assert rebuilt["Date"].isna().sum() == 0


# ---------------------------------------------------------------------------
# transactions
# ---------------------------------------------------------------------------

def _ledger_records(rows):
    return [
        {"Date": pd.Timestamp(d).to_pydatetime(), "Account_Alias": acct, "Account_Type": "checking",
         "Category": cat, "Merchant": merch, "Memo": memo, "Amount": amt, "Month_Year": d[:7],
         "Is_Income": amt > 0, "Is_Transfer": False}
        for d, acct, cat, merch, memo, amt in rows
    ]


def test_replace_transactions_is_idempotent():
    records = _ledger_records([("2024-01-05", "Checking 1", "Groceries", "Test Store", "Test Store", -50.0)])
    db.replace_transactions(records, uri="mongodb://localhost:27017", db_name=TEST_DB)
    db.replace_transactions(records, uri="mongodb://localhost:27017", db_name=TEST_DB)
    rows, total = db.query_transactions(uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert total == 1
    assert len(rows) == 1


def test_replace_transactions_actually_replaces_stale_rows():
    old_records = _ledger_records([("2024-01-05", "Checking 1", "Groceries", "Old Store", "Old Store", -50.0)])
    db.replace_transactions(old_records, uri="mongodb://localhost:27017", db_name=TEST_DB)
    new_records = _ledger_records([("2024-02-10", "Checking 1", "Travel", "New Store", "New Store", -100.0)])
    db.replace_transactions(new_records, uri="mongodb://localhost:27017", db_name=TEST_DB)

    rows, total = db.query_transactions(uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert total == 1
    assert rows[0]["Merchant"] == "New Store"


def test_query_transactions_filters_and_paginates():
    records = _ledger_records([
        ("2024-01-05", "Checking 1", "Groceries", "Whole Foods", "Whole Foods purchase", -50.0),
        ("2024-01-10", "Checking 1", "Travel", "Delta Air", "Delta Air flight", -300.0),
        ("2024-01-15", "Checking 1", "Groceries", "Trader Joes", "Trader Joes purchase", -40.0),
        ("2024-02-01", "Checking 1", "Income", "Employer Payroll", "Employer Payroll deposit", 2000.0),
    ])
    db.replace_transactions(records, uri="mongodb://localhost:27017", db_name=TEST_DB)

    rows, total = db.query_transactions(category="Groceries", uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert total == 2
    assert {r["Merchant"] for r in rows} == {"Whole Foods", "Trader Joes"}

    rows, total = db.query_transactions(search="delta", uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert total == 1
    assert rows[0]["Merchant"] == "Delta Air"

    rows, total = db.query_transactions(start="2024-01-11", end="2024-01-31", uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert total == 1
    assert rows[0]["Merchant"] == "Trader Joes"

    rows, total = db.query_transactions(page=1, page_size=2, uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert total == 4
    assert len(rows) == 2
    # Sorted by Date descending -- the most recent transaction (payroll) first.
    assert rows[0]["Merchant"] == "Employer Payroll"


def test_fetch_all_transactions_df_returns_empty_dataframe_when_no_data():
    result = db.fetch_all_transactions_df(uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert result.empty


def test_query_transactions_use_ai_category_prefers_ai_field_falls_back_to_deterministic():
    records = _ledger_records([
        ("2024-01-05", "Checking 1", "Groceries", "Whole Foods", "Whole Foods purchase", -50.0),
        ("2024-02-01", "Checking 1", "Income", "Employer Payroll", "Employer Payroll deposit", 2000.0),
    ])
    db.replace_transactions(records, uri="mongodb://localhost:27017", db_name=TEST_DB)
    db.bulk_update_ai_categories(
        [("Whole Foods", "Whole Foods purchase", "Groceries & Essentials")],
        uri="mongodb://localhost:27017", db_name=TEST_DB,
    )

    rows, total = db.query_transactions(use_ai_category=True, uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert total == 2
    by_merchant = {r["Merchant"]: r["Category"] for r in rows}
    assert by_merchant["Whole Foods"] == "Groceries & Essentials"  # ai_category
    assert by_merchant["Employer Payroll"] == "Income"  # untouched -- falls back to deterministic Category

    rows, _ = db.query_transactions(use_ai_category=True, category="Groceries & Essentials", uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert len(rows) == 1
    assert rows[0]["Merchant"] == "Whole Foods"

    # source=deterministic must never be affected by an ai_category write.
    rows, _ = db.query_transactions(uri="mongodb://localhost:27017", db_name=TEST_DB)
    by_merchant = {r["Merchant"]: r["Category"] for r in rows}
    assert by_merchant["Whole Foods"] == "Groceries"


# ---------------------------------------------------------------------------
# bulk_update_ai_categories
# ---------------------------------------------------------------------------

def test_bulk_update_ai_categories_sets_field_on_matching_docs_only():
    records = _ledger_records([
        ("2024-01-05", "Checking 1", "Groceries", "Whole Foods", "Whole Foods purchase", -50.0),
        ("2024-01-10", "Checking 1", "Travel", "Delta Air", "Delta Air flight", -300.0),
    ])
    db.replace_transactions(records, uri="mongodb://localhost:27017", db_name=TEST_DB)

    modified = db.bulk_update_ai_categories(
        [("Whole Foods", "Whole Foods purchase", "Groceries & Essentials"), ("Nonexistent", "Nonexistent", "Other")],
        uri="mongodb://localhost:27017", db_name=TEST_DB,
    )
    assert modified == 1

    rows, _ = db.query_transactions(use_ai_category=True, uri="mongodb://localhost:27017", db_name=TEST_DB)
    by_merchant = {r["Merchant"]: r["Category"] for r in rows}
    assert by_merchant["Whole Foods"] == "Groceries & Essentials"
    assert by_merchant["Delta Air"] == "Travel"  # untouched


def test_bulk_update_ai_categories_empty_list_is_a_noop():
    assert db.bulk_update_ai_categories([], uri="mongodb://localhost:27017", db_name=TEST_DB) == 0


# ---------------------------------------------------------------------------
# raw_parse_cache -- PARSER_VERSION invalidation, clear_parse_cache
# ---------------------------------------------------------------------------

def test_get_cached_parse_misses_on_parser_version_mismatch(monkeypatch):
    df = _sample_df()
    db.store_parsed_file("fileA.pdf", 1234, 1700000000.0, df, [], [], [], uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert db.get_cached_parse("fileA.pdf", 1234, 1700000000.0, uri="mongodb://localhost:27017", db_name=TEST_DB) is not None

    # Simulate a code change that bumped PARSER_VERSION -- even though the
    # file's own (size, mtime) hasn't changed at all, the cached doc must
    # now be treated as a miss so it gets re-parsed under the new logic.
    monkeypatch.setattr(db, "PARSER_VERSION", db.PARSER_VERSION + 1)
    assert db.get_cached_parse("fileA.pdf", 1234, 1700000000.0, uri="mongodb://localhost:27017", db_name=TEST_DB) is None


def test_clear_parse_cache_empties_collection_and_returns_count():
    df = _sample_df()
    db.store_parsed_file("fileA.pdf", 1234, 1700000000.0, df, [], [], [], uri="mongodb://localhost:27017", db_name=TEST_DB)
    db.store_parsed_file("fileB.pdf", 5678, 1700000001.0, df, [], [], [], uri="mongodb://localhost:27017", db_name=TEST_DB)

    removed = db.clear_parse_cache(uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert removed == 2
    assert db.get_cached_parse("fileA.pdf", 1234, 1700000000.0, uri="mongodb://localhost:27017", db_name=TEST_DB) is None
    assert db.get_cached_parse("fileB.pdf", 5678, 1700000001.0, uri="mongodb://localhost:27017", db_name=TEST_DB) is None


# ---------------------------------------------------------------------------
# manual_assets
# ---------------------------------------------------------------------------

def test_manual_asset_crud_round_trip():
    created = db.create_manual_asset("House", 450000.0, "2026-01-01", "Zillow estimate", uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert created["name"] == "House"
    assert created["value"] == 450000.0
    assert "id" in created

    listed = db.list_manual_assets(uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert len(listed) == 1
    assert listed[0]["id"] == created["id"]

    updated = db.update_manual_asset(created["id"], {"value": 460000.0}, uri="mongodb://localhost:27017", db_name=TEST_DB)
    assert updated["value"] == 460000.0
    assert updated["name"] == "House"  # untouched field survives a partial update

    assert db.delete_manual_asset(created["id"], uri="mongodb://localhost:27017", db_name=TEST_DB) is True
    assert db.list_manual_assets(uri="mongodb://localhost:27017", db_name=TEST_DB) == []


def test_manual_asset_update_and_delete_unknown_id_return_falsy():
    fake_id = "000000000000000000000000"
    assert db.update_manual_asset(fake_id, {"value": 1.0}, uri="mongodb://localhost:27017", db_name=TEST_DB) is None
    assert db.delete_manual_asset(fake_id, uri="mongodb://localhost:27017", db_name=TEST_DB) is False


def test_manual_asset_malformed_id_returns_falsy_not_an_exception():
    assert db.update_manual_asset("not-an-object-id", {"value": 1.0}, uri="mongodb://localhost:27017", db_name=TEST_DB) is None
    assert db.delete_manual_asset("not-an-object-id", uri="mongodb://localhost:27017", db_name=TEST_DB) is False


# ---------------------------------------------------------------------------
# pipeline_runs
# ---------------------------------------------------------------------------

def test_record_pipeline_run_inserts_content_free_doc():
    db.record_pipeline_run(
        {"timestamp": "2026-01-01T00:00:00", "duration_seconds": 12.3, "files_parsed": 5, "cache_hits": 3, "cache_misses": 2, "error_count": 0},
        uri="mongodb://localhost:27017", db_name=TEST_DB,
    )
    client = MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=2000)
    docs = list(client[TEST_DB]["pipeline_runs"].find({}))
    assert len(docs) == 1
    assert docs[0]["files_parsed"] == 5
