import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import main


def _sample_summary():
    return {
        "metadata": {"date_range": "2026-01-01 to 2026-08-20"},
        "breakdown_by_institution": {
            "Checking A": {"account_type": "checking"},
            "Card B": {"account_type": "credit_card"},
        },
        "starting_balances": {
            "Checking A": {
                "latest_statement_date": "2026-08-18",
                "actual_current_balance_as_of": "2026-08-20",
            },
        },
        "investment_balances": {
            "Brokerage C": {"as_of_date": "2026-07-01"},
        },
        "stale_accounts": [],
    }


def test_refresh_live_stale_accounts_keeps_other_accounts_when_one_refreshed(monkeypatch):
    # Card B has only an old transaction; Checking A is refreshed to 2026-11-20.
    df = pd.DataFrame([
        {"Account_Alias": "Checking A", "Account_Type": "checking", "Date": pd.Timestamp("2026-11-20")},
        {"Account_Alias": "Card B", "Account_Type": "credit_card", "Date": pd.Timestamp("2026-08-15")},
    ])
    monkeypatch.setattr(main.ledger, "load_ledger", lambda source="deterministic": df)

    summary = _sample_summary()
    summary["starting_balances"]["Checking A"]["latest_statement_date"] = "2026-11-20"
    summary["starting_balances"]["Checking A"]["actual_current_balance_as_of"] = "2026-11-20"

    result = main._refresh_live_stale_accounts(summary, today=date(2026, 11, 28))
    aliases = [a["account_alias"] for a in result["stale_accounts"]]

    assert "Checking A" not in aliases
    assert "Card B" in aliases
    assert "Brokerage C" in aliases


def test_refresh_live_stale_accounts_clears_only_when_all_accounts_current(monkeypatch):
    df = pd.DataFrame([
        {"Account_Alias": "Checking A", "Account_Type": "checking", "Date": pd.Timestamp("2026-11-20")},
        {"Account_Alias": "Card B", "Account_Type": "credit_card", "Date": pd.Timestamp("2026-11-22")},
    ])
    monkeypatch.setattr(main.ledger, "load_ledger", lambda source="deterministic": df)

    summary = _sample_summary()
    summary["starting_balances"]["Checking A"]["latest_statement_date"] = "2026-11-20"
    summary["starting_balances"]["Checking A"]["actual_current_balance_as_of"] = "2026-11-20"
    summary["investment_balances"]["Brokerage C"]["as_of_date"] = "2026-10-31"

    result = main._refresh_live_stale_accounts(summary, today=date(2026, 11, 28))
    assert result["stale_accounts"] == []
