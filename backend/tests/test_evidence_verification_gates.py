import pytest

from app.evidence_verification import (
    ReviewerIdentity,
    evaluate_evidence_traceability,
    normalize_doi,
    record_relevance_assessment,
    record_authenticated_relevance_assessment,
    verify_quotation,
    verify_source_metadata,
)

CLAIMED = {
    "doi": "https://doi.org/10.1234/Research.2026.01",
    "title": "Effects of spaced learning on retention.",
    "authors": ["A. Researcher", "B. Scientist"],
    "year": 2026,
}
REFERENCE = {
    "doi": "10.1234/research.2026.01",
    "title": "Effects of spaced learning on retention",
    "authors": ["A. Researcher"],
    "year": 2026,
}


def reviewed(
    identity=ReviewerIdentity.UNAUTHENTICATED_CALLER_CLAIM,
    claim="Claim",
    excerpt="Excerpt",
):
    return record_relevance_assessment(
        claim, excerpt, "supports", "The passage addresses the claim.",
        reviewer_identity=identity,
    )


def test_doi_normalization_accepts_valid_identifier_forms_only():
    assert normalize_doi("https://doi.org/10.1234/ABC.1") == "10.1234/abc.1"
    assert normalize_doi("doi:10.1234/ABC.1") == "10.1234/abc.1"
    assert normalize_doi("https://example.org/article") is None


def test_matching_metadata_is_consistent_but_never_authenticated():
    result = verify_source_metadata(CLAIMED, REFERENCE)
    assert result["status"] == "metadata_consistent"
    assert set(result["matched_fields"]) == {"doi", "title", "year", "first_author"}
    assert result["identity_verified"] is False
    assert result["source_authenticated"] is False
    assert result["provenance_status"] == "caller_supplied_unverified"
    assert result["verification_token"]


@pytest.mark.parametrize(
    ("field", "changed", "expected_field"),
    [
        ("doi", "10.1234/other.2", "doi"),
        ("title", "A different publication title", "title"),
        ("year", 2025, "year"),
        ("authors", ["Different Author"], "first_author"),
    ],
)
def test_any_explicit_bibliographic_conflict_prevents_consistency(field, changed, expected_field):
    reference = dict(REFERENCE)
    reference[field] = changed
    result = verify_source_metadata(CLAIMED, reference)
    assert result["status"] == "metadata_mismatch"
    assert result["identity_verified"] is False
    assert expected_field in result["mismatched_fields"]


def test_incomplete_metadata_never_becomes_verified():
    result = verify_source_metadata(
        {"title": CLAIMED["title"], "year": 2026},
        {"title": REFERENCE["title"], "year": 2026},
    )
    assert result["status"] == "partial_metadata_match"
    assert result["identity_verified"] is False
    assert "doi" in result["missing_fields"]


def test_non_mapping_metadata_is_not_verifiable():
    result = verify_source_metadata(None, REFERENCE)
    assert result["status"] == "not_verifiable"
    assert result["source_authenticated"] is False


@pytest.mark.parametrize("relation", ["supports", "partially_supports", "contradicts", "neutral", "out_of_scope"])
def test_relevance_is_an_explicit_unauthenticated_caller_record(relation):
    result = record_relevance_assessment(
        "Guided learning improves transfer.",
        "The intervention improved delayed transfer scores.",
        relation,
        "The reported outcome directly addresses the transfer component.",
    )
    assert result["status"] == "review_recorded"
    assert result["relation"] == relation
    assert result["claim_sha256"]
    assert result["excerpt_sha256"]
    assert result["reviewer_identity"] == "unauthenticated_caller_claim"
    assert result["automatic_relation_inference"] is False
    assert result["scientific_validity"] == "not_determined"
    assert result["claim_truth"] == "not_determined"


def test_unassessed_relation_is_allowed_but_not_counted_as_reviewed():
    result = record_relevance_assessment("Claim", "Excerpt", "unassessed", None)
    assert result["status"] == "not_assessed"


