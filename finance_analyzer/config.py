"""
Keyword lists, category rules, and other constants shared across the
finance_analyzer package -- plus the compiled regexes built from them.
"""

import os
import re

DEFAULT_RAW_CSV_DIR = "./raw_csvs"
DEFAULT_PDF_DIR = "./pdf_statements"
DEFAULT_OUTPUT_DIR = "./output"
DEFAULT_LOG_DIR = "./logs"
DEFAULT_PRIVATE_DIR = "./private"

# Local-only MongoDB used for the parse cache and the transactions ledger
# (see finance_analyzer/db.py). Never a remote/hosted URI -- same
# local-machine-only assumption as everything else in this project.
DEFAULT_MONGO_URI = "mongodb://localhost:27017"
MONGO_DB_NAME = "finance_analyzer"
# Unredacted per-file parse results (real account numbers, real names in
# memos) -- same privacy class as raw_csvs/pdf_statements/private, see
# CLAUDE.md. Must never be read by Claude.
RAW_PARSE_CACHE_COLLECTION = "raw_parse_cache"
# The redacted ledger, i.e. the Mongo analog of output/redacted_ledger.csv
# -- already safe, same privacy class as that file.
TRANSACTIONS_COLLECTION = "transactions"

# Content-free run telemetry (timestamps/durations/counts only, never
# filenames/merchants/amounts) -- see db.record_pipeline_run.
PIPELINE_RUNS_COLLECTION = "pipeline_runs"

# Manually-entered net-worth assets (house, car, etc.) that aren't derived
# from any statement -- outside the parser/redaction pipeline entirely, see
# db.list_manual_assets and friends.
MANUAL_ASSETS_COLLECTION = "manual_assets"

# Bump this integer any time a code change to parse.py/redact.py/identify.py/
# this file's extraction regexes would change what gets extracted from an
# already-seen file. raw_parse_cache entries store the PARSER_VERSION they
# were cached under; a mismatch is treated as a cache miss (see
# db.get_cached_parse), so bumping this forces every cached file to be
# re-parsed on the next run instead of silently keeping stale results
# forever. There's no way to auto-detect "this edit changes output" --
# bumping is a manual convention for whoever edits those files.
PARSER_VERSION = 10

# alias_map lives here: it is the ONLY place the mapping from a redacted
# alias back to the real account/person is kept. This directory must never
# be read by an AI/agent (see CLAUDE.md) -- everything under output/ is
# assumed to be AI-readable, this is not.
ALIAS_MAP_FILENAME = "pii_alias_map.json"

# User-maintained denylist of real names to always redact, one per line
# (# comments ok). Trigger-word heuristics alone miss names that show up
# with no "FROM"/"TO"/"INDN:" anchor next to them -- a business named after
# a person (e.g. a doctor's practice), or a bank that glues sender/receiver
# names onto the transaction code with no separator at all
# ("ZELLERECEIVEDJOHNDOE"). Anything listed here is redacted on sight,
# anywhere in the memo, regardless of context.
KNOWN_NAMES_FILENAME = "known_names.txt"

# User-maintained list of confirmation/reference-code PREFIXES, one per
# line, that should never be treated as (part of) a name. Some banks issue
# codes that are short enough (4-6 chars) and plausible-word-shaped enough
# that no spelling heuristic can reliably tell them apart from a genuine
# short surname -- but the same bank tends to reuse the same fixed prefix
# across every code it generates, which IS a reliable signal once you've
# seen it a few times. Seeded with "BAC", observed across many real
# examples from this user's own Zelle confirmation codes; add more here as
# you notice new ones (e.g. a different bank's own prefix).
CODE_PREFIXES_FILENAME = "known_code_prefixes.txt"

# User-maintained list of EXTRA transfer-detection phrases, one per line
# (# comments ok, matched the same way as TRANSFER_KEYWORDS below --
# case-insensitive, literal spaces tolerant of extra whitespace). Exists
# for phrases that are only recognizable as a self-transfer because they
# embed something specific to one person's own accounts (e.g. their name
# glued onto a bank name, or their surname appearing in a wire/ACH
# descriptor) -- those patterns can't live in the shared TRANSFER_KEYWORDS
# list below without hardcoding that person's identity into code everyone
# else runs too. Empty/missing file is fine; nothing here is required for
# the generic keyword list to work.
TRANSFER_KEYWORDS_FILENAME = "known_transfer_keywords.txt"

INCOME_KEYWORDS = [
    r"payroll", r"direct dep", r"moody'?s", r"salary", r"bonus",
    r"dividend", r"interest paid", r"interest credit",
    r"irs treas", r"tax ref", r"childctc", r"nysttaxrfd", r"misc pay", r"fema treas", r"xxtaxeip",
    # NOT a bare r"received": it matched any transaction text containing
    # that word regardless of context -- including a credit card's own
    # payment posting (e.g. "AUTOPAY PAYMENT RECEIVED - THANK YOU"), which
    # made is_internal_transfer's is_income short-circuit skip excluding a
    # legitimate self-payment as a transfer, inflating that card's
    # "inflow" total. Anchored to the specific incoming-money phrasings
    # that should actually count as income.
    r"deposit", r"payment from", r"funds received", r"wire received",
    r"deposit received", r"cashout", r"refund"
]

