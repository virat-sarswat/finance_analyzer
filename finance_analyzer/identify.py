"""
Institution/account-type detection from filenames, column headers, and
sample statement text.
"""
import logging
import os

logger = logging.getLogger(__name__)

ACCOUNT_OVERRIDES_FILENAME = "account_filename_overrides.txt"

def load_account_overrides(private_dir: str) -> tuple:
    """Reads private/account_filename_overrides.txt: one override per
    non-comment line, `token | institution | account_type | discriminator`
    (last two fields optional). `token` is matched as a case-insensitive
    substring of the filename -- the same fragile-but-accepted mechanism
    the old hardcoded "5835"/"3968" checks used, just moved out of shared
    source into a private, per-user file (see identify_account's own
    docstring for why: a truncated account digit is safe to display per
    CLAUDE.md's threat model, but it's still THIS user's specific file, and
    baking it into code everyone runs makes the code do nothing useful for
    anyone else's data).

    Two override shapes:
      - `token | institution | account_type`: a hard pin. Used when this
        file's own content is actively misleading (see the old "5835"
        case) -- identify_account returns (institution, account_type)
        immediately, skipping content-based detection entirely.
      - `token | institution` (account_type blank): a family hint. Used
        when the file's content simply never prints its institution name
        anywhere content-sniffing can see (the old "3968" case) --
        `institution` gets folded into the detection signal so
        identify_account's normal per-institution branch (which already
        knows how to tell checking from savings from credit card by
        content) can still decide the account type itself.

    `discriminator`, if given, overrides extract_account_discriminator's
    own last-4-digit extraction for any file matching `token`.

    Returns (institution_overrides, discriminator_overrides), both {} if
    the file doesn't exist -- identify_account is fully generic with zero
    overrides out of the box.
    """
    path = os.path.join(private_dir, ACCOUNT_OVERRIDES_FILENAME)
    institution_overrides = {}
    discriminator_overrides = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                parts = [p.strip() for p in line.split("|")]
                token = parts[0].lower()
                institution = parts[1] if len(parts) > 1 else ""
                account_type = parts[2] if len(parts) > 2 and parts[2] else None
                discriminator = parts[3] if len(parts) > 3 and parts[3] else None
                if not token:
                    continue
                if institution:
                    institution_overrides[token] = (institution, account_type)
                if discriminator:
                    discriminator_overrides[token] = discriminator
    return institution_overrides, discriminator_overrides

def _classify_bofa(meta: str, credit_card_signal: bool, bank_account_signal: bool) -> tuple:
    # Specific, low-ambiguity phrases only -- a bare single word ("saving",
    # "credit", "card") matches marketing/cross-sell boilerplate that BofA
    # statements routinely carry for OTHER products regardless of which
    # account the statement is actually for. Confirmed against this
    # dataset: a bare "saving"/"savings" check here (the original rule)
    # misclassified genuine credit card statements as "BofA Savings" purely
    # because their first page mentioned a savings cross-sell offer or
    # rewards summary -- the same failure mode as the bare "credit"/"card"
    # check that used to sit here for the credit-card branch.
    if "regular savings" in meta or "savings account" in meta or "bofa savings" in meta or "bank of america savings" in meta or "percentage yield earned" in meta:
        return "BofA Savings", "savings"
    # Specific checking-transaction-table section headers / account-name
    # phrases -- these are checking-statement-only boilerplate (also relied
    # on elsewhere for page-level BofA checking/savings detection) and
    # essentially never appear on a credit card statement.
    if "withdrawals and other subtractions" in meta or "deposits and other additions" in meta or "bank of america checking" in meta or "bofa checking" in meta or "adv plus banking" in meta:
        return "BofA Checking", "checking"
    # Credit-card-exclusive dollar-amount phrases. Checked before the
    # generic "beginning balance"/bank_account_signal fallback below --
    # BofA credit card statements often carry their own "Beginning
    # Balance"/"Ending Balance" line for a REWARDS POINTS summary, which
    # would otherwise falsely veto a genuine credit card statement into
    # "checking" here.
    if "credit card" in meta or credit_card_signal:
        return "BofA Credit Card", "credit_card"
    return "BofA Checking", "checking"

