"""Automated validation tests for `data/training_examples.jsonl`."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.models import CustomerIntent, ExtractedCustomerInfo, SafetyFlagType, SafetySeverity

JSONL_PATH = ROOT_DIR / "data" / "training_examples.jsonl"


class TestTrainingExamplesJSONL(unittest.TestCase):
    """Ensure exactly 10 valid JSONL examples match the real Pydantic schema."""

    def _load_records(self) -> list[dict]:
        self.assertTrue(JSONL_PATH.exists(), f"Missing JSONL file: {JSONL_PATH}")
        lines = [ln for ln in JSONL_PATH.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(len(lines), 10, "Expected exactly 10 JSONL training example records.")
        return [json.loads(ln) for ln in lines]

    def test_all_ten_records_validate_against_extracted_customer_info(self) -> None:
        records = self._load_records()
        ids: set[str] = set()
        for rec in records:
            for key in ("id", "input_message", "language", "expected_output"):
                self.assertIn(key, rec, f"Missing required key '{key}' in {rec.get('id')}")
            self.assertNotIn(rec["id"], ids, f"Duplicate example ID: {rec['id']}")
            ids.add(rec["id"])
            self.assertTrue(rec["input_message"].strip())

            # Validate directly against the project's actual Pydantic model
            parsed = ExtractedCustomerInfo.model_validate(rec["expected_output"])
            self.assertEqual(parsed.language_detected, rec["language"])

    def test_required_languages_and_scenario_coverage(self) -> None:
        records = self._load_records()
        parsed_list = [ExtractedCustomerInfo.model_validate(r["expected_output"]) for r in records]

        languages = {r["language"] for r in records}
        self.assertTrue({"en", "hi", "hinglish"}.issubset(languages))

        intents = {p.intent_result.intent for p in parsed_list}
        self.assertTrue(
            {
                CustomerIntent.CONFIRM,
                CustomerIntent.CANCEL,
                CustomerIntent.RESCHEDULE,
                CustomerIntent.REPORT_NEW_ISSUE,
                CustomerIntent.SAFETY_EMERGENCY,
                CustomerIntent.FAQ_QUESTION,
            }.issubset(intents)
        )

        # Appliance problems, landmarks, preferred time slots, unclear & missing info
        self.assertTrue(any(p.appliance_details is not None for p in parsed_list))
        self.assertTrue(any(p.landmark for p in parsed_list))
        self.assertTrue(any(p.preferred_slot_code in {"SLOT_1", "SLOT_2", "SLOT_3", "SLOT_4"} for p in parsed_list))
        self.assertTrue(any(p.is_vague_time for p in parsed_list))
        self.assertTrue(any(p.needs_clarification and p.missing_fields for p in parsed_list))

        # Safety hazard policy check
        hazards = [p for p in parsed_list if p.safety_flags.has_safety_risk]
        self.assertEqual(len(hazards), 1)
        self.assertIn(SafetyFlagType.BURNING_SMELL, hazards[0].safety_flags.flags)
        self.assertEqual(hazards[0].safety_flags.severity, SafetySeverity.CRITICAL)
        self.assertTrue(hazards[0].safety_flags.immediate_action_required)


if __name__ == "__main__":
    unittest.main()
