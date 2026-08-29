"""
Tests for process_finances.py.

Every fixture here is synthetic -- fabricated names, merchants, and amounts
chosen to exercise specific code paths. Nothing in this file reads from
raw_csvs/, pdf_statements/, or private/, and no fixture is derived from real
statement content, so these tests never need the privacy boundary CLAUDE.md
describes for the rest of this project.
"""
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import process_finances as pf


# ---------------------------------------------------------------------------
# clean_merchant
# ---------------------------------------------------------------------------

def test_clean_merchant_strips_long_digit_runs():
    assert pf.clean_merchant("STARBUCKS STORE 1234567 NY") == "Starbucks Store Ny"

def test_clean_merchant_strips_reference_codes():
    assert pf.clean_merchant("AMAZON.COM*AB12CD3") == "Amazon.Com"

def test_clean_merchant_truncates_to_30_chars():
    long_desc = "A" * 50
    assert len(pf.clean_merchant(long_desc)) == 30

def test_clean_merchant_non_string_input():
    assert pf.clean_merchant(None) == "Unknown"
    assert pf.clean_merchant(float("nan")) == "Unknown"

def test_clean_merchant_canonicalizes_known_cross_format_payee():
    # Two different raw description templates for the same real payee
    # (different bank/export formats) must collapse to one Clean_Merchant
    # string, or detect_recurring_charges never sees enough occurrences
    # under either name to flag it as recurring. The mapping itself now
    # lives in private/known_merchant_canonicalization.txt (see
    # compile_extra_merchant_canonicalization in config.py), never in
    # shared MERCHANT_CANONICALIZATION -- exercised here the same way a
    # user's own private entry would be, via extra_canonicalization.
    from finance_analyzer.config import _compile_all
    extra = [(p, "Sample HOA") for p in _compile_all([r"sample\s*h"])]
    assert pf.clean_merchant("SAMPLE HOA DES:DIR DEBIT ID:1234567890", extra) == "Sample HOA"
    assert pf.clean_merchant("SAMPLE HOMEOWNER ASSOCIATION PMT", extra) == "Sample HOA"
    # Without any extra_canonicalization, the same raw text falls through
    # to the generic cleanup instead -- shared code has no baked-in
    # knowledge of this payee.
    assert pf.clean_merchant("SAMPLE HOA DES:DIR DEBIT ID:1234567890") != "Sample HOA"


# ---------------------------------------------------------------------------
# is_income / is_internal_transfer / is_credit_card_refund / is_summary_line
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("desc", [
    "PAYROLL DIRECT DEP ACME CORP",
    "IRS TREAS 310 TAX REF",
    "ZELLE PAYMENT RECEIVED FROM JOHN",
])
def test_is_income_true(desc):
    assert pf.is_income(desc) is True

def test_is_income_false_for_ordinary_purchase():
    assert pf.is_income("STARBUCKS STORE #1234") is False

def test_is_internal_transfer_true_for_autopay():
    assert pf.is_internal_transfer("ONLINE PAYMENT - THANK YOU") is True

def test_is_internal_transfer_true_for_scheduled_payment_to_own_account():
    # Regression test: BofA's own wording for a self-transfer between the
    # user's own linked accounts ("Online Scheduled Payment To Acct#...")
    # was previously missed -- "Scheduled" sits between "Online" and
    # "Payment", so the existing adjacent-phrase "online payment" pattern
    # didn't match, and the transaction was being counted as real spend
    # (miscategorized as Auto & Loans by AI recategorization on top of
    # that).
    assert pf.is_internal_transfer("ONLINE SCHEDULED PAYMENT TO ACCT#1234") is True

def test_is_internal_transfer_zelle_scheduled_payment_with_inserted_word():
    # Regression test: "zelle payment"/"zelle transfer" as literal adjacent
    # phrases missed "Zelle Scheduled Payment To ..." because "Scheduled"
    # sits between the two trigger words. The .* -bridged pattern should
    # catch this.
    assert pf.is_internal_transfer("ZELLE SCHEDULED PAYMENT TO JANE DOE") is True

def test_is_internal_transfer_false_when_also_income():
    # is_income short-circuits is_internal_transfer -- an incoming Zelle
    # payment should count as income, not get excluded as a transfer.
    assert pf.is_internal_transfer("ZELLE PAYMENT RECEIVED FROM JANE DOE") is False

def test_is_credit_card_refund_true():
    assert pf.is_credit_card_refund("MERCHANDISE CREDIT ADJ") is True

def test_is_summary_line_true():
    assert pf.is_summary_line("BEGINNING BALANCE 1,234.56") is True

def test_is_summary_line_false_for_transaction():
    assert pf.is_summary_line("STARBUCKS STORE #1234") is False


# ---------------------------------------------------------------------------
# assign_category, including whitespace/glue-tolerance regression coverage
# ---------------------------------------------------------------------------

def test_assign_category_matches_known_merchant():
    assert pf.assign_category("COSTCO WHOLESALE #123") == "Groceries & Essentials"

def test_assign_category_town_suffix_does_not_catch_unrelated_merchants():
    # Regression test: a bare town-name keyword (e.g. one entered into
    # private/known_category_keywords.txt for a school district match)
    # must never be added as a substring-only pattern -- it would match
    # any merchant whose raw description happens to end with that same
    # town name (a Starbucks, CVS, a gas station, a clothing store),
    # misclassifying it all as Childcare & Education and preempting
    # Dining/Shopping/Transportation/Health & Fitness for every real,
    # unrelated transaction transacted locally. See
    # load_extra_category_keywords's own docstring for why this matters.
    assert pf.assign_category("STARBUCKS SPRINGFIELD NJ") == "Dining & Entertainment"
    assert pf.assign_category("OLD NAVY US SPRINGFIELD NJ") != "Childcare & Education"
    assert pf.assign_category("EXXON SPRINGFIELD MART SPRINGFIELD NJ") == "Transportation"

def test_assign_category_extra_category_patterns_only_apply_when_supplied():
    # A school-district-specific pattern (the kind that goes in
    # private/known_category_keywords.txt, never in shared CATEGORY_RULES)
    # only takes effect when explicitly passed in -- proving the shared
    # code has no baked-in knowledge of any particular town/district.
    from finance_analyzer.config import _compile_all
    extra_patterns = {"Childcare & Education": _compile_all([r"springfield\s*(township)?\s*boe", r"springfield public school"])}

    assert pf.assign_category("SPRINGFIELD BOE MEALS 800- NJ") == "Other Discretionary"
    assert pf.assign_category("SPRINGFIELD BOE MEALS 800- NJ", extra_patterns) == "Childcare & Education"
    assert pf.assign_category("SPRINGFIELD TOWNSHIP BOE MEALS800-", extra_patterns) == "Childcare & Education"
    assert pf.assign_category("SPRINGFIELD PUBLIC SCHOOLS WWW.SPRI", extra_patterns) == "Childcare & Education"

def test_load_extra_category_keywords_parses_pipe_delimited_lines(tmp_path):
    (tmp_path / "known_category_keywords.txt").write_text(
        "# comment line, ignored\n"
        "Childcare & Education | springfield\\s*(township)?\\s*boe\n"
        "Childcare & Education | springfield public school\n"
        "Housing & Utilities | springfield hoa\n",
        encoding="utf-8",
    )
    extra = pf.load_extra_category_keywords(str(tmp_path))
    assert extra == {
        "Childcare & Education": [r"springfield\s*(township)?\s*boe", "springfield public school"],
        "Housing & Utilities": ["springfield hoa"],
    }

def test_load_extra_category_keywords_missing_file_returns_empty(tmp_path):
    assert pf.load_extra_category_keywords(str(tmp_path)) == {}

def test_assign_category_preschool_matches_despite_no_word_boundary():
    # Regression test: "Preschool" has no word boundary before "school"
    # (both word characters), so the bare \bschool\b pattern missed it --
    # a real, common childcare merchant ("Fdr Preschool") was falling
    # into Other Discretionary.
    assert pf.assign_category("FDR PRESCHOOL EVANSTON IL") == "Childcare & Education"

def test_assign_category_defaults_to_other_discretionary():
    assert pf.assign_category("SOME RANDOM MERCHANT XYZ") == "Other Discretionary"

def test_assign_category_tolerates_double_spacing():
    # Regression test: a literal single-space pattern ("access property")
    # previously missed PDF-extraction artifacts like doubled internal
    # whitespace.
    assert pf.assign_category("ACCESS  PROPERTY MANAGEMENT BIL") == "Housing & Utilities"

def test_assign_category_tolerates_glued_words():
    # Regression test: words glued with zero separator (a common PDF/ACH
    # extraction artifact) previously missed the multi-word pattern entirely.
    assert pf.assign_category("ACCESSPROPERTY MGMT") == "Housing & Utilities"

def test_assign_category_new_travel_category():
    assert pf.assign_category("UNITED AIRLINES HOUSTON TX") == "Travel"

