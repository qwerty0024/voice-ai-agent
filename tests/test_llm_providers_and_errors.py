"""Unit tests for multi-provider (OpenAI / Gemini) LLM configuration and error handling.

These are deterministic unit tests using fakes/mocks — they do NOT consume live API quota.
Live Gemini API verification results are recorded separately in docs/assignment_test_cases.md
and docs/testing_report.md.
"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from voice_agent.workflow.understanding import (
    DEFAULT_LLM_MODELS,
    build_langchain_extractor,
    safe_extract_customer_info,
)


class _TimeoutLLM:
    def invoke(self, _messages):
        raise TimeoutError("Request timed out after 0.5s")


class _MalformedLLM:
    def invoke(self, _messages):
        return {"unexpected_field": "incomplete_payload"}


class _InvalidKeyLLM:
    def invoke(self, _messages):
        raise RuntimeError(
            "Authentication failed for key AIzaSyFakeSecretValue1234567890abcdef and sk-FakeOpenAISecret123456"
        )


class TestLLMProvidersAndErrorHandling(unittest.TestCase):
    def test_missing_openai_api_key_raises_and_safe_fallback_escalates(self) -> None:
        with patch.dict(
            os.environ,
            {"VOICE_AGENT_LLM_PROVIDER": "openai", "OPENAI_API_KEY": ""},
            clear=False,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                build_langchain_extractor()
            self.assertIn("OPENAI_API_KEY", str(ctx.exception))

            res = safe_extract_customer_info("Confirm my AC visit", provider="openai")
            self.assertFalse(res.ok)
            self.assertTrue(res.requires_human_review)
            self.assertEqual(res.mode, "fallback_human_review")
            self.assertEqual(res.error_type, "RuntimeError")

    def test_missing_gemini_api_key_raises_and_safe_fallback_escalates(self) -> None:
        with patch.dict(
            os.environ,
            {
                "VOICE_AGENT_LLM_PROVIDER": "gemini",
                "GEMINI_API_KEY": "",
                "GOOGLE_API_KEY": "",
            },
            clear=False,
        ):
            with self.assertRaises(RuntimeError) as ctx:
                build_langchain_extractor()
            self.assertIn("GEMINI_API_KEY", str(ctx.exception))

            res = safe_extract_customer_info("Mera AC confirm kar do", provider="gemini")
            self.assertFalse(res.ok)
            self.assertTrue(res.requires_human_review)
            self.assertEqual(res.mode, "fallback_human_review")
            self.assertEqual(res.error_type, "RuntimeError")

    def test_unsupported_provider_rejected(self) -> None:
        with self.assertRaises(RuntimeError):
            build_langchain_extractor(provider="not_a_real_provider")

    def test_gemini_provider_aliases_construct_runnable_without_calling_api(self) -> None:
        with patch.dict(
            os.environ,
            {"GEMINI_API_KEY": "AIzaSyDummyLocalOnlyForConstruction12345"},
            clear=False,
        ):
            for alias in ("gemini", "google", "google_genai"):
                runnable = build_langchain_extractor(provider=alias)
                self.assertIsNotNone(runnable)
        self.assertIn("gemini", DEFAULT_LLM_MODELS)

    def test_timeout_falls_back_to_human_review(self) -> None:
        res = safe_extract_customer_info("Please reschedule tomorrow", extractor=_TimeoutLLM())
        self.assertFalse(res.ok)
        self.assertTrue(res.requires_human_review)
        self.assertEqual(res.mode, "fallback_human_review")
        self.assertEqual(res.error_type, "TimeoutError")
        self.assertIn("timed out", (res.error_message or "").lower())

    def test_malformed_model_output_falls_back_to_human_review(self) -> None:
        res = safe_extract_customer_info("Confirm my visit", extractor=_MalformedLLM())
        self.assertFalse(res.ok)
        self.assertTrue(res.requires_human_review)
        self.assertEqual(res.mode, "fallback_human_review")
        self.assertEqual(res.error_type, "ValidationError")
        self.assertIn("Malformed or incomplete", res.error_message or "")

    def test_invalid_api_key_error_is_sanitized(self) -> None:
        res = safe_extract_customer_info("Confirm my visit", extractor=_InvalidKeyLLM())
        self.assertFalse(res.ok)
        self.assertTrue(res.requires_human_review)
        self.assertEqual(res.mode, "fallback_human_review")
        self.assertNotIn("AIzaSyFakeSecretValue", res.error_message or "")
        self.assertNotIn("sk-FakeOpenAISecret", res.error_message or "")
        self.assertIn("[REDACTED]", res.error_message or "")


if __name__ == "__main__":
    unittest.main()
