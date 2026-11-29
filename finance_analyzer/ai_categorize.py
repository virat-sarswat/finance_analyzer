"""
Opt-in Gemini-assisted category re-evaluation.

This module NEVER reads raw_csvs/, pdf_statements/, or private/. It reads
exclusively from output/redacted_ledger.csv -- the one ledger the main
pipeline already writes with names replaced by PERSON_N aliases, digit
runs stripped, and no account numbers -- and sends only that already-
redacted Merchant/Memo text to Gemini. It is a strict post-process step:
run_pipeline() in cli.py must have already produced redacted_ledger.csv.

Deliberately NOT wired into the default `python process_finances.py` run
-- this is `python categorize_ai.py`, opt-in, so anyone without a Gemini
key still gets the full deterministic report untouched.
"""

import inspect
import json
import logging
import os
import re
from collections import Counter

import pandas as pd

from . import db
from .config import CATEGORY_RULES, DEFAULT_OUTPUT_DIR
from .metrics import compute_category_totals_all_time, detect_recurring_charges
from .report import _json_safe, generate_ai_category_report

logger = logging.getLogger(__name__)

AI_CATEGORY_CACHE_FILENAME = "ai_category_cache.json"
CATEGORIES = list(CATEGORY_RULES.keys()) + ["Entertainment & Recreation", "Other Discretionary"]
BATCH_SIZE = 50
MODEL = "gemini-2.5-flash"
FALLBACK_MODEL = "gemini-3.6-flash"

def load_ledger(output_dir: str) -> pd.DataFrame:
    path = os.path.join(output_dir, "redacted_ledger.csv")
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"{path} not found -- run the main pipeline (python process_finances.py) first."
        )
    df = pd.read_csv(path)
    df['Date'] = pd.to_datetime(df['Date'])
    return df

def load_category_cache(output_dir: str) -> dict:
    path = os.path.join(output_dir, AI_CATEGORY_CACHE_FILENAME)
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Could not read AI category cache at {path} ({e}); starting fresh.")
    return {}

def save_category_cache(output_dir: str, cache: dict) -> str:
    os.makedirs(output_dir, exist_ok=True)
    path = os.path.join(output_dir, AI_CATEGORY_CACHE_FILENAME)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, sort_keys=True)
    return path

def cache_key(merchant, memo) -> str:
    return f"{merchant}|{memo}"

def get_unique_pairs(ledger: pd.DataFrame) -> list:
    """Unique (Merchant, Memo) pairs among expense rows -- the natural unit
    for categorization, since thousands of rows collapse to a few hundred
    distinct merchants, cutting API calls and cost dramatically."""
    expense = ledger[ledger['Amount'] < 0]
    pairs = expense[['Merchant', 'Memo']].drop_duplicates()
    return list(pairs.itertuples(index=False, name=None))

def build_client():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set -- check .env / environment.")
    from google import genai
    return genai.Client(api_key=api_key)

_CITY_STATE_RE = re.compile(
    r"\b([A-Za-z][A-Za-z. ]{2,20}\s+(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC))\b",
    re.IGNORECASE,
)


def infer_home_cities(ledger: pd.DataFrame, top_n: int = 8) -> list[str]:
    """Infer the user's usual local city/state pairs from frequent spend
    merchants so out-of-town expenses can be recognized as Travel."""
    spend = ledger[ledger['Amount'] < 0]
    counts: Counter[str] = Counter()
    for text in spend['Merchant'].dropna().astype(str):
        m = _CITY_STATE_RE.search(text)
        if m:
            counts[m.group(1).title()] += 1
    return [city for city, _ in counts.most_common(top_n)]


