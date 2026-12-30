"""Deterministic integrity gate for claim-level evidence synthesis.

This module evaluates traceability and review prerequisites only. It must never
infer scientific validity, source authenticity, contextual fidelity, or claim truth.
"""
from __future__ import annotations

import hashlib
from typing import Any


SCIENTIFIC_LIMITATIONS = [
    "source_authenticity_not_established",
    "contextual_fidelity_not_established",
    "study_independence_not_assessed",
    "methodological_quality_not_assessed",
    "risk_of_bias_not_assessed",
    "evidential_sufficiency_not_established",
    "scientific_validity_not_determined",
    "claim_truth_not_determined",
]


def assess_inference_integrity(
    decision: dict[str, Any],
    evidence_by_id: dict[int, dict[str, Any]],
    quote_verification_by_evidence: dict[int, dict[str, Any]] | None = None,
    human_review_by_claim_evidence: dict[tuple[int, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a fail-closed, explainable integrity status for one claim synthesis."""
    quote_verification_by_evidence = quote_verification_by_evidence or {}
    human_review_by_claim_evidence = human_review_by_claim_evidence or {}
    claim_id = int(decision["claim_id"])
    evidence_ids = sorted({int(value) for value in decision.get("evidence_ids", [])})
    blockers: list[str] = []
    evidence_checks: list[dict[str, Any]] = []

    if not evidence_ids:
        blockers.append("no_linked_evidence")
    if decision.get("conflict_ids"):
        blockers.append("conflict_detected")
    if not decision.get("supporting_evidence_ids"):
        blockers.append("no_recorded_supporting_relation")

    for evidence_id in evidence_ids:
        evidence = evidence_by_id.get(evidence_id)
        if evidence is None:
            evidence_checks.append({
                "evidence_id": evidence_id,
                "status": "blocked",
                "reasons": ["evidence_record_unavailable"],
                "quote_status": "not_checked",
                "human_review_status": "not_reviewed",
            })
            blockers.append(f"evidence_record_unavailable:{evidence_id}")
            continue

        reasons: list[str] = []
        has_source_reference = bool(
            evidence.get("source_id") or evidence.get("doi") or evidence.get("url")
        )
        if not has_source_reference:
            reasons.append("source_reference_missing")

        if not (evidence.get("excerpt") or "").strip():
            reasons.append("excerpt_missing")

        locator_status = evidence.get("locator_status")
        if locator_status is None:
            raw_status = evidence.get("source_location_status") or "missing"
            has_locator = any(
                value is not None and (not isinstance(value, str) or bool(value.strip()))
                for value in (
                    evidence.get("source_page_start"),
                    evidence.get("source_page_end"),
                    evidence.get("source_section"),
                    evidence.get("source_paragraph"),
                    evidence.get("source_locator"),
                )
            )
            locator_status = (
                "locator_not_applicable" if raw_status == "not_applicable"
                else "locator_present" if raw_status == "available" and has_locator
                else "locator_missing"
            )
        if locator_status == "locator_missing":
            reasons.append("source_passage_locator_missing")

        quote = quote_verification_by_evidence.get(evidence_id, {})
        quote_status = quote.get("status") or "not_checked"
        current_excerpt = evidence.get("excerpt")
        excerpt_digest_matches = bool(
            isinstance(current_excerpt, str)
            and current_excerpt.strip()
            and quote.get("excerpt_sha256")
            and hashlib.sha256(current_excerpt.encode("utf-8")).hexdigest() == quote.get("excerpt_sha256")
        )
        quote_is_current_unique_match = (
            quote_status == "unique_literal_match_recorded"
            and excerpt_digest_matches
            and quote.get("verification_status") == "exact_match"
            and quote.get("method") == "literal_substring"
            and int(quote.get("occurrence_count") or 0) == 1
            and quote.get("attachment_id") is not None
            and isinstance(quote.get("exact_offsets"), list)
            and len(quote.get("exact_offsets")) == 1
            and isinstance(quote.get("exact_offsets")[0], int)
            and not isinstance(quote.get("exact_offsets")[0], bool)
            and quote.get("exact_offsets")[0] >= 0
            and not bool(quote.get("source_text_truncated"))
            and bool(quote.get("source_attachment_sha256"))
            and bool(quote.get("extracted_text_sha256"))
            and bool(quote.get("excerpt_sha256"))
        )
        if not quote_is_current_unique_match:
            reasons.append("unique_current_quote_match_not_established")

        review = human_review_by_claim_evidence.get((claim_id, evidence_id), {})
        review_status = review.get("status") or "not_reviewed"
        review_matches_quote = (
            review.get("quote_verification_matches_latest") is True
            or (
                review.get("quote_verification_id") is not None
                and review.get("quote_verification_id") == quote.get("verification_id")
                and review.get("source_attachment_sha256") == quote.get("source_attachment_sha256")
                and review.get("extracted_text_sha256") == quote.get("extracted_text_sha256")
                and review.get("excerpt_sha256") == quote.get("excerpt_sha256")
            )
        )
        current_review = review_status == "human_review_recorded" and review_matches_quote
        if not current_review:
            reasons.append(
                "human_relevance_review_stale"
                if review_status in {
                    "stale",
                    "human_review_recorded_for_prior_verification",
                } or (review_status == "human_review_recorded" and not review_matches_quote)
                else "current_human_relevance_review_missing"
            )

        evidence_checks.append({
            "evidence_id": evidence_id,
            "status": "ready_for_bounded_review" if not reasons else "incomplete",
            "reasons": reasons,
            "source_reference_present": has_source_reference,
            "source_locator_status": locator_status,
            "quote_status": quote_status,
            "quote_match_current_unique": quote_is_current_unique_match,
            "excerpt_digest_matches_quote_audit": excerpt_digest_matches,
            "human_review_status": review_status,
            "human_review_current": current_review,
        })
        blockers.extend(f"{reason}:{evidence_id}" for reason in reasons)

    if not evidence_ids or decision.get("conflict_ids") or not decision.get("supporting_evidence_ids"):
        integrity_status = "blocked"
    elif any(
        reason.startswith(("source_reference_missing", "excerpt_missing", "source_passage_locator_missing",
                           "evidence_record_unavailable"))
        for reason in blockers
    ):
        integrity_status = "traceability_incomplete"
    elif any("unique_current_quote_match_not_established" in reason for reason in blockers):
        integrity_status = "quotation_unverified"
    elif any(
        reason.startswith(("current_human_relevance_review_missing", "human_relevance_review_stale"))
        for reason in blockers
    ):
        integrity_status = "human_review_pending"
    else:
        integrity_status = "reviewed_scientific_assessment_still_required"

    return {
        "integrity_status": integrity_status,
        "decision_scope": "recorded_relations_and_traceability_only",
        "scientific_conclusion_permitted": False,
        "claim_support_established": False,
        "blockers": blockers,
        "evidence_checks": evidence_checks,
        "limitations": list(SCIENTIFIC_LIMITATIONS),
    }