CREDIT_CARD_REFUND_KEYWORDS = [
    r"refund", r"return\b", r"credit adj", r"merchandise credit", r"chargeback", r"dispute credit"
]

TRANSFER_KEYWORDS = [
    r"payment - thank you", r"payment thank you", r"autopay", r"online payment", r"credit card pmt",
    r"bkofamerica credit card", r"bank of america(?:\s*-\s*)? credit card", r"american express.*ach",
    r"american express.*pmt", r"amex.*epayment", r"amz_storecrd_pmt",
    r"bkofamerica credit", r"fidelity transfer", r"transfer to", r"transfer from",
    r"online banking transfer", r"online/mobile recurring", r"epay", r"mobile payment", r"automatic payment",
    # zelle/quickpay phrasing varies ("Zelle Payment", "Zelle Scheduled Payment",
    # "Quickpay With Zelle Payment") -- .* bridges inserted words like "Scheduled"
    # that a literal adjacent phrase would miss.
    r"quickpay.*zelle", r"zelle.*payment", r"zelle.*transfer",
    r"moneyline ppd", r"xoom\.com", r"xoom debit", r"online transfer to",
    r"tdbank ck webxfr", r"non-chase atm", r"atm fee", r"atm withdrawal", r"atm.*withdrw", r"bc\s+\d{2}/\d{2}\s+withdrw", r"cash withdrawal",
    r"fidelity p fprs", r"achdebit,fidbkgsvc", r"wire transfer", r"counter check",
    r"tdbankbillpay", r"billpaycheck", r"discover.*e-?payment", r"discover.*card.*payment",
    r"online xfr",
    # "Online Scheduled Payment To Acct#..." -- BofA's own generic wording
    # for a self-transfer between the user's own linked accounts (a
    # "balancing" move, e.g. topping up checking from savings), confirmed
    # by the account owner directly. Distinct from "online payment" above
    # (which requires the two words adjacent, missing this because
    # "Scheduled" sits between them) and deliberately anchored on
    # "to acct#" specifically -- a genuine third-party bill payment names
    # the payee, never a bare account number, so this doesn't risk
    # catching a real recurring bill.
    r"scheduled payment to acct",
]

# Self-transfer patterns unambiguous enough to override is_internal_transfer's
# is_income() short-circuit (see that function) -- e.g. "Smart Choice Act
# Des:Deposit" matches the bare "deposit" income keyword, which would
# otherwise misclassify a same-household account-to-account transfer as
# income every month.
FORCE_TRANSFER_KEYWORDS = [
    r"smart choice act",
    r"zelle",
    r"quickpay",
    r"fid\s*bkg\s*svc",
    r"fidbkgsvc",
    r"fidelity\s+p\b",
    r"fidelity\b.*(?:fprs|des:fidelity)",
    r"\brobinhood\b",
]

# A statement-printed "Interest Charged On ..." line -- the bank's own,
# authoritative disclosure of whether a balance was carried into a new
# billing cycle, i.e. real evidence rather than an estimate. See
# compute_credit_card_balance_alerts (metrics.py) for how this is used:
# a $0.00 value here is a definitive "no carried balance" for that cycle,
# not an approximation. Deliberately distinct wording from
# SUMMARY_HEADER_BLACKLIST's "interest charges" (plural noun, a section
# header that gets dropped entirely) -- "interest charged" (verb) is the
# actual per-cycle disclosure line and must NOT be blacklisted, or this
# signal would never reach the parsed data at all.
INTEREST_CHARGE_KEYWORDS = [r"interest charged"]

SUMMARY_HEADER_BLACKLIST = [
    r"beginning balance", r"ending balance", r"previous balance", r"new balance",
    r"total deposits", r"total credits", r"total debits", r"total subtractions",
    r"credit limit", r"available credit", r"payment due", r"minimum payment",
    r"summary of account", r"interest charges", r"finance charge", r"account register",
    r"subtotal", r"adjusted balance", r"deposits and additions", r"checks paid"
]

# A category regex that names your own town, school district, or HOA
# (e.g. a specific town's Board of Education or recreation department)
# narrows down where you actually live, the same re-identification risk
# CLAUDE.md's privacy boundary exists to prevent for names/account
# numbers -- and, same as TRANSFER_KEYWORDS_FILENAME's own reasoning, a
# pattern keyed to one person's specific town/HOA is useless in shared
# code anyone else runs. Put a `Category Name | regex` line per entry in
# private/known_category_keywords.txt (see load_extra_category_keywords
# below) instead of adding it here directly.
CATEGORY_KEYWORDS_FILENAME = "known_category_keywords.txt"

