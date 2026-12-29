"""LangSmith tracing configuration and structured error-handling / recovery helpers.

Supports:
  - `LANGSMITH_TRACING` ("true" to enable remote LangSmith upload)
  - `LANGSMITH_API_KEY` (required for remote LangSmith upload; NEVER logged or exposed)
  - `LANGSMITH_PROJECT` (default: "shramii-voice-scheduler")

Clearly distinguishes:
  - `trace_mode = "local_structured_log"`: in-process structured record only (NOT in LangSmith cloud)
  - `trace_mode = "remote_langsmith"`: remote LangSmith tracing env is active
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Callable, TypeVar

T = TypeVar("T")


def is_langsmith_enabled() -> bool:
    """Return True only when remote LangSmith tracing is explicitly enabled AND configured."""
    flag = os.getenv("LANGSMITH_TRACING", "").strip().lower() in {"1", "true", "yes"}
    has_key = bool(os.getenv("LANGSMITH_API_KEY", "").strip())
    return flag and has_key


def configure_langsmith_env() -> dict[str, Any]:
    """Ensure LangSmith/LangGraph tracing env vars are aligned without exposing secrets."""
    project = os.getenv("LANGSMITH_PROJECT", "shramii-voice-scheduler")
    os.environ.setdefault("LANGSMITH_PROJECT", project)
    enabled = is_langsmith_enabled()
    return {
        "tracing_flag": os.getenv("LANGSMITH_TRACING", "false"),
        "project": project,
        "api_key_configured": bool(os.getenv("LANGSMITH_API_KEY", "").strip()),
        "remote_upload_active": enabled,
        "trace_mode": "remote_langsmith" if enabled else "local_structured_log",
    }


def get_langsmith_config_summary() -> dict[str, Any]:
    """Return a secret-safe summary of LangSmith tracing settings."""
    return configure_langsmith_env()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_with_tracing_and_recovery(
    run_name: str,
    fn: Callable[[], T],
    *,
    fallback: Callable[[Exception], T],
    metadata: dict[str, Any] | None = None,
    trace_log: list[dict[str, Any]] | None = None,
) -> tuple[T, dict[str, Any]]:
    """Execute a workflow operation with structured trace capture and safe error recovery.

    - Records `trace_mode` explicitly so local logs are never mistaken for cloud traces.
    - Records `status="success"` on normal completion.
    - Records `status="error"` with exception type/message (never secrets) on failure,
      then invokes `fallback(exc)` so the system recovers safely instead of crashing.
    """
    enabled = is_langsmith_enabled()
    trace: dict[str, Any] = {
        "run_name": run_name,
        "project": os.getenv("LANGSMITH_PROJECT", "shramii-voice-scheduler"),
        "remote_langsmith_active": enabled,
        "trace_mode": "remote_langsmith" if enabled else "local_structured_log",
        "started_at": _now_iso(),
        "metadata": dict(metadata or {}),
        "status": "running",
        "error_type": None,
        "error_message": None,
        "recovered": False,
        "finished_at": None,
    }
    try:
        result = fn()
        trace["status"] = "success"
        trace["finished_at"] = _now_iso()
        if trace_log is not None:
            trace_log.append(trace)
        return result, trace
    except Exception as exc:
        trace["status"] = "error"
        trace["error_type"] = type(exc).__name__
        trace["error_message"] = str(exc)
        trace["recovered"] = True
        trace["finished_at"] = _now_iso()
        if trace_log is not None:
            trace_log.append(trace)
        return fallback(exc), trace
