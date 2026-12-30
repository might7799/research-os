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


MAX_SOURCE_TEXT_CHARS = 1_000_000
MAX_REPORTED_EXACT_OFFSETS = 2


def _find_overlapping_occurrences(haystack: str, needle: str) -> tuple[int, list[int]]:
    """Count overlapping matches while retaining at most two original offsets.

    Exact counts are preserved for audit semantics, but offset storage is bounded:
    downstream gates need only distinguish zero, one, or multiple locations.
    """
    count = 0
    offsets: list[int] = []
    cursor = 0
    while cursor <= len(haystack) - len(needle):
        found = haystack.find(needle, cursor)
        if found < 0:
            break
        count += 1
        if len(offsets) < MAX_REPORTED_EXACT_OFFSETS:
            offsets.append(found)
        cursor = found + 1
    return count, offsets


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
    if len(source_text) > MAX_SOURCE_TEXT_CHARS or len(excerpt) > MAX_SOURCE_TEXT_CHARS:
        return {
            "status": "not_verifiable",
            "method": "none",
            "reason": "source_or_excerpt_too_large",
            "occurrence_count": 0,
            "exact_offsets": [],
            "source_sha256": _sha256(source_text),
            "excerpt_sha256": _sha256(excerpt),
        }

    exact_count, exact_offsets = _find_overlapping_occurrences(source_text, excerpt)

    common = {
        "source_sha256": _sha256(source_text),
        "excerpt_sha256": _sha256(excerpt),
    }
    if exact_count:
        return {
            **common,
            "status": "exact_match" if exact_count == 1 else "exact_match_multiple",
            "method": "literal_substring",
            "reason": None,
            "occurrence_count": exact_count,
            "exact_offsets": exact_offsets,
            "exact_offsets_truncated": exact_count > len(exact_offsets),
        }

    normalized_source = _normalize_for_matching(source_text)
    normalized_excerpt = _normalize_for_matching(excerpt)
    if normalized_excerpt:
        normalized_count, _ = _find_overlapping_occurrences(normalized_source, normalized_excerpt)
        if normalized_count:
            return {
                **common,
                "status": "normalized_match" if normalized_count == 1 else "normalized_match_multiple",
                "method": "unicode_nfc_and_whitespace",
                "reason": None,
                "occurrence_count": normalized_count,
                "exact_offsets": [],
                "exact_offsets_truncated": False,
            }

    return {
        **common,
        "status": "not_found",
        "method": "literal_then_conservative_normalization",
        "reason": "excerpt_not_present_in_source_text",
        "occurrence_count": 0,
        "exact_offsets": [],
        "exact_offsets_truncated": False,
    }
