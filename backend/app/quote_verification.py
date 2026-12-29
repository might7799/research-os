"""Deterministic excerpt matching against user-supplied source text.

A match only establishes that the excerpt occurs in the submitted text. It does
not authenticate the source, establish that the submitted text is complete, or
show that the source supports the linked claim.
"""
from __future__ import annotations

import hashlib
from array import array
from typing import Any


MAX_SOURCE_TEXT_CHARS = 1_000_000


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _collapse_whitespace_with_offsets(value: str) -> tuple[str, array]:
    """Collapse whitespace while retaining compact offsets into the input.

    Offsets use unsigned 32-bit integers; the API input limit is one million
    characters, so this is sufficient and substantially smaller than a Python
    list of boxed integers.
    """
    normalized: list[str] = []
    offsets = array("I")
    pending_space: int | None = None
    for index, character in enumerate(value):
        if character.isspace():
            if normalized and pending_space is None:
                pending_space = index
            continue
        if pending_space is not None:
            normalized.append(" ")
            offsets.append(pending_space)
            pending_space = None
        normalized.append(character)
        offsets.append(index)
    return "".join(normalized), offsets


def _find_occurrences(haystack: str, needle: str) -> list[int]:
    """Find at most two overlapping occurrences using optimized string search.

    The caller only needs to distinguish zero, one, or multiple matches. Capping
    at two prevents repetitive input from allocating an unbounded positions list.
    """
    positions: list[int] = []
    start = 0
    while len(positions) < 2:
        position = haystack.find(needle, start)
        if position < 0:
            break
        positions.append(position)
        start = position + 1
    return positions


def verify_excerpt(excerpt: str, source_text: str) -> dict[str, Any]:
    """Find a unique occurrence, allowing whitespace differences only."""
    if not excerpt or not excerpt.strip():
        raise ValueError("Evidence excerpt must not be empty")
    if not source_text or not source_text.strip():
        raise ValueError("Source text must not be empty")
    if len(source_text) > MAX_SOURCE_TEXT_CHARS:
        raise ValueError("Source text exceeds the 1,000,000 character limit")

    normalized_source, source_offsets = _collapse_whitespace_with_offsets(source_text)
    normalized_excerpt, _ = _collapse_whitespace_with_offsets(excerpt)
    if not normalized_excerpt:
        raise ValueError("Evidence excerpt must not be empty")

    positions = (
        _find_occurrences(normalized_source, normalized_excerpt)
        if len(normalized_excerpt) <= len(normalized_source)
        else []
    )

    if len(positions) > 1:
        status, match_type, start, end = "ambiguous", "multiple", None, None
    elif not positions:
        status, match_type, start, end = "not_found", "none", None, None
    else:
        position = positions[0]
        last = position + len(normalized_excerpt) - 1
        start = source_offsets[position]
        end = source_offsets[last] + 1
        if source_text[start:end] == excerpt:
            status, match_type = "matched_exact", "exact"
        else:
            status, match_type = "matched_whitespace_normalized", "whitespace_normalized"

    return {
        "status": status,
        "match_type": match_type,
        "match_start": start,
        "match_end": end,
        "source_text_sha256": sha256_text(source_text),
        "excerpt_sha256": sha256_text(excerpt),
        "verification_method": "case_sensitive_exact_or_whitespace_v1",
        "source_text_origin": "user_supplied",
        "source_authenticity_verified": False,
        "claim_support_assessed": False,
    }

def verify_excerpt_against_source(
    excerpt: str | None,
    source_text: str | None,
) -> dict[str, Any]:
    """Compatibility adapter for the conservative traceability-gate contract.

    The bounded matcher above remains the single matching implementation. This
    adapter preserves the established API consumed by evidence_verification.py:
    normalized matches never claim exact offsets, and only a unique literal
    occurrence can satisfy its exact-location gate.
    """
    if not isinstance(excerpt, str) or not excerpt.strip():
        return {
            "status": "not_verifiable",
            "method": "none",
            "reason": "excerpt_missing",
            "occurrence_count": 0,
            "exact_offsets": [],
            "source_sha256": sha256_text(source_text) if isinstance(source_text, str) else None,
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
            "excerpt_sha256": sha256_text(excerpt),
        }
    if len(source_text) > MAX_SOURCE_TEXT_CHARS:
        return {
            "status": "not_verifiable",
            "method": "none",
            "reason": "source_text_too_large",
            "occurrence_count": 0,
            "exact_offsets": [],
            "source_sha256": sha256_text(source_text),
            "excerpt_sha256": sha256_text(excerpt),
        }

    result = verify_excerpt(excerpt, source_text)
    common = {
        "source_sha256": result["source_text_sha256"],
        "excerpt_sha256": result["excerpt_sha256"],
    }
    if result["status"] == "matched_exact":
        return {
            **common,
            "status": "exact_match",
            "method": "literal_substring",
            "reason": None,
            "occurrence_count": 1,
            "exact_offsets": [result["match_start"]],
        }
    if result["status"] == "matched_whitespace_normalized":
        return {
            **common,
            "status": "normalized_match",
            "method": "unicode_nfc_and_whitespace",
            "reason": None,
            "occurrence_count": 1,
            "exact_offsets": [],
        }
    if result["status"] == "ambiguous":
        exact_count = len(_find_occurrences(source_text, excerpt))
        multiple_status = "exact_match_multiple" if exact_count > 1 else "normalized_match_multiple"
        return {
            **common,
            "status": multiple_status,
            "method": "literal_then_whitespace_normalization",
            "reason": None,
            "occurrence_count": 2,
            "exact_offsets": [],
        }
    return {
        **common,
        "status": "not_found",
        "method": "literal_then_whitespace_normalization",
        "reason": "excerpt_not_present_in_source_text",
        "occurrence_count": 0,
        "exact_offsets": [],
    }