def test_assign_category_new_insurance_keyword():
    assert pf.assign_category("STATE FARM RO 27 DES:SFPP") == "Insurance"

def test_assign_category_new_health_fitness_category():
    assert pf.assign_category("L A FITNESS DES: ID:") == "Health & Fitness"

def test_assign_category_telecom_under_housing_utilities():
    assert pf.assign_category("T-MOBILE.COM DES:PCS SVC") == "Housing & Utilities"

def test_assign_category_water_bill_still_matches():
    assert pf.assign_category("AMERICAN WATER WORKS BILL PMT") == "Housing & Utilities"

def test_assign_category_water_word_boundary_excludes_place_names():
    # Regression test: the bare "water" keyword previously matched as a
    # SUBSTRING inside town/venue names like "Bridgewater"/"Whitewater",
    # misclassifying unrelated purchases (a $1,700+ Apple Store charge
    # among them) as Housing & Utilities. Word-boundaried so it only
    # matches "water" as its own word.
    assert pf.assign_category("APPLE STORE BRIDGEWATER NJ") != "Housing & Utilities"
    assert pf.assign_category("WHITEWATER CHALLENGERS WHITE H") != "Housing & Utilities"


# ---------------------------------------------------------------------------
# compute_polarity
# ---------------------------------------------------------------------------

def test_compute_polarity_credit_card_negative_majority_kept_as_is():
    # Negative is the majority sign (2 vs 1) -- already true polarity
    # (charges negative, one payment/credit positive), so no flip.
    desc = pd.Series(["PURCHASE A", "PURCHASE B", "PAYMENT - THANK YOU"])
    raw = pd.Series([-50.0, -30.0, 100.0])
    result = pf.compute_polarity(desc, raw, "credit_card", "BofA Credit Card")
    assert list(result) == [-50.0, -30.0, 100.0]

def test_compute_polarity_credit_card_positive_majority_gets_flipped():
    # Regression test for the real bug: BofA's PDF-extracted statements
    # render ordinary charges as positive (confirmed via
    # diagnose_credit_card_sign_conventions against real statement files --
    # e.g. one file showed 134 positive rows vs 1 negative). Positive being
    # the strong majority is the signal that the file's charges are
    # positive-signed and need flipping to negative; the one minority
    # (negative) row is the genuine payment/credit and should end up
    # positive.
    desc = pd.Series(["PURCHASE A", "PURCHASE B", "PURCHASE C", "PAYMENT - THANK YOU"])
    raw = pd.Series([50.0, 30.0, 20.0, -100.0])
    result = pf.compute_polarity(desc, raw, "credit_card", "BofA Credit Card")
    assert list(result) == [-50.0, -30.0, -20.0, 100.0]

def test_compute_polarity_credit_card_tie_defaults_to_no_flip():
    desc = pd.Series(["PURCHASE A", "PAYMENT - THANK YOU"])
    raw = pd.Series([-50.0, 100.0])
    result = pf.compute_polarity(desc, raw, "credit_card", "BofA Credit Card")
    assert list(result) == [-50.0, 100.0]

def test_compute_polarity_credit_card_single_sign_file_defaults_to_debit_negative():
    # No minority-sign row at all to calibrate the majority rule against --
    # falls back to treating everything as a charge.
    desc = pd.Series(["PURCHASE A", "PURCHASE B"])
    raw = pd.Series([50.0, 75.0])
    result = pf.compute_polarity(desc, raw, "credit_card", "BofA Credit Card")
    assert list(result) == [-50.0, -75.0]

def test_compute_polarity_credit_card_two_files_same_institution_opposite_conventions():
    # Regression test for the Amex case: activity.csv and stmt.csv are two
    # real source files for the same institution that use OPPOSITE raw sign
    # conventions. A per-institution static convention can only be right for
    # one of them; the per-file majority rule handles both correctly without
    # needing to know which file is which.
    file_a = pf.compute_polarity(
        pd.Series(["PURCHASE A", "PURCHASE B", "PAYMENT - THANK YOU"]),
        pd.Series([50.0, 30.0, -20.0]), "credit_card", "Amex Credit Card",
    )
    file_b = pf.compute_polarity(
        pd.Series(["PURCHASE A", "PURCHASE B", "PAYMENT - THANK YOU"]),
        pd.Series([-50.0, -30.0, 20.0]), "credit_card", "Amex Credit Card",
    )
    assert list(file_a) == [-50.0, -30.0, 20.0]
    assert list(file_b) == [-50.0, -30.0, 20.0]

def test_compute_polarity_credit_card_refund_forced_positive():
    desc = pd.Series(["PURCHASE A", "PURCHASE B", "MERCHANDISE CREDIT ADJ"])
    raw = pd.Series([50.0, 30.0, 20.0])
    result = pf.compute_polarity(desc, raw, "credit_card", "Amex Credit Card")
    # Positive is the majority sign so the whole file flips negative, but
    # the refund override should force the credit-adj row back positive.
    assert list(result) == [-50.0, -30.0, 20.0]

def test_compute_polarity_checking_income_forced_positive_with_mixed_signs():
    desc = pd.Series(["PAYROLL DIRECT DEP", "STARBUCKS #1234"])
    raw = pd.Series([-2000.0, -5.0])  # source encodes payroll as negative
    result = pf.compute_polarity(desc, raw, "checking")
    assert list(result) == [2000.0, -5.0]

def test_compute_polarity_checking_uniform_signs_income_still_positive():
    desc = pd.Series(["PAYROLL DIRECT DEP", "STARBUCKS #1234"])
    raw = pd.Series([2000.0, 5.0])  # uniform positive source
    result = pf.compute_polarity(desc, raw, "checking")
    assert list(result) == [2000.0, -5.0]


# ---------------------------------------------------------------------------
# identify_account
# ---------------------------------------------------------------------------

def test_identify_account_no_false_match_without_overrides():
    # Out of the box (no private/account_filename_overrides.txt entries),
    # a filename-only digit token must NOT be treated as a hard identity
    # pin -- that behavior only exists for a user who has explicitly
    # confirmed it via their own override file.
    inst, acct_type = pf.identify_account("eStmt_2020-01-17_5835.pdf")
    assert (inst, acct_type) == ("Secondary Checking", "checking")

def test_identify_account_hard_pin_override():
    overrides = {"5835": ("BofA Credit Card", "credit_card")}
    inst, acct_type = pf.identify_account("eStmt_2020-01-17_5835.pdf", overrides=overrides)
    assert (inst, acct_type) == ("BofA Credit Card", "credit_card")

def test_identify_account_family_hint_override_still_uses_content_to_pick_type():
    # A blank account_type override just folds the institution name into
    # the detection signal -- the normal per-institution content check
    # (savings vs checking) still runs on top of it.
    overrides = {"3968": ("Chase", None)}
    inst, acct_type = pf.identify_account("export_3968.csv", "", "savings account summary", overrides=overrides)
    assert (inst, acct_type) == ("Chase Savings", "savings")
    inst, acct_type = pf.identify_account("export_3968.csv", overrides=overrides)
    assert (inst, acct_type) == ("Chase Checking", "checking")

def test_load_account_overrides_parses_hard_pin_and_family_hint(tmp_path):
    (tmp_path / "account_filename_overrides.txt").write_text(
        "# comment line, ignored\n"
        "5835 | BofA Credit Card | credit_card | 4400\n"
        "3968 | Chase\n",
        encoding="utf-8",
    )
    institution_overrides, discriminator_overrides = pf.load_account_overrides(str(tmp_path))
    assert institution_overrides == {
        "5835": ("BofA Credit Card", "credit_card"),
        "3968": ("Chase", None),
    }
    assert discriminator_overrides == {"5835": "4400"}

def test_load_account_overrides_missing_file_returns_empty(tmp_path):
    institution_overrides, discriminator_overrides = pf.load_account_overrides(str(tmp_path))
    assert institution_overrides == {}
    assert discriminator_overrides == {}

# ---------------------------------------------------------------------------
# compute_parse_config_fingerprint
# ---------------------------------------------------------------------------

def test_compute_parse_config_fingerprint_stable_with_no_files(tmp_path):
    # No account_filename_overrides.txt or known_merchant_canonicalization.txt
    # at all -- a brand-new user's private/ dir. Must still be a constant,
    # reproducible value (not e.g. raise, or vary run to run).
    a = pf.compute_parse_config_fingerprint(str(tmp_path))
    b = pf.compute_parse_config_fingerprint(str(tmp_path))
    assert a == b

def test_compute_parse_config_fingerprint_changes_when_account_overrides_edited(tmp_path):
    before = pf.compute_parse_config_fingerprint(str(tmp_path))
    (tmp_path / "account_filename_overrides.txt").write_text("5835 | BofA Credit Card | credit_card\n", encoding="utf-8")
    after_add = pf.compute_parse_config_fingerprint(str(tmp_path))
    assert before != after_add

    (tmp_path / "account_filename_overrides.txt").write_text("5835 | BofA Credit Card | credit_card\n3968 | Chase\n", encoding="utf-8")
    after_edit = pf.compute_parse_config_fingerprint(str(tmp_path))
    assert after_edit != after_add

