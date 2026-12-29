"""Conservative, deterministic gates for source-to-claim traceability.

All results are local computation over caller-supplied inputs. Signed verification
receipts prevent accidental or forged result-dictionary injection inside this
process; they do not authenticate a publication, a provider, or a user.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from enum import Enum
from typing import Any, NotRequired, TypedDict

from app.quote_verification import verify_excerpt_against_source

_DOI_PATTERN = re.compile(r"^10\.\d{4,9}/\S+$")
_RELATIONS = {
    "supports",
    "partially_supports",
    "contradicts",
    "neutral",
    "out_of_scope",
    "unassessed",
}
_QUOTE_MATCH_STATUSES = {
    "exact_match",
    "exact_match_multiple",
    "normalized_match",
    "normalized_match_multiple",
}
# Process-local secret: receipts cannot be manufactured by constructing a plain
# dict or copied from another process. This is intentionally not a persistent
# signature and must never be treated as an audit log or user authentication.
_RECEIPT_KEY = os.urandom(32)


class ReviewerIdentity(str, Enum):
    UNAUTHENTICATED_CALLER_CLAIM = "unauthenticated_caller_claim"
    AUTHENTICATED_SESSION_RECORD = "authenticated_session_record"
    AUTHENTICATED_USER_REQUEST = "authenticated_user_request"
    AUTOMATED_SUGGESTION = "automated_suggestion"


class MetadataVerificationResult(TypedDict):
    status: str
    matched_fields: list[str]
    mismatched_fields: list[str]
    missing_fields: list[str]
    identity_verified: bool
    source_authenticated: bool
    provenance_status: str
    comparison_scope: NotRequired[str]
    verification_token: str


class QuotationVerificationResult(TypedDict):
    status: str
    method: str
    reason: str | None
    occurrence_count: int
    exact_offsets: list[int]
    source_sha256: str | None
    excerpt_sha256: str | None
    verification_token: str


class RelevanceAssessment(TypedDict):
    status: str
    relation: str
    rationale: str | None
    claim_sha256: str
    excerpt_sha256: str
    reviewer_identity: str
    reviewer_session_id: str | None
    reviewer_user_id: NotRequired[int]
    scientific_validity: str
    claim_truth: str
    automatic_relation_inference: bool
    verification_token: str


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())

def _sha256_text(value: str) -> str:
    """Bind review records to the exact UTF-8 claim and excerpt supplied."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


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


