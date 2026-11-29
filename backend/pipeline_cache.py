"""
Caches the parsed `master` frame (and its opening/closing balance
observations) in memory after the first full parse, so date-range
balance-report queries don't re-parse every PDF (~150s) on every request.
Invalidated whenever /api/run or /api/categorize-ai completes, since new
statements may have been added or a categorization pass may have run.
"""

import os
import threading

from finance_analyzer.cli import _parse_all_sources
from finance_analyzer.config import (
    DEFAULT_OUTPUT_DIR,
    DEFAULT_PDF_DIR,
    DEFAULT_PRIVATE_DIR,
    DEFAULT_RAW_CSV_DIR,
    compile_extra_merchant_canonicalization,
)
from finance_analyzer.identify import load_account_overrides
from finance_analyzer.metrics import deduplicate_transactions, resolve_cross_file_duplicate_accounts

_lock = threading.Lock()
_cache = {"master": None, "opening_obs": None, "closing_obs": None, "investment_obs": None, "outputs_mtime": 0.0}
_report_cache: dict[tuple[str, str], dict] = {}


def _current_outputs_mtime(output_dir: str = DEFAULT_OUTPUT_DIR) -> float:
    mtimes = []
    for name in ("financial_summary.json", "ai_category_cache.json"):
        p = os.path.join(output_dir, name)
        if os.path.exists(p):
            mtimes.append(os.path.getmtime(p))
    return max(mtimes, default=0.0)


def invalidate():
    with _lock:
        _cache["master"] = None
        _cache["opening_obs"] = None
        _cache["closing_obs"] = None
        _cache["investment_obs"] = None
        _cache["outputs_mtime"] = 0.0
        _report_cache.clear()


def get_report(start: str, end: str) -> dict | None:
    latest = _current_outputs_mtime()
    with _lock:
        if latest > _cache["outputs_mtime"] and _cache["outputs_mtime"] > 0.0:
            _cache["master"] = None
            _cache["opening_obs"] = None
            _cache["closing_obs"] = None
            _cache["investment_obs"] = None
            _cache["outputs_mtime"] = 0.0
            _report_cache.clear()
            return None
        return _report_cache.get((start, end))


def set_report(start: str, end: str, data: dict) -> None:
    latest = _current_outputs_mtime()
    with _lock:
        if _cache["outputs_mtime"] == 0.0:
            _cache["outputs_mtime"] = latest
        _report_cache[(start, end)] = data


def warm_async(raw_csv_dir: str = DEFAULT_RAW_CSV_DIR, pdf_dir: str = DEFAULT_PDF_DIR) -> None:
    """Pre-load parsed transactions into memory on a daemon thread so the first
    balance-report request doesn't wait on a cold parse."""
    def _warm():
        try:
            get_parsed(raw_csv_dir, pdf_dir)
        except Exception:
            pass

    threading.Thread(target=_warm, daemon=True).start()


def get_parsed(raw_csv_dir: str = DEFAULT_RAW_CSV_DIR, pdf_dir: str = DEFAULT_PDF_DIR, private_dir: str = DEFAULT_PRIVATE_DIR):
    """Returns (master, opening_obs, closing_obs) -- deduplicated, internal
    transfers included (required for balance math). Parses on first call
    (or after invalidate()), served from memory after that."""
    with _lock:
        if _cache["master"] is None:
            account_overrides, discriminator_overrides = load_account_overrides(private_dir)
            extra_merchant_canonicalization = compile_extra_merchant_canonicalization(private_dir)
            master, opening_obs, closing_obs, investment_obs, _, _ = _parse_all_sources(
                raw_csv_dir, pdf_dir, account_overrides, discriminator_overrides, extra_merchant_canonicalization, private_dir
            )
            if master is not None:
                master, _ = resolve_cross_file_duplicate_accounts(master)
                master = deduplicate_transactions(master)
            _cache["master"] = master
            _cache["opening_obs"] = opening_obs
            _cache["closing_obs"] = closing_obs
            _cache["investment_obs"] = investment_obs
        return _cache["master"], _cache["opening_obs"], _cache["closing_obs"]


def get_investment_observations(raw_csv_dir: str = DEFAULT_RAW_CSV_DIR, pdf_dir: str = DEFAULT_PDF_DIR, private_dir: str = DEFAULT_PRIVATE_DIR):
    get_parsed(raw_csv_dir, pdf_dir, private_dir)
    with _lock:
        return _cache["investment_obs"] or []
