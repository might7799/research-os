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
