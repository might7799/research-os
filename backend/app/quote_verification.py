"""Conservative quotation-to-text verification primitives.

This module verifies only whether an excerpt occurs in caller-supplied source text.
It does not authenticate the source, verify a page locator, or assess whether the
excerpt supports a claim. Callers must obtain source_text from the original source
or a traceable extraction, not from the excerpt itself.
"""
from __future__ import annotations

import hashlib
import unicodedata
from typing import Any


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _normalize_for_matching(value: str) -> str:
    """Apply conservative canonical Unicode and whitespace normalization only."""
    canonical = unicodedata.normalize("NFC", value)
    return " ".join(canonical.split())


def verify_excerpt_against_source(
    excerpt: str | None,
    source_text: str | None,
) -> dict[str, Any]:
    """Check literal excerpt occurrence in supplied source text.

    Exact matching is preferred. The fallback changes only Unicode canonical
    composition and whitespace runs; punctuation, case, and wording are preserved.
    Offsets are returned only for exact matches because normalized offsets do not
    reliably map back to the original text.
    """
    if not isinstance(excerpt, str) or not excerpt.strip():
        return {
            "status": "not_verifiable",
            "method": "none",
            "reason": "excerpt_missing",
            "occurrence_count": 0,
            "exact_offsets": [],
            "source_sha256": _sha256(source_text) if isinstance(source_text, str) else None,
            "excerpt_sha256": None,
        }
    if not isinstance(source_text, str) or not source_text.strip():
        return {
            "status": "not_verifiable",
            "method": "none",
            "reason": "source_text_unavailable",
            "occurrence_count": 0,
            "exact_offsets": [],
            "source_sha256": None,
            "excerpt_sha256": _sha256(excerpt),
        }

    exact_offsets: list[int] = []
    cursor = 0
    while True:
        found = source_text.find(excerpt, cursor)
        if found < 0:
            break
        exact_offsets.append(found)
        cursor = found + 1

    common = {
        "source_sha256": _sha256(source_text),
        "excerpt_sha256": _sha256(excerpt),
    }
    if exact_offsets:
        return {
            **common,
            "status": "exact_match" if len(exact_offsets) == 1 else "exact_match_multiple",
            "method": "literal_substring",
            "reason": None,
            "occurrence_count": len(exact_offsets),
            "exact_offsets": exact_offsets,
        }

    normalized_source = _normalize_for_matching(source_text)
    normalized_excerpt = _normalize_for_matching(excerpt)
    if normalized_excerpt and normalized_excerpt in normalized_source:
        count = normalized_source.count(normalized_excerpt)
        return {
            **common,
            "status": "normalized_match" if count == 1 else "normalized_match_multiple",
            "method": "unicode_nfc_and_whitespace",
            "reason": None,
            "occurrence_count": count,
            "exact_offsets": [],
        }

    return {
        **common,
        "status": "not_found",
        "method": "literal_then_conservative_normalization",
        "reason": "excerpt_not_present_in_source_text",
        "occurrence_count": 0,
        "exact_offsets": [],
    }
