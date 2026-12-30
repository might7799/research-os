import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.database import get_connection


client = TestClient(app)


def _headers():
    suffix = uuid.uuid4().hex[:10]
    registered = client.post(
        "/api/auth/register",
        json={
            "username": f"review_{suffix}",
            "email": f"{suffix}@example.com",
            "password": "StrongPass123!",
        },
    )
    assert registered.status_code == 201
    return {"Authorization": f"Bearer {registered.json()['token']}"}


def _fixture(source_text: str, excerpt: str, *, link: bool = True):
    headers = _headers()
    claim = client.post(
        "/api/claims",
        headers=headers,
        json={"claim_text": "The intervention improves delayed retention."},
    )
    assert claim.status_code == 201
    evidence = client.post(
        "/api/evidence",
        headers=headers,
        json={
            "source_title": "A test source",
            "url": "https://example.org/source",
            "excerpt": excerpt,
            "evidence_type": "full_text",
            "relation": "uncertain",
        },
    )
    assert evidence.status_code == 201
    claim_id = claim.json()["id"]
    evidence_id = evidence.json()["id"]
    if link:
        linked = client.post(
            f"/api/claims/{claim_id}/evidence",
            headers=headers,
            json={"evidence_id": evidence_id},
        )
        assert linked.status_code == 200
    attachment = client.post(
        f"/api/attachments?scope_type=evidence&scope_id={evidence_id}",
        headers={**headers, "x-file-name": "source.txt"},
        content=source_text.encode("utf-8"),
    )
    assert attachment.status_code == 201
    verification = client.post(
        f"/api/attachments/{attachment.json()['id']}/verify-excerpt",
        headers=headers,
    )
    assert verification.status_code == 200
    return headers, claim_id, evidence_id, attachment.json(), verification.json()


def _review(headers, claim_id, evidence_id, attachment_id):
    return client.post(
        f"/api/claims/{claim_id}/evidence/{evidence_id}/relevance-reviews",
        headers=headers,
        json={
            "attachment_id": attachment_id,
            "relation": "supports",
            "rationale": "The quoted outcome directly addresses the stated retention claim.",
        },
    )


def test_authenticated_relevance_review_requires_exact_unique_complete_source_quote():
    excerpt = "The intervention improved delayed retention scores."
    headers, claim_id, evidence_id, attachment, verification = _fixture(
        f"Introduction. {excerpt} Conclusion.", excerpt
    )
    assert verification["verification"]["status"] == "exact_match"
    assert verification["source_text_truncated"] is False

    response = _review(headers, claim_id, evidence_id, attachment["id"])
    assert response.status_code == 201
    item = response.json()
    assert item["reviewer_identity"] == "authenticated_user_request"
    assert item["reviewer_user_id"] > 0
    assert item["reviewer_auth_method"] == "authenticated_access_token"
    assert item["relation"] == "supports"
    assert item["quote_verification_id"] == verification["verification_id"]
    assert item["occurrence_count"] == 1
    assert item["exact_offsets"] == verification["verification"]["exact_offsets"]
    assert item["source_attachment_sha256"] == attachment["sha256"]
    assert item["claim_sha256"] and item["excerpt_sha256"]
    assert item["source_authenticated"] is False
    assert item["scientific_validity"] == "not_determined"
    assert item["claim_truth"] == "not_determined"
    assert item["automatic_relation_inference"] is False
    with get_connection() as conn:
        evidence_row = conn.execute(
            "SELECT relation FROM evidence WHERE id = ?",
            (evidence_id,),
        ).fetchone()
    assert evidence_row["relation"] == "uncertain"

    history = client.get(
        f"/api/claims/{claim_id}/evidence/{evidence_id}/relevance-reviews",
        headers=headers,
    )
    assert history.status_code == 200
    assert len(history.json()) == 1
    assert history.json()[0]["id"] == item["id"]


def test_relevance_review_rejects_unlinked_claim_evidence_pair():
    excerpt = "The intervention improved delayed retention scores."
    headers, claim_id, evidence_id, attachment, _ = _fixture(
        f"Introduction. {excerpt} Conclusion.", excerpt, link=False
    )
    response = _review(headers, claim_id, evidence_id, attachment["id"])
    assert response.status_code == 409
    assert "linked to the claim" in response.json()["detail"]


def test_relevance_review_rejects_duplicate_quote_occurrences():
    excerpt = "The intervention improved delayed retention scores."
    source = f"{excerpt} Discussion. {excerpt}"
    headers, claim_id, evidence_id, attachment, verification = _fixture(source, excerpt)
    assert verification["verification"]["occurrence_count"] == 2
    response = _review(headers, claim_id, evidence_id, attachment["id"])
    assert response.status_code == 409
    assert "exact quotation match" in response.json()["detail"]


