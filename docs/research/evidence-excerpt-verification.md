# Evidence excerpt verification

## Scope

Research OS can compare an evidence record's stored `excerpt` with text explicitly supplied by the authenticated user. It does not fetch a DOI, URL, publisher page, or PDF. No remote URL is opened, so this endpoint does not add an SSRF-capable fetch path.

## API

- `POST /api/evidence/{evidence_id}/verify-excerpt`
  - Authenticated request body: `{"source_text":"..."}`.
  - The supplied text is limited to 1,000,000 characters.
  - The API compares the evidence excerpt case-sensitively, first as an exact substring and then after collapsing whitespace only.
  - Results: `matched_exact`, `matched_whitespace_normalized`, `not_found`, or `ambiguous`.
  - Match offsets are zero-based, end-exclusive offsets into the submitted source text. For whitespace-normalized matches, offsets identify the original substring including its internal whitespace.
- `GET /api/evidence/{evidence_id}/quote-verifications`
  - Returns up to the latest 50 audit records for the evidence owned by the authenticated user.

## Audit and privacy

Each check stores the evidence/user IDs, SHA-256 hashes of the submitted source text and excerpt, result, match type, offsets, method version, and timestamp. The submitted source text itself is not stored. Audit records are append-only through this API.

## Scientific interpretation and limitations

A successful result establishes only that the stored excerpt occurs uniquely in the text submitted by the user, under the stated matching rule. It does not establish:

- that the submitted text is the authentic publisher/source text;
- that the supplied text is complete or from the cited edition;
- that the recorded page/section locator is correct;
- that the excerpt is accurately transcribed from the original document;
- that the source supports, contradicts, or otherwise justifies the linked claim.

The comparison is deterministic and case-sensitive. It does not normalize punctuation, diacritics, ligatures, OCR errors, or Arabic orthographic variants. OCR noise may therefore cause a false negative. Repeated occurrences are marked ambiguous rather than selecting one arbitrarily.

The authenticated endpoint is exposed through a researcher-facing paste interface on linked evidence cards. Requests are limited to five verification attempts per client IP in a ten-minute window. The limiter is process-local, consistent with the current single-replica deployment; it must move to shared storage before horizontal scaling. Automatic extraction from attached PDFs and OCR are not implemented. No automatic source download is performed.
