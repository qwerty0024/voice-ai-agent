"""Deterministic grounded FAQ and service-price retrieval package."""

from shramii.rag.knowledge_base import (
    MIN_SUPPORT_SCORE,
    FAQAnswerResult,
    FAQEntry,
    answer_faq_question,
    load_faq_kb,
    retrieve_faq,
)

__all__ = [
    "FAQAnswerResult",
    "FAQEntry",
    "MIN_SUPPORT_SCORE",
    "answer_faq_question",
    "load_faq_kb",
    "retrieve_faq",
]
