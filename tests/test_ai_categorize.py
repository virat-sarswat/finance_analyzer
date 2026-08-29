"""
Tests for finance_analyzer/ai_categorize.py -- the opt-in Gemini
categorization script. Every fixture here is synthetic. The Gemini client
is always mocked/monkeypatched -- these tests never make a real network
call or require GEMINI_API_KEY, and only exercise the non-AI logic:
deduplication, caching, and the fallback-to-deterministic-category path
when a batch call fails.
"""
import json
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from finance_analyzer import ai_categorize as ac


@pytest.fixture(autouse=True)
def no_real_mongo_calls(monkeypatch):
    """categorize_with_ai also mirrors categorized pairs into MongoDB (see
    db.bulk_update_ai_categories) -- stubbed out here so these stay true
    unit tests (no real network/DB call) even when a local MongoDB happens
    to be reachable, matching this file's own docstring promise for the
    Gemini client. Tests that specifically want to verify the Mongo call
    itself override this stub locally."""
    monkeypatch.setattr(ac.db, "bulk_update_ai_categories", lambda *a, **k: 0)


def _ledger(rows):
    df = pd.DataFrame(rows)
    df['Date'] = pd.to_datetime(df['Date'])
    return df


def _base_rows():
    return [
        {"Date": "2024-01-01", "Account_Alias": "Checking 1", "Account_Type": "checking",
         "Category": "Other Discretionary", "Merchant": "Garden State Tennis", "Memo": "Garden State Tennis",
         "Amount": -50.0, "Month_Year": "2024-01", "Is_Income": False, "Is_Transfer": False},
        {"Date": "2024-01-05", "Account_Alias": "Checking 1", "Account_Type": "checking",
         "Category": "Other Discretionary", "Merchant": "Garden State Tennis", "Memo": "Garden State Tennis",
         "Amount": -50.0, "Month_Year": "2024-01", "Is_Income": False, "Is_Transfer": False},
        {"Date": "2024-01-10", "Account_Alias": "Checking 1", "Account_Type": "checking",
         "Category": "Groceries & Essentials", "Merchant": "Trader Joe'S", "Memo": "Trader Joe'S",
         "Amount": -80.0, "Month_Year": "2024-01", "Is_Income": False, "Is_Transfer": False},
        {"Date": "2024-01-15", "Account_Alias": "Checking 1", "Account_Type": "checking",
         "Category": "N/A", "Merchant": "Payroll", "Memo": "Payroll Direct Dep",
         "Amount": 2000.0, "Month_Year": "2024-01", "Is_Income": True, "Is_Transfer": False},
    ]


# ---------------------------------------------------------------------------
# get_unique_pairs
# ---------------------------------------------------------------------------

def test_get_unique_pairs_dedupes_and_excludes_income():
    ledger = _ledger(_base_rows())
    pairs = ac.get_unique_pairs(ledger)
    # Two Garden State Tennis rows collapse to one pair; the income row
    # (Amount > 0) is excluded entirely -- categorization is about spend.
    assert set(pairs) == {("Garden State Tennis", "Garden State Tennis"), ("Trader Joe'S", "Trader Joe'S")}


# ---------------------------------------------------------------------------
# categorize_with_ai: cache hit / miss / fallback
# ---------------------------------------------------------------------------

def test_categorize_with_ai_calls_batch_only_for_uncached_pairs(tmp_path, monkeypatch):
    ledger = _ledger(_base_rows())
    output_dir = str(tmp_path)

    # Pre-seed the cache for one of the two unique merchants.
    ac.save_category_cache(output_dir, {
        ac.cache_key("Trader Joe'S", "Trader Joe'S"): "Groceries & Essentials",
    })

    calls = []

    def fake_batch(client, pairs):
        calls.append(list(pairs))
        return {ac.cache_key(m, me): "Kids Activities & Sports" for m, me in pairs}

    monkeypatch.setattr(ac, "categorize_batch", fake_batch)

    result = ac.categorize_with_ai(ledger, output_dir, client=object())

    assert len(calls) == 1
    assert calls[0] == [("Garden State Tennis", "Garden State Tennis")]

    tennis_rows = result[result['Merchant'] == "Garden State Tennis"]
    assert (tennis_rows['Category'] == "Kids Activities & Sports").all()

    grocery_rows = result[result['Merchant'] == "Trader Joe'S"]
    assert (grocery_rows['Category'] == "Groceries & Essentials").all()

    # Income row is untouched -- categorize_with_ai never re-evaluates it.
    income_row = result[result['Amount'] > 0]
    assert (income_row['Category'] == "N/A").all()


def test_categorize_with_ai_falls_back_to_deterministic_category_on_batch_failure(tmp_path, monkeypatch):
    ledger = _ledger(_base_rows())
    output_dir = str(tmp_path)

    def failing_batch(client, pairs):
        raise RuntimeError("simulated Gemini API failure")

    monkeypatch.setattr(ac, "categorize_batch", failing_batch)

    result = ac.categorize_with_ai(ledger, output_dir, client=object())

    # Nothing was cached (the batch failed), so every row keeps its
    # original deterministic category -- a bad API call must never
    # silently mis-categorize or crash the whole run.
    tennis_rows = result[result['Merchant'] == "Garden State Tennis"]
    assert (tennis_rows['Category'] == "Other Discretionary").all()

    grocery_rows = result[result['Merchant'] == "Trader Joe'S"]
    assert (grocery_rows['Category'] == "Groceries & Essentials").all()


