"""
FastAPI backend for the Finance Analyzer web UI.

This is a thin HTTP layer over the existing deterministic pipeline
(finance_analyzer/) -- every endpoint either reads an already-written
output/*.json|csv file, or calls the SAME functions the CLI scripts use
(run_pipeline, run_categorization, compute_period_report_data). Nothing
here re-implements parsing/redaction/categorization logic; it just exposes
what already exists over HTTP so the React frontend can drive it.

Run with: uvicorn backend.main:app --reload
"""

import os

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from finance_analyzer import db
from finance_analyzer.ai_categorize import run_categorization
from finance_analyzer.cli import compute_period_report_data, run_pipeline
from finance_analyzer.config import DEFAULT_OUTPUT_DIR, DEFAULT_PDF_DIR, DEFAULT_PRIVATE_DIR, DEFAULT_RAW_CSV_DIR, compile_extra_category_patterns, load_extra_transfer_patterns
from finance_analyzer.report import _json_safe

from . import chat, jobs, ledger, pipeline_cache

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

app = FastAPI(title="Finance Analyzer API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# No request-level access logging exists today. If it's added later, the
# `search` (transactions) and `message` (chat) query/body values must be
# stripped before any log line -- those are free-text a user typed, unlike
# a filename or institution name (see CLAUDE.md's Account_Alias note).


def _read_json_output(filename: str) -> dict:
    path = os.path.join(DEFAULT_OUTPUT_DIR, filename)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail=f"{filename} not found -- run the pipeline first.")
    import json
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    job = jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job id.")
    return job


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------

@app.post("/api/upload")
async def upload(files: list[UploadFile]):
    saved = []
    for file in files:
        # Basename only -- strips any directory components a malicious or
        # malformed filename might carry (e.g. "../../etc/passwd"), so the
        # write can never land outside raw_csvs/pdf_statements.
        name = os.path.basename(file.filename or "")
        if not name or name in (".", ".."):
            raise HTTPException(status_code=400, detail=f"Invalid filename: {file.filename!r}")
        ext = os.path.splitext(name)[1].lower()
        if ext == ".csv":
            target_dir = DEFAULT_RAW_CSV_DIR
        elif ext == ".pdf":
            target_dir = DEFAULT_PDF_DIR
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported file type: {name} (only .csv/.pdf)")

        os.makedirs(target_dir, exist_ok=True)
        dest = os.path.join(target_dir, name)
        contents = await file.read()
        with open(dest, "wb") as f:
            f.write(contents)
        saved.append(dest)

    return {"saved": saved}


# ---------------------------------------------------------------------------
# Pipeline runs (background jobs)
# ---------------------------------------------------------------------------

def _run_pipeline_and_invalidate_cache():
    result = run_pipeline(DEFAULT_RAW_CSV_DIR, DEFAULT_PDF_DIR, DEFAULT_OUTPUT_DIR, "./logs", DEFAULT_PRIVATE_DIR)
    pipeline_cache.invalidate()
    return {"ok": result is not None}


@app.post("/api/run")
def trigger_run():
    job_id = jobs.start_job(_run_pipeline_and_invalidate_cache)
    return {"job_id": job_id}


def _run_categorization_and_invalidate_cache():
    result = run_categorization(DEFAULT_OUTPUT_DIR)
    pipeline_cache.invalidate()
    return result


@app.post("/api/categorize-ai")
def trigger_categorize_ai():
    job_id = jobs.start_job(_run_categorization_and_invalidate_cache)
    return {"job_id": job_id}


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------

@app.get("/api/summary")
def get_summary():
    return _read_json_output("financial_summary.json")


@app.get("/api/summary-ai")
def get_summary_ai():
    return _read_json_output("financial_summary_ai.json")


# ---------------------------------------------------------------------------
# Balance report
# ---------------------------------------------------------------------------

