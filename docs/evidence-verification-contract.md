# Conservative evidence verification contract

## Purpose

Research OS separates three questions:

1. **Bibliographic consistency:** do caller-supplied metadata fields agree with a separately supplied reference record?
2. **Quotation occurrence:** does an excerpt occur in text supplied to the local quotation verifier?
3. **Claim relevance:** has a reviewer recorded an assessment of the passage's relationship to the claim?

Passing one check never implies that another check passed.

## Current implementation boundary

The deterministic helpers in `backend/app/evidence_verification.py` compare DOI, title, publication year, and first-author metadata; validate typed relevance records; and combine independent check results. The authenticated relevance-review API is implemented in `backend/app/evidence_reviews.py` and is exposed under `/api/claims/{claim_id}/evidence/{evidence_id}/relevance-reviews`.

The metadata result means **internal consistency of caller-supplied inputs only**. The reference record's provenance is not authenticated. A `metadata_consistent` result is not source identity verification, publication authentication, or evidence that the publication exists.

Quotation matching in `backend/app/quote_verification.py` verifies text occurrence only. It does not authenticate the source, prove that the supplied text came from the publication, verify contextual fidelity, or establish scientific support.

## Trust contracts

- Reviewer identity is represented by the `ReviewerIdentity` enum, not a free-form string.
- `unauthenticated_caller_claim` records only what the caller claims. It is never treated as a verified human review.
- `authenticated_user_request` can be issued only by trusted server-side code after `get_current_user` validates the request token. The public API accepts no reviewer identity field; it derives reviewer identity from the authenticated account.
- The API records relevance reviews in the append-only `evidence_relevance_reviews` table, bound to the current claim hash, excerpt hash, attachment hash, extracted-text hash, and exact quotation-verification record. The API exposes no update/delete operation for these records.
- The researcher uploads the source attachment from the evidence card (scope `evidence`), runs quotation verification, and can record the relevance judgment only when the latest result is one literal occurrence with a unique offset in a non-truncated extraction.
- Claim-scoped general attachments are not accepted as evidence-source verification inputs; the attachment must be explicitly scoped to the evidence record.
- The evidence card exposes the authenticated review form and a read-only review-history view. Recording a review does not mutate the evidence's original relation field.
- Legacy `reviewer_kind="human"` is explicitly rejected.
- Metadata, quotation, and relevance-assessment results carry process-local HMAC verification receipts. The relevance receipt includes SHA-256 digests of the exact UTF-8 claim and excerpt supplied to the assessment; the evaluator compares both digests with the current claim and verified quotation before exposing the recorded relation. A valid receipt therefore cannot be reused for a different claim or excerpt. These receipts protect the integrity and input binding of local function outputs; they are not user signatures, persistent audit records, or source authentication.
- Receipts are process-local and intentionally do not survive restarts or cross worker processes. No API or database integration is implemented in this PR.

## Status semantics

- `metadata_consistent`: DOI, normalized title, year, and first author agree across the supplied inputs; nothing more.
- `partial_metadata_match`: at least two comparable fields agree, but required fields are missing.
- `metadata_mismatch`: one or more comparable fields conflict.
- `not_verifiable`: insufficient comparable metadata.
- `requires_authenticated_reviewer`: metadata fields are internally consistent, the quotation has exactly one literal occurrence with an original-text offset, and a relevance assessment is bound to the exact claim and quotation; only authenticated reviewer evidence is still missing. This status must not be used when an objective check fails.
- `relevance_assessment_mismatch`: a valid relevance receipt belongs to a different claim or excerpt and is not accepted for the current evidence record.
- `verification_receipt_invalid`: a metadata or quotation result was not issued by the approved local verifier or was modified after issuance. An invalid or malformed relevance result is not exposed as a recorded relation and leaves traceability incomplete.
- `traceability_checks_passed_not_authentication`: used only when metadata is internally consistent, one exact quotation occurrence has an original-text offset, and a valid authenticated-user review receipt exists. This status still does not authenticate the source or establish scientific validity. The API review endpoint records the authenticated relevance judgment but does not claim full traceability when source metadata provenance has not been independently established.
- `traceability_incomplete`: at least one objective check failed (including metadata inconsistency or an ambiguous/non-literal quotation), or no relevance assessment was recorded. Human review cannot override these failures.
- `authenticated_relevance_review_recorded` (API audit record): an authenticated account recorded a relation and rationale after a unique literal quote match against a complete extracted attachment. It is a human judgment record, not a verdict that the evidence is scientifically valid or the claim is true.

No status from this module means source authentication, contextual correctness, scientific validity, or claim truth.

## Non-negotiable invariants

- Never infer source authenticity from caller-supplied metadata.
- Never infer quotation presence from the excerpt itself.
- A normalized match without original-text offsets cannot pass the exact-location gate.
- An unauthenticated caller claim is not a human review.
- The `requires_authenticated_reviewer` status is reachable only after all objective metadata and exact-location checks pass; human review cannot repair an objective failure.
- An automated relevance suggestion is not an independent scientific judgment.
- Never infer claim relevance from text matching.
- Never convert a supporting relation into a truth verdict.
- Preserve contradictory and out-of-scope review outcomes.
- Do not mutate evidence relation or claim truth automatically.

## Validation scope

Tests use synthetic metadata and source-text fixtures with SQLite and PostgreSQL schema paths. They validate deterministic comparison, receipt integrity, tenant ownership, authenticated review recording, exact-quote gates, and trust-boundary semantics. They do not demonstrate live DOI resolution, publisher verification, original-publication retrieval, or scientific validity.

## Deferred work

A trusted source-provider adapter, multi-user reviewer roles, and persistent cryptographic signing keys are deferred. The relevance-review API performs no network retrieval or provider API calls. Its database table is additive and is not deployed to production by this branch. Any future provider adapter must enforce provider allowlists, safe URL handling, bounded response sizes/timeouts, SSRF protections, provenance capture, and explicit unavailable/ambiguous outcomes before it can be enabled.


## PDF page attribution

For PDF attachments, page attribution is derived from extraction-time character spans for each actual PDF page. The verifier maps the unique literal-match offset into those spans. It does not parse page-number marker strings from the extracted document body, so source text that happens to contain a string such as [صفحة 99] cannot spoof the audit page. Page attribution is omitted for ambiguous matches, normalized-only matches, and offsets outside the retained text after truncation.


## Synthesis provenance

Synthesis traceability carries the latest owner-scoped quotation audit for each evidence record, including its audit ID, attachment ID and digest, extracted-text and excerpt digests, verification method, occurrence count, and verified PDF page when available. It also carries the latest authenticated human relevance review for each claim/evidence pair. These are provenance records only: quotation matching does not authenticate the publication, establish contextual fidelity, or prove claim support; a human relevance review does not determine scientific validity or claim truth and does not automatically change the evidence relation.
