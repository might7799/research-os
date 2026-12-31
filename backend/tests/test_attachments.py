import uuid
from io import BytesIO
from zipfile import ZipFile
from pypdf import PdfWriter

from fastapi.testclient import TestClient

from app.main import app
from app import attachments as attachments_module
from app.database import get_connection

client = TestClient(app)


def _headers():
    suffix = uuid.uuid4().hex[:10]
    registered = client.post(
        "/api/auth/register",
        json={
            "username": f"attach_{suffix}",
            "email": f"{suffix}@example.com",
            "password": "StrongPass123!",
        },
    )
    assert registered.status_code == 201
    return {"Authorization": f"Bearer {registered.json()['token']}"}


def test_attachment_upload_download_list_and_delete():
    headers = _headers()
    payload = b"%PDF-1.7\nminimal test fixture"
    uploaded = client.post(
        "/api/attachments?scope_type=general",
        headers={**headers, "x-file-name": "study.pdf", "Content-Type": "application/pdf"},
        content=payload,
    )
    assert uploaded.status_code == 201
    item = uploaded.json()
    assert item["filename"] == "study.pdf"
    assert item["mime_type"] == "application/pdf"
    assert item["size_bytes"] == len(payload)

    listed = client.get("/api/attachments?scope_type=general", headers=headers)
    assert listed.status_code == 200
    assert [entry["id"] for entry in listed.json()] == [item["id"]]

    downloaded = client.get(f"/api/attachments/{item['id']}", headers=headers)
    assert downloaded.status_code == 200
    assert downloaded.content == payload
    assert downloaded.headers["x-content-type-options"] == "nosniff"
    assert "private" in downloaded.headers["cache-control"]

    deleted = client.delete(f"/api/attachments/{item['id']}", headers=headers)
    assert deleted.status_code == 204
    assert client.get(f"/api/attachments/{item['id']}", headers=headers).status_code == 404


def test_attachment_isolation_and_scope_ownership():
    owner_headers = _headers()
    other_headers = _headers()
    workspace = client.post(
        "/api/workspaces",
        headers=owner_headers,
        json={"title": "Private workspace", "research_question": "Test isolation"},
    )
    workspace_id = workspace.json()["id"]

    denied_scope = client.post(
        f"/api/attachments?scope_type=workspace&scope_id={workspace_id}",
        headers={**other_headers, "x-file-name": "note.txt"},
        content=b"private",
    )
    assert denied_scope.status_code == 404

    uploaded = client.post(
        "/api/attachments?scope_type=workspace&scope_id=" + str(workspace_id),
        headers={**owner_headers, "x-file-name": "note.txt"},
        content=b"private",
    )
    assert uploaded.status_code == 201
    attachment_id = uploaded.json()["id"]
    assert client.get(f"/api/attachments/{attachment_id}", headers=other_headers).status_code == 404
    assert client.delete(f"/api/attachments/{attachment_id}", headers=other_headers).status_code == 404


def test_attachment_rejects_mime_extension_mismatch_and_oversize():
    headers = _headers()
    mismatch = client.post(
        "/api/attachments",
        headers={**headers, "x-file-name": "fake.pdf"},
        content=b"this is plain text, not a PDF",
    )
    assert mismatch.status_code == 415

    oversized = client.post(
        "/api/attachments",
        headers={**headers, "x-file-name": "large.txt"},
        content=b"a" * (2 * 1024 * 1024 + 1),
    )
    assert oversized.status_code == 413



def test_global_attachment_quota_is_enforced(monkeypatch):
    with get_connection() as conn:
        conn.execute("DELETE FROM attachments")
    monkeypatch.setattr(attachments_module, "MAX_TOTAL_STORAGE_BYTES", 5)
    first_headers = _headers()
    second_headers = _headers()
    first = client.post(
        "/api/attachments",
        headers={**first_headers, "x-file-name": "five.txt"},
        content=b"12345",
    )
    assert first.status_code == 201

    blocked = client.post(
        "/api/attachments",
        headers={**second_headers, "x-file-name": "one.txt"},
        content=b"1",
    )
    assert blocked.status_code == 413
    assert "200 MiB safety limit" in blocked.json()["detail"]



def test_capacitor_cors_allows_attachment_filename_header():
    response = client.options(
        "/api/attachments",
        headers={
            "Origin": "capacitor://localhost",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type,x-file-name",
        },
    )
    assert response.status_code == 200
    assert "x-file-name" in response.headers["access-control-allow-headers"].lower()



