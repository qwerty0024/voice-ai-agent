"""Regression tests for centralized LangSmith observability status and UI consistency.

All tests are deterministic and mock network calls — zero external API quota consumed.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.observability import (
    get_langsmith_status,
    record_langsmith_verification,
    reset_langsmith_verification_state,
    run_with_tracing_and_recovery,
    verify_langsmith_run,
)
from voice_agent.ui import VoiceAgentUIBackend


class _FakeLangSmithClientOK:
    def read_run(self, run_id: str):
        return SimpleNamespace(
            id=run_id,
            url=f"https://apac.smith.langchain.com/r/{run_id}",
        )


class _FakeLangSmithClientAuthErr:
    def read_run(self, _run_id: str):
        raise RuntimeError("401 Unauthorized for key lsv2_pt_FakeSecretKey9876543210")


class _FakeLangSmithClientNetworkErr:
    def read_run(self, _run_id: str):
        raise ConnectionError("Could not reach https://apac.api.smith.langchain.com")


class TestLangSmithObservabilityStatus(unittest.TestCase):
    def setUp(self) -> None:
        reset_langsmith_verification_state()

    def tearDown(self) -> None:
        reset_langsmith_verification_state()

    def _clean_env(self, overrides: dict[str, str]) -> dict[str, str]:
        base = {
            "LANGSMITH_TRACING": "",
            "LANGSMITH_API_KEY": "",
            "LANGSMITH_PROJECT": "voice-ai-agent",
            "LANGSMITH_ENDPOINT": "https://apac.api.smith.langchain.com",
            "LANGCHAIN_TRACING_V2": "",
            "LANGCHAIN_API_KEY": "",
            "LANGCHAIN_PROJECT": "",
            "LANGCHAIN_ENDPOINT": "",
        }
        base.update(overrides)
        return base

    def test_missing_api_key_reports_disabled(self) -> None:
        with patch.dict(os.environ, self._clean_env({"LANGSMITH_TRACING": "true"}), clear=False):
            with patch("voice_agent.observability._load_env_once"):
                st = get_langsmith_status()
        self.assertEqual(st["status"], "disabled")
        self.assertFalse(st["configured"])
        self.assertFalse(st["enabled"])
        self.assertFalse(st["verified"])
        self.assertEqual(st["trace_mode"], "local_structured_log")

    def test_tracing_disabled_with_key_reports_configured(self) -> None:
        with patch.dict(
            os.environ,
            self._clean_env({"LANGSMITH_TRACING": "false", "LANGSMITH_API_KEY": "lsv2_pt_dummy123456789"}),
            clear=False,
        ):
            with patch("voice_agent.observability._load_env_once"):
                st = get_langsmith_status()
        self.assertEqual(st["status"], "configured")
        self.assertTrue(st["configured"])
        self.assertFalse(st["enabled"])
        self.assertFalse(st["verified"])
        self.assertEqual(st["trace_mode"], "local_structured_log")

    def test_invalid_api_key_reports_error_and_redacts_secret(self) -> None:
        with patch.dict(
            os.environ,
            self._clean_env({"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "lsv2_pt_dummy123456789"}),
            clear=False,
        ):
            with patch("voice_agent.observability._load_env_once"):
                st = verify_langsmith_run("run-123", client=_FakeLangSmithClientAuthErr())
        self.assertEqual(st["status"], "error")
        self.assertFalse(st["verified"])
        self.assertNotIn("FakeSecretKey", st["error"] or "")
        self.assertIn("[REDACTED]", st["error"] or "")

    def test_network_failure_reports_error(self) -> None:
        with patch.dict(
            os.environ,
            self._clean_env({"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "lsv2_pt_dummy123456789"}),
            clear=False,
        ):
            with patch("voice_agent.observability._load_env_once"):
                st = verify_langsmith_run("run-net", client=_FakeLangSmithClientNetworkErr())
        self.assertEqual(st["status"], "error")
        self.assertFalse(st["verified"])
        self.assertIn("ConnectionError", st["error"] or "")

    def test_successful_remote_verification_sets_verified_state(self) -> None:
        with patch.dict(
            os.environ,
            self._clean_env({"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "lsv2_pt_dummy123456789"}),
            clear=False,
        ):
            with patch("voice_agent.observability._load_env_once"):
                st = verify_langsmith_run("run-ok-001", client=_FakeLangSmithClientOK())
        self.assertEqual(st["status"], "verified")
        self.assertTrue(st["verified"])
        self.assertEqual(st["last_verified_run_id"], "run-ok-001")
        self.assertIn("run-ok-001", st["last_verified_url"] or "")
        self.assertEqual(st["trace_mode"], "remote_langsmith")

    def test_local_fallback_when_disabled(self) -> None:
        trace_log: list[dict] = []
        with patch.dict(os.environ, self._clean_env({"LANGSMITH_TRACING": "false"}), clear=False):
            with patch("voice_agent.observability._load_env_once"):
                val, trace = run_with_tracing_and_recovery(
                    "local_test_run",
                    lambda: "ok",
                    fallback=lambda _e: "fallback",
                    trace_log=trace_log,
                )
        self.assertEqual(val, "ok")
        self.assertEqual(trace["trace_mode"], "local_structured_log")
        self.assertFalse(trace["remote_langsmith_active"])

    def test_consistent_status_across_api_and_static_ui(self) -> None:
        backend = VoiceAgentUIBackend(force_in_memory=True)
        try:
            with patch.dict(
                os.environ,
                self._clean_env({"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "lsv2_pt_dummy123456789"}),
                clear=False,
            ):
                with patch("voice_agent.observability._load_env_once"):
                    record_langsmith_verification(
                        ok=True,
                        run_id="run-ui-001",
                        run_url="https://apac.smith.langchain.com/r/run-ui-001",
                    )
                    payload = backend.get_integration_status()
        finally:
            backend.close()

        ls_top = payload["langsmith"]
        ls_card = {s["name"]: s for s in payload["services"]}["LangSmith Tracing"]
        self.assertEqual(ls_top["status"], ls_card["status"])
        self.assertEqual(ls_top["trace_mode"], ls_card["mode"])
        self.assertEqual(ls_top["endpoint"], ls_card["endpoint"])

        # Ensure Activity Logs no longer hardcodes stale `local_structured_log` badge
        html = (ROOT_DIR / "src" / "voice_agent" / "ui" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="activity-trace-pill"', html)
        self.assertNotIn("remote LangSmith inactive until configured", html)
        self.assertNotIn(">local_structured_log<", html)
        js = (ROOT_DIR / "src" / "voice_agent" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("renderActivityTracingHeader", js)


if __name__ == "__main__":
    unittest.main()