def _classify_chase(meta: str, credit_card_signal: bool, bank_account_signal: bool) -> tuple:
    if credit_card_signal and not bank_account_signal:
        return "Chase Credit Card", "credit_card"
    if "saving" in meta or "savings" in meta:
        return "Chase Savings", "savings"
    return "Chase Checking", "checking"

def _classify_td(meta: str, credit_card_signal: bool, bank_account_signal: bool) -> tuple:
    if credit_card_signal and not bank_account_signal:
        return "TD Bank Credit Card", "credit_card"
    return "TD Bank Checking", "checking"

# Institutions with more than one account type (checking vs savings vs
# credit card) need their own content-based sub-classifier, above, so a
# family-hint override (see identify_account below) can jump straight to
# the right one. Single-account-type institutions don't need one -- their
# result never depends on content, just on which family matched.
_FAMILY_CLASSIFIERS = {"bofa": _classify_bofa, "chase": _classify_chase, "td": _classify_td}
_FAMILY_STATIC_RESULT = {
    "amex": ("Amex Credit Card", "credit_card"),
    "fidelity": ("Fidelity Brokerage", "investment"),
    "robinhood": ("Robinhood Investment", "investment"),
}

def identify_account(filename: str, col_str: str = "", sample_text: str = "", overrides: dict = None) -> tuple:
    meta = (filename + " " + col_str + " " + sample_text).lower()
    cols_lower = col_str.lower()

    credit_card_signal = (
        any(k in cols_lower for k in ["payee", "reference number"])
        or any(k in meta for k in ["minimum payment", "credit limit", "available credit", "payment due date", "new balance"])
    )
    bank_account_signal = "running bal" in cols_lower or "beginning balance" in meta

    # 1. User-supplied filename overrides (private/account_filename_overrides.txt,
    # see load_account_overrides above) -- empty by default, so this is a
    # no-op for anyone who hasn't populated that file.
    filename_lower = filename.lower()
    for token, (institution, account_type) in (overrides or {}).items():
        if token in filename_lower:
            if account_type:
                return institution, account_type
            # Family hint: dispatch STRAIGHT to that institution's own
            # classifier instead of folding the name into `meta` and
            # falling through the generic gate chain below -- the generic
            # chain checks institutions in a fixed order (Amex, then BofA,
            # then Chase, then TD, ...) with the first content-based match
            # winning, so a Chase statement whose own boilerplate happens
            # to also mention Bank of America would lose to the BofA gate
            # before Chase's ever ran. Dispatching directly reproduces
            # what the old hardcoded per-token overrides did (an immediate,
            # unconditional return that never had to compete with an
            # unrelated institution's gate).
            family = get_bank_family(institution)
            if family in _FAMILY_CLASSIFIERS:
                return _FAMILY_CLASSIFIERS[family](meta, credit_card_signal, bank_account_signal)
            if family in _FAMILY_STATIC_RESULT:
                return _FAMILY_STATIC_RESULT[family]
            # Unrecognized institution name (typo, or a bank with no
            # dedicated classifier yet): best-effort fallback, same as
            # before this dispatch existed.
            meta = meta + " " + institution.lower()
            break

    # "stmt.csv" is a BofA Checking export whose transaction content
    # includes at least one payment made TO American Express -- common
    # enough on any checking account that the content-sniffing "amex"/
    # "american express" check below (necessary because Amex CSVs don't
    # reliably self-identify any other way) would otherwise misclassify the
    # entire file as an Amex Credit Card statement before this function ever
    # reaches the BofA branch that already special-cases this filename.
    # Confirmed against the actual file, so this is a known, permanent
    # override rather than a guess -- same category of fragile-but-accepted
    # filename-specific override as the "5835"/"3968" checks above.
    if filename.lower() == "stmt.csv":
        return "BofA Checking", "checking"
    # "activity.csv"/"activity (1).csv" (the "(1)" is a browser's automatic
    # suffix for downloading the same filename twice) are both Amex Credit
    # Card exports. "activity.csv" already self-identifies via the "amex"/
    # "american express" content check below, but "activity (1).csv"'s
    # content doesn't reliably trip that same check -- without this, it
    # fell through all the way to the "activity" keyword in the TD Bank
    # branch further down and got misidentified as a TD Bank Checking
    # account entirely, which also fabricated a bogus account. Confirmed
    # against the actual files (both are Amex), so this is a known,
    # permanent override rather than a guess -- same category as "5835"/
    # "3968" above.
    if "activity" in filename.lower():
        return "Amex Credit Card", "credit_card"

    # 2. Amex Credit Card (Check this before Chase, as Chase check is broad)
    if "amex" in meta or "american express" in meta or "appears on your statement as" in meta:
        return "Amex Credit Card", "credit_card"

    if "bofa" in meta or "bank of america" in meta or "bkofamerica" in meta or "stmt.csv" in filename:
        return _classify_bofa(meta, credit_card_signal, bank_account_signal)

    # 4. Chase checking/savings (Ensure we don't match BofA or Amex statements here)
    if "chase" in meta:
        return _classify_chase(meta, credit_card_signal, bank_account_signal)

    # 5. TD Bank Checking or Credit Card
    if "td bank" in meta or "tdbank" in meta:
        return _classify_td(meta, credit_card_signal, bank_account_signal)

    # 6. Fidelity Brokerage
    if "fidelity" in meta:
        return "Fidelity Brokerage", "investment"

    # 6b. Robinhood -- previously unrecognized here, which meant a
    # Robinhood statement fell all the way through to the "Secondary
    # Checking" fallback below and had its balance/activity silently
    # mixed into real checking-account cash totals.
    if "robinhood" in meta:
        return "Robinhood Investment", "investment"

    # 7. Fallbacks -- no bank-specific fingerprint matched anywhere above,
    # so this statement gets a generic label instead of a real institution
    # name (see get_account_alias in redact.py, which is what turns this
    # into the "Checking 2"/"Checking 3"-style aliases visible in the
    # dashboard). Logging the filename here is the only way to trace a
    # generic alias back to which raw file produced it without ever
    # opening that file's content -- this pipeline never reads
    # raw_csvs/pdf_statements itself, so identifying the real bank for one
    # of these requires a human to open the specific flagged file.
    if credit_card_signal and not bank_account_signal:
        logger.warning(f"[UNIDENTIFIED INSTITUTION] {filename}: no bank fingerprint matched, falling back to 'Unidentified Credit Card'. Open this file to find the real institution name.")
        return "Unidentified Credit Card", "credit_card"

    logger.warning(f"[UNIDENTIFIED INSTITUTION] {filename}: no bank fingerprint matched, falling back to 'Secondary Checking'. Open this file to find the real institution name.")
    return "Secondary Checking", "checking"