def test_compute_parse_config_fingerprint_changes_when_merchant_canonicalization_edited(tmp_path):
    before = pf.compute_parse_config_fingerprint(str(tmp_path))
    (tmp_path / "known_merchant_canonicalization.txt").write_text("timberline\\s*h | Timberline HOA\n", encoding="utf-8")
    after = pf.compute_parse_config_fingerprint(str(tmp_path))
    assert before != after

def test_compute_parse_config_fingerprint_ignores_files_it_does_not_cover(tmp_path):
    # known_names.txt/known_transfer_keywords.txt/known_category_keywords.txt
    # are applied AFTER parsing, against Raw_Desc regardless of cache
    # hit/miss -- they must NOT affect the parse-time fingerprint, or every
    # file would get needlessly re-parsed whenever one of those changes.
    before = pf.compute_parse_config_fingerprint(str(tmp_path))
    (tmp_path / "known_names.txt").write_text("Jane Doe\n", encoding="utf-8")
    (tmp_path / "known_transfer_keywords.txt").write_text("somepattern\n", encoding="utf-8")
    (tmp_path / "known_category_keywords.txt").write_text("Housing & Utilities | somehoa\n", encoding="utf-8")
    after = pf.compute_parse_config_fingerprint(str(tmp_path))
    assert before == after

def test_get_filename_discriminator_override_matches_token():
    assert pf.get_filename_discriminator_override("eStmt_5835.pdf", {"5835": "4400"}) == "4400"
    assert pf.get_filename_discriminator_override("eStmt_9999.pdf", {"5835": "4400"}) is None
    assert pf.get_filename_discriminator_override("eStmt_5835.pdf") is None

def test_identify_account_amex():
    inst, acct_type = pf.identify_account("statement.pdf", "", "This account appears on your statement as AMEX")
    assert (inst, acct_type) == ("Amex Credit Card", "credit_card")

def test_identify_account_chase_checking_default():
    inst, acct_type = pf.identify_account("chase_export.csv", "date,description,amount")
    assert (inst, acct_type) == ("Chase Checking", "checking")

def test_identify_account_stmt_csv_is_bofa_checking_even_with_amex_content():
    # Regression test: stmt.csv is a confirmed BofA Checking export whose
    # transaction content includes a payment made TO American Express --
    # common on any checking account -- which previously made the
    # content-sniffing Amex check misclassify the whole file before the
    # BofA branch (which already special-cased this filename) ever ran.
    inst, acct_type = pf.identify_account(
        "stmt.csv", "date,description,amount",
        "01/15/2024 AUTOPAY PAYMENT TO AMERICAN EXPRESS -500.00",
    )
    assert (inst, acct_type) == ("BofA Checking", "checking")

def test_identify_account_bofa_checking_not_misled_by_debit_card_boilerplate():
    # Regression test: a real BofA checking statement's first page routinely
    # mentions "card" (debit card usage, ATM card boilerplate) even though
    # it's not a credit card statement at all. The old rule treated a bare
    # "credit"/"card" substring anywhere on the page as a credit-card
    # signal, which misclassified genuine checking statements as "BofA
    # Credit Card" -- folding their payroll/Zelle/transfer income into the
    # credit card's institution bucket.
    inst, acct_type = pf.identify_account(
        "eStmt_2025-07-18.pdf", "",
        "Bank of America Checking Statement\nBeginning balance $1,234.56\n"
        "Use your debit card for everyday purchases.\n"
        "Withdrawals and other subtractions",
    )
    assert (inst, acct_type) == ("BofA Checking", "checking")

def test_identify_account_bofa_credit_card_still_detected_by_statement_content():
    inst, acct_type = pf.identify_account(
        "eStmt_2024-03-27.pdf", "",
        "Bank of America Credit Card Account Summary\n"
        "New Balance Total $543.21\nMinimum Payment Due $35.00\nPayment Due Date 04/20/2024",
    )
    assert (inst, acct_type) == ("BofA Credit Card", "credit_card")


# ---------------------------------------------------------------------------
# redact_memo -- synthetic names only
# ---------------------------------------------------------------------------

def test_redact_memo_known_name_gets_stable_alias_across_calls():
    alias_map = {}
    lookup = pf.build_known_name_lookup(["Jane Doe"], alias_map)
    first = pf.redact_memo("ZELLE PAYMENT FROM JANE DOE", alias_map, lookup)
    second = pf.redact_memo("QUICKPAY WITH ZELLE PAYMENT FROM JANE DOE CONF123", alias_map, lookup)
    assert "Person_" in first
    alias = [w for w in first.split() if w.lower().startswith("person_")][0]
    assert alias in second

def test_redact_memo_leaves_ordinary_merchant_purchase_alone():
    alias_map = {}
    lookup = pf.build_known_name_lookup(["Jane Doe"], alias_map)
    result = pf.redact_memo("STARBUCKS STORE #1234 NEW YORK NY", alias_map, lookup)
    assert "person" not in result.lower()
    assert "Starbucks" in result

def test_redact_memo_unknown_p2p_sender_gets_heuristic_alias():
    alias_map = {}
    result = pf.redact_memo("ZELLE PAYMENT FROM ALEX SMITH", alias_map)
    assert "Person_" in result
    assert "Alex" not in result and "Smith" not in result

def test_redact_memo_two_different_people_sharing_surname_stay_distinct():
    alias_map = {}
    lookup = pf.build_known_name_lookup(["Jane Doe", "John Doe"], alias_map)
    jane = pf.redact_memo("ZELLE PAYMENT FROM JANE DOE", alias_map, lookup)
    john = pf.redact_memo("ZELLE PAYMENT FROM JOHN DOE", alias_map, lookup)
    jane_alias = [w for w in jane.split() if w.lower().startswith("person_")][0]
    john_alias = [w for w in john.split() if w.lower().startswith("person_")][0]
    assert jane_alias != john_alias


# ---------------------------------------------------------------------------
# parse_csv_file -- synthetic CSV fixtures written to tmp_path
# ---------------------------------------------------------------------------

def test_parse_csv_file_amount_column(tmp_path):
    csv_path = tmp_path / "chase_export.csv"
    csv_path.write_text(
        "Date,Description,Amount\n"
        "01/15/2024,STARBUCKS STORE #1234,-5.75\n"
        "01/16/2024,PAYROLL DIRECT DEP,2000.00\n",
        encoding="utf-8",
    )
    df = pf.parse_csv_file(str(csv_path))
    assert len(df) == 2
    assert set(df["Institution"]) == {"Chase Checking"}
    assert df.loc[df["Raw_Desc"].str.contains("PAYROLL"), "Amount"].iloc[0] == 2000.00

def test_parse_csv_file_debit_credit_columns(tmp_path):
    csv_path = tmp_path / "bofa_export.csv"
    csv_path.write_text(
        "Date,Description,Debit,Credit,Running Bal.\n"
        "01/15/2024,STARBUCKS STORE #1234,5.75,,1000.00\n"
        "01/16/2024,PAYROLL DIRECT DEP,,2000.00,3000.00\n",
        encoding="utf-8",
    )
    df = pf.parse_csv_file(str(csv_path))
    assert len(df) == 2
    starbucks_row = df[df["Raw_Desc"].str.contains("STARBUCKS")]
    assert starbucks_row["Amount"].iloc[0] == -5.75

def test_parse_csv_file_missing_date_column_returns_empty(tmp_path):
    csv_path = tmp_path / "bad_export.csv"
    csv_path.write_text("Foo,Bar\n1,2\n", encoding="utf-8")
    df = pf.parse_csv_file(str(csv_path))
    assert df.empty


# ---------------------------------------------------------------------------
# derived-metrics helpers (Phase 3)
# ---------------------------------------------------------------------------

def _mini_filtered_df():
    return pd.DataFrame({
        "Category": ["Groceries & Essentials", "Groceries & Essentials", "Dining & Entertainment"],
        "Amount": [-100.0, -50.0, -20.0],
        "Clean_Merchant": ["Costco", "Costco", "Starbucks"],
        "Month_Year": ["2024-01", "2024-02", "2024-01"],
    })

def test_compute_category_totals_all_time():
    totals = pf.compute_category_totals_all_time(_mini_filtered_df())
    assert totals == {"Groceries & Essentials": 150.0, "Dining & Entertainment": 20.0}

