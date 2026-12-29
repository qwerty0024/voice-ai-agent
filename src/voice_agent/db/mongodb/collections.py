"""MongoDB collection schemas ($jsonSchema validators) and index definitions.

MongoDB is NOT the source of truth for bookings (PostgreSQL is).
It stores flexible call transcripts, structured LLM extraction snapshots,
decision audit logs, and human handoff tickets.
"""

from __future__ import annotations

from typing import Any

TRANSCRIPTS_COLLECTION = "transcripts"
EXTRACTED_DETAILS_COLLECTION = "extracted_details"
DECISION_LOGS_COLLECTION = "decision_logs"
HUMAN_HANDOFFS_COLLECTION = "human_handoffs"

COLLECTION_VALIDATORS: dict[str, dict[str, Any]] = {
    TRANSCRIPTS_COLLECTION: {
        "$jsonSchema": {
            "bsonType": "object",
            "required": [
                "call_id",
                "visit_id",
                "customer_id",
                "language_detected",
                "full_transcript",
                "turns",
                "created_at",
            ],
            "properties": {
                "call_id": {"bsonType": "string"},
                "visit_id": {"bsonType": "string"},
                "customer_id": {"bsonType": "string"},
                "language_detected": {"bsonType": "string"},
                "full_transcript": {"bsonType": "string"},
                "turns": {
                    "bsonType": "array",
                    "items": {
                        "bsonType": "object",
                        "required": ["speaker", "text"],
                        "properties": {
                            "speaker": {"enum": ["system", "customer", "agent"]},
                            "text": {"bsonType": "string"},
                            "language": {"bsonType": "string"},
                            "timestamp_iso": {"bsonType": "string"},
                        },
                    },
                },
                "call_metadata": {"bsonType": "object"},
                "created_at": {"bsonType": "date"},
            },
        }
    },
    EXTRACTED_DETAILS_COLLECTION: {
        "$jsonSchema": {
            "bsonType": "object",
            "required": [
                "call_id",
                "visit_id",
                "customer_id",
                "extracted_info",
                "extraction_model",
                "prompt_version",
                "needs_clarification",
                "created_at",
            ],
            "properties": {
                "call_id": {"bsonType": "string"},
                "visit_id": {"bsonType": "string"},
                "customer_id": {"bsonType": "string"},
                "transcript_id": {"bsonType": "string"},
                "extracted_info": {"bsonType": "object"},
                "confidence_overall": {"bsonType": "double", "minimum": 0.0, "maximum": 1.0},
                "extraction_model": {"bsonType": "string"},
                "prompt_version": {"bsonType": "string"},
                "needs_clarification": {"bsonType": "bool"},
                "created_at": {"bsonType": "date"},
            },
        }
    },
    DECISION_LOGS_COLLECTION: {
        "$jsonSchema": {
            "bsonType": "object",
            "required": [
                "call_id",
                "visit_id",
                "customer_id",
                "action",
                "reason",
                "requires_human",
                "evaluated_rules",
                "created_at",
            ],
            "properties": {
                "call_id": {"bsonType": "string"},
                "visit_id": {"bsonType": "string"},
                "customer_id": {"bsonType": "string"},
                "action": {"bsonType": "string"},
                "reason": {"bsonType": "string"},
                "requires_human": {"bsonType": "bool"},
                "assigned_technician_id": {"bsonType": ["string", "null"]},
                "assigned_slot_code": {"bsonType": ["string", "null"]},
                "assigned_date": {"bsonType": ["string", "null"]},
                "evaluated_rules": {"bsonType": "array"},
                "candidate_slots": {"bsonType": "array"},
                "decision_payload": {"bsonType": "object"},
                "created_at": {"bsonType": "date"},
            },
        }
    },
    HUMAN_HANDOFFS_COLLECTION: {
        "$jsonSchema": {
            "bsonType": "object",
            "required": [
                "handoff_id",
                "call_id",
                "visit_id",
                "customer_id",
                "reason_code",
                "severity",
                "status",
                "summary",
                "created_at",
            ],
            "properties": {
                "handoff_id": {"bsonType": "string"},
                "call_id": {"bsonType": "string"},
                "visit_id": {"bsonType": "string"},
                "customer_id": {"bsonType": "string"},
                "reason_code": {"bsonType": "string"},
                "severity": {"enum": ["low", "medium", "high", "critical"]},
                "status": {"enum": ["open", "in_review", "resolved", "dismissed"]},
                "summary": {"bsonType": "string"},
                "safety_flags": {"bsonType": "object"},
                "assigned_queue": {"bsonType": "string"},
                "resolution_notes": {"bsonType": ["string", "null"]},
                "created_at": {"bsonType": "date"},
                "resolved_at": {"bsonType": ["date", "null"]},
            },
        }
    },
}

# Each entry: (key_spec, kwargs)
COLLECTION_INDEXES: dict[str, list[tuple[list[tuple[str, int]], dict[str, Any]]]] = {
    TRANSCRIPTS_COLLECTION: [
        ([("call_id", 1)], {"name": "uq_transcripts_call_id", "unique": True}),
        ([("visit_id", 1), ("created_at", -1)], {"name": "idx_transcripts_visit_created"}),
        ([("customer_id", 1)], {"name": "idx_transcripts_customer_id"}),
    ],
    EXTRACTED_DETAILS_COLLECTION: [
        ([("call_id", 1)], {"name": "idx_extracted_call_id"}),
        ([("visit_id", 1), ("created_at", -1)], {"name": "idx_extracted_visit_created"}),
        ([("needs_clarification", 1)], {"name": "idx_extracted_needs_clarification"}),
    ],
    DECISION_LOGS_COLLECTION: [
        ([("call_id", 1)], {"name": "idx_decisions_call_id"}),
        ([("visit_id", 1), ("created_at", -1)], {"name": "idx_decisions_visit_created"}),
        ([("action", 1)], {"name": "idx_decisions_action"}),
    ],
    HUMAN_HANDOFFS_COLLECTION: [
        ([("handoff_id", 1)], {"name": "uq_handoffs_handoff_id", "unique": True}),
        (
            [("status", 1), ("severity", 1), ("created_at", -1)],
            {"name": "idx_handoffs_status_severity_created"},
        ),
        ([("visit_id", 1)], {"name": "idx_handoffs_visit_id"}),
    ],
}
