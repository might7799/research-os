"""Deterministic excerpt matching against user-supplied source text.

A match only establishes that the excerpt occurs in the submitted text. It does
not authenticate the source, establish that the submitted text is complete, or
show that the source supports the linked claim.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any


MAX_SOURCE_TEXT_CHARS = 1_000_000


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _collapse_whitespace_with_offsets(value: str) -> tuple[str, list[int]]:
    normalized: list[str] = []
    offsets: list[int] = []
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


def verify_excerpt(excerpt: str, source_text: str) -> dict[str, Any]:
    """Find a unique exact or whitespace-normalized occurrence, case-sensitively."""
    if not excerpt or not excerpt.strip():
        raise ValueError("Evidence excerpt must not be empty")
    if not source_text or not source_text.strip():
        raise ValueError("Source text must not be empty")
    if len(source_text) > MAX_SOURCE_TEXT_CHARS:
        raise ValueError("Source text exceeds the 1,000,000 character limit")

    first_exact = source_text.find(excerpt)
    second_exact = source_text.find(excerpt, first_exact + 1) if first_exact >= 0 else -1
    if first_exact >= 0:
        status = "matched_exact" if second_exact < 0 else "ambiguous"
        start = first_exact if second_exact < 0 else None
        end = start + len(excerpt) if start is not None else None
        match_type = "exact"
    else:
        normalized_source, source_offsets = _collapse_whitespace_with_offsets(source_text)
        normalized_excerpt, _ = _collapse_whitespace_with_offsets(excerpt)
        if not normalized_excerpt:
            raise ValueError("Evidence excerpt must not be empty")
        if len(normalized_excerpt) > len(normalized_source):
            positions = []
        else:
            positions = [m.start() for m in re.finditer(
                rf"(?={re.escape(normalized_excerpt)})", normalized_source
            )]
        if len(positions) > 1:
            status, start, end, match_type = "ambiguous", None, None, "whitespace_normalized"
        elif len(positions) == 1:
            position = positions[0]
            last = position + len(normalized_excerpt) - 1
            start = source_offsets[position]
            end = source_offsets[last] + 1
            status, match_type = "matched_whitespace_normalized", "whitespace_normalized"
        else:
            status, start, end, match_type = "not_found", None, None, "none"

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
