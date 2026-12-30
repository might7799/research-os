"""Authenticated, bounded attachment storage for small research files.

Files are stored in the application's existing database; no ephemeral disk or
new paid storage service is required. The deliberately small cap protects the
shared PostgreSQL volume. Extraction/OCR is intentionally not performed here.
"""
import hashlib
import io
import json
import re
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pypdf import PdfReader

from app.database import get_connection, insert_and_get_id
from app.evidence_verification import verify_quotation

MAX_ATTACHMENT_BYTES = 2 * 1024 * 1024
MAX_ACCOUNT_STORAGE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_STORAGE_BYTES = 200 * 1024 * 1024
ALLOWED_SCOPES = {"general", "workspace", "chat", "claim", "evidence", "search"}
ALLOWED_MIME = {
    "image/jpeg", "image/png", "image/gif", "image/webp",
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/plain",
}


def _safe_filename(value: str) -> str:
    value = unicodedata.normalize("NFKC", unquote(value or "attachment"))
    value = value.replace("\\", "/").split("/")[-1]
    value = re.sub(r"[\x00-\x1f\x7f]", "", value).strip(" .")
    value = re.sub(r"[^\w.() \-\u0600-\u06ff]", "_", value, flags=re.UNICODE)
    if not value or value in {".", ".."}:
        value = "attachment"
    return value[:180]


def _detect_type(data: bytes, filename: str) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        detected = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        detected = "image/jpeg"
    elif data.startswith((b"GIF87a", b"GIF89a")):
        detected = "image/gif"
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        detected = "image/webp"
    elif data.startswith(b"%PDF-"):
        detected = "application/pdf"
    elif data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = set(archive.namelist())
                if (len(names) > 200 or "[Content_Types].xml" not in names
                        or "word/document.xml" not in names):
                    raise ValueError("Not a valid DOCX package")
                if any(name.startswith("/") or ".." in name.split("/") for name in names):
                    raise ValueError("Unsafe DOCX package path")
                if sum(item.file_size for item in archive.infolist()) > 10 * 1024 * 1024:
                    raise ValueError("DOCX expands beyond the permitted size")
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            raise ValueError("Invalid DOCX file") from exc
        detected = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError("Unsupported or unrecognized file type") from exc
        if not text or "\\x00" in text or sum(ord(ch) < 9 or 13 < ord(ch) < 32 for ch in text) > max(2, len(text) // 100):
            raise ValueError("Unsupported binary file")
        detected = "text/plain"

    if detected not in ALLOWED_MIME:
        raise ValueError("Unsupported file type")
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    allowed_extensions = {
        "image/jpeg": {"jpg", "jpeg"}, "image/png": {"png"},
        "image/gif": {"gif"}, "image/webp": {"webp"},
        "application/pdf": {"pdf"},
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {"docx"},
        "text/plain": {"txt", "text", "md", "csv"},
    }
    if extension not in allowed_extensions[detected]:
        raise ValueError("File extension does not match its actual content")
    return detected



MAX_EXTRACTED_CHARS = 50_000
MAX_PDF_PAGES = 100
EXTRACTION_CHUNK_CHARS = 4_500


def _extract_text(mime_type: str, data: bytes) -> dict:
    page_spans = []
    if mime_type == "text/plain":
        extracted = data.decode("utf-8-sig")
        method = "utf8"
    elif mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                xml = archive.read("word/document.xml")
            root = ET.fromstring(xml)
            paragraphs = []
            for paragraph in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
                parts = [
                    node.text or ""
                    for node in paragraph.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")
                ]
                if parts:
                    paragraphs.append("".join(parts))
            extracted = "\n".join(paragraphs)
        except (KeyError, ET.ParseError, zipfile.BadZipFile, OSError) as exc:
            raise HTTPException(status_code=422, detail="Unable to extract text from this DOCX file") from exc
        method = "docx_xml"
    elif mime_type == "application/pdf":
        try:
            reader = PdfReader(io.BytesIO(data), strict=True)
            if reader.is_encrypted:
                raise HTTPException(status_code=422, detail="Encrypted PDFs are not supported")
            if len(reader.pages) > MAX_PDF_PAGES:
                raise HTTPException(status_code=413, detail="PDF exceeds the 100-page extraction limit")
            page_text = []
            cursor = 0
            for page_number, page in enumerate(reader.pages, start=1):
                text = (page.extract_text() or "").strip()
                if text:
                    separator = "\n\n" if page_text else ""
                    start = cursor + len(separator)
                    end = start + len(text)
                    page_text.append(separator + text)
                    page_spans.append({"page": page_number, "start": start, "end": end})
                    cursor = end
            # Page labels are metadata, not source content: never inject synthetic
            # markers into the text that the quotation verifier scans.
            extracted = "".join(page_text)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=422, detail="Unable to read text from this PDF") from exc
        method = "pypdf"
    else:
        raise HTTPException(status_code=422, detail="Text extraction is not supported for this file type; image OCR is not available")

    extracted = extracted.strip()
    if not extracted:
        raise HTTPException(status_code=422, detail="No selectable text was found; scanned PDFs and image OCR are not supported")
    if len(extracted) > MAX_EXTRACTED_CHARS:
        extracted = extracted[:MAX_EXTRACTED_CHARS]
        page_spans = [
            {**span, "end": min(span["end"], MAX_EXTRACTED_CHARS)}
            for span in page_spans if span["start"] < MAX_EXTRACTED_CHARS
        ]
        truncated = True
    else:
        truncated = False
    return {"text": extracted, "method": method, "characters": len(extracted), "truncated": truncated, "page_spans": page_spans}