def categorize_batch(client, pairs: list, home_cities: list[str] | None = None) -> dict:
    """One Gemini call for up to BATCH_SIZE (merchant, memo) pairs.
    Returns {cache_key: category}. Raises on API/parse failure -- the
    caller decides the fallback, this never silently mis-categorizes.

    Tries MODEL first, then FALLBACK_MODEL if that call itself fails
    (e.g. the model is temporarily unavailable or rate-limited) -- a
    model-level retry, distinct from and tried before the caller's own
    deterministic-category fallback for when BOTH models fail."""
    items = [{"index": i, "merchant": str(m), "memo": str(me)} for i, (m, me) in enumerate(pairs)]
    home_ctx = (
        f"The user's usual home area includes these frequent local cities: {', '.join(home_cities)}. "
        if home_cities else ""
    )
    prompt = (
        "Classify each transaction below into EXACTLY ONE of these categories: "
        f"{CATEGORIES}.\n"
        "Rules:\n"
        "- Fold related expenses into the main buckets rather than leaving them in 'Other Discretionary'. "
        "Use 'Other Discretionary' only if truly nothing else fits.\n"
        "- Travel: flights/airlines, Airbnb/hotels/resorts/lodging, car rentals/bookings (Hertz, Avis, Enterprise, Turo, etc.), "
        "airport expenses (airport parking, lounges, shuttles, TSA/Global Entry, airport shops/dining), foreign-currency purchases, "
        f"and expenses clearly incurred out-of-town/on vacation outside the user's usual home area. {home_ctx}\n"
        "- Dining & Entertainment (Eating Out): restaurants, cafes, coffee shops, bakeries, fast food, bars, and food takeout/delivery "
        "(DoorDash, Uber Eats, Grubhub). Do NOT put liquor stores (use Groceries & Essentials), adventure parks, ski resorts, or event tickets here.\n"
        "- Entertainment & Recreation: movies/cinemas, streaming (Netflix, Spotify, etc.), concerts/event tickets (Ticketmaster, Ticketsatwork), "
        "ski resorts, skating rinks, bowling, and adventure/trampoline parks (Kids Empire, Funplex, Rock N Air, Love Skate).\n"
        "- Childcare & Education: daycare, schools, tuition, STEM/after-school academies, tutoring, camps, "
        "and kids' coaching/lessons (e.g., tennis coaching, swim, music/dance classes).\n"
        "- Auto & Loans: strictly auto loans/leases (Wells Fargo Auto, Ally Auto) and car dealers/repairs/service. "
        "Do NOT put gas stations, EV charging, tolls/EZPass, furniture/retail (Wayfair / Wf 866-263-), or retail 'Auto Pymt' bill-pays "
        "(e.g. Macys Des:Auto Pymt -> Shopping & Discretionary, Best Buy Des:Auto Pymt -> Home Improvement & Retail) here.\n"
        "- Transportation: local gas stations (Exxon, Exxonmobil, Shell, Costco Gas), EV charging (Tesla Supercharger), "
        "tolls (EZPass, NJ Ezpass), DMV/MVC (Njmvc), commuter rail/transit, local Uber/Lyft, local parking.\n"
        "- Home Improvement & Retail: Lowe's, Home Depot, Wayfair (Wf Wayfair, Wf 866-263-), furniture stores, electronics/appliances (Best Buy).\n"
        "- Groceries & Essentials: supermarkets, grocery stores, warehouse clubs, liquor stores, pharmacies/household essentials.\n"
        "- Shopping & Discretionary: retail/clothing/electronics, salons/personal care, and cloud/AI/software subscriptions "
        "(Google Cloud, AWS, Google One, Anthropic/Claude, LinkedIn Premium).\n"
        "- Health & Fitness: doctors, hospitals/medical e-bills (JFK Ebill), dental, pharmacies, gyms/fitness.\n\n"
        'Respond with a JSON array of objects {"index": int, "category": str}, one entry per input item.\n\n'
        f"Transactions: {json.dumps(items)}"
    )
    try:
        response = client.models.generate_content(
            model=MODEL,
            contents=prompt,
            config={"response_mime_type": "application/json"},
        )
    except Exception as e:
        logger.warning(f"Gemini model {MODEL} failed ({e}); retrying this batch with {FALLBACK_MODEL}.")
        response = client.models.generate_content(
            model=FALLBACK_MODEL,
            contents=prompt,
            config={"response_mime_type": "application/json"},
        )
    parsed = json.loads(response.text)
    result = {}
    for entry in parsed:
        idx = entry["index"]
        cat = entry["category"] if entry["category"] in CATEGORIES else "Other Discretionary"
        merchant, memo = pairs[idx]
        result[cache_key(merchant, memo)] = cat
    return result