def test_compute_credit_card_balance_alerts_unconfirmed_fallback_when_no_interest_data():
    # No interest-charged line available for either cycle (e.g. a
    # CSV-only export) -- falls back to the weaker balance-arithmetic
    # estimate, clearly marked unconfirmed. A statement closes on the
    # 15th of each month. Cycle Jan15->Feb15 charges $300, but the
    # Feb15 closing balance is $900 -- $600 of that predates the cycle,
    # an estimated carried-over balance. The next cycle (Feb15->Mar15)
    # charges $300 and closes at exactly $300 -- fully explained by
    # that cycle's own spending, so it's normal float, not debt.
    daily_liabilities = {
        "2024-01-15": 100.0,
        "2024-01-31": 250.0,
        "2024-02-15": 900.0,
        "2024-02-29": 900.0,
        "2024-03-15": 300.0,
        "2024-03-31": 300.0,
    }
    daily_charges = {
        "2024-01-20": 150.0, "2024-02-01": 150.0,   # cycle 1: $300
        "2024-02-20": 150.0, "2024-03-01": 150.0,   # cycle 2: $300
    }
    anchor_dates = [pd.Timestamp("2024-01-15"), pd.Timestamp("2024-02-15"), pd.Timestamp("2024-03-15")]
    alerts = pf.compute_credit_card_balance_alerts(daily_liabilities, daily_charges, anchor_dates)
    assert len(alerts) == 1
    assert alerts[0]["month"] == "2024-02"
    assert alerts[0]["confirmed"] is False
    assert alerts[0]["carried_over_from_prior_cycle"] == 600.0
    assert alerts[0]["interest_charged"] is None

def test_compute_credit_card_balance_alerts_zero_interest_overrides_arithmetic():
    # The statement's own "Interest Charged" line reads exactly $0.00 for
    # the Feb15 cycle -- authoritative proof no balance was carried, even
    # though the balance-only arithmetic (same numbers as the unconfirmed
    # test above) would otherwise suggest $600 carried over. The bank's
    # own disclosure wins.
    daily_liabilities = {
        "2024-01-15": 100.0, "2024-02-15": 900.0, "2024-03-15": 300.0,
    }
    daily_charges = {
        "2024-01-20": 150.0, "2024-02-01": 150.0,
        "2024-02-20": 150.0, "2024-03-01": 150.0,
    }
    daily_interest_charged = {"2024-02-15": 0.0, "2024-03-15": 0.0}
    anchor_dates = [pd.Timestamp("2024-01-15"), pd.Timestamp("2024-02-15"), pd.Timestamp("2024-03-15")]
    alerts = pf.compute_credit_card_balance_alerts(daily_liabilities, daily_charges, anchor_dates, daily_interest_charged)
    assert alerts == []

def test_compute_credit_card_balance_alerts_nonzero_interest_confirms_alert():
    daily_liabilities = {"2024-01-15": 100.0, "2024-02-15": 900.0}
    daily_charges = {"2024-01-20": 150.0, "2024-02-01": 150.0}
    daily_interest_charged = {"2024-02-15": 12.34}
    anchor_dates = [pd.Timestamp("2024-01-15"), pd.Timestamp("2024-02-15")]
    alerts = pf.compute_credit_card_balance_alerts(daily_liabilities, daily_charges, anchor_dates, daily_interest_charged)
    assert len(alerts) == 1
    assert alerts[0]["confirmed"] is True
    assert alerts[0]["interest_charged"] == 12.34
    assert alerts[0]["carried_over_from_prior_cycle"] is None

def test_compute_credit_card_balance_alerts_no_anchor_yields_no_alert():
    # No real statement has ever closed for this account -- nothing to
    # compare the balance against, so it should not alert.
    alerts = pf.compute_credit_card_balance_alerts({"2024-01-31": 500.0}, {}, [])
    assert alerts == []

def test_detect_recurring_charges_flags_stable_monthly_merchant():
    df = pd.DataFrame({
        "Date": pd.to_datetime(["2024-01-15", "2024-02-15", "2024-03-15", "2024-01-10"]),
        "Amount": [-37.31, -37.31, -37.31, -20.0],
        "Clean_Merchant": ["La Fitness", "La Fitness", "La Fitness", "One Off Store"],
        "Month_Year": ["2024-01", "2024-02", "2024-03", "2024-01"],
    })
    recurring = pf.detect_recurring_charges(df, min_months=3)
    merchants = [r["merchant"] for r in recurring]
    assert "La Fitness" in merchants
    assert "One Off Store" not in merchants

def test_detect_recurring_charges_flags_price_creep():
    df = pd.DataFrame({
        "Date": pd.to_datetime(["2024-01-15", "2024-02-15", "2024-03-15", "2024-04-15"]),
        "Amount": [-9.99, -9.99, -10.49, -10.99],
        "Clean_Merchant": ["Streaming Co"] * 4,
        "Month_Year": ["2024-01", "2024-02", "2024-03", "2024-04"],
    })
    recurring = pf.detect_recurring_charges(df, min_months=3)
    assert len(recurring) == 1
    r = recurring[0]
    assert r["first_amount"] == 9.99
    assert r["latest_amount"] == 10.99
    assert r["pct_change_first_to_latest"] > 0
    assert r["monthly_amounts"] == {"2024-01": 9.99, "2024-02": 9.99, "2024-03": 10.49, "2024-04": 10.99}
    assert r["cadence"] == "monthly"
    assert r["last_occurrence_date"] == "2024-04-15"

def test_detect_recurring_charges_is_active_reflects_recency_and_cadence():
    today = pd.Timestamp.now().normalize()
    recent_monthly_dates = [today - pd.Timedelta(days=90 - 30 * i) for i in range(3)]
    stale_monthly_dates = [today - pd.Timedelta(days=300 - 30 * i) for i in range(3)]
    annual_dates = [today - pd.Timedelta(days=600), today - pd.Timedelta(days=235)]
    df = pd.DataFrame({
        "Date": recent_monthly_dates + stale_monthly_dates + annual_dates,
        "Amount": [-15.0] * 3 + [-15.0] * 3 + [-1200.0, -1200.0],
        "Clean_Merchant": ["Gym"] * 3 + ["Old Subscription"] * 3 + ["Yearly Insurance"] * 2,
        "Month_Year": [d.strftime("%Y-%m") for d in recent_monthly_dates + stale_monthly_dates + annual_dates],
    })
    recurring = pf.detect_recurring_charges(df, min_months=2)
    by_merchant = {r["merchant"]: r for r in recurring}

    assert by_merchant["Gym"]["cadence"] == "monthly"
    assert by_merchant["Gym"]["is_active"] is True

    assert by_merchant["Old Subscription"]["cadence"] == "monthly"
    assert by_merchant["Old Subscription"]["is_active"] is False

    # Annual cadence (~365-day gap): still active within the 2-year window
    # even though its last charge is well outside the 6-month monthly window
    # -- this is the case that distinguishes cadence-aware logic from a
    # naive "last seen within 6 months" rule.
    assert by_merchant["Yearly Insurance"]["cadence"] == "annual"
    assert by_merchant["Yearly Insurance"]["is_active"] is True

    # Active merchants sort first, highest total_amount first within each group.
    merchants_in_order = [r["merchant"] for r in recurring]
    assert merchants_in_order.index("Yearly Insurance") < merchants_in_order.index("Old Subscription")
    assert merchants_in_order.index("Gym") < merchants_in_order.index("Old Subscription")

def _healthy_household_inputs():
    monthly_cash_flow = {
        f"2024-{m:02d}": {"income": 8000.0, "outflow": 5000.0, "savings_rate_pct": 37.5}
        for m in range(1, 7)
    }
    collective_balance_by_month = {"2024-06": 30000.0}
    collective_liabilities_by_month = {"2024-06": 500.0}
    cc_charges_by_month = {"2024-04": 500.0, "2024-05": 500.0, "2024-06": 500.0}
    return monthly_cash_flow, collective_balance_by_month, collective_liabilities_by_month, cc_charges_by_month

def _struggling_household_inputs():
    monthly_cash_flow = {
        f"2024-{m:02d}": {"income": 4000.0, "outflow": 5000.0, "savings_rate_pct": -25.0}
        for m in range(1, 7)
    }
    collective_balance_by_month = {"2024-06": 500.0}
    collective_liabilities_by_month = {"2024-06": 15000.0}
    cc_charges_by_month = {"2024-04": 3000.0, "2024-05": 3000.0, "2024-06": 3000.0}
    return monthly_cash_flow, collective_balance_by_month, collective_liabilities_by_month, cc_charges_by_month

def test_compute_financial_health_score_rewards_healthy_household():
    score = pf.compute_financial_health_score(*_healthy_household_inputs())
    assert score["overall_score"] >= 80
    assert score["label"] == "Excellent"
    assert score["components"]["debt_load"]["score"] == 100.0

def test_compute_financial_health_score_penalizes_struggling_household():
    score = pf.compute_financial_health_score(*_struggling_household_inputs())
    assert score["overall_score"] < 40
    assert score["label"] == "Needs Attention"
    assert score["components"]["savings_rate"]["score"] == 25.0  # -25% + 50

def test_compute_financial_health_score_empty_input_returns_none():
    score = pf.compute_financial_health_score({}, {}, {}, {})
    assert score["overall_score"] is None
    assert score["label"] == "Not enough data"