@pytest.mark.parametrize(
    ("claim", "excerpt", "relation", "rationale", "error"),
    [
        ("", "Excerpt", "supports", "Reason", "claim_required"),
        ("Claim", "", "supports", "Reason", "excerpt_required"),
        ("Claim", "Excerpt", "supports", " ", "rationale_required"),
        ("Claim", "Excerpt", "invented", "Reason", "unsupported_relation"),
    ],
)
def test_invalid_review_records_are_rejected(claim, excerpt, relation, rationale, error):
    with pytest.raises(ValueError, match=error):
        record_relevance_assessment(claim, excerpt, relation, rationale)


def test_legacy_human_string_is_rejected_as_unauthenticated_claim():
    with pytest.raises(ValueError, match="unauthenticated_human_reviewer_claim"):
        record_relevance_assessment(
            "Claim", "Excerpt", "supports", "Reviewed.",
            reviewer_kind="human",
        )


def test_authenticated_session_contract_is_reserved_and_cannot_be_caller_issued():
    with pytest.raises(ValueError, match="authenticated_session_record_reserved"):
        reviewed(ReviewerIdentity.AUTHENTICATED_SESSION_RECORD)


def test_caller_cannot_supply_session_id_to_claim_authentication():
    with pytest.raises(ValueError, match="reviewer_session_id_cannot_be_caller_supplied"):
        record_relevance_assessment(
            "Claim", "Excerpt", "supports", "Reviewed.",
            reviewer_session_id="invented-session",
        )


def test_quote_receipt_is_issued_by_approved_verifier():
    quote = verify_quotation("matching excerpt", "A source with matching excerpt.")
    assert quote["status"] == "exact_match"
    assert quote["occurrence_count"] == 1
    assert quote["exact_offsets"] == [14]
    assert quote["verification_token"]


def test_truncated_source_negative_match_is_inconclusive_and_receipted():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    excerpt = "excerpt beyond extraction limit"
    quote = verify_quotation(excerpt, "bounded source text", source_truncated=True)
    relevance = record_relevance_assessment(
        "Claim", excerpt, "supports", "The passage addresses the claim."
    )
    result = evaluate_evidence_traceability(metadata, quote, relevance, claim="Claim")

    assert quote["status"] == "not_verifiable"
    assert quote["reason"] == "source_text_truncated"
    assert result["checks"]["quotation_receipt_valid"] is True
    assert result["checks"]["quotation_matches"] is False
    assert result["checks"]["relevance_assessment_bound_to_quotation"] is True
    assert result["checks"]["objective_traceability_checks_passed"] is False
    assert result["traceability_status"] == "traceability_incomplete"


def test_all_local_checks_pass_but_unauthenticated_human_claim_requires_reviewer():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    excerpt = "The outcome contradicts the claim."
    quote = verify_quotation(excerpt, f"Text. {excerpt} More text.")
    relevance = record_relevance_assessment(
        "Claim", excerpt, "contradicts", "The outcome runs counter to the claim."
    )
    result = evaluate_evidence_traceability(metadata, quote, relevance, claim="Claim")
    assert result["traceability_status"] == "requires_authenticated_reviewer"
    assert result["checks"]["metadata_consistent"] is True
    assert result["checks"]["source_authenticated"] is False
    assert result["checks"]["quotation_matches"] is True
    assert result["checks"]["quotation_location_unique"] is True
    assert result["checks"]["relevance_assessment_bound_to_claim"] is True
    assert result["checks"]["relevance_assessment_bound_to_quotation"] is True
    assert result["checks"]["relevance_reviewed_by_authenticated_session"] is False
    assert result["reviewed_relation"] is None
    assert result["recorded_relation"] == "contradicts"
    assert result["scientific_validity"] == "not_determined"
    assert result["claim_truth"] == "not_determined"


def test_authenticated_user_review_receipt_passes_only_after_objective_gates():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    excerpt = "The outcome contradicts the claim."
    quote = verify_quotation(excerpt, f"Text. {excerpt} More text.")
    relevance = record_authenticated_relevance_assessment(
        "Claim",
        excerpt,
        "contradicts",
        "The measured outcome directly conflicts with the stated claim.",
        reviewer_user_id=42,
    )
    result = evaluate_evidence_traceability(metadata, quote, relevance, claim="Claim")

    assert result["traceability_status"] == "traceability_checks_passed_not_authentication"
    assert result["reviewer_identity"] == "authenticated_user_request"
    assert result["reviewer_user_id"] == 42
    assert result["checks"]["relevance_reviewed_by_authenticated_user"] is True
    assert result["checks"]["relevance_reviewed_by_authenticated_session"] is False
    assert result["checks"]["source_authenticated"] is False
    assert result["reviewed_relation"] == "contradicts"
    assert result["scientific_validity"] == "not_determined"
    assert result["claim_truth"] == "not_determined"