def test_relevance_review_rejects_truncated_source_even_if_excerpt_is_found():
    excerpt = "The intervention improved delayed retention scores."
    source = f"{excerpt} " + ("additional extracted text. " * 2500)
    headers, claim_id, evidence_id, attachment, verification = _fixture(source, excerpt)
    assert verification["source_text_truncated"] is True
    assert verification["verification"]["status"] == "exact_match"
    response = _review(headers, claim_id, evidence_id, attachment["id"])
    assert response.status_code == 409
    assert "truncated source extraction" in response.json()["detail"]


def test_relevance_review_is_tenant_scoped_and_requires_authentication():
    excerpt = "The intervention improved delayed retention scores."
    owner, claim_id, evidence_id, attachment, _ = _fixture(
        f"Introduction. {excerpt} Conclusion.", excerpt
    )
    other = _headers()
    endpoint = f"/api/claims/{claim_id}/evidence/{evidence_id}/relevance-reviews"
    unauthenticated = client.post(
        endpoint,
        json={
            "attachment_id": attachment["id"],
            "relation": "supports",
            "rationale": "The quote addresses the claim in the stated outcome.",
        },
    )
    assert unauthenticated.status_code in {401, 403}
    assert _review(other, claim_id, evidence_id, attachment["id"]).status_code == 404
    assert client.get(endpoint, headers=other).status_code == 404
    assert client.get(endpoint, headers=owner).status_code == 200


def test_relevance_review_rejects_nonexistent_attachment_and_short_rationale():
    excerpt = "The intervention improved delayed retention scores."
    headers, claim_id, evidence_id, attachment, _ = _fixture(
        f"Introduction. {excerpt} Conclusion.", excerpt
    )
    endpoint = f"/api/claims/{claim_id}/evidence/{evidence_id}/relevance-reviews"
    missing_attachment = client.post(
        endpoint, headers=headers,
        json={"attachment_id": attachment["id"] + 100000, "relation": "supports", "rationale": "This rationale is sufficiently long."},
    )
    assert missing_attachment.status_code == 404
    short_rationale = client.post(
        endpoint, headers=headers,
        json={"attachment_id": attachment["id"], "relation": "supports", "rationale": "Too short."},
    )
    assert short_rationale.status_code == 422

def test_review_history_marks_claim_and_excerpt_changes_as_stale():
    excerpt = "The intervention improved delayed retention scores."
    headers, claim_id, evidence_id, attachment, _ = _fixture(
        f"Introduction. {excerpt} Conclusion.", excerpt
    )
    created = _review(headers, claim_id, evidence_id, attachment["id"])
    assert created.status_code == 201

    with get_connection() as conn:
        conn.execute(
            "UPDATE claims SET claim_text = ? WHERE id = ?",
            ("The intervention has no effect on delayed retention.", claim_id),
        )
        conn.execute(
            "UPDATE evidence SET excerpt = ? WHERE id = ?",
            ("The intervention did not improve delayed retention scores.", evidence_id),
        )

    history = client.get(
        f"/api/claims/{claim_id}/evidence/{evidence_id}/relevance-reviews",
        headers=headers,
    )
    assert history.status_code == 200
    item = history.json()[0]
    assert item["id"] == created.json()["id"]
    assert item["snapshot_status"] == "stale"
    assert "claim_changed" in item["snapshot_stale_reasons"]
    assert "evidence_excerpt_changed" in item["snapshot_stale_reasons"]


def test_review_history_marks_deleted_source_attachment_as_stale():
    excerpt = "The intervention improved delayed retention scores."
    headers, claim_id, evidence_id, attachment, _ = _fixture(
        f"Introduction. {excerpt} Conclusion.", excerpt
    )
    created = _review(headers, claim_id, evidence_id, attachment["id"])
    assert created.status_code == 201

    deleted = client.delete(
        f"/api/attachments/{attachment['id']}",
        headers=headers,
    )
    assert deleted.status_code == 204

    history = client.get(
        f"/api/claims/{claim_id}/evidence/{evidence_id}/relevance-reviews",
        headers=headers,
    )
    assert history.status_code == 200
    item = history.json()[0]
    assert item["id"] == created.json()["id"]
    assert item["snapshot_status"] == "stale"
    assert "source_attachment_unavailable" in item["snapshot_stale_reasons"]
    assert "quotation_verification_unavailable" not in item["snapshot_stale_reasons"]