def test_compute_financial_health_score_investment_value_boosts_emergency_fund():
    monthly_cash_flow, collective_balance_by_month, collective_liabilities_by_month, cc_charges_by_month = _struggling_household_inputs()
    without_investments = pf.compute_financial_health_score(monthly_cash_flow, collective_balance_by_month, collective_liabilities_by_month, cc_charges_by_month)
    with_investments = pf.compute_financial_health_score(
        monthly_cash_flow, collective_balance_by_month, collective_liabilities_by_month, cc_charges_by_month,
        investment_value_total=50000.0,
    )
    assert with_investments["components"]["emergency_fund"]["score"] > without_investments["components"]["emergency_fund"]["score"]
    assert with_investments["overall_score"] > without_investments["overall_score"]


# ---------------------------------------------------------------------------
# Investment/brokerage accounts (Fidelity/Robinhood) -- snapshot value only,
# never individual buy/sell/dividend transactions
# ---------------------------------------------------------------------------

def test_identify_account_recognizes_robinhood():
    inst, acct_type = pf.identify_account("robinhood_statement.pdf", "", "Robinhood Total Account Value $12,345.67")
    assert inst == "Robinhood Investment"
    assert acct_type == "investment"

def test_extract_investment_value_matches_common_phrasings():
    from finance_analyzer.parse import extract_investment_value
    assert extract_investment_value("Total Portfolio Value $45,231.09") == 45231.09
    assert extract_investment_value("Account Value: $1,234.56") == 1234.56
    assert extract_investment_value("Just some unrelated narrative text.") is None

def test_parse_csv_file_investment_account_yields_no_transactions(tmp_path):
    csv_path = tmp_path / "robinhood_export.csv"
    csv_path.write_text(
        "Date,Description,Amount,Balance\n"
        "08/01/2026,Dividend AAPL,12.34,5000.00\n"
        "08/15/2026,Buy AAPL,-500.00,4500.00\n",
        encoding="utf-8",
    )
    investment_values = []
    df = pf.parse_csv_file(str(csv_path), investment_values=investment_values)
    assert df.empty
    assert len(investment_values) == 1
    assert investment_values[0]["institution"] == "Robinhood Investment"
    assert investment_values[0]["balance"] == 4500.00
    assert investment_values[0]["as_of_date"] == "2026-08-15"

def test_compute_investment_balances_keeps_latest_per_institution():
    observations = [
        {"institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage", "balance": 10000.0, "as_of_date": "2026-06-30", "source_file": "a.pdf"},
        {"institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage", "balance": 11000.0, "as_of_date": "2026-07-31", "source_file": "b.pdf"},
        {"institution": "Robinhood Investment", "account_alias": "Robinhood Investment", "balance": 2000.0, "as_of_date": "2026-07-15", "source_file": "c.csv"},
    ]
    result = pf.compute_investment_balances(observations)
    assert result == {
        "Fidelity Brokerage": {"value": 11000.0, "as_of_date": "2026-07-31"},
        "Robinhood Investment": {"value": 2000.0, "as_of_date": "2026-07-15"},
    }

def test_compute_investment_balances_keeps_two_accounts_of_same_institution_separate():
    """The actual collision bug this item fixes: two real Fidelity Brokerage
    accounts must never collapse into one entry just because they share an
    institution name -- account_alias (minted by get_account_alias with a
    per-account discriminator) is what disambiguates them."""
    observations = [
        {"institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage ...1111", "balance": 10000.0, "as_of_date": "2026-06-30", "source_file": "a.pdf"},
        {"institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage ...2222", "balance": 55000.0, "as_of_date": "2026-06-30", "source_file": "b.pdf"},
    ]
    result = pf.compute_investment_balances(observations)
    assert set(result.keys()) == {"Fidelity Brokerage ...1111", "Fidelity Brokerage ...2222"}
    assert result["Fidelity Brokerage ...1111"]["value"] == 10000.0
    assert result["Fidelity Brokerage ...2222"]["value"] == 55000.0

def test_compute_investment_balances_captures_earliest_starting_value():
    """The account-balances table's investment rows need a starting value
    the same way bank rows do -- earliest statement's own Beginning
    Portfolio Value, regardless of which observation happens to be latest
    for `value`."""
    observations = [
        {
            "institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage", "balance": 10000.0, "opening_balance": 9500.0,
            "as_of_date": "2026-06-30", "period_start_date": "2026-06-01", "source_file": "jun.pdf",
        },
        {
            "institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage", "balance": 3025.67, "opening_balance": 2900.0,
            "as_of_date": "2015-12-31", "period_start_date": "2015-12-01", "source_file": "dec2015.pdf",
        },
        # A CSV-sourced observation (no opening_balance/period_start_date) must never crash
        # or clobber the starting value with a missing-key lookup.
        {"institution": "Robinhood Investment", "account_alias": "Robinhood Investment", "balance": 2000.0, "as_of_date": "2026-07-15", "source_file": "c.csv"},
    ]
    result = pf.compute_investment_balances(observations)
    assert result["Fidelity Brokerage"]["value"] == 10000.0
    assert result["Fidelity Brokerage"]["as_of_date"] == "2026-06-30"
    assert result["Fidelity Brokerage"]["starting_value"] == 2900.0
    assert result["Fidelity Brokerage"]["starting_as_of_date"] == "2015-12-01"
    assert "starting_value" not in result["Robinhood Investment"]

def test_extract_investment_value_specific_ignores_broad_only_matches():
    """The specific extractor must only fire on the well-anchored "Ending/
    Total/Net Portfolio/Account Value" phrasing, never on a bare "Account
    Value"/"Net Worth" line with no such anchor -- that's the whole point
    of splitting it out from extract_investment_value (see
    _INVESTMENT_VALUE_SPECIFIC_RE in config.py)."""
    from finance_analyzer.parse import extract_investment_value_specific
    assert extract_investment_value_specific("Ending Portfolio Value ** $158,432.19") == 158432.19
    assert extract_investment_value_specific("Fund XYZ Account Value: $9,214.53") is None


def test_parse_pdf_file_investment_specific_value_never_overwritten_by_later_broad_match(tmp_path):
    """Regression test for a real bug: a multi-page Fidelity statement's
    front-page "Ending Portfolio Value" summary total ($158,432.19) got
    silently overwritten by a later holdings-detail page's own smaller
    per-position "Account Value" figure ($9,214.53), because the old code
    let ANY page's match -- regardless of how specific the matched pattern
    was -- overwrite whatever was already captured."""
    from unittest.mock import MagicMock, patch

    page1 = "INVESTMENT REPORT\nJuly 1, 2026 - July 31, 2026\nEnding Portfolio Value ** $158,432.19"
    page2 = "Holdings Detail\nFund XYZ Account Value: $9,214.53"
    fake_pages = []
    for text in (page1, page2):
        page = MagicMock()
        page.extract_text.return_value = text
        fake_pages.append(page)
    fake_pdf = MagicMock()
    fake_pdf.pages = fake_pages
    fake_pdf.__enter__ = MagicMock(return_value=fake_pdf)
    fake_pdf.__exit__ = MagicMock(return_value=False)

    pdf_path = tmp_path / "fidelity_2026-07.pdf"
    pdf_path.write_bytes(b"unused, pdfplumber.open is mocked")

    with patch("finance_analyzer.parse.pdfplumber.open", return_value=fake_pdf):
        investment_values = []
        df = pf.parse_pdf_file(str(pdf_path), investment_values=investment_values)

    assert df.empty  # investment statements never yield transaction rows
    assert len(investment_values) == 1
    assert investment_values[0]["balance"] == 158432.19
    assert investment_values[0]["as_of_date"] == "2026-07-31"


def test_extract_investment_opening_value_matches_beginning_portfolio_value():
    assert pf.extract_investment_opening_value("Beginning Portfolio Value $151,908.44") == 151908.44
    assert pf.extract_investment_opening_value("Ending Portfolio Value $158,432.19") is None

def test_extract_investment_period_parses_month_day_year_range():
    text = "INVESTMENT REPORT\nJuly 1, 2026 - July 31, 2026\nYour Portfolio Value:"
    assert pf.extract_investment_period(text) == ("2026-07-01", "2026-07-31")

def test_extract_investment_period_handles_single_digit_day_and_early_year():
    text = "INVESTMENT REPORT\nJanuary 1, 2016 - January 31, 2016"
    assert pf.extract_investment_period(text) == ("2016-01-01", "2016-01-31")

def test_extract_investment_period_returns_none_when_absent():
    assert pf.extract_investment_period("Just some unrelated narrative text.") == (None, None)