def load_extra_category_keywords(private_dir: str) -> dict:
    """Reads CATEGORY_KEYWORDS_FILENAME from private_dir: `Category Name |
    regex` per non-comment line, grouped into {category: [pattern, ...]}.
    Merged into CATEGORY_RULES' own categories at compile time (see
    _CATEGORY_RE and assign_category in parse.py) -- a category named here
    that doesn't already exist in CATEGORY_RULES is simply never matched
    against, same silent-no-op-if-absent behavior as every other private
    config file. Returns {} if the file doesn't exist."""
    path = os.path.join(private_dir, CATEGORY_KEYWORDS_FILENAME)
    extra = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if not line or "|" not in line:
                    continue
                parts = [part.strip() for part in line.split("|")]
                if len(parts) == 2:
                    category, pattern = parts
                    if category and pattern:
                        extra.setdefault(category, []).append(pattern)
    return extra


def load_extra_amount_category_rules(private_dir: str) -> list[tuple[str, re.Pattern, float]]:
    """Reads 3-field lines `Category Name | regex | amount` from
    CATEGORY_KEYWORDS_FILENAME so ambiguous P2P memos (e.g. Venmo) can be
    matched by both memo pattern and exact transaction amount."""
    path = os.path.join(private_dir, CATEGORY_KEYWORDS_FILENAME)
    rules: list[tuple[str, re.Pattern, float]] = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                parts = [part.strip() for part in line.split("|")]
                if len(parts) == 3 and parts[0] and parts[1] and parts[2]:
                    try:
                        rules.append((parts[0], re.compile(parts[1], re.IGNORECASE), float(parts[2])))
                    except (re.error, ValueError):
                        continue
    return rules

CATEGORY_RULES = {
    "Housing & Utilities": [
        r"mortgage", r"pseg", r"public service",
        r"\bwater\b", r"utility", r"wf home mtg", r"amerihome", r"access property", r"executive property",
        r"elizabethtown", r"optimum", r"t-?mobile", r"speedtalk", r"verizon", r"at&t", r"comcast", r"spectrum", r"xfinity",
    ],
    "Investments & Savings": [r"fidelity", r"vanguard", r"schwab", r"robinhood", r"fid bkg svc", r"wire out.*fidelity"],
    "Tax Payments": [r"new jersey tgi", r"irs usataxpymt", r"njweb40", r"state tax", r"estimated tax"],
    "Insurance": [r"geico", r"insurance", r"state farm", r"allstate", r"progressive"],
    "Groceries & Essentials": [r"costco", r"patel", r"trader joe", r"wholefds", r"target", r"walmart", r"shoprite", r"kroger", r"safeway", r"bikan"],
    # A bare town-name pattern is dangerous here even in a private file --
    # see load_extra_category_keywords above -- it'll match as a SUBSTRING
    # in every merchant whose raw description happens to end with your
    # town's name (a Starbucks, a gas station, CVS, an unrelated retail
    # purchase -- anything transacted locally), preempting Dining/Shopping/
    # Transportation/Health & Fitness/Home Improvement for real, unrelated
    # transactions since this category is checked before all of those in
    # this dict (confirmed against real data: only a small fraction of
    # town-name-suffixed transactions were genuinely school/daycare-related).
    # Anchor to the actual specific merchant/institution name instead, the
    # same way this dict already does everywhere else.
    "Childcare & Education": [r"daycare", r"\bschool\b", r"pre-?school", r"kumon"],
    "Auto & Loans": [r"wells fargo auto", r"ally paymt", r"auto loan"],
    "Home Improvement & Retail": [r"lowe'?s", r"home depot", r"wayfair", r"\bwf\b.*866-263", r"ikea", r"menards"],
    "Dining & Entertainment": [
        r"starbucks", r"doordash", r"uber eats", r"restaurant", r"cafe", r"netflix", r"spotify", r"cinema", r"amc",
        r"\btst\*", r"dosa", r"biryani", r"sushi", r"pizza", r"grill", r"bakery", r"coffee", r"tavern",
        r"cantina", r"chipotle", r"tim hortons", r"subway", r"auntie anne", r"fast food",
    ],
    "Transportation": [r"shell", r"exxon", r"bp\b", r"costco gas", r"supercharger", r"toll", r"ezpass", r"uber\b", r"lyft"],
    "Shopping & Discretionary": [r"amazon", r"apple", r"best buy", r"ebay", r"clothing", r"nike", r"nordstrom"],
    "Travel": [r"united airlines", r"delta air", r"southwest air", r"jetblue", r"spirit air", r"amextravel", r"expedia", r"airbnb", r"marriott", r"hilton", r"\bhotel\b"],
    "Health & Fitness": [r"l\s*a\s*fitness", r"planet fitness", r"\bgym\b", r"\bfitness\b", r"\bcvs\b", r"walgreens", r"pharmacy", r"\bdental\b", r"\bmedical\b", r"jfk\s*ebill", r"jfkm"],
}

