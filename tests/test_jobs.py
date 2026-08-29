"""
Tests for backend/jobs.py -- specifically that a failed job's error state
never leaks a raw traceback (which could stringify unredacted row content)
to whatever reads job["error"] (the frontend, via /api/jobs/{job_id}).
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backend import jobs


def _wait_for(job_id, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = jobs.get_job(job_id)
        if job["status"] != "running":
            return job
        time.sleep(0.01)
    raise TimeoutError(f"job {job_id} did not finish in time")


def test_failed_job_error_has_no_traceback_but_has_exception_type():
    def boom():
        raise ValueError("Merchant='Real Person Name' Memo='raw unredacted text'")

    job_id = jobs.start_job(boom)
    job = _wait_for(job_id)

    assert job["status"] == "failed"
    assert "Traceback" not in job["error"]
    assert "ValueError" in job["error"]
    # The exception's own message is still short/generic enough to be
    # useful, but this test's real point is the absence of a traceback --
    # a full stack frame dump (file paths, local variable repr) is exactly
    # what could otherwise leak raw row content before redaction ever ran.


def test_successful_job_returns_result():
    job_id = jobs.start_job(lambda: {"ok": True})
    job = _wait_for(job_id)
    assert job["status"] == "completed"
    assert job["result"] == {"ok": True}
    assert job["error"] is None


def test_get_job_returns_none_for_unknown_id():
    assert jobs.get_job("not-a-real-job-id") is None