def test_fix_cross_year_pdf_dates_shifts_december_back_a_year():
    # A statement titled/dated for its January close assigns default_year
    # (2024) to every dateless line, including December ones that really
    # belong to 2023 -- the parser has no way to know that until this
    # ordering-based correction runs.
    df = pd.DataFrame({
        "Date": pd.to_datetime(["2024-12-16", "2024-12-20", "2024-12-31", "2024-01-05", "2024-01-27"]),
        "Institution": ["BofA Credit Card"] * 5,
        "Source_File": ["eStmt_2024-01-27.pdf"] * 5,
        "Amount": [-10, -20, -30, -40, -50],
    })
    fixed = pf.fix_cross_year_pdf_dates(df.copy())
    assert list(fixed["Date"].dt.strftime("%Y-%m-%d")) == [
        "2023-12-16", "2023-12-20", "2023-12-31", "2024-01-05", "2024-01-27",
    ]

def test_fix_cross_year_pdf_dates_leaves_single_year_statement_alone():
    df = pd.DataFrame({
        "Date": pd.to_datetime(["2024-03-01", "2024-03-15", "2024-03-28"]),
        "Institution": ["BofA Credit Card"] * 3,
        "Source_File": ["eStmt_2024-03-28.pdf"] * 3,
        "Amount": [-10, -20, -30],
    })
    fixed = pf.fix_cross_year_pdf_dates(df.copy())
    assert list(fixed["Date"].dt.strftime("%Y-%m-%d")) == ["2024-03-01", "2024-03-15", "2024-03-28"]

def test_compute_investment_balance_series_backfills_gap_month_from_beginning_value():
    """Only alternating months were uploaded (Jan and Mar); Mar's own
    "Beginning Portfolio Value" is really Feb's ending value, so it should
    fill the Feb gap -- without fabricating any month a real statement
    doesn't imply."""
    observations = [
        {
            "institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage", "balance": 10000.0,
            "as_of_date": "2026-01-31", "source_file": "jan.pdf",
        },
        {
            "institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage", "balance": 11200.0, "opening_balance": 10800.0,
            "as_of_date": "2026-03-31", "period_start_date": "2026-03-01", "source_file": "mar.pdf",
        },
    ]
    result = pf.compute_investment_balance_series(observations)
    assert result["Fidelity Brokerage"] == {
        "2026-01": 10000.0,
        "2026-02": 10800.0,  # backfilled from March's Beginning Portfolio Value
        "2026-03": 11200.0,
    }

def test_compute_investment_balance_series_real_value_never_overwritten_by_backfill():
    """A real statement for the gap month must win over another
    statement's Beginning-Value guess for that same month, regardless of
    which order the two statements are processed in."""
    observations = [
        {
            "institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage", "balance": 11200.0, "opening_balance": 10800.0,
            "as_of_date": "2026-03-31", "period_start_date": "2026-03-01", "source_file": "mar.pdf",
        },
        {
            "institution": "Fidelity Brokerage", "account_alias": "Fidelity Brokerage", "balance": 10050.0,
            "as_of_date": "2026-02-28", "period_start_date": "2026-02-01", "source_file": "feb.pdf",
        },
    ]
    result = pf.compute_investment_balance_series(observations)
    assert result["Fidelity Brokerage"]["2026-02"] == 10050.0

def test_diagnose_credit_card_sign_conventions_separates_refund_from_unexplained():
    master = pd.DataFrame({
        "Account_Type": ["credit_card"] * 4,
        "Institution": ["BofA Credit Card"] * 4,
        "Source_File": ["fileA.csv", "fileA.csv", "fileB.pdf", "fileB.pdf"],
        "Raw_Amount": [-50.0, 30.0, 20.0, -10.0],
        "Amount": [-50.0, 30.0, 20.0, -10.0],
        "Raw_Desc": ["PURCHASE A", "MERCHANDISE CREDIT ADJ", "PURCHASE B", "PURCHASE C"],
        "Is_Transfer": [False, False, False, False],
    })
    result = pf.diagnose_credit_card_sign_conventions(master)
    bofa = result["BofA Credit Card"]
    assert bofa["kept_positive_amount_rows"] == 2  # 30.0 and 20.0
    assert bofa["matches_refund_keyword"] == 1      # the CREDIT ADJ row
    assert bofa["unexplained_positive_count"] == 1  # PURCHASE B at +20.0
    assert bofa["unexplained_positive_sum"] == 20.0
    assert bofa["per_source_file_raw_sign_stats"]["fileA.csv"]["positive_count"] == 1
    assert bofa["per_source_file_raw_sign_stats"]["fileB.pdf"]["positive_count"] == 1

def test_deduplicate_transactions_collapses_csv_and_pdf_duplicate():
    # Regression test: the same real-world transaction reported by both a
    # CSV export and a PDF statement (different Source_File, same
    # Date/Merchant/Amount/Institution) previously survived as two rows
    # because Source_File was part of the dedup identity key.
    df = pd.DataFrame({
        "Date": ["2024-01-15", "2024-01-15"],
        "Clean_Merchant": ["Starbucks", "Starbucks"],
        "Amount": [-5.75, -5.75],
        "Institution": ["BofA Checking", "BofA Checking"],
        "Source_File": ["export.csv", "eStmt_2024-01.pdf"],
    })
    result = pf.deduplicate_transactions(df)
    assert len(result) == 1

def test_deduplicate_transactions_keeps_genuine_same_day_repeats():
    df = pd.DataFrame({
        "Date": ["2024-01-15", "2024-01-15"],
        "Clean_Merchant": ["Starbucks", "Starbucks"],
        "Amount": [-5.75, -5.75],
        "Institution": ["BofA Checking", "BofA Checking"],
        "Source_File": ["export.csv", "export.csv"],
    })
    result = pf.deduplicate_transactions(df)
    assert len(result) == 2

def test_deduplicate_transactions_keeps_same_values_on_different_accounts():
    df = pd.DataFrame({
        "Date": ["2024-01-15", "2024-01-15"],
        "Clean_Merchant": ["Starbucks", "Starbucks"],
        "Amount": [-5.75, -5.75],
        "Institution": ["BofA Checking", "Amex Credit Card"],
        "Source_File": ["export.csv", "activity.csv"],
    })
    result = pf.deduplicate_transactions(df)
    assert len(result) == 2

def _account_merge_df(cand_rows, ref_rows, anchor_pairs=10):
    # anchor_pairs: exact-(Date,Amount)-matching filler rows shared by
    # both files, needed so the file-level overlap_fraction check (which
    # decides whether to merge the two files' Discriminator at all)
    # clears overlap_threshold on its own -- independent of whatever
    # near-date-only rows the test is actually exercising, mirroring how
    # the real stmt.csv/eStmt.pdf pair merges on the strength of its many
    # ordinary same-day purchases before any near-date HOA row is ever
    # considered.
    anchor_dates = pd.date_range("2020-01-01", periods=anchor_pairs, freq="10D")
    anchor_amounts = [-(10.0 + i) for i in range(anchor_pairs)]
    cand_dates, cand_amounts = zip(*cand_rows)
    ref_dates, ref_amounts = zip(*ref_rows)
    n_cand, n_ref = len(cand_rows), len(ref_rows)
    return pd.DataFrame({
        "Date": pd.to_datetime(list(cand_dates) + list(anchor_dates) + list(ref_dates) + list(anchor_dates)),
        "Clean_Merchant": ["Sample HOA"] * n_cand + ["Anchor Merchant"] * anchor_pairs
                          + ["Sample HOA"] * n_ref + ["Anchor Merchant"] * anchor_pairs,
        "Amount": list(cand_amounts) + anchor_amounts + list(ref_amounts) + anchor_amounts,
        "Institution": ["BofA Checking"] * (n_cand + anchor_pairs + n_ref + anchor_pairs),
        "Account_Type": ["checking"] * (n_cand + anchor_pairs + n_ref + anchor_pairs),
        "Source_File": ["stmt.csv"] * (n_cand + anchor_pairs) + ["eStmt.pdf"] * (n_ref + anchor_pairs),
        "Discriminator": [None] * (n_cand + anchor_pairs) + ["4830"] * (n_ref + anchor_pairs),
    })

def test_resolve_cross_file_duplicate_accounts_drops_near_date_duplicate():
    # Regression test: the same real HOA debit posts a few days later in
    # one export ("date initiated") than the other ("date posted") for
    # every occurrence -- an exact-date match alone (the original
    # behavior) missed all of these, letting the same payment
    # double-count every month despite the account itself being
    # correctly merged onto one Discriminator.
    df = _account_merge_df(
        cand_rows=[("2026-05-07", -725.0), ("2026-06-10", -725.0), ("2026-07-10", -725.0)],
        ref_rows=[("2026-05-06", -725.0), ("2026-06-08", -725.0), ("2026-07-07", -725.0)],
    )
    resolved, merge_log = pf.resolve_cross_file_duplicate_accounts(df)
    hoa = resolved[resolved['Clean_Merchant'] == "Sample HOA"]
    assert len(hoa) == 3
    assert (resolved['Discriminator'] == "4830").all()
    assert merge_log[0]["near_date_duplicate_rows_dropped"] == 3