# Categories excluded from the financial_health_score's savings-rate and
# spend-stability inputs (see compute_financial_health_score) -- voluntarily
# moving cash into your own brokerage account, or paying a tax bill you
# already knew about, isn't "unstable spending" or "not saved," it's just
# categorized as an outflow like everything else. Left in every other
# output (category totals, source_totals, the Income vs Expense chart) --
# this exclusion applies only to the health score's own inputs.
HEALTH_SCORE_EXCLUDED_CATEGORIES = ["Investments & Savings", "Tax Payments"]

ACCOUNT_TYPE_LABELS = {
    "checking": "Checking",
    "savings": "Savings",
    "credit_card": "Credit Card",
    "investment": "Investment",
}

# How many days an account's most recent activity (last transaction date
# for checking/savings/credit_card, last balance as_of_date for
# investment) can trail today before compute_stale_accounts flags it as
# "you probably forgot to drop in a statement." Checking/savings/credit
# card all close monthly, so ~45 days gives one full cycle plus a grace
# window before flagging. Investment statements are more often quarterly
# and less urgent to catch same-month, so they get a longer leash.
STALE_ACCOUNT_THRESHOLD_DAYS = {
    "checking": 45,
    "savings": 45,
    "credit_card": 45,
    "investment": 45,
}

# Known payees whose raw description text differs enough across bank/
# export formats that clean_merchant()'s generic truncate-and-title-case
# pass produces two (or more) different Clean_Merchant strings for the
# SAME real recurring payee -- e.g. an ACH-style "SOME HOA DES:DIR DEBIT
# ID:..." line vs. a "SOME HOMEOWNER ASSOCIATION..." line from a different
# export. That split silently halves the occurrence count
# detect_recurring_charges (metrics.py) sees under either name, and
# fragments spending-by-merchant totals the same way the un-merged
# filename/account-alias bugs this project already fixed fragmented
# balances. Matched against the FULL raw description, before
# clean_merchant's generic cleanup -- any match here wins outright over
# the generic pass.
#
# A payee name here is often something identifying to YOU specifically
# (a named HOA, a specific landlord, a specific local business) rather
# than a nationally-recognized merchant -- the same re-identification
# concern as CATEGORY_KEYWORDS_FILENAME above, and just as useless in
# shared code anyone else runs. Put a `regex | Canonical Name` line per
# entry in private/known_merchant_canonicalization.txt (see
# load_extra_merchant_canonicalization below) instead of adding it here
# directly; only add a payee here when it's a widely-recognized merchant
# (a national chain, a well-known institution) rather than something
# personal to one user's own life.
MERCHANT_CANONICALIZATION = {}

MERCHANT_CANONICALIZATION_FILENAME = "known_merchant_canonicalization.txt"

def load_extra_merchant_canonicalization(private_dir: str) -> dict:
    """Reads MERCHANT_CANONICALIZATION_FILENAME from private_dir: `regex |
    Canonical Name` per non-comment line. Merged with MERCHANT_CANONICALIZATION
    at compile time (see compile_extra_merchant_canonicalization and
    _MERCHANT_CANONICALIZATION_RE). Returns {} if the file doesn't exist."""
    path = os.path.join(private_dir, MERCHANT_CANONICALIZATION_FILENAME)
    extra = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if not line or "|" not in line:
                    continue
                pattern, canonical = (part.strip() for part in line.split("|", 1))
                if pattern and canonical:
                    extra[pattern] = canonical
    return extra

def compile_extra_merchant_canonicalization(private_dir: str) -> list:
    """load_extra_merchant_canonicalization, compiled the same way
    MERCHANT_CANONICALIZATION itself is (see _MERCHANT_CANONICALIZATION_RE
    below) -- [(compiled_pattern, canonical), ...], [] if the file doesn't
    exist."""
    return [
        (re.compile(pattern.replace(" ", r"\s*"), re.IGNORECASE), canonical)
        for pattern, canonical in load_extra_merchant_canonicalization(private_dir).items()
    ]

US_STATE_ABBR = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA",
    "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT",
    "VA", "WA", "WV", "WI", "WY", "DC"
}