def test_text_and_docx_extraction_is_local_and_user_scoped():
    headers = _headers()
    text_upload = client.post(
        "/api/attachments",
        headers={**headers, "x-file-name": "notes.txt"},
        content="نص بحثي قابل للاستخراج".encode("utf-8"),
    )
    assert text_upload.status_code == 201
    text_result = client.post(f"/api/attachments/{text_upload.json()['id']}/extract", headers=headers)
    assert text_result.status_code == 200
    assert text_result.json()["text"] == "نص بحثي قابل للاستخراج"
    assert text_result.json()["external_processing"] is False
    assert text_result.json()["method"] == "utf8"

    docx_buffer = BytesIO()
    document_xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p><w:r><w:t>First research paragraph</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Second paragraph</w:t></w:r></w:p></w:body></w:document>'
    )
    with ZipFile(docx_buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document_xml)
    docx_upload = client.post(
        "/api/attachments",
        headers={**headers, "x-file-name": "paper.docx"},
        content=docx_buffer.getvalue(),
    )
    assert docx_upload.status_code == 201
    docx_result = client.post(f"/api/attachments/{docx_upload.json()['id']}/extract", headers=headers)
    assert docx_result.status_code == 200
    assert docx_result.json()["text"] == "First research paragraph\nSecond paragraph"
    assert docx_result.json()["method"] == "docx_xml"

    long_text = "A" * 5000
    long_upload = client.post(
        "/api/attachments",
        headers={**headers, "x-file-name": "long.txt"},
        content=long_text.encode("utf-8"),
    )
    first_chunk = client.post(f"/api/attachments/{long_upload.json()['id']}/extract", headers=headers)
    assert first_chunk.status_code == 200
    assert len(first_chunk.json()["text"]) == 4500
    assert first_chunk.json()["has_more"] is True
    second_chunk = client.post(
        f"/api/attachments/{long_upload.json()['id']}/extract?offset={first_chunk.json()['next_offset']}",
        headers=headers,
    )
    assert second_chunk.status_code == 200
    assert second_chunk.json()["text"] == "A" * 500
    assert second_chunk.json()["has_more"] is False


def test_image_extraction_reports_ocr_unavailable():
    headers = _headers()
    image = client.post(
        "/api/attachments",
        headers={**headers, "x-file-name": "figure.png"},
        content=b"\x89PNG\r\n\x1a\n",
    )
    assert image.status_code == 201
    response = client.post(f"/api/attachments/{image.json()['id']}/extract", headers=headers)
    assert response.status_code == 422
    assert "image OCR is not available" in response.json()["detail"]



def test_pdf_extraction_rejects_scanned_or_empty_text_without_claiming_ocr():
    headers = _headers()
    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.write(buffer)
    uploaded = client.post(
        "/api/attachments",
        headers={**headers, "x-file-name": "blank.pdf"},
        content=buffer.getvalue(),
    )
    assert uploaded.status_code == 201
    response = client.post(f"/api/attachments/{uploaded.json()['id']}/extract", headers=headers)
    assert response.status_code == 422
    assert "scanned PDFs and image OCR are not supported" in response.json()["detail"]



def test_evidence_excerpt_verification_uses_its_owned_source_attachment():
    headers = _headers()
    evidence = client.post(
        "/api/evidence",
        headers=headers,
        json={
            "source_title": "Verification source",
            "url": "https://example.org/verification-source",
            "excerpt": "The intervention improved retention.",
            "evidence_type": "full_text",
            "relation": "supporting",
        },
    )
    assert evidence.status_code == 201
    evidence_id = evidence.json()["id"]

    uploaded = client.post(
        f"/api/attachments?scope_type=evidence&scope_id={evidence_id}",
        headers={**headers, "x-file-name": "source.txt"},
        content=b"Introduction. The intervention improved retention. Conclusion.",
    )
    assert uploaded.status_code == 201

    result = client.post(
        f"/api/attachments/{uploaded.json()['id']}/verify-excerpt",
        headers=headers,
    )
    assert result.status_code == 200
    payload = result.json()
    assert payload["evidence_id"] == evidence_id
    assert payload["verification"]["status"] == "exact_match"
    assert payload["verification"]["method"] == "literal_substring"
    assert payload["source_attachment_sha256"] == uploaded.json()["sha256"]
    assert payload["persisted"] is True
    assert payload["verification_id"] > 0
    history = client.get(
        f"/api/attachments/{uploaded.json()['id']}/verification-history",
        headers=headers,
    )
    assert history.status_code == 200
    assert len(history.json()) == 1
    assert history.json()[0]["id"] == payload["verification_id"]
    assert history.json()[0]["verification_status"] == "exact_match"
    assert history.json()[0]["source_attachment_sha256"] == uploaded.json()["sha256"]
    assert payload["external_processing"] is False
    assert client.delete(
        f"/api/attachments/{uploaded.json()['id']}",
        headers=headers,
    ).status_code == 204
    retained_history = client.get(
        f"/api/attachments/{uploaded.json()['id']}/verification-history",
        headers=headers,
    )
    assert retained_history.status_code == 200
    assert retained_history.json()[0]["id"] == payload["verification_id"]