def test_public_relevance_helper_cannot_claim_authenticated_user_identity():
    with pytest.raises(ValueError, match="authenticated_user_request_reserved"):
        record_relevance_assessment(
            "Claim",
            "Excerpt",
            "supports",
            "The passage addresses the claim.",
            reviewer_identity=ReviewerIdentity.AUTHENTICATED_USER_REQUEST,
        )


def test_authenticated_review_rejects_short_rationale():
    with pytest.raises(ValueError, match="rationale_must_contain_20_to_4000_characters"):
        record_authenticated_relevance_assessment(
            "Claim", "Excerpt", "supports", "short", reviewer_user_id=42
        )


def test_authenticated_review_rejects_invalid_user_identity():
    with pytest.raises(ValueError, match="authenticated_reviewer_user_id_required"):
        record_authenticated_relevance_assessment(
            "Claim", "Excerpt", "supports", "The passage addresses the claim.", reviewer_user_id=True
        )


def test_relevance_receipt_cannot_be_reused_for_a_different_claim():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = verify_quotation("Excerpt", "Prefix Excerpt suffix")
    relevance = record_relevance_assessment(
        "A different claim", "Excerpt", "supports", "The passage addresses the claim."
    )
    result = evaluate_evidence_traceability(metadata, quote, relevance, claim="Claim")
    assert result["traceability_status"] == "relevance_assessment_mismatch"
    assert result["checks"]["relevance_assessment_bound_to_claim"] is False
    assert result["checks"]["relevance_assessment_bound_to_quotation"] is True
    assert result["checks"]["relevance_recorded"] is False
    assert result["recorded_relation"] is None


def test_relevance_receipt_cannot_be_reused_for_a_different_excerpt():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = verify_quotation("Excerpt", "Prefix Excerpt suffix")
    relevance = record_relevance_assessment(
        "Claim", "A different excerpt", "supports", "The passage addresses the claim."
    )
    result = evaluate_evidence_traceability(metadata, quote, relevance, claim="Claim")
    assert result["traceability_status"] == "relevance_assessment_mismatch"
    assert result["checks"]["relevance_assessment_bound_to_claim"] is True
    assert result["checks"]["relevance_assessment_bound_to_quotation"] is False
    assert result["checks"]["relevance_recorded"] is False
    assert result["recorded_relation"] is None


def test_malformed_relevance_result_does_not_raise_or_create_a_relation():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = verify_quotation("Excerpt", "Prefix Excerpt suffix")
    result = evaluate_evidence_traceability(metadata, quote, [], claim="Claim")
    assert result["traceability_status"] == "traceability_incomplete"
    assert result["checks"]["review_receipt_valid"] is False
    assert result["checks"]["relevance_recorded"] is False
    assert result["recorded_relation"] is None


def test_forged_human_payload_cannot_pass_reviewer_gate():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = verify_quotation("Excerpt", "Prefix Excerpt suffix")
    forged = {
        "relation": "supports",
        "reviewer_identity": "authenticated_session_record",
        "reviewer_session_id": "forged-session",
    }
    result = evaluate_evidence_traceability(metadata, quote, forged, claim="Claim")
    assert result["traceability_status"] == "traceability_incomplete"
    assert result["checks"]["review_receipt_valid"] is False
    assert result["checks"]["relevance_reviewed_by_authenticated_session"] is False
    assert result["recorded_relation"] is None


def test_injected_metadata_result_without_issued_receipt_is_rejected():
    quote = verify_quotation("Excerpt", "Prefix Excerpt suffix")
    forged_metadata = {
        "status": "metadata_consistent",
        "verification_token": "made-up-token",
    }
    result = evaluate_evidence_traceability(forged_metadata, quote, reviewed(), claim="Claim")
    assert result["traceability_status"] == "verification_receipt_invalid"
    assert result["checks"]["metadata_receipt_valid"] is False


