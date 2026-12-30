"""Authenticated, append-only evidence relevance review records."""
import hashlib
import json
from typing import Any

from fastapi import HTTPException

from app.database import get_connection, insert_and_get_id
from app.evidence_verification import record_authenticated_relevance_assessment


ALLOWED_RELATIONS = {"supports", "partially_supports", "contradicts", "neutral", "out_of_scope"}


def _review_response(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["exact_offsets"] = json.loads(item.pop("exact_offsets_json") or "[]")
    item["source_text_truncated"] = bool(item["source_text_truncated"])
    item["scientific_validity"] = "not_determined"
    item["claim_truth"] = "not_determined"
    item["source_authenticated"] = False
    item["automatic_relation_inference"] = False
    return item


def record_authenticated_relevance_review(
    user_id: int,
    claim_id: int,
    evidence_id: int,
    attachment_id: int,
    relation: str,
    rationale: str,
) -> dict[str, Any]:
    """Record an authenticated user judgment tied to a successful exact quote audit.

    The caller must pass the user identity returned by the authenticated API dependency.
    This function never fetches a source URL and never infers the relation.
    """
    if relation not in ALLOWED_RELATIONS:
        raise HTTPException(status_code=422, detail="Unsupported evidence relevance relation")
    if not isinstance(rationale, str) or not 20 <= len(rationale.strip()) <= 4000:
        raise HTTPException(status_code=422, detail="Review rationale must contain 20–4000 characters")

    with get_connection() as conn:
        claim = conn.execute(
            "SELECT id, claim_text FROM claims WHERE id = ? AND user_id = ?",
            (claim_id, user_id),
        ).fetchone()
        evidence = conn.execute(
            "SELECT id, excerpt FROM evidence WHERE id = ? AND user_id = ?",
            (evidence_id, user_id),
        ).fetchone()
        if not claim or not evidence:
            raise HTTPException(status_code=404, detail="Claim or evidence not found")

        linked = conn.execute(
            "SELECT 1 FROM claim_evidence WHERE claim_id = ? AND evidence_id = ?",
            (claim_id, evidence_id),
        ).fetchone()
        if not linked:
            raise HTTPException(status_code=409, detail="Evidence must be linked to the claim before review")
        if not isinstance(evidence["excerpt"], str) or not evidence["excerpt"].strip():
            raise HTTPException(status_code=409, detail="Evidence has no excerpt to review")

        attachment = conn.execute(
            """SELECT id, sha256 FROM attachments
               WHERE id = ? AND user_id = ? AND scope_type = 'evidence' AND scope_id = ?""",
            (attachment_id, user_id, evidence_id),
        ).fetchone()
        if not attachment:
            raise HTTPException(status_code=404, detail="Evidence source attachment not found")

        verification = conn.execute(
            """SELECT id, source_attachment_sha256, extracted_text_sha256, excerpt_sha256,
                      verification_status, verification_method, occurrence_count,
                      exact_offsets_json, page, source_text_truncated, created_at
               FROM quote_verification_audit
               WHERE user_id = ? AND evidence_id = ? AND attachment_id = ?
               ORDER BY id DESC LIMIT 1""",
            (user_id, evidence_id, attachment_id),
        ).fetchone()
        if not verification:
            raise HTTPException(status_code=409, detail="Verify the excerpt against this attachment before reviewing relevance")

        assessment = record_authenticated_relevance_assessment(
            claim["claim_text"],
            evidence["excerpt"],
            relation,
            rationale.strip(),
            reviewer_user_id=user_id,
        )
        excerpt_sha256 = assessment["excerpt_sha256"]
        if verification["source_attachment_sha256"] != attachment["sha256"]:
            raise HTTPException(status_code=409, detail="Attachment changed after quotation verification")
        if verification["excerpt_sha256"] != excerpt_sha256:
            raise HTTPException(status_code=409, detail="Evidence excerpt changed after quotation verification")
        if verification["verification_status"] != "exact_match":
            raise HTTPException(status_code=409, detail="Only an exact quotation match can proceed to relevance review")
        if verification["verification_method"] != "literal_substring":
            raise HTTPException(status_code=409, detail="A literal source-text match is required")
        if int(verification["occurrence_count"] or 0) != 1:
            raise HTTPException(status_code=409, detail="Quotation must have exactly one occurrence in the extracted source text")
        if bool(verification["source_text_truncated"]):
            raise HTTPException(status_code=409, detail="A truncated source extraction cannot establish a unique quotation location")
        try:
            offsets = json.loads(verification["exact_offsets_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            offsets = []
        if (
            not isinstance(offsets, list)
            or len(offsets) != 1
            or isinstance(offsets[0], bool)
            or not isinstance(offsets[0], int)
            or offsets[0] < 0
        ):
            raise HTTPException(status_code=409, detail="A unique original-text quotation offset is required")
        if not verification["extracted_text_sha256"]:
            raise HTTPException(status_code=409, detail="The extracted source text has no integrity digest")

        review_id = insert_and_get_id(
            conn,
            """INSERT INTO evidence_relevance_reviews
               (user_id, reviewer_user_id, claim_id, evidence_id, attachment_id,
                quote_verification_id, claim_sha256, excerpt_sha256, reviewer_identity,
                source_attachment_sha256, extracted_text_sha256,
                verification_status, verification_method, occurrence_count,
                exact_offsets_json, page, source_text_truncated, relation, rationale,
                reviewer_auth_method)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user_id, user_id, claim_id, evidence_id, attachment_id, verification["id"],
                assessment["claim_sha256"], assessment["excerpt_sha256"],
                assessment["reviewer_identity"], verification["source_attachment_sha256"],
                verification["extracted_text_sha256"], verification["verification_status"],
                verification["verification_method"], verification["occurrence_count"],
                json.dumps(offsets), verification["page"], False, relation, rationale.strip(),
                "authenticated_access_token",
            ),
        )
        row = conn.execute(
            "SELECT * FROM evidence_relevance_reviews WHERE id = ? AND user_id = ?",
            (review_id, user_id),
        ).fetchone()
    return _review_response(row)


def list_authenticated_relevance_reviews(
    user_id: int, claim_id: int, evidence_id: int
) -> list[dict[str, Any]]:
    with get_connection() as conn:
        linked = conn.execute(
            """SELECT 1 FROM claims c
               JOIN evidence e ON e.user_id = c.user_id
               JOIN claim_evidence ce ON ce.claim_id = c.id AND ce.evidence_id = e.id
               WHERE c.id = ? AND e.id = ? AND c.user_id = ? AND e.user_id = ?""",
            (claim_id, evidence_id, user_id, user_id),
        ).fetchone()
        if not linked:
            raise HTTPException(status_code=404, detail="Claim or linked evidence not found")
        rows = conn.execute(
            """SELECT r.*,
                      c.claim_text AS current_claim_text,
                      e.excerpt AS current_excerpt,
                      a.sha256 AS current_attachment_sha256,
                      q.id AS current_verification_id,
                      q.source_attachment_sha256 AS current_verified_attachment_sha256,
                      q.extracted_text_sha256 AS current_extracted_text_sha256,
                      q.excerpt_sha256 AS current_verified_excerpt_sha256,
                      q.verification_status AS current_verification_status,
                      q.verification_method AS current_verification_method,
                      q.occurrence_count AS current_occurrence_count,
                      q.exact_offsets_json AS current_exact_offsets_json,
                      q.page AS current_page,
                      q.source_text_truncated AS current_source_text_truncated
               FROM evidence_relevance_reviews r
               LEFT JOIN claims c ON c.id = r.claim_id AND c.user_id = r.user_id
               LEFT JOIN evidence e ON e.id = r.evidence_id AND e.user_id = r.user_id
               LEFT JOIN attachments a ON a.id = r.attachment_id
                    AND a.user_id = r.user_id
                    AND a.scope_type = 'evidence'
                    AND a.scope_id = r.evidence_id
               LEFT JOIN quote_verification_audit q ON q.id = r.quote_verification_id
                    AND q.user_id = r.user_id
                    AND q.evidence_id = r.evidence_id
                    AND q.attachment_id = r.attachment_id
               WHERE r.user_id = ? AND r.claim_id = ? AND r.evidence_id = ?
               ORDER BY r.id DESC LIMIT 50""",
            (user_id, claim_id, evidence_id),
        ).fetchall()

    reviews = []
    for row in rows:
        item = _review_response(row)
        stale_reasons = []
        if row["current_claim_text"] is None:
            stale_reasons.append("claim_unavailable")
        elif hashlib.sha256(row["current_claim_text"].encode("utf-8")).hexdigest() != row["claim_sha256"]:
            stale_reasons.append("claim_changed")
        if row["current_excerpt"] is None:
            stale_reasons.append("evidence_excerpt_unavailable")
        elif hashlib.sha256(row["current_excerpt"].encode("utf-8")).hexdigest() != row["excerpt_sha256"]:
            stale_reasons.append("evidence_excerpt_changed")
        if row["current_attachment_sha256"] is None:
            stale_reasons.append("source_attachment_unavailable")
        elif row["current_attachment_sha256"] != row["source_attachment_sha256"]:
            stale_reasons.append("source_attachment_changed")
        if row["current_verification_id"] is None:
            stale_reasons.append("quotation_verification_unavailable")
        else:
            if row["current_verified_attachment_sha256"] != row["source_attachment_sha256"]:
                stale_reasons.append("verified_attachment_digest_mismatch")
            if row["current_extracted_text_sha256"] != row["extracted_text_sha256"]:
                stale_reasons.append("extracted_source_digest_mismatch")
            if row["current_verified_excerpt_sha256"] != row["excerpt_sha256"]:
                stale_reasons.append("verified_excerpt_digest_mismatch")
            if row["current_verification_status"] != row["verification_status"]:
                stale_reasons.append("verification_status_changed")
            if row["current_verification_method"] != row["verification_method"]:
                stale_reasons.append("verification_method_changed")
            if int(row["current_occurrence_count"] or 0) != int(row["occurrence_count"] or 0):
                stale_reasons.append("quotation_occurrence_count_changed")
            if row["current_exact_offsets_json"] != row["exact_offsets_json"]:
                stale_reasons.append("quotation_offsets_changed")
            if row["current_page"] != row["page"]:
                stale_reasons.append("quotation_page_changed")
            if bool(row["current_source_text_truncated"]) != bool(row["source_text_truncated"]):
                stale_reasons.append("source_truncation_status_changed")
        item["snapshot_status"] = "stale" if stale_reasons else "current"
        item["snapshot_stale_reasons"] = stale_reasons
        for key in list(item):
            if key.startswith("current_"):
                item.pop(key, None)
        reviews.append(item)
    return reviews