EXTRA_BANKING_VOCAB = {
    "PAYMENT", "THANK", "YOU", "FROM", "TO", "WITH", "AND", "THE", "OF", "FOR", "ON", "AT", "IN",
    "ZELLE", "VENMO", "PAYPAL", "CASHAPP", "QUICKPAY", "ACH", "WIRE", "ATM", "POS", "DEBIT",
    "CREDIT", "CARD", "PURCHASE", "ONLINE", "MOBILE", "WEB", "ID", "REF", "AUTOPAY", "BILL",
    "PAY", "RECURRING", "DIRECT", "PAYROLL", "INTEREST", "FEE", "CHARGE", "REFUND", "RETURN",
    "ADJUSTMENT", "DEPOSIT", "WITHDRAWAL", "TRANSFER", "CHECK", "INC", "LLC", "CORP", "CO",
    "LTD", "STORE", "SHOP", "MARKET", "RESTAURANT", "NUMBER", "DES", "INDN", "PPD", "CCD",
    "TEL", "XFER", "ACCT", "ACCOUNT", "APPLE", "GOOGLE", "COM", "USA", "US",
    "SAVINGS", "CHECKING", "BANK", "BANKING", "ORDER", "PENDING", "ORIGINATED", "ENTRY",
    "CHASE", "BOFA", "AMEX", "TD", "FIDELITY", "VANGUARD", "SCHWAB", "ALLY", "WELLS", "FARGO",
    "AMERICA", "AMERICAN", "EXPRESS", "CITI", "CITIBANK", "CAPITAL", "ONE", "USBANK", "PNC",
    "DISCOVER", "SANTANDER", "REGIONS", "TRUIST", "GOOGLEPAY", "GPAY"
}

def _extract_words(patterns):
    words = set()
    for p in patterns:
        for w in re.findall(r"[A-Za-z']+", p):
            if len(w) > 1:
                words.add(w.upper())
    return words

def _build_banking_vocab():
    # Deliberately does NOT pull words from CATEGORY_RULES. Those patterns
    # exist to recognize merchants ("patel" is there for the Patel Brothers
    # grocery chain), but the same word is also an extremely common surname
    # -- if it's in this vocab, the P2P name heuristic below treats it as a
    # safe stop-word and leaves a real person's surname sitting in the
    # output unredacted right when a transfer memo happens to use it. This
    # vocab is only used to decide "is this a name candidate," so it should
    # stay restricted to generic banking/transfer terminology, not the
    # merchant list (which assign_category still uses separately).
    vocab = set(EXTRA_BANKING_VOCAB) | US_STATE_ABBR
    for lst in [INCOME_KEYWORDS, TRANSFER_KEYWORDS, CREDIT_CARD_REFUND_KEYWORDS, SUMMARY_HEADER_BLACKLIST]:
        vocab |= _extract_words(lst)
    return vocab

def _compile_all(patterns):
    # PDF/CSV extraction is inconsistent about whitespace between words in a
    # merchant/keyword phrase -- a line-wrap, double space, or fully glued
    # rendering ("ACCESSPROPERTY") is common. A literal single space in a
    # pattern only matches the single-space rendering, silently missing the
    # others and routing the transaction into the "Other Discretionary"
    # catch-all instead. Replacing every literal space with \s* (zero or
    # more whitespace) makes every multi-word pattern here tolerant of that
    # variance, matching the same tolerance already used for name matching.
    flexible = [p.replace(" ", r"\s*") for p in patterns]
    return [re.compile(p, re.IGNORECASE) for p in flexible]

def load_extra_transfer_patterns(private_dir: str) -> list:
    """Reads TRANSFER_KEYWORDS_FILENAME from private_dir (one phrase per
    line, # comments ok) and compiles it the same way as the generic
    TRANSFER_KEYWORDS list, so a user's own name/account-specific
    transfer phrasing can extend detection without ever being committed
    to shared code. Returns [] if the file doesn't exist."""
    path = os.path.join(private_dir, TRANSFER_KEYWORDS_FILENAME)
    phrases = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if line:
                    phrases.append(line)
    return _compile_all(phrases)

def compile_extra_category_patterns(private_dir: str) -> dict:
    """load_extra_category_keywords, compiled the same way CATEGORY_RULES
    itself is (see _CATEGORY_RE below) -- {category: [compiled_pattern, ...]},
    {} if the file doesn't exist."""
    return {cat: _compile_all(pats) for cat, pats in load_extra_category_keywords(private_dir).items()}

_INCOME_RE = _compile_all(INCOME_KEYWORDS)
_CC_REFUND_RE = _compile_all(CREDIT_CARD_REFUND_KEYWORDS)
_TRANSFER_RE = _compile_all(TRANSFER_KEYWORDS)
_FORCE_TRANSFER_RE = _compile_all(FORCE_TRANSFER_KEYWORDS)
_INTEREST_CHARGE_RE = _compile_all(INTEREST_CHARGE_KEYWORDS)
_SUMMARY_RE = _compile_all(SUMMARY_HEADER_BLACKLIST)
_CATEGORY_RE = {cat: _compile_all(pats) for cat, pats in CATEGORY_RULES.items()}
_MERCHANT_CANONICALIZATION_RE = [
    (re.compile(pattern.replace(" ", r"\s*"), re.IGNORECASE), canonical)
    for pattern, canonical in MERCHANT_CANONICALIZATION.items()
]
_BANKING_VOCAB = _build_banking_vocab()
_PERSON_ALIAS_RE = re.compile(r"^PERSON_(\d+)$")

