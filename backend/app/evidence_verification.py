"""Conservative, deterministic gates for source-to-claim traceability.

This module compares metadata supplied by a caller; it does not retrieve records,
authenticate a provider response, or establish that a publication is genuine.
Quotation matching must be performed separately against traceable source text.
Claim relevance is an explicit reviewer assessment, never inferred here.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

_DOI_PATTERN = re.compile(r"^10\.\d{4,9}/\S+$")
_QUOTE_MATCH_STATUSES = {
    "exact_match",
    "exact_match_multiple",
    "normalized_match",
    "normalized_match_multiple",
}
_RELATIONS = {
    "supports",
    "partially_supports",
    "contradicts",
    "neutral",
    "out_of_scope",
    "unassessed",
}


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def normalize_doi(value: Any) -> str | None:
    """Normalize a DOI identifier without treating an arbitrary URL as proof."""
    raw = _clean_text(value)
    if not raw:
        return None
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "doi:"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):].strip()
            break
    raw = raw.rstrip(".,;")
    if not _DOI_PATTERN.fullmatch(raw):
        return None
    return raw


def _normalize_title(value: Any) -> str:
    text = _clean_text(value)
    return " ".join(
        char if not unicodedata.category(char).startswith("P") else " "
        for char in text
    ).split()


def _first_author(value: Any) -> str:
    if isinstance(value, str):
        authors: Sequence[Any] = [value]
    elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        authors = value
    else:
        authors = []
    if not authors:
        return ""
    first = authors[0]
    if isinstance(first, Mapping):
        first = first.get("name") or first.get("family") or ""
    return _clean_text(first)


def verify_source_metadata(
    claimed: Mapping[str, Any] | None,
    reference: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Compare bibliographic fields while refusing to claim source authentication.

    The reference is caller-supplied data. Its provenance is not authenticated by
    this function, even when all compared fields match.
    """
    if not isinstance(claimed, Mapping) or not isinstance(reference, Mapping):
        return {
            "status": "not_verifiable",
            "matched_fields": [],
            "mismatched_fields": [],
            "missing_fields": ["claimed_metadata", "reference_metadata"],
            "identity_verified": False,
            "source_authenticated": False,
            "provenance_status": "caller_supplied_unverified",
        }

    matched: list[str] = []
    mismatched: list[str] = []
    missing: list[str] = []

    claimed_doi = normalize_doi(claimed.get("doi"))
    reference_doi = normalize_doi(reference.get("doi"))
    if claimed_doi and reference_doi:
        (matched if claimed_doi == reference_doi else mismatched).append("doi")
    else:
        missing.append("doi")

    claimed_title = _normalize_title(claimed.get("title"))
    reference_title = _normalize_title(reference.get("title"))
    if claimed_title and reference_title:
        (matched if claimed_title == reference_title else mismatched).append("title")
    else:
        missing.append("title")

    claimed_year = str(claimed.get("year") or "").strip()
    reference_year = str(reference.get("year") or "").strip()
    if claimed_year.isdigit() and reference_year.isdigit():
        (matched if claimed_year == reference_year else mismatched).append("year")
    else:
        missing.append("year")

    claimed_author = _first_author(claimed.get("authors"))
    reference_author = _first_author(reference.get("authors"))
    if claimed_author and reference_author:
        (matched if claimed_author == reference_author else mismatched).append("first_author")
    else:
        missing.append("first_author")

    if mismatched:
        status = "metadata_mismatch"
    elif len(matched) == 4:
        status = "metadata_consistent"
    elif len(matched) >= 2:
        status = "partial_metadata_match"
    else:
        status = "not_verifiable"

    return {
        "status": status,
        "matched_fields": matched,
        "mismatched_fields": mismatched,
        "missing_fields": missing,
        "identity_verified": False,
        "source_authenticated": False,
        "provenance_status": "caller_supplied_unverified",
        "comparison_scope": "doi_title_year_first_author",
    }


def record_relevance_assessment(
    claim: str,
    excerpt: str,
    relation: str,
    rationale: str | None,
    reviewer_kind: str = "human",
) -> dict[str, Any]:
    """Validate an explicit assessment; do not infer relevance from text."""
    if not isinstance(claim, str) or not claim.strip():
        raise ValueError("claim_required")
    if not isinstance(excerpt, str) or not excerpt.strip():
        raise ValueError("excerpt_required")
    if relation not in _RELATIONS:
        raise ValueError("unsupported_relation")
    if reviewer_kind not in {"human", "automated_suggestion"}:
        raise ValueError("unsupported_reviewer_kind")
    if relation != "unassessed" and (not isinstance(rationale, str) or not rationale.strip()):
        raise ValueError("rationale_required")

    return {
        "status": "not_assessed" if relation == "unassessed" else "review_recorded",
        "relation": relation,
        "rationale": rationale.strip() if isinstance(rationale, str) and rationale.strip() else None,
        "reviewer_kind": reviewer_kind,
        "scientific_validity": "not_determined",
        "claim_truth": "not_determined",
        "automatic_relation_inference": False,
    }


def evaluate_evidence_traceability(
    metadata_result: Mapping[str, Any] | None,
    quotation_result: Mapping[str, Any] | None,
    relevance_result: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Combine independent gates without collapsing them into a truth verdict."""
    metadata_status = (metadata_result or {}).get("status", "not_verifiable")
    quote_status = (quotation_result or {}).get("status", "not_verifiable")
    quote_count = (quotation_result or {}).get("occurrence_count", 0)
    quote_offsets = (quotation_result or {}).get("exact_offsets", [])
    relation = (relevance_result or {}).get("relation", "unassessed")
    reviewer_kind = (relevance_result or {}).get("reviewer_kind", "unknown")

    metadata_consistent = metadata_status == "metadata_consistent"
    quote_matches = quote_status in _QUOTE_MATCH_STATUSES
    unique_quote_occurrence = quote_matches and quote_count == 1
    exact_quote_location = quote_status == "exact_match" and unique_quote_occurrence and bool(quote_offsets)
    relevance_recorded = relation in _RELATIONS - {"unassessed"}
    relevance_reviewed = relevance_recorded and reviewer_kind == "human"

    if metadata_consistent and exact_quote_location and relevance_reviewed:
        traceability_status = "traceability_checks_passed_not_authentication"
    else:
        traceability_status = "traceability_incomplete"

    return {
        "traceability_status": traceability_status,
        "checks": {
            "metadata_consistent": metadata_consistent,
            "source_authenticated": False,
            "quotation_matches": quote_matches,
            "quotation_occurrence_unique": unique_quote_occurrence,
            "quotation_location_unique": exact_quote_location,
            "exact_offsets_available": bool(quote_offsets),
            "relevance_recorded": relevance_recorded,
            "relevance_reviewed_by_human": relevance_reviewed,
        },
        "source_metadata_status": metadata_status,
        "quotation_status": quote_status,
        "recorded_relation": relation if relevance_recorded else None,
        "reviewed_relation": relation if relevance_reviewed else None,
        "reviewer_kind": reviewer_kind,
        "scientific_validity": "not_determined",
        "claim_truth": "not_determined",
        "limitations": [
            "Metadata comparison does not authenticate the source or the provenance of the reference record.",
            "Quotation matching establishes text occurrence only, not contextual fidelity.",
            "A relevance label is a recorded review judgment, not proof of scientific validity.",
            "No claim truth or evidence relation is inferred or changed automatically.",
        ],
    }
