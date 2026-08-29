"""
Caches the parsed `master` frame (and its opening/closing balance
observations) in memory after the first full parse, so date-range
balance-report queries don't re-parse every PDF (~150s) on every request.
Invalidated whenever /api/run or /api/categorize-ai completes, since new
statements may have been added or a categorization pass may have run.
"""

import threading

from finance_analyzer.cli import _parse_all_sources
from finance_analyzer.config import DEFAULT_PDF_DIR, DEFAULT_RAW_CSV_DIR
from finance_analyzer.metrics import deduplicate_transactions

_lock = threading.Lock()
_cache = {"master": None, "opening_obs": None, "closing_obs": None}


def invalidate():
    with _lock:
        _cache["master"] = None
        _cache["opening_obs"] = None
        _cache["closing_obs"] = None


def get_parsed(raw_csv_dir: str = DEFAULT_RAW_CSV_DIR, pdf_dir: str = DEFAULT_PDF_DIR):
    """Returns (master, opening_obs, closing_obs) -- deduplicated, internal
    transfers included (required for balance math). Parses on first call
    (or after invalidate()), served from memory after that."""
    with _lock:
        if _cache["master"] is None:
            master, opening_obs, closing_obs, _, _, _ = _parse_all_sources(raw_csv_dir, pdf_dir)
            if master is not None:
                master = deduplicate_transactions(master)
            _cache["master"] = master
            _cache["opening_obs"] = opening_obs
            _cache["closing_obs"] = closing_obs
        return _cache["master"], _cache["opening_obs"], _cache["closing_obs"]