# Filename-literal discriminator overrides now live in
# private/account_filename_overrides.txt (see load_account_overrides
# above) -- exists for files whose content never printed a recognizable
# account number (so extract_account_discriminator misses), where
# cross-file (Date, Amount) overlap analysis (see
# resolve_cross_file_duplicate_accounts, metrics.py) found a real but
# partial match against an already-known discriminator-bearing account of
# the same institution+type, and the account owner then confirmed directly
# that it's the same real account. Confirmed, not guessed: each entry is a
# specific ambiguous case a human resolved, not a pattern Claude inferred
# from statement content it never opened.

def get_filename_discriminator_override(filename: str, discriminator_overrides: dict = None):
    name_lower = filename.lower()
    for token, discriminator in (discriminator_overrides or {}).items():
        if token in name_lower:
            return discriminator
    return None

def get_bank_family(inst_name):
    if not inst_name:
        return None
    name_lower = inst_name.lower()
    if "chase" in name_lower:
        return "chase"
    if "bofa" in name_lower or "bank of america" in name_lower:
        return "bofa"
    if "td bank" in name_lower or "tdbank" in name_lower:
        return "td"
    if "amex" in name_lower or "american express" in name_lower:
        return "amex"
    if "fidelity" in name_lower:
        return "fidelity"
    if "robinhood" in name_lower:
        return "robinhood"
    return "other"