def categorize_with_ai(ledger: pd.DataFrame, output_dir: str, client=None, refresh: bool = False) -> pd.DataFrame:
    """Returns a COPY of `ledger` with Category re-evaluated by Gemini
    wherever a call succeeded, falling back to the existing deterministic
    Category for anything a batch failed on or that was never sent (income
    rows aren't re-evaluated -- categorization is about spend). Never
    hard-fails the whole run over one bad batch."""
    cache = {} if refresh else load_category_cache(output_dir)
    pairs = get_unique_pairs(ledger)
    to_fetch = [p for p in pairs if cache_key(*p) not in cache]
    home_cities = infer_home_cities(ledger)

    logger.info(f"AI categorization: {len(pairs)} unique merchant/memo pairs, {len(to_fetch)} to fetch (refresh={refresh}).")

    if to_fetch:
        client = client or build_client()
        accepts_home = "home_cities" in inspect.signature(categorize_batch).parameters
        for i in range(0, len(to_fetch), BATCH_SIZE):
            batch = to_fetch[i:i + BATCH_SIZE]
            try:
                batch_res = categorize_batch(client, batch, home_cities=home_cities) if accepts_home else categorize_batch(client, batch)
                cache.update(batch_res)
            except Exception as e:
                logger.warning(
                    f"Gemini categorization batch failed ({e}); keeping the deterministic "
                    f"category for these {len(batch)} merchants."
                )
        save_category_cache(output_dir, cache)

    result = ledger.copy()
    mask = result['Amount'] < 0
    # Never let AI overwrite an explicit user-configured override on a redacted
    # Person_N Zelle/P2P row (Gemini only sees PERSON_N, not the real name).
    keep_det = (
        (result['Category'] != 'Other Discretionary')
        & (
            result['Merchant'].astype(str).str.contains(r'Person_\d+', case=False, na=False)
            | result['Memo'].astype(str).str.contains(r'Person_\d+', case=False, na=False)
        )
    )
    apply_mask = mask & (~keep_det)
    result.loc[apply_mask, 'Category'] = result.loc[apply_mask].apply(
        lambda r: cache.get(cache_key(r['Merchant'], r['Memo']), r['Category']), axis=1
    )

    # Mirrors the final categorized pairs into MongoDB's `transactions`
    # collection (an `ai_category` field on the same docs the deterministic
    # ledger already lives in -- see db.bulk_update_ai_categories) so
    # /api/transactions?source=ai can query Mongo directly instead of
    # re-reading redacted_ledger_ai.csv on every request.
    final_pairs = (
        result.loc[mask, ['Merchant', 'Memo', 'Category']]
        .drop_duplicates(subset=['Merchant', 'Memo'])
        .itertuples(index=False, name=None)
    )
    pairs_with_category = [(m, memo, cat) for m, memo, cat in final_pairs if cache_key(m, memo) in cache or cat != 'Other Discretionary']
    try:
        modified = db.bulk_update_ai_categories(pairs_with_category)
        logger.info(f"Mirrored AI categories into MongoDB: {modified} transaction doc(s) updated.")
    except db.MongoUnavailable as e:
        logger.warning(f"Could not mirror AI categories into MongoDB ({e}) -- /api/transactions?source=ai will fall back to redacted_ledger_ai.csv.")

    return result

