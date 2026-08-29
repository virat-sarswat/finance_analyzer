"""
Tests for finance_analyzer/metrics.py's balance-reconciliation functions.
Every fixture here is synthetic (fabricated institution/dates/amounts).
"""
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from finance_analyzer.metrics import compute_reconciled_balance_series


def _cash(rows):
    df = pd.DataFrame(rows)
    df['Date'] = pd.to_datetime(df['Date'])
    return df


def test_reconciled_balance_series_snaps_to_real_anchor_instead_of_drifting():
    """The whole point of this function: two statements whose OWN closing
    balance doesn't exactly match "previous anchor + summed transactions"
    (a $20 real-world discrepancy) -- the reconciled series must snap to
    the second statement's actual $850, not silently carry the wrong
    $870 estimate forward."""
    cash = _cash([
        {"Institution": "Test Checking", "Source_File": "fileA.pdf", "Date": "2024-01-05", "Amount": -50.0},
        {"Institution": "Test Checking", "Source_File": "fileA.pdf", "Date": "2024-01-10", "Amount": 20.0},
        {"Institution": "Test Checking", "Source_File": "fileB.pdf", "Date": "2024-02-05", "Amount": -100.0},
    ])
    opening = [
        {"institution": "Test Checking", "balance": 1000.0, "source_file": "fileA.pdf"},
        {"institution": "Test Checking", "balance": 970.0, "source_file": "fileB.pdf"},
    ]
    closing = [
        {"institution": "Test Checking", "balance": 970.0, "source_file": "fileA.pdf"},
        # Intentionally NOT 970 - 100 = 870 -- simulates a real bank
        # statement whose stated ending balance doesn't exactly match a
        # naive transaction-sum estimate.
        {"institution": "Test Checking", "balance": 850.0, "source_file": "fileB.pdf"},
    ]

    result = compute_reconciled_balance_series(cash, opening, closing)
    series = result["Test Checking"]

    assert series["2024-01-04"] == 1000.0  # opening anchor, before that day's txns
    assert series["2024-01-05"] == 950.0   # 1000 - 50
    assert series["2024-01-09"] == 950.0   # no txns, unchanged
    assert series["2024-01-10"] == 970.0   # closing anchor day: 950 + 20 = 970, matches anchor
    assert series["2024-02-04"] == 970.0   # opening anchor for file B, matches
    # Naive estimate would be 970 - 100 = 870; the real captured closing
    # balance is 850 -- the series must reflect the real number.
    assert series["2024-02-05"] == 850.0


def test_reconciled_balance_series_collective_sums_across_institutions():
    cash = _cash([
        {"Institution": "Checking A", "Source_File": "a.pdf", "Date": "2024-01-05", "Amount": -50.0},
        {"Institution": "Savings B", "Source_File": "b.pdf", "Date": "2024-01-05", "Amount": 10.0},
    ])
    opening = [
        {"institution": "Checking A", "balance": 500.0, "source_file": "a.pdf"},
        {"institution": "Savings B", "balance": 200.0, "source_file": "b.pdf"},
    ]
    closing = [
        {"institution": "Checking A", "balance": 450.0, "source_file": "a.pdf"},
        {"institution": "Savings B", "balance": 210.0, "source_file": "b.pdf"},
    ]

    result = compute_reconciled_balance_series(cash, opening, closing)
    assert result["Checking A"]["2024-01-05"] == 450.0
    assert result["Savings B"]["2024-01-05"] == 210.0
    assert result["Collective"]["2024-01-05"] == 660.0


def test_reconciled_balance_series_carries_stale_institution_forward_in_collective():
    """Two institutions whose OWN transaction history ends on different
    dates -- Bank A goes quiet after 01-05, Bank B has activity through
    01-08. Collective on 01-08 must still include Bank A's last known
    balance ($450, carried forward with no new activity), not silently
    drop it just because Bank A itself has no row that day."""
    cash = _cash([
        {"Institution": "Bank A", "Source_File": "a.pdf", "Date": "2024-01-05", "Amount": -50.0},
        {"Institution": "Bank B", "Source_File": "b.pdf", "Date": "2024-01-05", "Amount": 10.0},
        {"Institution": "Bank B", "Source_File": "b.pdf", "Date": "2024-01-08", "Amount": -5.0},
    ])
    opening = [
        {"institution": "Bank A", "balance": 500.0, "source_file": "a.pdf"},
        {"institution": "Bank B", "balance": 200.0, "source_file": "b.pdf"},
    ]
    closing = [
        {"institution": "Bank A", "balance": 450.0, "source_file": "a.pdf"},
        {"institution": "Bank B", "balance": 205.0, "source_file": "b.pdf"},
    ]

    result = compute_reconciled_balance_series(cash, opening, closing)
    assert result["Bank A"]["2024-01-08"] == 450.0  # carried forward, no new activity
    assert result["Bank B"]["2024-01-08"] == 205.0
    assert result["Collective"]["2024-01-08"] == 655.0


def test_reconciled_balance_series_invert_sign_for_credit_cards():
    """A $20 charge (Amount=-20, this codebase's convention) must INCREASE
    a credit card's balance owed when invert_sign=True, not decrease it
    like a checking account's balance would. The 01-06 charge falls AFTER
    the statement's own closing anchor (01-05), so nothing overrides it --
    the only way it reaches 170 instead of 130 is if the sign was actually
    inverted, not just matched by the closing anchor snap."""
    cash = _cash([
        {"Institution": "Some Card", "Source_File": "c.pdf", "Date": "2024-01-05", "Amount": -50.0},
        {"Institution": "Some Card", "Source_File": "d.pdf", "Date": "2024-01-06", "Amount": -20.0},
    ])
    opening = [{"institution": "Some Card", "balance": 100.0, "source_file": "c.pdf"}]
    closing = [{"institution": "Some Card", "balance": 150.0, "source_file": "c.pdf"}]

    result = compute_reconciled_balance_series(cash, opening, closing, invert_sign=True)
    assert result["Some Card"]["2024-01-05"] == 150.0  # closing anchor, matches 100 + 50
    assert result["Some Card"]["2024-01-06"] == 170.0  # 150 + 20 (inverted charge), not 130


def test_reconciled_balance_series_institution_with_no_anchors_is_excluded():
    cash = _cash([
        {"Institution": "No Anchor Bank", "Source_File": "x.pdf", "Date": "2024-01-05", "Amount": -50.0},
    ])
    result = compute_reconciled_balance_series(cash, [], [])
    assert "No Anchor Bank" not in result
    assert result["Collective"] == {}
