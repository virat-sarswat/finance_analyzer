"""
Tiny in-memory background-job tracker. This is a local, single-user tool
-- no Celery/Redis needed, just a dict guarded by a lock and one thread
per job. Jobs are lost on process restart, which is fine for this use case
(re-running the pipeline is cheap to trigger again from the UI).
"""

import logging
import threading
import uuid
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

_jobs = {}
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def start_job(fn, *args, **kwargs) -> str:
    """Runs fn(*args, **kwargs) in a background thread, tracked under a
    new job id. Returns the job id immediately."""
    job_id = str(uuid.uuid4())
    with _lock:
        _jobs[job_id] = {"status": "running", "started_at": _now(), "finished_at": None, "error": None, "result": None}

    def runner():
        try:
            result = fn(*args, **kwargs)
            with _lock:
                _jobs[job_id]["status"] = "completed"
                _jobs[job_id]["result"] = result
        except Exception as e:
            # Full traceback goes only to the log file -- it could
            # stringify raw row content (a memo, a name) before redaction
            # ever ran. `_jobs[job_id]["error"]` is read directly by the
            # frontend (AiCategorization.tsx/UploadRun.tsx), so it only
            # ever gets a generic class+message, never the traceback.
            logger.exception(f"Job {job_id} failed")
            with _lock:
                _jobs[job_id]["status"] = "failed"
                _jobs[job_id]["error"] = f"{type(e).__name__}: {e}"
        finally:
            with _lock:
                _jobs[job_id]["finished_at"] = _now()

    threading.Thread(target=runner, daemon=True).start()
    return job_id


def get_job(job_id: str):
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job is not None else None
