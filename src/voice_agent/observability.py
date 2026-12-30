"""LangSmith tracing configuration and structured error-handling / recovery helpers.

Supports loading from local `.env` (via `python-dotenv`) without printing secrets:
  - `LANGSMITH_TRACING` ("true" to enable remote LangSmith upload)
  - `LANGSMITH_API_KEY` (required for remote LangSmith upload; NEVER logged or exposed)
  - `LANGSMITH_PROJECT` (default: "voice-ai-agent")
  - `LANGSMITH_ENDPOINT` (e.g. "https://apac.api.smith.langchain.com")

Centralized status states returned by `get_langsmith_status()`:
  - `verified`: a real remote trace has been confirmed in LangSmith during this process
  - `enabled`: credentials exist and tracing is enabled in the current process
  - `configured`: credentials exist, but tracing flag is not enabled
  - `disabled`: tracing is intentionally disabled (no key or flag off)
  - `error`: configuration or remote submission/verification failed
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any, Callable, TypeVar

from dotenv import load_dotenv

T = TypeVar("T")

_DEFAULT_PROJECT = "voice-ai-agent"
_DEFAULT_ENDPOINT = "https://api.smith.langchain.com"

_VERIFICATION_STATE: dict[str, Any] = {
    "verified": False,
    "last_verified_run_id": None,
    "last_verified_url": None,
    "last_verified_at": None,
    "error": None,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_env_once() -> None:
    """Load local `.env` without overriding explicit process environment variables."""
    load_dotenv(override=False)


def _redact_secret(text: str) -> str:
    """Strip potential LangSmith / OpenAI / Gemini API keys from error messages."""
    cleaned = re.sub(
        r"(lsv2_[A-Za-z0-9_\-]{10,}|sk-[A-Za-z0-9_\-]{10,}|AIza[0-9A-Za-z_\-]{15,})",
        "[REDACTED]",
        text,
    )
    return cleaned[:240]


def reset_langsmith_verification_state() -> None:
    """Reset in-process verification cache (primarily for deterministic unit tests)."""
    _VERIFICATION_STATE.update(
        {
            "verified": False,
            "last_verified_run_id": None,
            "last_verified_url": None,
            "last_verified_at": None,
            "error": None,
        }
    )


def record_langsmith_verification(
    *,
    ok: bool,
    run_id: str | None = None,
    run_url: str | None = None,
    error: str | None = None,
) -> None:
    """Record the outcome of a real remote LangSmith trace verification."""
    if ok:
        _VERIFICATION_STATE.update(
            {
                "verified": True,
                "last_verified_run_id": run_id,
                "last_verified_url": run_url,
                "last_verified_at": _now_iso(),
                "error": None,
            }
        )
    else:
        _VERIFICATION_STATE.update(
            {
                "verified": False,
                "error": _redact_secret(error or "Remote LangSmith verification failed."),
            }
        )


def _is_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes"}


def is_langsmith_enabled() -> bool:
    """Return True only when remote LangSmith tracing is explicitly enabled AND configured."""
    _load_env_once()
    flag = _is_truthy(os.getenv("LANGSMITH_TRACING")) or _is_truthy(
        os.getenv("LANGCHAIN_TRACING_V2")
    )
    has_key = bool(
        (os.getenv("LANGSMITH_API_KEY") or os.getenv("LANGCHAIN_API_KEY") or "").strip()
    )
    return flag and has_key


def configure_langsmith_env() -> dict[str, Any]:
    """Load `.env`, align LangSmith/LangChain env vars (including endpoint), return secret-safe status."""
    _load_env_once()
    project = (
        os.getenv("LANGSMITH_PROJECT")
        or os.getenv("LANGCHAIN_PROJECT")
        or _DEFAULT_PROJECT
    ).strip()
    endpoint = (
        os.getenv("LANGSMITH_ENDPOINT")
        or os.getenv("LANGCHAIN_ENDPOINT")
        or _DEFAULT_ENDPOINT
    ).strip()
    api_key = (
        os.getenv("LANGSMITH_API_KEY")
        or os.getenv("LANGCHAIN_API_KEY")
        or ""
    ).strip()
    tracing_flag_raw = (
        os.getenv("LANGSMITH_TRACING")
        or os.getenv("LANGCHAIN_TRACING_V2")
        or "false"
    ).strip()
    tracing_flag_on = _is_truthy(tracing_flag_raw)

    os.environ.setdefault("LANGSMITH_PROJECT", project)
    os.environ.setdefault("LANGSMITH_ENDPOINT", endpoint)

    enabled = tracing_flag_on and bool(api_key)
    if enabled:
        os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
        os.environ.setdefault("LANGCHAIN_PROJECT", project)
        os.environ.setdefault("LANGCHAIN_ENDPOINT", endpoint)
        os.environ.setdefault("LANGCHAIN_API_KEY", api_key)

    configured = bool(api_key) and bool(project)
    last_err = _VERIFICATION_STATE.get("error")
    verified = bool(_VERIFICATION_STATE.get("verified")) and enabled

    if last_err and tracing_flag_on:
        status = "error"
        detail = f"Project: {project}. Remote tracing error: {last_err}"
    elif verified:
        status = "verified"
        detail = (
            f"Project: {project} ({endpoint}). "
            f"Remote trace verified (run {_VERIFICATION_STATE['last_verified_run_id']})."
        )
    elif enabled:
        status = "enabled"
        detail = (
            f"Project: {project} ({endpoint}). Tracing enabled in this process; "
            "awaiting live remote verification."
        )
    elif configured:
        status = "configured"
        detail = (
            f"Project: {project}. API key configured, but LANGSMITH_TRACING is disabled "
            "(using local structured logs)."
        )
    else:
        status = "disabled"
        detail = f"Project: {project}. Remote tracing disabled (local structured logs only)."

    return {
        "status": status,
        "configured": configured,
        "enabled": enabled,
        "verified": verified,
        "tracing_flag": tracing_flag_raw,
        "project": project,
        "endpoint": endpoint,
        "api_key_configured": bool(api_key),
        "remote_upload_active": enabled,
        "trace_mode": "remote_langsmith" if enabled else "local_structured_log",
        "last_verified_run_id": _VERIFICATION_STATE.get("last_verified_run_id") if verified else None,
        "last_verified_url": _VERIFICATION_STATE.get("last_verified_url") if verified else None,
        "last_verified_at": _VERIFICATION_STATE.get("last_verified_at") if verified else None,
        "error": last_err if last_err and tracing_flag_on else None,
        "detail": detail,
    }


def get_langsmith_status() -> dict[str, Any]:
    """Single centralized, secret-safe LangSmith status source for backend and UI."""
    return configure_langsmith_env()


def get_langsmith_config_summary() -> dict[str, Any]:
    """Backwards-compatible alias delegating to `get_langsmith_status()`."""
    return get_langsmith_status()


def verify_langsmith_run(run_id: str, *, client: Any = None) -> dict[str, Any]:
    """Confirm a real remote run exists in LangSmith without creating artificial traces."""
    cfg = get_langsmith_status()
    if not cfg["enabled"]:
        return cfg
    try:
        if client is None:
            from langsmith import Client

            api_key = (
                os.getenv("LANGSMITH_API_KEY") or os.getenv("LANGCHAIN_API_KEY") or ""
            ).strip()
            client = Client(api_url=cfg["endpoint"], api_key=api_key)
        run = client.read_run(run_id)
        run_url = getattr(run, "url", None)
        record_langsmith_verification(ok=True, run_id=str(run.id), run_url=run_url)
    except Exception as exc:
        record_langsmith_verification(ok=False, error=f"{type(exc).__name__}: {exc}")
    return get_langsmith_status()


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
    - Records `status="error"` with exception type/message (redacted) on failure,
      then invokes `fallback(exc)` so the system recovers safely instead of crashing.
    """
    cfg = get_langsmith_status()
    enabled = bool(cfg["enabled"])
    trace: dict[str, Any] = {
        "run_name": run_name,
        "project": cfg["project"],
        "endpoint": cfg["endpoint"],
        "remote_langsmith_active": enabled,
        "trace_mode": cfg["trace_mode"],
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
        trace["error_message"] = _redact_secret(str(exc))
        trace["recovered"] = True
        trace["finished_at"] = _now_iso()
        if trace_log is not None:
            trace_log.append(trace)
        return fallback(exc), trace