def _page_for_offset(page_spans: list[dict], offset: int) -> int | None:
    """Map a text offset to the PDF page whose extracted content contains it."""
    for span in page_spans:
        if span["start"] <= offset < span["end"]:
            return int(span["page"])
    return None


def ensure_sqlite_attachment_schema() -> None:
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                scope_type TEXT NOT NULL,
                scope_id INTEGER,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                content BLOB NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_attachments_owner_scope ON attachments(user_id, scope_type, scope_id, created_at)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS quote_verification_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                evidence_id INTEGER NOT NULL,
                attachment_id INTEGER NOT NULL,
                source_attachment_sha256 TEXT NOT NULL,
                extracted_text_sha256 TEXT,
                excerpt_sha256 TEXT,
                verification_status TEXT NOT NULL,
                verification_method TEXT NOT NULL,
                occurrence_count INTEGER NOT NULL DEFAULT 0,
                exact_offsets_json TEXT NOT NULL DEFAULT '[]',
                page INTEGER,
                source_text_truncated BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_quote_verification_user_evidence ON quote_verification_audit(user_id, evidence_id, id DESC)")


        conn.execute("""
            CREATE TABLE IF NOT EXISTS evidence_relevance_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                reviewer_user_id INTEGER NOT NULL REFERENCES users(id),
                claim_id INTEGER NOT NULL,
                evidence_id INTEGER NOT NULL,
                attachment_id INTEGER NOT NULL,
                quote_verification_id INTEGER NOT NULL,
                claim_sha256 TEXT NOT NULL,
                excerpt_sha256 TEXT NOT NULL,
                reviewer_identity TEXT NOT NULL CHECK (reviewer_identity = 'authenticated_user_request'),
                source_attachment_sha256 TEXT NOT NULL,
                extracted_text_sha256 TEXT NOT NULL,
                verification_status TEXT NOT NULL CHECK (verification_status = 'exact_match'),
                verification_method TEXT NOT NULL CHECK (verification_method = 'literal_substring'),
                occurrence_count INTEGER NOT NULL CHECK (occurrence_count = 1),
                exact_offsets_json TEXT NOT NULL,
                page INTEGER,
                source_text_truncated BOOLEAN NOT NULL DEFAULT FALSE CHECK (source_text_truncated = FALSE),
                relation TEXT NOT NULL CHECK (relation IN ('supports', 'partially_supports', 'contradicts', 'neutral', 'out_of_scope')),
                rationale TEXT NOT NULL,
                reviewer_auth_method TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_evidence_relevance_review_owner ON evidence_relevance_reviews(user_id, claim_id, evidence_id, id DESC)")


def create_attachments_router(get_current_user):
    router = APIRouter(prefix="/api/attachments", tags=["attachments"])

    def validate_scope(conn, user_id: int, scope_type: str, scope_id: int | None):
        if scope_type not in ALLOWED_SCOPES:
            raise HTTPException(status_code=422, detail="Unsupported attachment scope")
        if scope_type == "general":
            if scope_id is not None:
                raise HTTPException(status_code=422, detail="General attachments cannot have a scope id")
            return
        if scope_id is None:
            raise HTTPException(status_code=422, detail="scope_id is required for this scope")
        tables = {
            "workspace": "research_workspaces",
            "chat": "ai_chat_sessions",
            "claim": "claims",
            "evidence": "evidence",
            "search": "searches",
        }
        row = conn.execute(
            f"SELECT id FROM {tables[scope_type]} WHERE id = ? AND user_id = ?",
            (scope_id, user_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Attachment scope not found")

    @router.post("", status_code=201)
    async def upload_attachment(
        request: Request,
        scope_type: str = "general",
        scope_id: int | None = None,
        user: dict = Depends(get_current_user),
    ):
        declared = request.headers.get("content-length")
        if declared:
            try:
                if int(declared) > MAX_ATTACHMENT_BYTES:
                    raise HTTPException(status_code=413, detail="File exceeds the 2 MiB limit")
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid Content-Length")
        chunks = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_ATTACHMENT_BYTES:
                raise HTTPException(status_code=413, detail="File exceeds the 2 MiB limit")
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            raise HTTPException(status_code=400, detail="Empty files are not allowed")
        filename = _safe_filename(request.headers.get("x-file-name", "attachment.txt"))
        try:
            mime_type = _detect_type(data, filename)
        except ValueError as exc:
            raise HTTPException(status_code=415, detail=str(exc)) from exc
        user_id = int(user["id"])
        digest = hashlib.sha256(data).hexdigest()
        with get_connection() as conn:
            validate_scope(conn, user_id, scope_type, scope_id)
            if getattr(conn, "is_postgresql", False):
                conn.execute("SELECT pg_advisory_xact_lock(?)", (734921680215,))
            used = conn.execute("SELECT COALESCE(SUM(size_bytes), 0) AS total FROM attachments WHERE user_id = ?", (user_id,)).fetchone()["total"]
            if int(used) + len(data) > MAX_ACCOUNT_STORAGE_BYTES:
                raise HTTPException(status_code=413, detail="Your 20 MiB attachment quota is full")
            total_used = conn.execute("SELECT COALESCE(SUM(size_bytes), 0) AS total FROM attachments").fetchone()["total"]
            if int(total_used) + len(data) > MAX_TOTAL_STORAGE_BYTES:
                raise HTTPException(status_code=413, detail="Research OS attachment storage is at its 200 MiB safety limit")
            attachment_id = insert_and_get_id(
                conn,
                """INSERT INTO attachments
                   (user_id, scope_type, scope_id, filename, mime_type, size_bytes, sha256, content)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (user_id, scope_type, scope_id, filename, mime_type, len(data), digest, data),
            )
        return {
            "id": attachment_id, "scope_type": scope_type, "scope_id": scope_id,
            "filename": filename, "mime_type": mime_type, "size_bytes": len(data),
            "sha256": digest,
        }

    @router.get("")
    def list_attachments(
        scope_type: str | None = None,
        scope_id: int | None = None,
        user: dict = Depends(get_current_user),
    ):
        if scope_type is not None and scope_type not in ALLOWED_SCOPES:
            raise HTTPException(status_code=422, detail="Unsupported attachment scope")
        query = """SELECT id, scope_type, scope_id, filename, mime_type,
                          size_bytes, sha256, created_at
                   FROM attachments WHERE user_id = ?"""
        params = [int(user["id"])]
        if scope_type is not None:
            query += " AND scope_type = ?"
            params.append(scope_type)
        if scope_id is not None:
            query += " AND scope_id = ?"
            params.append(scope_id)
        query += " ORDER BY created_at DESC, id DESC"
        with get_connection() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [dict(row) for row in rows]


    @router.post("/{attachment_id}/extract")
    def extract_attachment(attachment_id: int, offset: int = Query(default=0, ge=0, le=MAX_EXTRACTED_CHARS), user: dict = Depends(get_current_user)):
        with get_connection() as conn:
            row = conn.execute(
                "SELECT filename, mime_type, content FROM attachments WHERE id = ? AND user_id = ?",
                (attachment_id, int(user["id"])),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Attachment not found")
        extracted = _extract_text(row["mime_type"], bytes(row["content"]))
        full_text = extracted["text"]
        if offset >= len(full_text):
            raise HTTPException(status_code=416, detail="No more extracted text remains")
        chunk = full_text[offset:offset + EXTRACTION_CHUNK_CHARS]
        next_offset = offset + len(chunk)
        return {
            "attachment_id": attachment_id,
            "filename": row["filename"],
            "mime_type": row["mime_type"],
            "text": chunk,
            "method": extracted["method"],
            "characters": len(chunk),
            "offset": offset,
            "next_offset": next_offset,
            "total_characters": len(full_text),
            "has_more": next_offset < len(full_text),
            "source_truncated": extracted["truncated"],
            "external_processing": False,
        }

    @router.post("/{attachment_id}/verify-excerpt")
    def verify_evidence_excerpt(attachment_id: int, user: dict = Depends(get_current_user)):
        """Compare an evidence excerpt with text extracted from its attached source file."""
        user_id = int(user["id"])
        with get_connection() as conn:
            attachment = conn.execute(
                """SELECT id, scope_id, filename, mime_type, sha256, content
                   FROM attachments
                   WHERE id = ? AND user_id = ? AND scope_type = 'evidence'""",
                (attachment_id, user_id),
            ).fetchone()
            if not attachment:
                raise HTTPException(status_code=404, detail="Evidence attachment not found")
            evidence = conn.execute(
                "SELECT id, excerpt FROM evidence WHERE id = ? AND user_id = ?",
                (attachment["scope_id"], user_id),
            ).fetchone()
        if not evidence:
            raise HTTPException(status_code=404, detail="Linked evidence not found")

        extracted = _extract_text(attachment["mime_type"], bytes(attachment["content"]))
        result = verify_quotation(
            evidence["excerpt"],
            extracted["text"],
            source_truncated=extracted["truncated"],
        )

        page = None
        if attachment["mime_type"] == "application/pdf" and result["status"] == "exact_match" and result["exact_offsets"]:
            page = _page_for_offset(extracted.get("page_spans", []), result["exact_offsets"][0])

        with get_connection() as conn:
            audit_id = insert_and_get_id(
                conn,
                """INSERT INTO quote_verification_audit
                   (user_id, evidence_id, attachment_id, source_attachment_sha256,
                    extracted_text_sha256, excerpt_sha256, verification_status,
                    verification_method, occurrence_count, exact_offsets_json,
                    page, source_text_truncated)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    user_id, evidence["id"], attachment_id, attachment["sha256"],
                    result.get("source_sha256"), result.get("excerpt_sha256"),
                    result["status"], result["method"], result["occurrence_count"],
                    json.dumps(result["exact_offsets"]), page, extracted["truncated"],
                ),
            )
            audit = conn.execute(
                "SELECT created_at FROM quote_verification_audit WHERE id = ? AND user_id = ?",
                (audit_id, user_id),
            ).fetchone()

        return {
            "attachment_id": attachment_id,
            "evidence_id": evidence["id"],
            "filename": attachment["filename"],
            "method": extracted["method"],
            "verification": result,
            "source_attachment_sha256": attachment["sha256"],
            "source_text_truncated": extracted["truncated"],
            "page": page,
            "page_status": "derived_from_pdf_text_span" if page is not None else "not_verified",
            "verification_id": audit_id,
            "verified_at": str(audit["created_at"]) if audit else None,
            "persisted": True,
            "external_processing": False,
        }

    @router.get("/{attachment_id}/verification-history")
    def list_verification_history(attachment_id: int, user: dict = Depends(get_current_user)):
        with get_connection() as conn:
            rows = conn.execute(
                """SELECT id, evidence_id, attachment_id, source_attachment_sha256,
                          extracted_text_sha256, excerpt_sha256, verification_status,
                          verification_method, occurrence_count, exact_offsets_json,
                          page, source_text_truncated, created_at
                   FROM quote_verification_audit
                   WHERE user_id = ? AND attachment_id = ?
                   ORDER BY id DESC LIMIT 50""",
                (int(user["id"]), attachment_id),
            ).fetchall()
            if not rows:
                attachment = conn.execute(
                    "SELECT id FROM attachments WHERE id = ? AND user_id = ? AND scope_type = 'evidence'",
                    (attachment_id, int(user["id"])),
                ).fetchone()
                if not attachment:
                    raise HTTPException(status_code=404, detail="Evidence attachment not found")
        return [
            {
                **{key: row[key] for key in (
                    "id", "evidence_id", "attachment_id", "source_attachment_sha256",
                    "extracted_text_sha256", "excerpt_sha256", "verification_status",
                    "verification_method", "occurrence_count", "page",
                    "created_at"
                )},
                "source_text_truncated": bool(row["source_text_truncated"]),
                "exact_offsets": json.loads(row["exact_offsets_json"] or "[]"),
            }
            for row in rows
        ]

    @router.get("/{attachment_id}")
    def download_attachment(attachment_id: int, user: dict = Depends(get_current_user)):
        with get_connection() as conn:
            row = conn.execute(
                "SELECT filename, mime_type, content FROM attachments WHERE id = ? AND user_id = ?",
                (attachment_id, int(user["id"])),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Attachment not found")
        filename = _safe_filename(row["filename"])
        return Response(
            content=bytes(row["content"]),
            media_type=row["mime_type"],
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )

    @router.delete("/{attachment_id}", status_code=204)
    def delete_attachment(attachment_id: int, user: dict = Depends(get_current_user)):
        with get_connection() as conn:
            cursor = conn.execute(
                "DELETE FROM attachments WHERE id = ? AND user_id = ?",
                (attachment_id, int(user["id"])),
            )
            if cursor.rowcount == 0:
                raise HTTPException(status_code=404, detail="Attachment not found")
        return Response(status_code=204)

    return router