@app.get("/api/balance-report")
def get_balance_report(start: str, end: str):
    master, opening_obs, closing_obs = pipeline_cache.get_parsed()
    if master is None:
        raise HTTPException(status_code=404, detail="No transactions parsed -- run the pipeline first.")
    try:
        data = compute_period_report_data(
            master, opening_obs, closing_obs, start, end,
            load_extra_transfer_patterns(DEFAULT_PRIVATE_DIR), compile_extra_category_patterns(DEFAULT_PRIVATE_DIR),
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _json_safe(data)


# ---------------------------------------------------------------------------
# Transactions (paginated redacted ledger)
# ---------------------------------------------------------------------------

@app.get("/api/transactions")
def get_transactions(
    page: int = 1, page_size: int = 50, category: str = None, search: str = None,
    start: str = None, end: str = None, source: str = "deterministic",
):
    if source in ("deterministic", "ai"):
        # Server-side filter/sort/paginate straight out of MongoDB's
        # transactions collection -- no full-ledger load into pandas per
        # request. "ai" reads the same collection's `ai_category` field
        # (set by ai_categorize.run_categorization via
        # db.bulk_update_ai_categories), falling back to the file-based
        # redacted_ledger_ai.csv path below only when Mongo is unreachable
        # -- same resilience the file-only path always had, kept as a
        # fallback rather than removed.
        try:
            rows, total = db.query_transactions(
                category=category, search=search, start=start, end=end,
                page=page, page_size=page_size, use_ai_category=(source == "ai"),
            )
            return {"total": total, "page": page, "page_size": page_size, "rows": rows}
        except db.MongoUnavailable as e:
            if source == "deterministic":
                raise HTTPException(status_code=404, detail=f"MongoDB unreachable ({e}) -- run the pipeline first, or check MongoDB is running.")
            # "ai" falls through to the file-based path below.

    try:
        df = ledger.load_ledger(source)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    df = ledger.filter_ledger(df, category=category, search=search, start=start, end=end)

    total = len(df)
    start_idx = (page - 1) * page_size
    page_df = df.sort_values("Date", ascending=False).iloc[start_idx:start_idx + page_size].copy()
    page_df["Date"] = page_df["Date"].dt.strftime("%Y-%m-%d")

    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "rows": page_df.to_dict(orient="records"),
    }


# ---------------------------------------------------------------------------
# Manual assets (house, car, etc. -- not statement-derived, see
# finance_analyzer/db.py's manual_assets section). First PUT/DELETE
# endpoints in this app.
# ---------------------------------------------------------------------------

@app.get("/api/manual-assets")
def list_manual_assets():
    try:
        return db.list_manual_assets()
    except db.MongoUnavailable as e:
        raise HTTPException(status_code=404, detail=f"MongoDB unreachable ({e}) -- check MongoDB is running.")


@app.post("/api/manual-assets")
def create_manual_asset(body: dict):
    name = body.get("name")
    value = body.get("value")
    if not name or value is None:
        raise HTTPException(status_code=400, detail="name and value are required.")
    try:
        return db.create_manual_asset(name, value, body.get("as_of_date", ""), body.get("notes", ""))
    except db.MongoUnavailable as e:
        raise HTTPException(status_code=404, detail=f"MongoDB unreachable ({e}) -- check MongoDB is running.")


@app.put("/api/manual-assets/{asset_id}")
def update_manual_asset(asset_id: str, body: dict):
    updates = {k: v for k, v in body.items() if k in ("name", "value", "as_of_date", "notes")}
    try:
        updated = db.update_manual_asset(asset_id, updates)
    except db.MongoUnavailable as e:
        raise HTTPException(status_code=404, detail=f"MongoDB unreachable ({e}) -- check MongoDB is running.")
    if updated is None:
        raise HTTPException(status_code=404, detail=f"No manual asset with id {asset_id!r}.")
    return updated


@app.delete("/api/manual-assets/{asset_id}")
def delete_manual_asset(asset_id: str):
    try:
        deleted = db.delete_manual_asset(asset_id)
    except db.MongoUnavailable as e:
        raise HTTPException(status_code=404, detail=f"MongoDB unreachable ({e}) -- check MongoDB is running.")
    if not deleted:
        raise HTTPException(status_code=404, detail=f"No manual asset with id {asset_id!r}.")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------------

@app.post("/api/chat")
def post_chat(body: dict):
    message = body.get("message", "")
    history = body.get("history", [])
    if not message:
        raise HTTPException(status_code=400, detail="message is required.")
    try:
        reply = chat.ask(message, history)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Chat request failed: {e}")
    return {"reply": reply}