def test_resolve_cross_file_duplicate_accounts_keeps_distinct_transactions_outside_window():
    # A second, genuinely separate same-amount transaction 20 days later
    # (outside the tolerance window) must survive, not get swept up as a
    # near-date duplicate of the first.
    df = _account_merge_df(
        cand_rows=[("2026-05-07", -725.0), ("2026-05-27", -725.0)],
        ref_rows=[("2026-05-06", -725.0)],
    )
    resolved, merge_log = pf.resolve_cross_file_duplicate_accounts(df)
    hoa = resolved[resolved['Clean_Merchant'] == "Sample HOA"]
    assert len(hoa) == 2
    assert merge_log[0]["near_date_duplicate_rows_dropped"] == 1

def test_resolve_cross_file_duplicate_accounts_near_date_match_is_one_to_one():
    # Two candidate rows both fall within the tolerance window of the
    # SAME single reference row -- only one may match it; the other
    # (a genuinely separate transaction) must survive as its own row,
    # not be silently dropped as if it were the same reference twice.
    df = _account_merge_df(
        cand_rows=[("2026-05-07", -725.0), ("2026-05-09", -725.0)],
        ref_rows=[("2026-05-06", -725.0)],
    )
    resolved, merge_log = pf.resolve_cross_file_duplicate_accounts(df)
    hoa = resolved[resolved['Clean_Merchant'] == "Sample HOA"]
    assert len(hoa) == 2
    assert merge_log[0]["near_date_duplicate_rows_dropped"] == 1

def _mini_summary_payload():
    return {
        "metadata": {"date_range": "2024-01-01 to 2024-02-28", "total_analyzed_transactions": 10},
        "monthly_cash_flow": {
            "2024-01": {"income": 5000.0, "other_inflow_unclassified": 0.0, "total_inflow": 5000.0,
                        "outflow": 3000.0, "net_surplus": 2000.0, "savings_rate_pct": 40.0},
        },
        "category_totals_all_time": {"Groceries & Essentials": 500.0, "Dining & Entertainment": 200.0},
        "top_spending_merchants": {"Costco": 500.0},
        "likely_recurring_charges": [{"merchant": "Netflix", "months_seen": 3, "average_amount": 15.0, "total_amount": 45.0, "amount_pattern": "fixed"}],
        "credit_card_balance_alerts": [{"month": "2024-01", "status": "Possible Unpaid Balance", "confirmed": True, "cumulative_unpaid_balance": 50.0, "interest_charged": 12.34, "carried_over_from_prior_cycle": None}],
        "breakdown_by_institution": {"Chase Checking": {"total_transactions": 10, "total_inflow": 5000.0, "total_outflow": 3000.0}},
        "suspicious_positive_expense_merchants_REVIEW_ME": {"transaction_count": 2, "total_amount": 100.0, "merchants": {}},
        "unclassified_inflow_merchants_REVIEW_ME": {"Mystery Deposit": 300.0},
    }

def test_generate_html_report_contains_key_figures():
    html_out = pf.generate_html_report(_mini_summary_payload())
    assert "<title>Financial Health Report</title>" in html_out
    assert "$5,000.00" in html_out  # total income
    assert "$3,000.00" in html_out  # total outflow
    assert "Costco" in html_out
    assert "Netflix" in html_out
    assert "Possible Unpaid Balance" in html_out

def test_generate_html_report_escapes_merchant_text():
    payload = _mini_summary_payload()
    payload["top_spending_merchants"] = {"<script>alert(1)</script>": 10.0}
    html_out = pf.generate_html_report(payload)
    assert "<script>alert(1)</script>" not in html_out
    assert "&lt;script&gt;" in html_out

def test_diagnose_institution_identity_splits_by_source_file():
    master = pd.DataFrame({
        "Institution": ["Amex Credit Card"] * 3,
        "Source_File": ["fileA.csv", "fileA.csv", "fileB.csv"],
        "Amount": [-50.0, 30.0, -1000.0],
        "Clean_Merchant": ["Restaurant X", "Payment Credit", "Mortgage Co"],
    })
    result = pf.diagnose_institution_identity(master, "Amex Credit Card")
    assert set(result.keys()) == {"fileA.csv", "fileB.csv"}
    assert result["fileA.csv"]["row_count"] == 2
    assert "Restaurant X" in result["fileA.csv"]["top_negative_amount_merchants"]
    assert "Mortgage Co" in result["fileB.csv"]["top_negative_amount_merchants"]

def test_detect_recurring_charges_ignores_volatile_amounts_with_irregular_cadence():
    # High amount variance AND no real cadence (random-ish gaps, not
    # ~monthly/~annual) -- e.g. a coffee shop visited at random -- should
    # be excluded outright, unlike a variable-amount merchant that DOES
    # bill on a real schedule (see the HOA/utility-style test below).
    df = pd.DataFrame({
        "Date": pd.to_datetime(["2024-01-03", "2024-02-20", "2024-05-15"]),
        "Amount": [-10.0, -80.0, -45.0],
        "Clean_Merchant": ["Volatile Merchant"] * 3,
        "Month_Year": ["2024-01", "2024-02", "2024-05"],
    })
    recurring = pf.detect_recurring_charges(df, min_months=3)
    assert recurring == []

def test_detect_recurring_charges_flags_variable_amount_on_real_cadence():
    # A real monthly bill (HOA dues, a utility) whose amount genuinely
    # varies (rate increases, usage-based charges) should still surface
    # as recurring, distinguished by amount_pattern="variable" rather
    # than silently dropped for failing the fixed-amount CV check.
    df = pd.DataFrame({
        "Date": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"]),
        "Amount": [-166.0, -249.0, -493.0, -503.0],
        "Clean_Merchant": ["Sample HOA"] * 4,
        "Month_Year": ["2024-01", "2024-02", "2024-03", "2024-04"],
    })
    recurring = pf.detect_recurring_charges(df, min_months=3)
    assert len(recurring) == 1
    assert recurring[0]["merchant"] == "Sample HOA"
    assert recurring[0]["amount_pattern"] == "variable"
    assert recurring[0]["cadence"] == "monthly"


# ---------------------------------------------------------------------------
# get_account_alias -- account disambiguation (Checking 1/2 style numbering,
# and the newer "{institution} ...{last4}" scheme)
# ---------------------------------------------------------------------------

def test_get_account_alias_without_discriminator_is_stable_and_idempotent():
    alias_map = {}
    first = pf.get_account_alias("BofA Checking", "checking", alias_map)
    second = pf.get_account_alias("BofA Checking", "checking", alias_map)
    assert first == "BofA Checking"  # first call, unnumbered
    assert second == "BofA Checking"  # same key, idempotent lookup -- not re-minted

def test_get_account_alias_without_discriminator_numbers_a_second_account_once_one_discriminator_exists():
    """A same-institution account that DOES have a discriminator already
    minted its own suffixed key, so a second account with NO discriminator
    correctly falls through to sequential numbering instead of colliding
    with it. (Two accounts that BOTH lack an extractable discriminator
    still collide into one alias -- an inherent limit of a stateless,
    per-call key with no way to distinguish "same account, called again"
    from "different account, first time": there's no digit-based
    discriminator to key on, and nothing else stable across a real
    account's separate monthly statement files to use instead. Same
    limitation the pre-existing sequential numbering had for two
    same-institution accounts. See get_account_alias's docstring.)"""
    alias_map = {"ACCOUNT::BofA Checking::1111": "BofA Checking ...1111"}
    alias = pf.get_account_alias("BofA Checking", "checking", alias_map, discriminator=None)
    assert alias == "BofA Checking 2"

def test_get_account_alias_with_discriminator_builds_truncated_label():
    alias_map = {}
    alias = pf.get_account_alias("Fidelity Brokerage", "investment", alias_map, discriminator="4821")
    assert alias == "Fidelity Brokerage ...4821"

def test_get_account_alias_two_discriminators_stay_distinct_and_stable():
    alias_map = {}
    first = pf.get_account_alias("Fidelity Brokerage", "investment", alias_map, discriminator="1111")
    second = pf.get_account_alias("Fidelity Brokerage", "investment", alias_map, discriminator="2222")
    first_again = pf.get_account_alias("Fidelity Brokerage", "investment", alias_map, discriminator="1111")
    assert first == "Fidelity Brokerage ...1111"
    assert second == "Fidelity Brokerage ...2222"
    assert first_again == first  # idempotent, not re-minted into a new alias


# ---------------------------------------------------------------------------
# extract_account_discriminator
# ---------------------------------------------------------------------------

def test_extract_account_discriminator_matches_common_phrasings():
    from finance_analyzer.parse import extract_account_discriminator
    assert extract_account_discriminator("Account Number: 1234567890123968") == "3968"
    assert extract_account_discriminator("Your account ending in 4821") == "4821"
    assert extract_account_discriminator("Card XXXXXXXX1111") == "1111"
    assert extract_account_discriminator("Just some unrelated narrative text.") is None


