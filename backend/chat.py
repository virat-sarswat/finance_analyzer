"""
Natural-language Q&A over the financial data, backed by Gemini function
calling. The model never sees raw statement content -- every tool below
reads exclusively from output/redacted_ledger.csv (already redacted: no
names, no account numbers) or output/financial_summary*.json (fully
aggregated). Same boundary as finance_analyzer/ai_categorize.py, just
exposed as callable tools instead of a batch categorization pass.

Uses the google-genai SDK's automatic function calling: the tool functions
below are passed directly as `tools=[...]`, and the SDK executes them
locally (in this process) as the model requests, then returns a final text
answer -- no data ever leaves this process except the tool's OWN return
value, which the model only sees after we've already computed it here.
"""

import json
import os

from . import ledger
from finance_analyzer.config import DEFAULT_OUTPUT_DIR

MODEL = "gemini-2.5-flash"
FALLBACK_MODEL = "gemini-3.6-flash"

SYSTEM_INSTRUCTION = (
    "You are a financial assistant answering questions about the user's own "
    "spending, income, and account balances. Use the provided tools to look "
    "up real data before answering -- never guess or make up numbers. "
    "Dates are 'YYYY-MM-DD'. When a question implies a time frame ('this "
    "month', 'last quarter', 'in 2023'), resolve it to explicit start/end "
    "dates before calling a tool. Keep answers concise and cite concrete "
    "figures from the tool results."
)


def _read_summary(filename: str) -> dict:
    path = os.path.join(DEFAULT_OUTPUT_DIR, filename)
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_category_totals(start: str = None, end: str = None) -> dict:
    """Total spend per category, optionally restricted to a date range.
    Use this for questions like "what did I spend on groceries" or
    "biggest spending category this year". start/end are 'YYYY-MM-DD',
    inclusive; omit either to leave that side of the range open.
    """
    df = ledger.load_ledger("deterministic")
    df = ledger.filter_ledger(df, start=start, end=end)
    totals = df[df["Amount"] < 0].groupby("Category")["Amount"].sum().abs().sort_values(ascending=False)
    return {k: round(v, 2) for k, v in totals.items()}


def get_monthly_cash_flow(start: str = None, end: str = None) -> dict:
    """Income, outflow, and net surplus per month, optionally restricted to
    a date range. Use this for questions about overall cash flow, savings
    rate, or "what happened financially in [time frame]".
    """
    df = ledger.load_ledger("deterministic")
    df = ledger.filter_ledger(df, start=start, end=end)
    income = df[df["Amount"] > 0].groupby("Month_Year")["Amount"].sum()
    outflow = df[df["Amount"] < 0].groupby("Month_Year")["Amount"].sum().abs()
    months = sorted(set(income.index) | set(outflow.index))
    return {
        m: {
            "income": round(float(income.get(m, 0)), 2),
            "outflow": round(float(outflow.get(m, 0)), 2),
            "net_surplus": round(float(income.get(m, 0) - outflow.get(m, 0)), 2),
        }
        for m in months
    }


def get_top_merchants(category: str = None, start: str = None, end: str = None, limit: int = 10) -> dict:
    """Top merchants by total spend, optionally filtered by category and/or
    date range. Use this for "where did I spend the most on X" questions.
    """
    df = ledger.load_ledger("deterministic")
    df = ledger.filter_ledger(df, category=category, start=start, end=end)
    spend = df[df["Amount"] < 0]
    totals = spend.groupby("Merchant")["Amount"].sum().abs().sort_values(ascending=False).head(limit)
    return {k: round(v, 2) for k, v in totals.items()}


def search_transactions(category: str = None, merchant: str = None, start: str = None, end: str = None, limit: int = 30) -> list:
    """Individual transactions matching a category and/or merchant search
    term and/or date range, most recent first. Use this when the user asks
    about specific transactions rather than a total (e.g. "list what I
    spent at Starbucks in March"). Capped at `limit` rows.
    """
    df = ledger.load_ledger("deterministic")
    df = ledger.filter_ledger(df, category=category, search=merchant, start=start, end=end)
    rows = df.sort_values("Date", ascending=False).head(limit)
    return [
        {"date": r.Date.date().isoformat(), "merchant": r.Merchant, "category": r.Category, "amount": round(r.Amount, 2)}
        for r in rows.itertuples()
    ]


def get_account_balances() -> dict:
    """Starting and current balance for each checking/savings/credit
    account. Use this for "how much do I have", "what's my balance", or
    "how much do I owe on my credit card" questions.
    """
    summary = _read_summary("financial_summary.json")
    return summary.get("starting_balances", {})


TOOLS = [get_category_totals, get_monthly_cash_flow, get_top_merchants, search_transactions, get_account_balances]


def ask(message: str, history: list = None) -> str:
    """Sends `message` (plus optional prior [{role, text}] turns) to Gemini
    with the tools above and returns its final text answer. Raises on API
    failure -- the caller (the /api/chat endpoint) turns that into a 502,
    same "never silently misrepresent a bad call" stance as ai_categorize.py.
    """
    from google import genai
    from google.genai import types

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set -- check .env / environment.")
    client = genai.Client(api_key=api_key)

    contents = []
    for turn in history or []:
        role = "model" if turn.get("role") == "assistant" else "user"
        contents.append(types.Content(role=role, parts=[types.Part(text=turn["text"])]))
    contents.append(types.Content(role="user", parts=[types.Part(text=message)]))

    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        tools=TOOLS,
    )
    try:
        response = client.models.generate_content(model=MODEL, contents=contents, config=config)
    except Exception:
        # Model-level retry (e.g. MODEL is temporarily unavailable or
        # rate-limited) -- same fallback pairing as ai_categorize.py.
        response = client.models.generate_content(model=FALLBACK_MODEL, contents=contents, config=config)
    return response.text
