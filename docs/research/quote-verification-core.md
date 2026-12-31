# Conservative quotation verification core

## What this component does

The deterministic core compares a supplied quotation with separately supplied
source text. It reports one of:

- `exact_match` / `exact_match_multiple`: literal substring occurrence.
- `normalized_match` / `normalized_match_multiple`: occurrence after Unicode NFC
  normalization and whitespace collapsing only.
- `not_found`: no occurrence under either matching rule.
- `not_verifiable`: quotation or source text is unavailable.

It records SHA-256 fingerprints for the supplied source text and quotation.
Offsets are returned only for literal matches. Multiple occurrences are surfaced
rather than silently selecting one. If extraction is truncated, the endpoint reports
`not_verifiable` even when a match was observed in the retained prefix, because the
unseen remainder could contain additional occurrences.

## What it does not prove

A match does not authenticate the source, prove that the supplied source text
came from the cited publication, verify a page or paragraph locator, establish
that the quotation is complete or contextually faithful, or show that the passage
supports the linked claim. It is a text-occurrence check only.

The caller must supply source text obtained independently from the original
source or a traceable extraction. Supplying the quotation itself as source text
invalidates the check.

## Integration boundary

The primitive is exposed through an authenticated endpoint for files attached
with scope_type=evidence. The endpoint reads the excerpt from the linked evidence
record and compares it with locally extracted text from that user's attachment.
It does not accept arbitrary source text from the request and does not send files
outside the application. Each verification appends an audit row containing the verification outcome, method,
source attachment fingerprint, extracted-text and excerpt fingerprints, occurrence
count, exact offsets, verified PDF page number derived from source-text spans, truncation flag, and timestamp.
For PDF files, page attribution is mapped from extraction-time character spans for
each actual page. Synthetic page labels are never inserted into source text, so they
cannot create false quotation matches. A page-like string that genuinely occurs in
the PDF remains source content. Truncated extraction never receives a verified
quotation status or a page attribution.

The audit history is available through the authenticated
`GET /api/attachments/{attachment_id}/verification-history` endpoint. The evidence
status itself is not changed. The evidence attachment UI exposes the verification
action and displays the audit receipt.
