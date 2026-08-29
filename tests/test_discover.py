"""
Tests for finance_analyzer/discover.py.

Every fixture here is synthetic -- fabricated names, merchants, filenames,
and amounts written to tmp_path, never to raw_csvs/, pdf_statements/, or
private/. Nothing in this file reads real statement content, so it never
needs the privacy boundary CLAUDE.md describes for the rest of this
project.
"""
import json
import os

import pandas as pd
import pytest

from finance_analyzer import discover


def _write_csv(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write("Date,Description,Amount\n")
        for date, desc, amount in rows:
            f.write(f"{date},{desc},{amount}\n")


# ---------------------------------------------------------------------------
# discover_account_overrides
# ---------------------------------------------------------------------------

def test_discover_account_overrides_flags_unidentified_file(tmp_path):
    raw_csv_dir = tmp_path / "raw_csvs"
    pdf_dir = tmp_path / "pdf_statements"
    raw_csv_dir.mkdir()
    pdf_dir.mkdir()
    # No institution-identifying keyword anywhere -- falls through
    # identify_account's content sniffing to the generic fallback.
    _write_csv(raw_csv_dir / "mystery_export.csv", [("2026-01-05", "GROCERY STORE", "-42.50")])

    lines = discover.discover_account_overrides(str(raw_csv_dir), str(pdf_dir))
    joined = "\n".join(lines)
    assert "mystery_export" in joined
    assert "FILL IN INSTITUTION" in joined


def test_discover_account_overrides_empty_when_everything_identified(tmp_path):
    raw_csv_dir = tmp_path / "raw_csvs"
    pdf_dir = tmp_path / "pdf_statements"
    raw_csv_dir.mkdir()
    pdf_dir.mkdir()
    _write_csv(raw_csv_dir / "chase_export.csv", [("2026-01-05", "CHASE ATM WITHDRAWAL", "-40.00")])

    lines = discover.discover_account_overrides(str(raw_csv_dir), str(pdf_dir))
    assert lines == []


def test_discover_account_overrides_does_not_reflag_already_overridden_file(tmp_path):
    # Regression test: discovery must apply whatever
    # account_filename_overrides.txt ALREADY confirms before deciding a
    # file is still "unidentified" -- otherwise every file the user has
    # already resolved shows up as a fresh candidate on every single
    # --discover run, forever, since identify_account with zero overrides
    # can never see that an override for it exists.
    raw_csv_dir = tmp_path / "raw_csvs"
    pdf_dir = tmp_path / "pdf_statements"
    private_dir = tmp_path / "private"
    raw_csv_dir.mkdir()
    pdf_dir.mkdir()
    private_dir.mkdir()
    _write_csv(raw_csv_dir / "mystery_5835.csv", [("2026-01-05", "GROCERY STORE", "-42.50")])
    (private_dir / "account_filename_overrides.txt").write_text(
        "5835 | BofA Credit Card | credit_card\n", encoding="utf-8",
    )

    lines = discover.discover_account_overrides(str(raw_csv_dir), str(pdf_dir), str(private_dir))
    assert lines == []

    # Without private_dir (no overrides applied), the same file is still
    # correctly flagged -- proving the fix is about APPLYING overrides,
    # not about silently hiding files.
    lines_without_overrides = discover.discover_account_overrides(str(raw_csv_dir), str(pdf_dir))
    assert "mystery_5835" in "\n".join(lines_without_overrides)


def test_discover_account_overrides_no_files_returns_empty(tmp_path):
    raw_csv_dir = tmp_path / "raw_csvs"
    pdf_dir = tmp_path / "pdf_statements"
    raw_csv_dir.mkdir()
    pdf_dir.mkdir()
    assert discover.discover_account_overrides(str(raw_csv_dir), str(pdf_dir)) == []


def test_account_override_lines_from_master_surfaces_merge_log():
    # Same fixture shape as test_process_finances.py's _account_merge_df:
    # a discriminator-less file overlapping a discriminator-bearing one on
    # (Date, Amount) gets merged by resolve_cross_file_duplicate_accounts,
    # and that merge should be surfaced as a discriminator-override
    # candidate for a human to confirm.
    anchor_dates = pd.date_range("2020-01-01", periods=10, freq="10D")
    anchor_amounts = [-(10.0 + i) for i in range(10)]
    master = pd.DataFrame({
        "Date": pd.to_datetime(list(anchor_dates) * 2),
        "Clean_Merchant": ["Anchor Merchant"] * 20,
        "Amount": anchor_amounts * 2,
        "Institution": ["BofA Checking"] * 20,
        "Account_Type": ["checking"] * 20,
        "Source_File": ["stmt.csv"] * 10 + ["eStmt.pdf"] * 10,
        "Discriminator": [None] * 10 + ["4830"] * 10,
    })
    lines = discover._account_override_lines_from_master(master)
    joined = "\n".join(lines)
    assert "stmt | BofA Checking | checking | 4830" in joined


# ---------------------------------------------------------------------------
# discover_known_names
# ---------------------------------------------------------------------------

def test_discover_known_names_flags_unregistered_alias(tmp_path):
    private_dir = tmp_path / "private"
    private_dir.mkdir()
    (private_dir / "pii_alias_map.json").write_text(json.dumps({
        "PERSON::JANE::DOE": "PERSON_1",
        "PERSON::AMY::DOE": "PERSON_2",
    }), encoding="utf-8")
    (private_dir / "known_names.txt").write_text("Jane Doe\n", encoding="utf-8")

    lines = discover.discover_known_names(str(private_dir))
    joined = "\n".join(lines)
    assert "Jane Doe" not in [l.strip() for l in lines if not l.startswith("#")]
    assert "Amy Doe" in joined or "Doe Amy" in joined


def test_discover_known_names_empty_when_all_registered(tmp_path):
    private_dir = tmp_path / "private"
    private_dir.mkdir()
    (private_dir / "pii_alias_map.json").write_text(json.dumps({
        "PERSON::JANE::DOE": "PERSON_1",
    }), encoding="utf-8")
    (private_dir / "known_names.txt").write_text("Jane Doe\n", encoding="utf-8")

    assert discover.discover_known_names(str(private_dir)) == []


def test_discover_known_names_skips_solo_aliases(tmp_path):
    private_dir = tmp_path / "private"
    private_dir.mkdir()
    (private_dir / "pii_alias_map.json").write_text(json.dumps({
        "PERSON::DOE": "PERSON_1",
    }), encoding="utf-8")

    assert discover.discover_known_names(str(private_dir)) == []


def test_discover_known_names_no_alias_map_returns_empty(tmp_path):
    private_dir = tmp_path / "private"
    private_dir.mkdir()
    assert discover.discover_known_names(str(private_dir)) == []


# ---------------------------------------------------------------------------
# discover_code_prefixes
# ---------------------------------------------------------------------------

def test_discover_code_prefixes_finds_recurring_short_prefix(tmp_path):
    raw_csv_dir = tmp_path / "raw_csvs"
    pdf_dir = tmp_path / "pdf_statements"
    private_dir = tmp_path / "private"
    raw_csv_dir.mkdir()
    pdf_dir.mkdir()
    private_dir.mkdir()
    # Each token individually passes _looks_code_like's own heuristic
    # (no 4+ consonant run, under 10 chars) -- only the shared "GAR"
    # prefix recurring across many DIFFERENT transactions is the signal
    # this discovery function is meant to surface.
    tokens = ["GARABA", "GARINO", "GARONE", "GARENA", "GARUSO"]
    rows = [(f"2026-01-{i:02d}", f"ZELLE PAYMENT FROM {t}", "50.00") for i, t in enumerate(tokens, 1)]
    _write_csv(raw_csv_dir / "checking.csv", rows)

    lines = discover.discover_code_prefixes(str(raw_csv_dir), str(pdf_dir), str(private_dir), min_occurrences=5)
    joined = "\n".join(lines)
    assert "GAR" in joined


def test_discover_code_prefixes_respects_existing_prefixes(tmp_path):
    raw_csv_dir = tmp_path / "raw_csvs"
    pdf_dir = tmp_path / "pdf_statements"
    private_dir = tmp_path / "private"
    raw_csv_dir.mkdir()
    pdf_dir.mkdir()
    private_dir.mkdir()
    (private_dir / "known_code_prefixes.txt").write_text("GAR\n", encoding="utf-8")
    tokens = ["GARABA", "GARINO", "GARONE", "GARENA", "GARUSO"]
    rows = [(f"2026-01-{i:02d}", f"ZELLE PAYMENT FROM {t}", "50.00") for i, t in enumerate(tokens, 1)]
    _write_csv(raw_csv_dir / "checking.csv", rows)

    lines = discover.discover_code_prefixes(str(raw_csv_dir), str(pdf_dir), str(private_dir), min_occurrences=5)
    assert lines == []


# ---------------------------------------------------------------------------
# discover_transfer_keywords
# ---------------------------------------------------------------------------

def test_discover_transfer_keywords_finds_glued_name(tmp_path):
    raw_csv_dir = tmp_path / "raw_csvs"
    pdf_dir = tmp_path / "pdf_statements"
    private_dir = tmp_path / "private"
    raw_csv_dir.mkdir()
    pdf_dir.mkdir()
    private_dir.mkdir()
    (private_dir / "known_names.txt").write_text("Jane Doe\n", encoding="utf-8")
    rows = [(f"2026-01-{i:02d}", "ONLINE TRANSFER JANEDOECHK", "100.00") for i in range(1, 4)]
    _write_csv(raw_csv_dir / "checking.csv", rows)

    lines = discover.discover_transfer_keywords(str(raw_csv_dir), str(pdf_dir), str(private_dir), min_occurrences=2)
    joined = "\n".join(lines)
    assert "jane" in joined or "doe" in joined


def test_discover_transfer_keywords_no_known_names_returns_empty(tmp_path):
    raw_csv_dir = tmp_path / "raw_csvs"
    pdf_dir = tmp_path / "pdf_statements"
    private_dir = tmp_path / "private"
    raw_csv_dir.mkdir()
    pdf_dir.mkdir()
    private_dir.mkdir()
    _write_csv(raw_csv_dir / "checking.csv", [("2026-01-01", "SOME TRANSFER JANEDOECHK", "100.00")])

    assert discover.discover_transfer_keywords(str(raw_csv_dir), str(pdf_dir), str(private_dir)) == []


# ---------------------------------------------------------------------------
# run_discovery
# ---------------------------------------------------------------------------

def test_run_discovery_writes_suggested_files_never_live_ones(tmp_path):
    raw_csv_dir = tmp_path / "raw_csvs"
    pdf_dir = tmp_path / "pdf_statements"
    private_dir = tmp_path / "private"
    raw_csv_dir.mkdir()
    pdf_dir.mkdir()
    _write_csv(raw_csv_dir / "mystery_export.csv", [("2026-01-05", "GROCERY STORE", "-42.50")])

    counts = discover.run_discovery(str(raw_csv_dir), str(pdf_dir), str(private_dir))

    assert (private_dir / "account_filename_overrides.suggested.txt").exists()
    assert (private_dir / "known_names.suggested.txt").exists()
    assert (private_dir / "known_code_prefixes.suggested.txt").exists()
    assert (private_dir / "known_transfer_keywords.suggested.txt").exists()
    assert not (private_dir / "account_filename_overrides.txt").exists()
    assert not (private_dir / "known_names.txt").exists()
    assert not (private_dir / "known_code_prefixes.txt").exists()
    assert not (private_dir / "known_transfer_keywords.txt").exists()
    assert counts["account_filename_overrides.suggested.txt"] >= 1