def test_evidence_excerpt_verification_rejects_unrelated_or_other_users_files():
    owner_headers = _headers()
    other_headers = _headers()
    evidence = client.post(
        "/api/evidence",
        headers=owner_headers,
        json={
            "source_title": "Private verification source",
            "url": "https://example.org/private-verification-source",
            "excerpt": "Private excerpt text.",
            "evidence_type": "full_text",
            "relation": "uncertain",
        },
    )
    evidence_id = evidence.json()["id"]
    uploaded = client.post(
        f"/api/attachments?scope_type=evidence&scope_id={evidence_id}",
        headers={**owner_headers, "x-file-name": "private.txt"},
        content=b"Private excerpt text.",
    )
    attachment_id = uploaded.json()["id"]

    assert client.post(
        f"/api/attachments/{attachment_id}/verify-excerpt",
        headers=other_headers,
    ).status_code == 404
    assert client.get(
        f"/api/attachments/{attachment_id}/verification-history",
        headers=other_headers,
    ).status_code == 404

    general = client.post(
        "/api/attachments",
        headers={**owner_headers, "x-file-name": "general.txt"},
        content=b"Private excerpt text.",
    )
    assert client.post(
        f"/api/attachments/{general.json()['id']}/verify-excerpt",
        headers=owner_headers,
    ).status_code == 404


def test_pdf_synthetic_page_label_cannot_be_verified_as_a_source_quote(monkeypatch):
    class FakePage:
        def __init__(self, text):
            self._text = text
        def extract_text(self):
            return self._text
    class FakeReader:
        is_encrypted = False
        def __init__(self, stream, strict=True):
            self.pages = [FakePage("First page contains ordinary source text."), FakePage("Second page contains a different passage.")]
    monkeypatch.setattr(attachments_module, "PdfReader", FakeReader)
    headers = _headers()
    evidence = client.post("/api/evidence", headers=headers, json={
        "source_title": "PDF page-label regression fixture", "url": "https://example.org/pdf-page-label-fixture",
        "excerpt": "[صفحة 2]", "evidence_type": "full_text", "relation": "uncertain",
    })
    assert evidence.status_code == 201
    uploaded = client.post(
        f"/api/attachments?scope_type=evidence&scope_id={evidence.json()['id']}",
        headers={**headers, "x-file-name": "page-label-fixture.pdf"}, content=b"%PDF-1.4 fake fixture",
    )
    assert uploaded.status_code == 201
    result = client.post(f"/api/attachments/{uploaded.json()['id']}/verify-excerpt", headers=headers)
    assert result.status_code == 200
    assert result.json()["verification"]["status"] == "not_found"
    assert result.json()["verification"]["occurrence_count"] == 0
    assert result.json()["page"] is None


def test_pdf_page_mapping_uses_extracted_text_spans_not_page_marker_text(monkeypatch):
    class FakePage:
        def __init__(self, text):
            self._text = text
        def extract_text(self):
            return self._text
    class FakeReader:
        is_encrypted = False
        def __init__(self, stream, strict=True):
            self.pages = [FakePage("Alpha passage with a spoofed [صفحة 99] marker."), FakePage("Beta passage on the second page.")]
    monkeypatch.setattr(attachments_module, "PdfReader", FakeReader)
    extracted = attachments_module._extract_text("application/pdf", b"%PDF-1.4 fake")
    alpha_offset = extracted["text"].index("Alpha passage")
    beta_offset = extracted["text"].index("Beta passage")
    spoof_offset = extracted["text"].index("[صفحة 99]")
    assert "[صفحة 1]" not in extracted["text"]
    assert "[صفحة 2]" not in extracted["text"]
    assert attachments_module._page_for_offset(extracted["page_spans"], alpha_offset, len("Alpha passage")) == 1
    assert attachments_module._page_for_offset(extracted["page_spans"], beta_offset, len("Beta passage")) == 2
    assert attachments_module._page_for_offset(extracted["page_spans"], spoof_offset, len("[صفحة 99]")) == 1

    cross_page_text = "Last words on page one.\n\nFirst words on page two."
    cross_page_offset = cross_page_text.index("page one.")
    spans = [{"page": 1, "start": 0, "end": len("Last words on page one.")},
             {"page": 2, "start": len("Last words on page one.") + 2, "end": len(cross_page_text)}]
    assert attachments_module._page_for_offset(spans, cross_page_offset, len("page one.\n\nFirst")) is None