def build_category_changes(original: pd.DataFrame, ai: pd.DataFrame) -> list:
    """Rows where the AI category differs from the deterministic one,
    grouped by (merchant, old category, new category) -- the "what
    changed" table, not a row-by-row dump."""
    merged = original[['Merchant', 'Category', 'Amount']].rename(columns={'Category': 'Old_Category'})
    merged['New_Category'] = ai['Category']
    changed = merged[merged['Old_Category'] != merged['New_Category']]
    if changed.empty:
        return []
    grouped = changed.groupby(['Merchant', 'Old_Category', 'New_Category']).agg(
        transaction_count=('Amount', 'size'), total_amount=('Amount', lambda s: round(s.abs().sum(), 2))
    ).reset_index()
    grouped = grouped.sort_values('total_amount', ascending=False)
    return [
        {
            "merchant": r.Merchant, "old_category": r.Old_Category, "new_category": r.New_Category,
            "transaction_count": int(r.transaction_count), "total_amount": r.total_amount,
        }
        for r in grouped.itertuples()
    ]

def run_categorization(output_dir: str = DEFAULT_OUTPUT_DIR, refresh: bool = False) -> dict:
    """The end-to-end opt-in AI categorization step: load
    redacted_ledger.csv, re-evaluate categories with Gemini, recompute the
    category-dependent aggregates, and write redacted_ledger_ai.csv +
    financial_summary_ai.json + financial_report_ai.html into `output_dir`
    -- never touching the deterministic baseline. Extracted out of
    categorize_ai.py's CLI so it's directly callable (e.g. from a backend
    API) without argparse/sys.argv, same pattern as cli.run_pipeline().

    Returns the ai_summary dict written to financial_summary_ai.json
    (already _json_safe'd).
    """
    logger.info("=== Starting Gemini-assisted category re-evaluation (opt-in) ===")

    original = load_ledger(output_dir)
    ai = categorize_with_ai(original, output_dir, refresh=refresh)

    ai['Clean_Merchant'] = ai['Merchant']  # detect_recurring_charges' expected column name
    category_totals_all_time = compute_category_totals_all_time(ai)
    category_spending_by_month = (
        ai[ai['Amount'] < 0].groupby(['Month_Year', 'Category'])['Amount']
        .sum().abs().unstack(fill_value=0).to_dict(orient='index')
    )
    spend_df = ai[(ai['Amount'] < 0) & (~ai['Is_Income']) & (ai['Merchant'] != 'Unknown')]
    top_spending_merchants = {
        k: round(v, 2) for k, v in
        spend_df.groupby('Merchant')['Amount'].sum().abs().sort_values(ascending=False).head(20).to_dict().items()
    }
    likely_recurring_charges = detect_recurring_charges(ai)
    category_changes = build_category_changes(original, ai)

    ai_summary = _json_safe({
        "category_totals_all_time": category_totals_all_time,
        "category_spending_by_month": category_spending_by_month,
        "top_spending_merchants": top_spending_merchants,
        "likely_recurring_charges": likely_recurring_charges,
        "category_changes": category_changes,
    })

    ledger_out = os.path.join(output_dir, "redacted_ledger_ai.csv")
    ai.drop(columns=['Clean_Merchant']).to_csv(ledger_out, index=False)

    summary_out = os.path.join(output_dir, "financial_summary_ai.json")
    with open(summary_out, "w") as f:
        json.dump(ai_summary, f, indent=2)

    report_out = os.path.join(output_dir, "financial_report_ai.html")
    with open(report_out, "w", encoding="utf-8") as f:
        f.write(generate_ai_category_report(ai_summary))

    logger.info(f"{len(category_changes)} merchant(s) got a different category from Gemini than the deterministic rules.")
    logger.info(f"AI-recategorized ledger saved to: {ledger_out}")
    logger.info(f"AI summary JSON saved to: {summary_out}")
    logger.info(f"AI report saved to: {report_out}")
    return ai_summary