# Captures the dollar figure off a "Beginning Balance"/"Previous Balance" (or
# "Ending Balance"/"New Balance") statement summary line -- a line already
# recognized and discarded as non-transactional by
# SUMMARY_HEADER_BLACKLIST/is_summary_line, but whose actual number is
# exactly the account's balance at the start (or end) of that statement.
# Extracting it (see extract_opening_balance/extract_closing_balance in
# parse.py) means the pipeline no longer has to silently assume every
# account started the analyzed period at $0, or approximate its current
# balance by summing transactions instead of just reading the number the
# statement already prints.
#
# The gap between the label and the number uses `.` (any character), not
# `\D` (non-digit) -- a first version used `\D` on the assumption nothing
# but words/punctuation would sit in between, but real statements commonly
# phrase this as "Beginning balance as of 8/22/19 $1,234.56", where the
# date itself contains digits that `\D` can never skip past, silently
# breaking the match on every statement phrased that way.
_OPENING_BALANCE_RE = re.compile(
    r"(?:beginning|previous)\s*balance.{0,40}?(-?\$?[\d,]+\.\d{2}-?)",
    re.IGNORECASE,
)
_CLOSING_BALANCE_RE = re.compile(
    r"(?:ending|new)\s*balance.{0,40}?(-?\$?[\d,]+\.\d{2}-?)",
    re.IGNORECASE,
)

# Investment/brokerage statement analog of _CLOSING_BALANCE_RE -- Fidelity/
# Robinhood/etc never phrase this as "Ending Balance"/"New Balance", they
# print a total account/portfolio value instead.
#
# Split into a SPECIFIC pattern (this well-anchored "Ending/Total/Net
# Portfolio/Account Value" phrasing, which is Fidelity's own front-page
# summary label) and two BROAD fallback patterns ("account value"/"net
# worth" alone, with no "ending/total/net portfolio/account" anchor).
# The broad patterns exist for other institutions whose statements never
# use the specific phrasing at all -- but they're dangerous to trust once
# a specific match has already been found: a multi-page brokerage
# statement's later holdings-detail pages routinely print their OWN
# smaller per-position "Account Value" or "Net Worth" figure, and a
# generic "last match in the document wins" policy would silently let
# that clobber the real front-page total (confirmed: a real statement's
# $158,432.19 front-page total got overwritten down to $9,214.53 -- a
# single holding's value from later in the same document). See
# extract_investment_value_specific in parse.py: once the specific
# pattern matches anywhere in a file, later pages (specific OR broad) are
# never allowed to overwrite it.
# If your statement uses different wording, tell me the exact phrase and
# a pattern gets added here -- same process as BALANCE_ALIASES.
_INVESTMENT_VALUE_SPECIFIC_RE = re.compile(
    r"(?:total|ending|net)\s*(?:portfolio|account)\s*value.{0,40}?(-?\$?[\d,]+\.\d{2}-?)",
    re.IGNORECASE,
)
_INVESTMENT_VALUE_BROAD_RE = [
    re.compile(p, re.IGNORECASE) for p in [
        r"account\s*value.{0,40}?(-?\$?[\d,]+\.\d{2}-?)",
        r"net\s*worth.{0,40}?(-?\$?[\d,]+\.\d{2}-?)",
    ]
]
_INVESTMENT_VALUE_RE = [_INVESTMENT_VALUE_SPECIFIC_RE] + _INVESTMENT_VALUE_BROAD_RE

# Beginning-of-period analog of _INVESTMENT_VALUE_RE -- a brokerage
# statement's own "Beginning Portfolio Value" line, same role
# _OPENING_BALANCE_RE plays for a bank statement's "Beginning Balance".
_INVESTMENT_OPENING_VALUE_RE = [
    re.compile(p, re.IGNORECASE) for p in [
        r"beginning\s*(?:portfolio|account)\s*value.{0,40}?(-?\$?[\d,]+\.\d{2}-?)",
    ]
]

# The reporting period printed on a Fidelity-style investment statement,
# e.g. "INVESTMENT REPORT\nJuly 1, 2026 - July 31, 2026" -- gives each
# captured investment value a real statement-printed as-of date instead of
# falling back to the PDF file's own mtime (wrong for a historical
# statement uploaded long after its period, see extract_investment_period
# in parse.py). `\s+` between the label and the first date tolerates the
# date sitting on its own line, which is how this is actually laid out.
_INVESTMENT_PERIOD_RE = re.compile(
    r"investment report\s+([A-Za-z]+ \d{1,2}, \d{4})\s*-\s*([A-Za-z]+ \d{1,2}, \d{4})",
    re.IGNORECASE,
)

