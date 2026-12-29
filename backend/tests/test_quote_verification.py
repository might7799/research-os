import pytest
from fastapi.testclient import TestClient

from app.quote_verification import MAX_SOURCE_TEXT_CHARS, verify_excerpt, verify_excerpt_against_source
from app.main import app


def test_exact_unique_excerpt_match():
    result = verify_excerpt("important result", "Intro. important result. Conclusion.")
    assert result["status"] == "matched_exact"
    assert result["match_type"] == "exact"
    assert result["match_start"] == 7
    assert result["match_end"] == 23


def test_whitespace_normalized_match_preserves_original_offsets():
    source = "Intro:\n  A claim\tis here. End."
    excerpt = "A claim is here."
    result = verify_excerpt(excerpt, source)
    assert result["status"] == "matched_whitespace_normalized"
    assert source[result["match_start"]:result["match_end"]] == "A claim\tis here."


def test_missing_excerpt_is_not_verified():
    result = verify_excerpt("The exact claimed sentence.", "A different source passage.")
    assert result["status"] == "not_found"
    assert result["match_start"] is None
    assert result["match_end"] is None


def test_duplicate_exact_and_overlapping_matches_are_ambiguous():
    assert verify_excerpt("same", "same then same")["status"] == "ambiguous"
    assert verify_excerpt("aa", "aaa")["status"] == "ambiguous"


def test_duplicate_whitespace_normalized_matches_are_ambiguous():
    result = verify_excerpt("same sentence", "same\n sentence; same sentence")
    assert result["status"] == "ambiguous"
    assert result["match_type"] == "multiple"


def test_matching_is_case_and_punctuation_sensitive():
    result = verify_excerpt("A result.", "a result")
    assert result["status"] == "not_found"


@pytest.mark.parametrize(
    ("excerpt", "source"),
    [("", "text"), ("text", ""), ("   ", "text"), ("text", "  ")],
)
def test_empty_excerpt_or_source_is_rejected(excerpt, source):
    with pytest.raises(ValueError):
        verify_excerpt(excerpt, source)


def test_source_text_size_limit_is_enforced():
    with pytest.raises(ValueError, match="1,000,000"):
        verify_excerpt("needle", "x" * (MAX_SOURCE_TEXT_CHARS + 1))


def test_authenticated_api_records_hash_only_and_enforces_ownership():
    client = TestClient(app)
    owner = client.post(
        "/api/auth/register",
        json={"username": "quote_owner_test", "email": "quote-owner-test@example.com", "password": "StrongPass123"},
    )
    assert owner.status_code == 201
    owner_headers = {"Authorization": f"Bearer {owner.json()['token']}"}
    other = client.post(
        "/api/auth/register",
        json={"username": "quote_other_test", "email": "quote-other-test@example.com", "password": "StrongPass123"},
    )
    assert other.status_code == 201
    other_headers = {"Authorization": f"Bearer {other.json()['token']}"}

    evidence = client.post(
        "/api/evidence",
        headers=owner_headers,
        json={
            "source_title": "Quote verification source",
            "doi": "10.1234/quote-verification",
            "excerpt": "A verified phrase appears here.",
            "evidence_type": "full_text",
        },
    )
    assert evidence.status_code == 201
    evidence_id = evidence.json()["id"]
    source_text = "Beginning.\nA verified phrase appears here.\nEnd."
    response = client.post(
        f"/api/evidence/{evidence_id}/verify-excerpt",
        headers=owner_headers,
        json={"source_text": source_text},
    )
    assert response.status_code == 201
    result = response.json()
    assert result["status"] == "matched_exact"
    assert result["source_text_origin"] == "user_supplied"
    assert result["source_authenticity_verified"] is False
    assert result["claim_support_assessed"] is False
    assert source_text not in response.text

    history = client.get(
        f"/api/evidence/{evidence_id}/quote-verifications",
        headers=owner_headers,
    )
    assert history.status_code == 200
    assert len(history.json()) == 1
    assert history.json()[0]["source_text_sha256"] == result["source_text_sha256"]

    denied = client.get(
        f"/api/evidence/{evidence_id}/quote-verifications",
        headers=other_headers,
    )
    assert denied.status_code == 404
    denied = client.post(
        f"/api/evidence/{evidence_id}/verify-excerpt",
        headers=other_headers,
        json={"source_text": source_text},
    )
    assert denied.status_code == 404


def test_repetitive_source_stops_after_detecting_ambiguity():
    # A million-character repeated source must not accumulate every match offset.
    result = verify_excerpt("aa", "a" * 500_000)
    assert result["status"] == "ambiguous"
    assert result["match_start"] is None
    assert result["match_end"] is None



def test_canonical_verification_contract_remains_available_for_traceability_gates():
    exact = verify_excerpt_against_source("unique phrase", "Prefix unique phrase suffix")
    assert exact["status"] == "exact_match"
    assert exact["exact_offsets"] == [7]
    assert exact["occurrence_count"] == 1

    normalized = verify_excerpt_against_source("line one line two", "line one\\nline two")
    assert normalized["status"] == "normalized_match"
    assert normalized["exact_offsets"] == []

    repeated = verify_excerpt_against_source("same", "same then same")
    assert repeated["status"] == "exact_match_multiple"
    assert repeated["occurrence_count"] == 2
    assert repeated["exact_offsets"] == []

    missing = verify_excerpt_against_source("absent", "different text")
    assert missing["status"] == "not_found"
    assert missing["exact_offsets"] == []


def test_canonical_verification_contract_reports_unavailable_inputs_conservatively():
    missing_excerpt = verify_excerpt_against_source(" ", "source text")
    assert missing_excerpt["status"] == "not_verifiable"
    assert missing_excerpt["reason"] == "excerpt_missing"

    missing_source = verify_excerpt_against_source("excerpt", None)
    assert missing_source["status"] == "not_verifiable"
    assert missing_source["reason"] == "source_text_unavailable"

    oversized = verify_excerpt_against_source("needle", "x" * (MAX_SOURCE_TEXT_CHARS + 1))
    assert oversized["status"] == "not_verifiable"
    assert oversized["reason"] == "source_text_too_large"
