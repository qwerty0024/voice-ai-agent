"""Lightweight grounded FAQ and service-price retrieval (mock RAG knowledge base).

Deliberately answers ONLY when retrieved evidence meets `MIN_SUPPORT_SCORE`.
Unsupported or out-of-scope questions are escalated to human review instead
of inventing prices or policies.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

KB_PATH = Path(__file__).resolve().parent.parent / "data" / "faq_kb.json"
MIN_SUPPORT_SCORE: float = 0.28

_STOPWORDS = frozenset(
    {
        "a", "an", "the", "is", "are", "was", "were", "do", "does", "did", "can",
        "could", "would", "should", "what", "how", "much", "me", "my", "you",
        "your", "for", "of", "to", "in", "on", "at", "and", "or", "if", "i",
        "hai", "kya", "ka", "ki", "ke", "bhi", "pls", "please", "tell", "about",
    }
)


class FAQEntry(BaseModel):
    """Single FAQ / service-price knowledge base record."""

    id: str
    category: str
    question: str
    answer: str
    answers: dict[str, str] = Field(default_factory=dict)
    keywords: list[str] = Field(default_factory=list)


class FAQAnswerResult(BaseModel):
    """Grounded RAG response indicating whether evidence supports answering."""

    query: str
    supported: bool
    score: float = Field(ge=0.0, le=1.0)
    answer: str | None = None
    sources: list[dict[str, Any]] = Field(default_factory=list)
    escalation_required: bool = False
    unknown_repair_cost: bool = False


_TOTAL_REPAIR_COST_PATTERNS = (
    r"\brepair\s+(cost|price|charge|bill|quote|amount)\b",
    r"\bhow\s+much\s+will\s+(the\s+)?repair\b",
    r"\btotal\s+(repair\s+)?(cost|bill|price|charge)\b",
    r"\bexact\s+(repair\s+)?(cost|price|quote)\b",
    r"\brepair\s+(mein\s+)?kitna\s+(kharcha|paisa|charge|lagega)\b",
    r"मरम्मत.*कितना|रिपेयर.*खर्च",
)

_INSPECTION_EXPLICIT_PATTERNS = (
    r"\binspection\b",
    r"\bvisiting\s+charge\b",
    r"\bvisit\s+charge\b",
    r"\bservice\s+charge\b",
    r"\bcheckup\b",
)


def is_unknown_repair_cost_question(query: str) -> bool:
    """Detect questions asking for an exact total repair cost before inspection.

    Never confuses the standard inspection/visiting fee with the final repair cost.
    """
    lowered = query.lower()
    asks_repair_total = any(re.search(pat, lowered) for pat in _TOTAL_REPAIR_COST_PATTERNS)
    asks_inspection_only = any(re.search(pat, lowered) for pat in _INSPECTION_EXPLICIT_PATTERNS)
    return asks_repair_total and not asks_inspection_only


def load_faq_kb(path: Path | None = None) -> list[FAQEntry]:
    """Load the mock FAQ & service-price knowledge base from JSON."""
    kb_file = path or KB_PATH
    with kb_file.open("r", encoding="utf-8") as handle:
        raw_items = json.load(handle)
    return [FAQEntry(**item) for item in raw_items]


def _tokenize(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9_]+", text.lower())
    return {tok for tok in tokens if tok not in _STOPWORDS and len(tok) > 1}


def retrieve_faq(
    query: str,
    *,
    top_k: int = 3,
    kb: list[FAQEntry] | None = None,
) -> list[tuple[FAQEntry, float]]:
    """Score and rank FAQ entries by keyword/token overlap with the query."""
    entries = kb if kb is not None else load_faq_kb()
    query_tokens = _tokenize(query)
    if not query_tokens:
        return []

    scored: list[tuple[FAQEntry, float]] = []
    for entry in entries:
        keyword_tokens = {kw.lower() for kw in entry.keywords}
        text_tokens = _tokenize(f"{entry.question} {entry.answer}")

        kw_hits = len(query_tokens & keyword_tokens)
        text_hits = len(query_tokens & text_tokens)

        if kw_hits == 0 and text_hits == 0:
            continue

        # Weight explicit domain keywords higher than incidental answer tokens.
        raw_score = (0.75 * (kw_hits / max(len(query_tokens), 1))) + (
            0.25 * (text_hits / max(len(query_tokens), 1))
        )
        # Boost slightly when multiple domain keywords align strongly.
        if kw_hits >= 2:
            raw_score = min(1.0, raw_score + 0.15)
        score = round(min(1.0, raw_score), 3)
        scored.append((entry, score))

    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:top_k]


def answer_faq_question(
    query: str,
    *,
    language: str = "en",
    min_score: float = MIN_SUPPORT_SCORE,
    kb: list[FAQEntry] | None = None,
) -> FAQAnswerResult:
    """Return a grounded answer in the detected language; otherwise flag escalation.

    Explicitly distinguishes inspection/visiting charges from unknown total repair costs.
    """
    if is_unknown_repair_cost_question(query):
        return FAQAnswerResult(
            query=query,
            supported=False,
            score=0.0,
            answer=None,
            sources=[],
            escalation_required=True,
            unknown_repair_cost=True,
        )

    matches = retrieve_faq(query, top_k=3, kb=kb)
    if not matches or matches[0][1] < min_score:
        return FAQAnswerResult(
            query=query,
            supported=False,
            score=matches[0][1] if matches else 0.0,
            answer=None,
            sources=[],
            escalation_required=True,
        )

    best_entry, best_score = matches[0]
    norm_lang = (language or "en").strip().lower()
    if norm_lang in {"hi", "hindi"}:
        localized_answer = best_entry.answers.get("hi", best_entry.answer)
    elif norm_lang in {"hinglish", "romanized_hindi", "hi-en", "mixed"}:
        localized_answer = best_entry.answers.get("hinglish", best_entry.answer)
    else:
        localized_answer = best_entry.answers.get("en", best_entry.answer)

    sources = [
        {"id": entry.id, "category": entry.category, "question": entry.question, "score": score}
        for entry, score in matches
        if score >= min_score
    ]
    return FAQAnswerResult(
        query=query,
        supported=True,
        score=best_score,
        answer=localized_answer,
        sources=sources,
        escalation_required=False,
    )
