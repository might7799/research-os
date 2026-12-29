import pytest

from app.evidence_verification import (
    evaluate_evidence_traceability,
    normalize_doi,
    record_relevance_assessment,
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
    claimed = {"title": CLAIMED["title"], "year": 2026}
    reference = {"title": REFERENCE["title"], "year": 2026}

    result = verify_source_metadata(claimed, reference)

    assert result["status"] == "partial_metadata_match"
    assert result["identity_verified"] is False
    assert "doi" in result["missing_fields"]


def test_non_mapping_metadata_is_not_verifiable():
    result = verify_source_metadata(None, REFERENCE)

    assert result["status"] == "not_verifiable"
    assert result["source_authenticated"] is False


@pytest.mark.parametrize("relation", ["supports", "partially_supports", "contradicts", "neutral", "out_of_scope"])
def test_relevance_is_an_explicit_review_record_not_an_inference(relation):
    result = record_relevance_assessment(
        "Guided learning improves transfer.",
        "The intervention improved delayed transfer scores.",
        relation,
        "The reported outcome directly addresses the transfer component.",
    )

    assert result["status"] == "review_recorded"
    assert result["relation"] == relation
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


def test_all_gates_pass_without_claiming_source_authenticity_or_scientific_truth():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = {
        "status": "exact_match",
        "occurrence_count": 1,
        "exact_offsets": [24],
    }
    relevance = record_relevance_assessment(
        "Claim", "Excerpt", "contradicts", "The outcome runs counter to the claim."
    )

    result = evaluate_evidence_traceability(metadata, quote, relevance)

    assert result["traceability_status"] == "traceability_checks_passed_not_authentication"
    assert result["checks"]["metadata_consistent"] is True
    assert result["checks"]["source_authenticated"] is False
    assert result["checks"]["quotation_matches"] is True
    assert result["checks"]["quotation_location_unique"] is True
    assert result["checks"]["relevance_reviewed_by_human"] is True
    assert result["reviewed_relation"] == "contradicts"
    assert result["scientific_validity"] == "not_determined"
    assert result["claim_truth"] == "not_determined"


def test_multiple_quote_occurrences_do_not_pass_unique_location_gate():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = {"status": "exact_match_multiple", "occurrence_count": 2, "exact_offsets": [4, 40]}
    relevance = record_relevance_assessment("Claim", "Excerpt", "supports", "Reviewed.")

    result = evaluate_evidence_traceability(metadata, quote, relevance)

    assert result["traceability_status"] == "traceability_incomplete"
    assert result["checks"]["quotation_matches"] is True
    assert result["checks"]["quotation_location_unique"] is False


def test_normalized_match_is_not_reported_as_exact_offset_verified():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = {"status": "normalized_match", "occurrence_count": 1, "exact_offsets": []}
    relevance = record_relevance_assessment("Claim", "Excerpt", "supports", "Reviewed.")

    result = evaluate_evidence_traceability(metadata, quote, relevance)

    assert result["checks"]["quotation_matches"] is True
    assert result["checks"]["quotation_occurrence_unique"] is True
    assert result["checks"]["quotation_location_unique"] is False
    assert result["checks"]["exact_offsets_available"] is False
    assert result["traceability_status"] == "traceability_incomplete"


def test_metadata_mismatch_blocks_complete_traceability_even_when_quote_matches():
    wrong_reference = dict(REFERENCE, title="Different title")
    metadata = verify_source_metadata(CLAIMED, wrong_reference)
    quote = {"status": "exact_match", "occurrence_count": 1, "exact_offsets": [0]}
    relevance = record_relevance_assessment("Claim", "Excerpt", "supports", "Reviewed.")

    result = evaluate_evidence_traceability(metadata, quote, relevance)

    assert result["traceability_status"] == "traceability_incomplete"
    assert result["checks"]["metadata_consistent"] is False
    assert result["checks"]["quotation_matches"] is True



def test_automated_suggestion_is_not_counted_as_human_relevance_review():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = {"status": "exact_match", "occurrence_count": 1, "exact_offsets": [0]}
    suggestion = record_relevance_assessment(
        "Claim", "Excerpt", "supports", "Machine-generated suggestion.",
        reviewer_kind="automated_suggestion",
    )

    result = evaluate_evidence_traceability(metadata, quote, suggestion)

    assert result["checks"]["relevance_recorded"] is True
    assert result["checks"]["relevance_reviewed_by_human"] is False
    assert result["reviewed_relation"] is None
    assert result["recorded_relation"] == "supports"
    assert result["traceability_status"] == "traceability_incomplete"


def test_exact_match_without_offsets_does_not_pass_location_gate():
    metadata = verify_source_metadata(CLAIMED, REFERENCE)
    quote = {"status": "exact_match", "occurrence_count": 1, "exact_offsets": []}
    relevance = record_relevance_assessment("Claim", "Excerpt", "supports", "Human reviewed.")

    result = evaluate_evidence_traceability(metadata, quote, relevance)

    assert result["checks"]["quotation_matches"] is True
    assert result["checks"]["quotation_occurrence_unique"] is True
    assert result["checks"]["quotation_location_unique"] is False
    assert result["traceability_status"] == "traceability_incomplete"