def _canonical_payload(kind: str, payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        {"kind": kind, "payload": dict(payload)},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _issue_receipt(kind: str, payload: dict[str, Any]) -> str:
    return hmac.new(_RECEIPT_KEY, _canonical_payload(kind, payload), hashlib.sha256).hexdigest()


def _has_valid_receipt(kind: str, result: Any) -> bool:
    if not isinstance(result, Mapping):
        return False
    token = result.get("verification_token")
    if not isinstance(token, str):
        return False
    payload = {key: value for key, value in result.items() if key != "verification_token"}
    expected = _issue_receipt(kind, payload)
    return hmac.compare_digest(token, expected)


def verify_source_metadata(
    claimed: Mapping[str, Any] | None,
    reference: Mapping[str, Any] | None,
) -> MetadataVerificationResult:
    """Compare caller-supplied bibliographic fields; never authenticate a source."""
    if not isinstance(claimed, Mapping) or not isinstance(reference, Mapping):
        payload: dict[str, Any] = {
            "status": "not_verifiable",
            "matched_fields": [],
            "mismatched_fields": [],
            "missing_fields": ["claimed_metadata", "reference_metadata"],
            "identity_verified": False,
            "source_authenticated": False,
            "provenance_status": "caller_supplied_unverified",
        }
    else:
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

        payload = {
            "status": status,
            "matched_fields": matched,
            "mismatched_fields": mismatched,
            "missing_fields": missing,
            "identity_verified": False,
            "source_authenticated": False,
            "provenance_status": "caller_supplied_unverified",
            "comparison_scope": "doi_title_year_first_author",
        }

    return {**payload, "verification_token": _issue_receipt("metadata", payload)}


def verify_quotation(
    excerpt: str | None,
    source_text: str | None,
    *,
    source_truncated: bool = False,
) -> QuotationVerificationResult:
    """Verify excerpt occurrence and issue a receipt for the final bounded result.

    A negative match against truncated source text is inconclusive, not proof that
    the excerpt is absent. The truncation adjustment happens before receipt signing.
    """
    raw = verify_excerpt_against_source(excerpt, source_text)
    if source_truncated is True and raw["status"] == "not_found":
        raw = {
            **raw,
            "status": "not_verifiable",
            "reason": "source_text_truncated",
        }
    payload = {
        "status": raw["status"],
        "method": raw["method"],
        "reason": raw["reason"],
        "occurrence_count": raw["occurrence_count"],
        "exact_offsets": list(raw["exact_offsets"]),
        "source_sha256": raw["source_sha256"],
        "excerpt_sha256": raw["excerpt_sha256"],
    }
    return {**payload, "verification_token": _issue_receipt("quotation", payload)}


def record_relevance_assessment(
    claim: str,
    excerpt: str,
    relation: str,
    rationale: str | None,
    reviewer_identity: ReviewerIdentity = ReviewerIdentity.UNAUTHENTICATED_CALLER_CLAIM,
    *,
    reviewer_session_id: str | None = None,
    reviewer_kind: str | None = None,
) -> RelevanceAssessment:
    """Record a review claim without authenticating the reviewer.

    Authenticated session records are reserved for a future authenticated service
    boundary and are deliberately rejected by this offline-only implementation.
    """
    if not isinstance(claim, str) or not claim.strip():
        raise ValueError("claim_required")
    if not isinstance(excerpt, str) or not excerpt.strip():
        raise ValueError("excerpt_required")
    if relation not in _RELATIONS:
        raise ValueError("unsupported_relation")
    if reviewer_kind is not None:
        if reviewer_kind == "human":
            raise ValueError("unauthenticated_human_reviewer_claim")
        raise ValueError("reviewer_kind_string_not_supported")
    if not isinstance(reviewer_identity, ReviewerIdentity):
        raise ValueError("reviewer_identity_must_be_typed")
    if reviewer_identity is ReviewerIdentity.AUTHENTICATED_SESSION_RECORD:
        raise ValueError("authenticated_session_record_reserved")
    if reviewer_identity is ReviewerIdentity.AUTHENTICATED_USER_REQUEST:
        raise ValueError("authenticated_user_request_reserved")
    if reviewer_session_id is not None:
        raise ValueError("reviewer_session_id_cannot_be_caller_supplied")
    if relation != "unassessed" and (not isinstance(rationale, str) or not rationale.strip()):
        raise ValueError("rationale_required")

    payload = {
        "status": "not_assessed" if relation == "unassessed" else "review_recorded",
        "relation": relation,
        "rationale": rationale.strip() if isinstance(rationale, str) and rationale.strip() else None,
        "claim_sha256": _sha256_text(claim),
        "excerpt_sha256": _sha256_text(excerpt),
        "reviewer_identity": reviewer_identity.value,
        "reviewer_session_id": None,
        "scientific_validity": "not_determined",
        "claim_truth": "not_determined",
        "automatic_relation_inference": False,
    }
    return {**payload, "verification_token": _issue_receipt("review", payload)}


def record_authenticated_relevance_assessment(
    claim: str,
    excerpt: str,
    relation: str,
    rationale: str | None,
    *,
    reviewer_user_id: int,
) -> RelevanceAssessment:
    """Issue a process receipt for a user identity supplied by an authenticated API boundary.

    Do not expose this as a request field. The caller must pass the user id returned
    by the server-side authentication dependency after token verification.
    """
    if not isinstance(claim, str) or not claim.strip():
        raise ValueError("claim_required")
    if not isinstance(excerpt, str) or not excerpt.strip():
        raise ValueError("excerpt_required")
    if relation not in _RELATIONS or relation == "unassessed":
        raise ValueError("unsupported_relation")
    if isinstance(reviewer_user_id, bool) or not isinstance(reviewer_user_id, int) or reviewer_user_id <= 0:
        raise ValueError("authenticated_reviewer_user_id_required")
    if not isinstance(rationale, str) or not 20 <= len(rationale.strip()) <= 4000:
        raise ValueError("rationale_must_contain_20_to_4000_characters")

    payload = {
        "status": "review_recorded",
        "relation": relation,
        "rationale": rationale.strip(),
        "claim_sha256": _sha256_text(claim),
        "excerpt_sha256": _sha256_text(excerpt),
        "reviewer_identity": ReviewerIdentity.AUTHENTICATED_USER_REQUEST.value,
        "reviewer_session_id": None,
        "reviewer_user_id": reviewer_user_id,
        "scientific_validity": "not_determined",
        "claim_truth": "not_determined",
        "automatic_relation_inference": False,
    }
    return {**payload, "verification_token": _issue_receipt("review", payload)}


def evaluate_evidence_traceability(
    metadata_result: MetadataVerificationResult | Mapping[str, Any] | None,
    quotation_result: QuotationVerificationResult | Mapping[str, Any] | None,
    relevance_result: RelevanceAssessment | Mapping[str, Any] | None,
    *,
    claim: str,
) -> dict[str, Any]:
    """Combine receipts and require the relevance review to match this claim and quote."""
    if not isinstance(claim, str) or not claim.strip():
        raise ValueError("claim_required")

    metadata_receipt_valid = _has_valid_receipt("metadata", metadata_result)
    quotation_receipt_valid = _has_valid_receipt("quotation", quotation_result)
    review_receipt_valid = _has_valid_receipt("review", relevance_result)

    if not metadata_receipt_valid or not quotation_receipt_valid:
        return {
            "traceability_status": "verification_receipt_invalid",
            "checks": {
                "metadata_receipt_valid": metadata_receipt_valid,
                "quotation_receipt_valid": quotation_receipt_valid,
                "review_receipt_valid": review_receipt_valid,
                "source_authenticated": False,
            },
            "scientific_validity": "not_determined",
            "claim_truth": "not_determined",
            "limitations": [
                "Only unmodified results issued by the approved local verification functions are accepted.",
                "Receipt validity does not authenticate a source or establish scientific validity.",
            ],
        }

    relevance_data = relevance_result if isinstance(relevance_result, Mapping) else {}
    metadata_status = metadata_result["status"]
    quote_status = quotation_result["status"]
    quote_count = quotation_result["occurrence_count"]
    quote_offsets = quotation_result["exact_offsets"]
    relation_value = relevance_data.get("relation")
    reviewer_identity_value = relevance_data.get("reviewer_identity")

    claim_binding_valid = (
        review_receipt_valid
        and relevance_data.get("claim_sha256") == _sha256_text(claim)
    )
    excerpt_binding_valid = (
        review_receipt_valid
        and relevance_data.get("excerpt_sha256") == quotation_result.get("excerpt_sha256")
        and bool(quotation_result.get("excerpt_sha256"))
    )
    relevance_context_valid = claim_binding_valid and excerpt_binding_valid
    relation = (
        relation_value
        if relevance_context_valid and isinstance(relation_value, str) and relation_value in _RELATIONS
        else None
    )
    reviewer_identity = reviewer_identity_value if relevance_context_valid else None

    metadata_consistent = metadata_status == "metadata_consistent"
    quote_matches = quote_status in _QUOTE_MATCH_STATUSES
    unique_quote_occurrence = quote_matches and quote_count == 1
    exact_quote_location = quote_status == "exact_match" and unique_quote_occurrence and bool(quote_offsets)
    relevance_recorded = relation is not None and relation != "unassessed"
    reviewer_user_id = relevance_data.get("reviewer_user_id")
    authenticated_human_review = (
        relevance_recorded
        and review_receipt_valid
        and reviewer_identity == ReviewerIdentity.AUTHENTICATED_USER_REQUEST.value
        and isinstance(reviewer_user_id, int)
        and not isinstance(reviewer_user_id, bool)
        and reviewer_user_id > 0
    )

    # Human review is the final gate, not a substitute for objective checks.
    # An authenticated reviewer cannot repair mismatched metadata, an ambiguous
    # quotation, or a normalized match without a stable original-text offset.
    objective_traceability_passed = metadata_consistent and exact_quote_location

    if review_receipt_valid and not relevance_context_valid:
        traceability_status = "relevance_assessment_mismatch"
    elif not objective_traceability_passed or not relevance_recorded:
        traceability_status = "traceability_incomplete"
    elif not authenticated_human_review:
        traceability_status = "requires_authenticated_reviewer"
    else:
        traceability_status = "traceability_checks_passed_not_authentication"

    return {
        "traceability_status": traceability_status,
        "checks": {
            "metadata_receipt_valid": metadata_receipt_valid,
            "quotation_receipt_valid": quotation_receipt_valid,
            "review_receipt_valid": review_receipt_valid,
            "metadata_consistent": metadata_consistent,
            "objective_traceability_checks_passed": objective_traceability_passed,
            "source_authenticated": False,
            "quotation_matches": quote_matches,
            "quotation_occurrence_unique": unique_quote_occurrence,
            "quotation_location_unique": exact_quote_location,
            "exact_offsets_available": bool(quote_offsets),
            "relevance_recorded": relevance_recorded,
            "relevance_assessment_bound_to_claim": claim_binding_valid,
            "relevance_assessment_bound_to_quotation": excerpt_binding_valid,
            "relevance_reviewed_by_authenticated_user": authenticated_human_review,
            "relevance_reviewed_by_authenticated_session": False,
        },
        "source_metadata_status": metadata_status,
        "quotation_status": quote_status,
        "recorded_relation": relation if relevance_recorded else None,
        "reviewed_relation": relation if authenticated_human_review else None,
        "reviewer_identity": reviewer_identity,
        "reviewer_user_id": reviewer_user_id if authenticated_human_review else None,
        "scientific_validity": "not_determined",
        "claim_truth": "not_determined",
        "limitations": [
            "Metadata comparison establishes internal consistency of caller-supplied fields only.",
            "Quotation matching establishes text occurrence only, not source authenticity or contextual fidelity.",
            "Relevance receipts bind the review to exact claim and excerpt hashes, but do not authenticate the reviewer.",
            "A caller-supplied reviewer claim is unauthenticated and cannot satisfy human review.",
            "An authenticated user request record proves only that an authenticated account submitted the review; it does not authenticate the source or establish scientific validity.",
            "No claim truth or scientific validity is inferred.",
        ],
    }