def test_pdf_page_verification_reports_actual_page_from_text_span(monkeypatch):
    class FakePage:
        def __init__(self, text):
            self._text = text
        def extract_text(self):
            return self._text
    class FakeReader:
        is_encrypted = False
        def __init__(self, stream, strict=True):
            self.pages = [FakePage("First page content."), FakePage("The quoted passage is on page two.")]
    monkeypatch.setattr(attachments_module, "PdfReader", FakeReader)
    headers = _headers()
    evidence = client.post("/api/evidence", headers=headers, json={
        "source_title": "PDF page span fixture", "url": "https://example.org/page-span",
        "excerpt": "The quoted passage is on page two.", "evidence_type": "full_text", "relation": "uncertain",
    })
    assert evidence.status_code == 201
    uploaded = client.post(
        f"/api/attachments?scope_type=evidence&scope_id={evidence.json()['id']}",
        headers={**headers, "x-file-name": "page-span.pdf"}, content=b"%PDF-1.4 fake fixture",
    )
    assert uploaded.status_code == 201
    result = client.post(f"/api/attachments/{uploaded.json()['id']}/verify-excerpt", headers=headers)
    assert result.status_code == 200
    assert result.json()["verification"]["status"] == "exact_match"
    assert result.json()["page"] == 2
    assert result.json()["page_status"] == "derived_from_pdf_text_span"


def test_pdf_page_spans_are_clipped_when_extracted_text_is_truncated(monkeypatch):
    class FakePage:
        def __init__(self, text):
            self._text = text
        def extract_text(self):
            return self._text
    class FakeReader:
        is_encrypted = False
        def __init__(self, stream, strict=True):
            self.pages = [FakePage("First page has a long body."), FakePage("Second page body.")]
    monkeypatch.setattr(attachments_module, "PdfReader", FakeReader)
    monkeypatch.setattr(attachments_module, "MAX_EXTRACTED_CHARS", 24)
    extracted = attachments_module._extract_text("application/pdf", b"%PDF-1.4 fake")
    assert extracted["truncated"] is True
    assert all(span["end"] <= 24 for span in extracted["page_spans"])
    assert attachments_module._page_for_offset(extracted["page_spans"], 12) == 1
    assert attachments_module._page_for_offset(extracted["page_spans"], 24) is None


def test_truncated_source_match_is_not_reported_as_verified_or_unique(monkeypatch):
    headers = _headers()
    excerpt = "A quote in the retained prefix."
    evidence = client.post("/api/evidence", headers=headers, json={
        "source_title": "Truncated matching source", "url": "https://example.org/truncated-match",
        "excerpt": excerpt, "evidence_type": "full_text", "relation": "uncertain",
    })
    assert evidence.status_code == 201
    monkeypatch.setattr(attachments_module, "MAX_EXTRACTED_CHARS", 48)
    source_text = excerpt + " Additional source text after the retained prefix."
    uploaded = client.post(
        f"/api/attachments?scope_type=evidence&scope_id={evidence.json()['id']}",
        headers={**headers, "x-file-name": "truncated-match.txt"}, content=source_text.encode("utf-8"),
    )
    assert uploaded.status_code == 201
    result = client.post(f"/api/attachments/{uploaded.json()['id']}/verify-excerpt", headers=headers)
    assert result.status_code == 200
    payload = result.json()
    assert payload["verification"]["status"] == "not_verifiable"
    assert payload["verification"]["reason"] == "source_text_truncated"
    assert payload["verification"]["observed_status"] == "exact_match"
    assert payload["verification"]["occurrence_count"] == 1
    assert payload["page"] is None


