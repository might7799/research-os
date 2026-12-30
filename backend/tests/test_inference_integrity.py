import hashlib

from app.inference_integrity import assess_inference_integrity


def base_inputs():
    decision = {
        "claim_id": 17,
        "evidence_ids": [31],
        "supporting_evidence_ids": [31],
        "conflict_ids": [],
    }
    evidence = {
        31: {
            "id": 31,
            "source_id": "source-31",
            "source_title": "A documented study",
            "excerpt": "A unique source passage.",
            "source_location_status": "available",
            "source_page_start": 4,
            "source_page_end": 4,
            "source_locator": "paragraph-2",
        }
    }
    quote = {
        31: {
            "status": "unique_literal_match_recorded",
            "verification_status": "exact_match",
            "verification_id": 91,
            "attachment_id": 71,
            "exact_offsets": [5],
            "method": "literal_substring",
            "occurrence_count": 1,
            "source_text_truncated": False,
            "source_attachment_sha256": "a" * 64,
            "extracted_text_sha256": "b" * 64,
            "excerpt_sha256": hashlib.sha256(b"A unique source passage.").hexdigest(),
        }
    }
    review = {
        (17, 31): {
            "status": "human_review_recorded",
            "quote_verification_id": 91,
            "source_attachment_sha256": "a" * 64,
            "extracted_text_sha256": "b" * 64,
            "excerpt_sha256": hashlib.sha256(b"A unique source passage.").hexdigest(),
        }
    }
    return decision, evidence, quote, review


def test_conflicting_or_unsupported_claim_is_blocked():
    decision, evidence, quote, review = base_inputs()
    decision["conflict_ids"] = ["conflict-1"]
    result = assess_inference_integrity(decision, evidence, quote, review)
    assert result["integrity_status"] == "blocked"
    assert "conflict_detected" in result["blockers"]
    assert result["scientific_conclusion_permitted"] is False


def test_missing_source_or_passage_locator_fails_closed():
    decision, evidence, quote, review = base_inputs()
    evidence[31]["source_id"] = None
    evidence[31]["source_location_status"] = "missing"
    evidence[31]["source_locator"] = None
    result = assess_inference_integrity(decision, evidence, quote, review)
    assert result["integrity_status"] == "traceability_incomplete"
    assert "source_reference_missing:31" in result["blockers"]
    assert "source_passage_locator_missing:31" in result["blockers"]


def test_excerpt_must_match_a_unique_untruncated_source_quote():
    decision, evidence, quote, review = base_inputs()
    quote[31]["occurrence_count"] = 2
    result = assess_inference_integrity(decision, evidence, quote, review)
    assert result["integrity_status"] == "quotation_unverified"
    assert "unique_current_quote_match_not_established:31" in result["blockers"]


def test_human_review_must_match_the_latest_quote_snapshot():
    decision, evidence, quote, review = base_inputs()
    review[(17, 31)]["excerpt_sha256"] = "d" * 64
    result = assess_inference_integrity(decision, evidence, quote, review)
    assert result["integrity_status"] == "human_review_pending"
    assert "human_relevance_review_stale:31" in result["blockers"]


def test_complete_traceability_still_never_establishes_scientific_truth():
    decision, evidence, quote, review = base_inputs()
    result = assess_inference_integrity(decision, evidence, quote, review)
    assert result["integrity_status"] == "reviewed_scientific_assessment_still_required"
    assert result["scientific_conclusion_permitted"] is False
    assert result["claim_support_established"] is False
    assert "methodological_quality_not_assessed" in result["limitations"]


def test_absent_human_review_remains_pending_even_with_exact_quote():
    decision, evidence, quote, _ = base_inputs()
    result = assess_inference_integrity(decision, evidence, quote, {})
    assert result["integrity_status"] == "human_review_pending"
    assert "current_human_relevance_review_missing:31" in result["blockers"]


def test_changed_excerpt_cannot_reuse_an_old_exact_quote_audit():
    decision, evidence, quote, review = base_inputs()
    evidence[31]["excerpt"] = "A changed evidence excerpt."
    result = assess_inference_integrity(decision, evidence, quote, review)
    assert result["integrity_status"] == "quotation_unverified"
    assert "unique_current_quote_match_not_established:31" in result["blockers"]