def test_modified_metadata_result_invalidates_receipt():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    metadata["status"] = "metadata_consistent"
    metadata["source_authenticated"] = True
    quote = verify_quotation("Excerpt", "Prefix Excerpt suffix")
    result = evaluate_evidence_traceability(metadata, quote, reviewed(), claim="Claim")
    assert result["traceability_status"] == "verification_receipt_invalid"


def test_injected_quote_result_without_issued_receipt_is_rejected():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    forged_quote = {
        "status": "exact_match",
        "occurrence_count": 1,
        "exact_offsets": [0],
        "verification_token": "fake",
    }
    result = evaluate_evidence_traceability(metadata, forged_quote, reviewed(), claim="Claim")
    assert result["traceability_status"] == "verification_receipt_invalid"
    assert result["checks"]["quotation_receipt_valid"] is False


def test_modified_quote_offsets_invalidate_receipt():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = verify_quotation("Excerpt", "Prefix Excerpt suffix")
    quote["exact_offsets"] = [999]
    result = evaluate_evidence_traceability(metadata, quote, reviewed(), claim="Claim")
    assert result["traceability_status"] == "verification_receipt_invalid"


def test_multiple_quote_occurrences_do_not_pass_unique_location_gate():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = verify_quotation("Excerpt", "Excerpt occurs twice. Excerpt occurs twice.")
    result = evaluate_evidence_traceability(metadata, quote, reviewed(), claim="Claim")
    assert result["traceability_status"] == "traceability_incomplete"
    assert result["checks"]["quotation_matches"] is True
    assert result["checks"]["quotation_location_unique"] is False
    assert result["checks"]["objective_traceability_checks_passed"] is False


def test_normalized_match_is_not_reported_as_exact_offset_verified():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = verify_quotation("line one line two", "line one\nline two")
    result = evaluate_evidence_traceability(
        metadata, quote, reviewed(excerpt="line one line two"), claim="Claim"
    )
    assert result["checks"]["quotation_matches"] is True
    assert result["checks"]["quotation_occurrence_unique"] is True
    assert result["checks"]["quotation_location_unique"] is False
    assert result["checks"]["exact_offsets_available"] is False
    assert result["checks"]["objective_traceability_checks_passed"] is False
    assert result["traceability_status"] == "traceability_incomplete"


def test_metadata_mismatch_blocks_complete_traceability_even_when_quote_matches():
    metadata = verify_source_metadata(CLAIMED, dict(REFERENCE, title="Different title"))
    quote = verify_quotation("Excerpt", "Prefix Excerpt suffix")
    result = evaluate_evidence_traceability(metadata, quote, reviewed(), claim="Claim")
    assert result["traceability_status"] == "traceability_incomplete"
    assert result["checks"]["metadata_consistent"] is False
    assert result["checks"]["quotation_matches"] is True
    assert result["checks"]["objective_traceability_checks_passed"] is False


def test_missing_quotation_cannot_be_resolved_by_requesting_human_review():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = verify_quotation("Absent excerpt", "The supplied source contains other text.")
    relevance = record_relevance_assessment(
        "Claim", "Absent excerpt", "supports", "The excerpt is said to support the claim."
    )
    result = evaluate_evidence_traceability(metadata, quote, relevance, claim="Claim")

    assert result["traceability_status"] == "traceability_incomplete"
    assert result["checks"]["metadata_consistent"] is True
    assert result["checks"]["quotation_matches"] is False
    assert result["checks"]["objective_traceability_checks_passed"] is False
    assert result["checks"]["relevance_reviewed_by_authenticated_session"] is False


def test_automated_suggestion_is_not_counted_as_human_relevance_review():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = verify_quotation("Excerpt", "Prefix Excerpt suffix")
    suggestion = reviewed(ReviewerIdentity.AUTOMATED_SUGGESTION)
    result = evaluate_evidence_traceability(metadata, quote, suggestion, claim="Claim")
    assert result["checks"]["relevance_recorded"] is True
    assert result["checks"]["relevance_reviewed_by_authenticated_session"] is False
    assert result["reviewed_relation"] is None
    assert result["recorded_relation"] == "supports"
    assert result["traceability_status"] == "requires_authenticated_reviewer"


def test_invalid_receipt_result_type_is_rejected():
    result = evaluate_evidence_traceability([], {}, {}, claim="Claim")
    assert result["traceability_status"] == "verification_receipt_invalid"