def test_end_to_end_research_to_verified_excerpt_and_claim_synthesis():
    """Exercise one isolated workflow from research question through source text and synthesis."""
    headers = _headers()
    workspace = client.post(
        "/api/workspaces",
        headers=headers,
        json={
            "title": "End-to-end evidence traceability",
            "research_question": "Does the intervention improve retention?",
            "notes": "Integration fixture; not a real scientific finding.",
        },
    )
    assert workspace.status_code == 201
    workspace_id = workspace.json()["id"]

    claim = client.post(
        "/api/claims",
        headers=headers,
        json={
            "claim_text": "The intervention improved retention.",
            "workspace_id": workspace_id,
        },
    )
    assert claim.status_code == 201
    claim_id = claim.json()["id"]

    excerpt = "The intervention improved retention in the observed sample."
    source_text = (
        "Results\n"
        "The intervention improved retention in the observed sample. "
        "The study did not establish long-term effects.\n"
        "Limitations\n"
        "The sample was limited to one institution."
    )
    evidence = client.post(
        "/api/evidence",
        headers=headers,
        json={
            "source_id": "integration-fixture-retention-001",
            "source_title": "Integration fixture: retention study",
            "authors": ["Test Author"],
            "year": 2026,
            "url": "https://example.org/fixture-retention-study",
            "excerpt": excerpt,
            "source_page_start": 2,
            "source_page_end": 2,
            "source_section": "Results",
            "source_paragraph": 1,
            "source_location_status": "available",
            "source_location_method": "manual",
            "evidence_type": "full_text",
            "relation": "supporting",
            "workspace_id": workspace_id,
        },
    )
    assert evidence.status_code == 201
    evidence_id = evidence.json()["id"]
    assert evidence.json()["source_location_status"] == "available"
    assert evidence.json()["source_location_method"] == "manual"

    linked = client.post(
        f"/api/claims/{claim_id}/evidence",
        headers=headers,
        json={"evidence_id": evidence_id},
    )
    assert linked.status_code == 200
    assert evidence_id in linked.json()["evidence_ids"]

    uploaded = client.post(
        f"/api/attachments?scope_type=evidence&scope_id={evidence_id}",
        headers={**headers, "x-file-name": "retention-source.txt"},
        content=source_text.encode("utf-8"),
    )
    assert uploaded.status_code == 201
    attachment_id = uploaded.json()["id"]

    extracted = client.post(
        f"/api/attachments/{attachment_id}/extract",
        headers=headers,
    )
    assert extracted.status_code == 200
    assert extracted.json()["text"] == source_text
    assert extracted.json()["external_processing"] is False

    verified = client.post(
        f"/api/attachments/{attachment_id}/verify-excerpt",
        headers=headers,
    )
    assert verified.status_code == 200
    verification = verified.json()
    assert verification["evidence_id"] == evidence_id
    assert verification["verification"]["status"] == "exact_match"
    assert verification["verification"]["occurrence_count"] == 1
    assert verification["verification"]["exact_offsets"] == [source_text.index(excerpt)]
    assert verification["source_attachment_sha256"] == uploaded.json()["sha256"]
    assert verification["persisted"] is True
    # A manually entered page locator is not promoted to a verified page by text matching.
    assert verification["page"] is None
    assert verification["page_status"] == "not_verified"

    history = client.get(
        f"/api/attachments/{attachment_id}/verification-history",
        headers=headers,
    )
    assert history.status_code == 200
    assert len(history.json()) == 1
    assert history.json()[0]["verification_status"] == "exact_match"
    assert history.json()[0]["evidence_id"] == evidence_id

    critic = client.get(f"/api/claims/{claim_id}/critic", headers=headers)
    assert critic.status_code == 200
    assert critic.json()["audit_status"] == "supporting_evidence_present"

    workspace_view = client.get(
        f"/api/workspaces/{workspace_id}/view",
        headers=headers,
    )
    assert workspace_view.status_code == 200
    view = workspace_view.json()
    assert view["summary"]["claim_count"] == 1
    assert view["summary"]["evidence_count"] == 1
    stored_evidence = next(item for item in view["evidence"] if item["id"] == evidence_id)
    assert stored_evidence["source_page_start"] == 2
    assert stored_evidence["source_section"] == "Results"
    assert view["claims"][0]["critic"]["audit_status"] == "supporting_evidence_present"

    synthesis = client.get(
        f"/api/workspaces/{workspace_id}/council/synthesis",
        headers=headers,
    )
    assert synthesis.status_code == 200
    result = synthesis.json()
    assert result["overall_status"] == "supporting_relation_recorded"
    assert len(result["claim_syntheses"]) == 1
    claim_result = result["claim_syntheses"][0]
    assert claim_result["decision_status"] == "supporting_relation_recorded"
    assert claim_result["supporting_evidence_ids"] == [evidence_id]
    assert claim_result["source_ids"] == ["integration-fixture-retention-001"]
    assert claim_result["traceability"]["evidence_ids"] == [evidence_id]
    assert "structural_assessment_only" in claim_result["limitations"]
    assert "لا يثبت صحة الادعاء" in claim_result["synthesis_statement"]

    memory = client.get(
        f"/api/workspaces/{workspace_id}/memory",
        headers=headers,
    )
    assert memory.status_code == 200
    assert memory.json()["evidence"][0]["source_section"] == "Results"
    assert memory.json()["claims"][0]["evidence_ids"] == [evidence_id]