# ---------------------------------------------------------------------------
# compute_starting_balances -- disambiguation across two same-institution
# accounts (the collision bug this item fixes)
# ---------------------------------------------------------------------------

def test_compute_starting_balances_keeps_two_accounts_of_same_institution_separate():
    from finance_analyzer.metrics import compute_starting_balances

    master = pd.DataFrame({
        "Date": pd.to_datetime(["2024-01-05", "2024-01-10", "2024-02-01", "2024-02-05"]),
        "Institution": ["BofA Checking", "BofA Checking", "BofA Checking", "BofA Checking"],
        "Account_Alias": ["BofA Checking ...1111", "BofA Checking ...1111", "BofA Checking ...2222", "BofA Checking ...2222"],
        "Account_Type": ["checking"] * 4,
        "Amount": [-20.0, -5.0, 100.0, -30.0],
        "Source_File": ["acct1.csv", "acct1.csv", "acct2.csv", "acct2.csv"],
    })
    opening_obs = [
        {"institution": "BofA Checking", "account_type": "checking", "balance": 1000.0, "source_file": "acct1.csv"},
        {"institution": "BofA Checking", "account_type": "checking", "balance": 5000.0, "source_file": "acct2.csv"},
    ]
    result = compute_starting_balances(master, opening_obs)
    assert set(result.keys()) == {"BofA Checking ...1111", "BofA Checking ...2222"}
    assert result["BofA Checking ...1111"]["starting_balance"] == 1000.0
    assert result["BofA Checking ...2222"]["starting_balance"] == 5000.0
    # Net flow only sums THIS account's own transactions, not the other
    # account's -- the actual bug: grouping by raw Institution instead of
    # Account_Alias would mix both accounts' amounts into one estimate.
    assert result["BofA Checking ...1111"]["estimated_current_balance"] == 1000.0 - 20.0 - 5.0
    assert result["BofA Checking ...2222"]["estimated_current_balance"] == 5000.0 + 100.0 - 30.0


# ---------------------------------------------------------------------------
# compute_stale_accounts -- "did I forget to drop in a statement" check
# ---------------------------------------------------------------------------

def test_compute_stale_accounts_flags_account_past_threshold():
    master = pd.DataFrame({
        "Date": pd.to_datetime(["2026-01-05", "2026-01-10"]),
        "Account_Alias": ["BofA Checking ...1111", "BofA Checking ...1111"],
        "Account_Type": ["checking", "checking"],
    })
    result = pf.compute_stale_accounts(master, [], {"checking": 45}, as_of="2026-03-01")
    assert len(result) == 1
    assert result[0]["account_alias"] == "BofA Checking ...1111"
    assert result[0]["last_activity_date"] == "2026-01-10"
    assert result[0]["days_stale"] == (pd.Timestamp("2026-03-01") - pd.Timestamp("2026-01-10")).days

def test_compute_stale_accounts_ignores_account_within_threshold():
    master = pd.DataFrame({
        "Date": pd.to_datetime(["2026-02-20"]),
        "Account_Alias": ["BofA Checking ...1111"],
        "Account_Type": ["checking"],
    })
    result = pf.compute_stale_accounts(master, [], {"checking": 45}, as_of="2026-03-01")
    assert result == []

def test_compute_stale_accounts_flags_investment_from_observations_not_master():
    """Investment accounts have zero transaction rows (see parse_pdf_file --
    investment statements yield only a balance snapshot), so staleness for
    them has to come from investment_value_observations' as_of_date, not
    from the (always investment-empty) master frame."""
    master = pd.DataFrame(columns=["Date", "Account_Alias", "Account_Type"])
    observations = [
        {"account_alias": "Fidelity Brokerage ...4821", "as_of_date": "2025-10-01"},
    ]
    result = pf.compute_stale_accounts(master, observations, {"investment": 100}, as_of="2026-03-01")
    assert len(result) == 1
    assert result[0]["account_type"] == "investment"
    assert result[0]["account_alias"] == "Fidelity Brokerage ...4821"

def test_compute_stale_accounts_keeps_two_accounts_of_same_institution_separate():
    master = pd.DataFrame({
        "Date": pd.to_datetime(["2026-01-01", "2026-02-25"]),
        "Account_Alias": ["BofA Checking ...1111", "BofA Checking ...2222"],
        "Account_Type": ["checking", "checking"],
    })
    result = pf.compute_stale_accounts(master, [], {"checking": 45}, as_of="2026-03-01")
    assert len(result) == 1
    assert result[0]["account_alias"] == "BofA Checking ...1111"

def test_compute_stale_accounts_not_flagged_when_recent_statement_had_zero_transactions():
    """The actual false-positive this item fixes: an account had a real
    statement for a recent, quiet period (zero transaction rows -- nothing
    to read a recent Date off of in dedup_master) but its opening/closing
    balance WAS captured and is recent. That statement_observations entry
    alone should be enough to keep the account off the stale list, even
    though dedup_master's last transaction is old."""
    master = pd.DataFrame({
        "Date": pd.to_datetime(["2025-06-01"]),
        "Account_Alias": ["BofA Checking ...1111"],
        "Account_Type": ["checking"],
    })
    statement_observations = [
        {"account_alias": "BofA Checking ...1111", "account_type": "checking", "statement_date": "2026-02-20"},
    ]
    result = pf.compute_stale_accounts(master, [], {"checking": 45}, as_of="2026-03-01", statement_observations=statement_observations)
    assert result == []

def test_compute_stale_accounts_flagged_when_statement_observation_also_old():
    master = pd.DataFrame({
        "Date": pd.to_datetime(["2025-06-01"]),
        "Account_Alias": ["BofA Checking ...1111"],
        "Account_Type": ["checking"],
    })
    statement_observations = [
        {"account_alias": "BofA Checking ...1111", "account_type": "checking", "statement_date": "2025-07-01"},
    ]
    result = pf.compute_stale_accounts(master, [], {"checking": 45}, as_of="2026-03-01", statement_observations=statement_observations)
    assert len(result) == 1
    assert result[0]["last_activity_date"] == "2025-07-01"

def test_compute_stale_accounts_statement_observation_alone_registers_account():
    """An account whose ONLY evidence is a statement_observations entry (no
    transaction rows in dedup_master at all -- e.g. its first-ever
    statement covers a zero-activity period) must still be evaluated for
    staleness, not silently skipped for lacking a dedup_master row."""
    master = pd.DataFrame(columns=["Date", "Account_Alias", "Account_Type"])
    statement_observations = [
        {"account_alias": "TD Bank Checking ...3770", "account_type": "checking", "statement_date": "2025-01-01"},
    ]
    result = pf.compute_stale_accounts(master, [], {"checking": 45}, as_of="2026-03-01", statement_observations=statement_observations)
    assert len(result) == 1
    assert result[0]["account_alias"] == "TD Bank Checking ...3770"

def test_compute_stale_accounts_sorted_worst_first():
    master = pd.DataFrame({
        "Date": pd.to_datetime(["2025-10-01", "2025-12-01"]),
        "Account_Alias": ["Checking A", "Checking B"],
        "Account_Type": ["checking", "checking"],
    })
    result = pf.compute_stale_accounts(master, [], {"checking": 45}, as_of="2026-03-01")
    assert [r["account_alias"] for r in result] == ["Checking A", "Checking B"]

# ---------------------------------------------------------------------------
# mtimes_look_bulk_copied
# ---------------------------------------------------------------------------

def test_mtimes_look_bulk_copied_true_for_tight_cluster():
    # A whole folder copied/restored in one sitting: every file's mtime
    # lands within a few minutes of each other, regardless of how far
    # apart the statements themselves actually are in time.
    base = 1_700_000_000
    mtimes = [base + i for i in range(20)]
    assert pf.mtimes_look_bulk_copied(mtimes) is True

def test_mtimes_look_bulk_copied_false_for_organic_spread():
    # Files saved individually as each statement became available over
    # roughly two years -- no tight cluster anywhere.
    base = 1_700_000_000
    month = 30 * 24 * 3600
    mtimes = [base + i * month for i in range(20)]
    assert pf.mtimes_look_bulk_copied(mtimes) is False

def test_mtimes_look_bulk_copied_false_for_too_few_files():
    # Below the minimum sample size, a coincidental cluster shouldn't be
    # trusted as evidence of a bulk copy.
    assert pf.mtimes_look_bulk_copied([1_700_000_000, 1_700_000_001, 1_700_000_002]) is False

def test_mtimes_look_bulk_copied_true_for_partial_cluster_above_threshold():
    # Half the files clustered together (the default 50% threshold) is
    # still enough to distrust mtime, even if the other half is spread out
    # normally -- e.g. an old archive plus a bulk re-download of recent
    # statements.
    base = 1_700_000_000
    month = 30 * 24 * 3600
    clustered = [base + i for i in range(10)]
    spread = [base - i * month for i in range(1, 11)]
    assert pf.mtimes_look_bulk_copied(clustered + spread) is True