# A checking/savings/credit-card statement's own printed period-end or
# closing date -- the bank-statement analog of _INVESTMENT_PERIOD_RE,
# needed because compute_starting_balances' "actual_current_balance_as_of"
# is only ever the latest KEPT TRANSACTION's date, which silently
# understates how recent an account's data actually is whenever the
# latest uploaded statement covers a quiet period (few/no transactions
# near its own closing date). Each entry is (regex, date_format); tried in
# order, first match wins, most-specific label first so a generic
# "Statement Date" line on a page that also has a real "Statement Period"
# elsewhere never gets to shadow it (see extract_statement_period_end in
# parse.py for how the ordering is actually enforced across pages).
# "to"/"-"/"through"/"thru" all appear across real statements for the
# range separator; only the END date is captured, since only that anchors
# "how current is this statement" the way period_end does for investments.
# The separator alternation includes en dash (–) and em dash (—)
# alongside a plain hyphen -- confirmed necessary: a TD Bank statement's
# "Statement Period: Jun 26 2026-Jul 25 2026" line matched fine as a typed
# string but silently missed against the real PDF-extracted text, because
# pdfplumber renders that statement's range dash as an en dash, not the
# plain "-" a human retyping the line by hand naturally reaches for. `\s*`
# around it (not stricter) is what lets it match a plain hyphen with zero
# surrounding spaces too, same pattern as everywhere else here.
#
# The TD Bank pattern below additionally has to survive pdfplumber
# collapsing ALL internal whitespace on this statement's summary line --
# the real extracted text reads "StatementPeriod: Jun262026-Jul252026",
# not "Statement Period: Jun 26 2026-Jul 25 2026" as a human retyping it
# by hand naturally writes it (confirmed via a one-off diagnostic script
# the user ran and pasted the output of -- never read by AI directly, see
# CLAUDE.md). `[A-Za-z]{3}\d{1,2}\d{4}` (no `\s` between the month/day/
# year tokens at all) matches that concatenated form; strptime's "%b%d%Y"
# still parses it correctly because %Y always consumes exactly the last 4
# digits, leaving %d whatever's left (1 or 2 digits) -- see
# extract_statement_period_end for where this format string is used.
# If your statement prints this differently, tell me the exact phrase and
# a pattern gets added here -- same process as BALANCE_ALIASES.
_DASH = r"[-–—]"
_STATEMENT_PERIOD_RE = [
    (re.compile(p, re.IGNORECASE), fmt) for p, fmt in [
        # Confirmed real phrasings (user-provided, one line each -- never
        # read from a raw statement file directly, see CLAUDE.md):
        #   BofA checking: "for July 21, 2026 to August 18, 2026"
        #   Chase checking: "June 26, 2026 through July 24, 2026"
        #   TD Bank checking (as pdfplumber actually extracts it, spaces
        #   collapsed): "StatementPeriod: Jun262026-Jul252026"
        (r"for\s+[A-Za-z]+ \d{1,2}, \d{4}\s*to\s*([A-Za-z]+ \d{1,2}, \d{4})", "%B %d, %Y"),
        (r"[A-Za-z]+ \d{1,2}, \d{4}\s*through\s*([A-Za-z]+ \d{1,2}, \d{4})", "%B %d, %Y"),
        (rf"statement\s*period[:\s]*[A-Za-z]{{3}}\d{{1,2}}\d{{4}}\s*{_DASH}\s*([A-Za-z]{{3}}\d{{1,2}}\d{{4}})", "%b%d%Y"),
        (rf"statement\s*period[:\s]+[A-Za-z]{{3}}\s+\d{{1,2}}\s+\d{{4}}\s*{_DASH}\s*([A-Za-z]{{3}}\s+\d{{1,2}}\s+\d{{4}})", "%b %d %Y"),
        (rf"statement\s*period[:\s]+\d{{1,2}}/\d{{1,2}}/\d{{2,4}}\s*(?:to|{_DASH}|through|thru)\s*(\d{{1,2}}/\d{{1,2}}/\d{{2,4}})", "%m/%d/%Y"),
        (rf"billing\s*period[:\s]+\d{{1,2}}/\d{{1,2}}/\d{{2,4}}\s*(?:to|{_DASH}|through|thru)\s*(\d{{1,2}}/\d{{1,2}}/\d{{2,4}})", "%m/%d/%Y"),
        (rf"for\s+the\s+period.{{0,20}}?\d{{1,2}}/\d{{1,2}}/\d{{2,4}}\s*(?:to|{_DASH}|through|thru)\s*(\d{{1,2}}/\d{{1,2}}/\d{{2,4}})", "%m/%d/%Y"),
        (rf"statement\s*period[:\s]+[A-Za-z]+ \d{{1,2}}, \d{{4}}\s*(?:to|{_DASH}|through|thru)\s*([A-Za-z]+ \d{{1,2}}, \d{{4}})", "%B %d, %Y"),
        (r"statement\s*closing\s*date[:\s]+(\d{1,2}/\d{1,2}/\d{2,4})", "%m/%d/%Y"),
        (r"closing\s*date[:\s]+(\d{1,2}/\d{1,2}/\d{2,4})", "%m/%d/%Y"),
        (r"statement\s*date[:\s]+(\d{1,2}/\d{1,2}/\d{2,4})", "%m/%d/%Y"),
    ]
]