def test_categorize_with_ai_updates_cache_file(tmp_path, monkeypatch):
    ledger = _ledger(_base_rows())
    output_dir = str(tmp_path)

    def fake_batch(client, pairs):
        return {ac.cache_key(m, me): "Kids Activities & Sports" for m, me in pairs}

    monkeypatch.setattr(ac, "categorize_batch", fake_batch)
    ac.categorize_with_ai(ledger, output_dir, client=object())

    cache_path = os.path.join(output_dir, ac.AI_CATEGORY_CACHE_FILENAME)
    assert os.path.exists(cache_path)
    with open(cache_path) as f:
        cache = json.load(f)
    assert cache[ac.cache_key("Garden State Tennis", "Garden State Tennis")] == "Kids Activities & Sports"


# ---------------------------------------------------------------------------
# Mongo mirroring (db.bulk_update_ai_categories) -- consistency with the
# deterministic path, not what avoids repeat Gemini calls (that's the
# on-disk cache above).
# ---------------------------------------------------------------------------

def test_categorize_with_ai_mirrors_categorized_pairs_into_mongo(tmp_path, monkeypatch):
    ledger = _ledger(_base_rows())
    output_dir = str(tmp_path)

    def fake_batch(client, pairs):
        return {ac.cache_key(m, me): ("Kids Activities & Sports" if m == "Garden State Tennis" else "Groceries & Essentials") for m, me in pairs}

    monkeypatch.setattr(ac, "categorize_batch", fake_batch)

    calls = []
    monkeypatch.setattr(ac.db, "bulk_update_ai_categories", lambda pairs, **k: calls.append(pairs) or len(pairs))

    ac.categorize_with_ai(ledger, output_dir, client=object())

    assert len(calls) == 1
    assert set(calls[0]) == {
        ("Garden State Tennis", "Garden State Tennis", "Kids Activities & Sports"),
        ("Trader Joe'S", "Trader Joe'S", "Groceries & Essentials"),
    }


def test_categorize_with_ai_mongo_unavailable_does_not_block_outputs(tmp_path, monkeypatch):
    ledger = _ledger(_base_rows())
    output_dir = str(tmp_path)

    def fake_batch(client, pairs):
        return {ac.cache_key(m, me): "Kids Activities & Sports" for m, me in pairs}

    monkeypatch.setattr(ac, "categorize_batch", fake_batch)

    def raise_unavailable(*a, **k):
        raise ac.db.MongoUnavailable("simulated Mongo outage")

    monkeypatch.setattr(ac.db, "bulk_update_ai_categories", raise_unavailable)

    # Must not raise -- a Mongo outage degrades gracefully, same as every
    # other Mongo write in this codebase.
    result = ac.categorize_with_ai(ledger, output_dir, client=object())
    tennis_rows = result[result['Merchant'] == "Garden State Tennis"]
    assert (tennis_rows['Category'] == "Kids Activities & Sports").all()


# ---------------------------------------------------------------------------
# categorize_batch: model-level fallback (MODEL -> FALLBACK_MODEL)
# ---------------------------------------------------------------------------

class _FakeModels:
    def __init__(self, responses_by_model):
        self.responses_by_model = responses_by_model
        self.calls = []

    def generate_content(self, model, contents, config):
        self.calls.append(model)
        result = self.responses_by_model[model]
        if isinstance(result, Exception):
            raise result
        return result


class _FakeResponse:
    def __init__(self, text):
        self.text = text


class _FakeClient:
    def __init__(self, responses_by_model):
        self.models = _FakeModels(responses_by_model)


def test_categorize_batch_retries_with_fallback_model_on_primary_failure():
    pairs = [("Garden State Tennis", "Garden State Tennis")]
    fallback_response = _FakeResponse(json.dumps([{"index": 0, "category": "Health & Fitness"}]))
    client = _FakeClient({
        ac.MODEL: RuntimeError("simulated primary model outage"),
        ac.FALLBACK_MODEL: fallback_response,
    })

    result = ac.categorize_batch(client, pairs)

    assert client.models.calls == [ac.MODEL, ac.FALLBACK_MODEL]
    assert result[ac.cache_key("Garden State Tennis", "Garden State Tennis")] == "Health & Fitness"


def test_categorize_batch_uses_primary_model_when_it_succeeds():
    pairs = [("Garden State Tennis", "Garden State Tennis")]
    primary_response = _FakeResponse(json.dumps([{"index": 0, "category": "Health & Fitness"}]))
    client = _FakeClient({ac.MODEL: primary_response})

    result = ac.categorize_batch(client, pairs)

    assert client.models.calls == [ac.MODEL]
    assert result[ac.cache_key("Garden State Tennis", "Garden State Tennis")] == "Health & Fitness"


def test_build_client_raises_clear_error_without_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        ac.build_client()


def test_load_ledger_missing_file_raises_clear_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="redacted_ledger.csv"):
        ac.load_ledger(str(tmp_path))