# Pulls the LAST 4 digits of an account/routing number off a statement --
# used only to tell two accounts of the same institution+type apart (see
# get_account_alias in redact.py), never a full account number. The
# trailing \b after each (\d{4}) capture is what keeps this to exactly the
# last 4 digits even when the label is followed by a full, unmasked
# account number: \d{4}\b can only match once the digit run actually ends,
# so the lazy `.{0,30}?` gap backtracks one character at a time through the
# whole run until it lands on the final 4 digits, same truncation a bank's
# own "ending in 1234" phrasing would print directly. `.` (not `\D`) is
# required for that backtracking to reach INTO a long digit run at all --
# `\D` can never match a digit character, so it would only ever be able to
# start the capture attempt at the very first digit of the run, missing
# anything longer than 4 digits entirely. The accepted tradeoff: if a date
# happens to sit between the label and the number, `.` could occasionally
# capture the date's own digits instead -- graceful-miss territory the
# same as any other extract_* function here (see get_account_alias's
# docstring for what happens when this returns None), not a correctness
# issue for the redacted output either way, since only a 4-digit fragment
# is ever kept. Never stores or logs anything but that 4-digit fragment --
# see PARSER_VERSION's module-level privacy note in this file and
# CLAUDE.md's Account_Alias description for why a truncated fragment
# (unlike a full number) is fine to keep.
_ACCOUNT_DISCRIMINATOR_RE = [
    re.compile(p, re.IGNORECASE) for p in [
        r"account\s*(?:number|#|no\.?).{0,30}?(\d{4})\b",
        r"acct\.?\s*(?:number|#|no\.?).{0,30}?(\d{4})\b",
        r"ending\s+in\s+(\d{4})\b",
        r"[xX*]{4,}(\d{4})\b",
    ]
]

# Redaction is intentionally *scoped*: it only fires on transactions that
# already look like a person-to-person transfer (Zelle/Venmo/wire/check/
# payroll ACH etc). Plain merchant purchases ("UBER EATS", "OPTIMUM 973 NY")
# are left alone -- a blanket per-word whitelist scan was tried first and
# it misfired on the vast majority of ordinary merchant names (anything not
# in a finite keyword list got flagged as a "name"), which defeats the
# point of keeping the gist. Only the neighborhood right after a
# from/to/payable-to/indn-style trigger is treated as a name candidate.
_P2P_SIGNAL_RE = re.compile(
    r"zelle|venmo|quickpay|cashapp|paypal|\bwire\b|\bach\b|\bcheck\b|indn|ppd|payroll|direct dep",
    re.IGNORECASE
)
_NAME_TRIGGER_RE = re.compile(
    r"(pay to the order of|payable to|received from|quickpay with zelle payment (?:from|to)|"
    r"zelle payment (?:from|to)|payment (?:from|to)|transfer (?:from|to)|indn:?|ppd id:?|"
    r"\bfrom\b|\bto\b)"
    # \s* not \s+: real statement text often has no space after "INDN:"
    # (e.g. "INDN:JOHN DOE"). Span allows digits/commas so a reference
    # code glued directly onto the name ("BACHU698FB78FF") gets consumed
    # into the match instead of leaking as trailing raw text -- the digit
    # noise is then discarded (not included in the alias key) in repl().
    # Underscore is included specifically so this can capture a *whole*
    # already-inserted "PERSON_7" token when the known-names pass runs
    # right beforehand -- without it, the capture stops at "PERSON" (no
    # underscore), the "PERSON_" in span guard below never sees the full
    # token and misses it, and the orphaned "_7" tail gets stitched back on
    # by the regex engine outside the match, producing "PERSON_5_7" garbage.
    r"\s*([A-Za-z][A-Za-z0-9'.,_-]*(?:\s+[A-Za-z0-9][A-Za-z0-9'.,_-]*){0,7})",
    re.IGNORECASE
)

MONTH_MAP = {
    'jan': '01', 'feb': '02', 'mar': '03', 'apr': '04', 'may': '05', 'jun': '06',
    'jul': '07', 'aug': '08', 'sep': '09', 'oct': '10', 'nov': '11', 'dec': '12'
}

DATE_ALIASES = ['date', 'posting date', 'posted date', 'transaction date', 'post date', 'trans date']
DESC_ALIASES = ['description', 'payee', 'merchant', 'name', 'memo', 'payee / description', 'details']

# A CSV export's own running-balance column (when it has one) is a more
# direct source for "current balance" than summing every transaction since
# a statement's starting balance -- no PDF statement covers a CSV export's
# most recent rows, so an account whose latest activity lives only in a CSV
# would otherwise never get an actual (non-estimated) current balance at
# all. See extract_closing_balance_from_csv in parse.py.
BALANCE_ALIASES = [
    'balance', 'running balance', 'account balance', 'ending balance', 'ledger balance',
    'current balance', 'available balance', 'avail balance', 'balance ($)', 'bal',
    'running bal.', 'running bal',
]
