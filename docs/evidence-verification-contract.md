# Conservative evidence verification contract

## Purpose

Research OS separates three questions:

1. **Bibliographic consistency:** do caller-supplied metadata fields agree with a separately supplied reference record?
2. **Quotation occurrence:** does an excerpt occur in text supplied to the local quotation verifier?
3. **Claim relevance:** has a reviewer recorded an assessment of the passage's relationship to the claim?

Passing one check never implies that another check passed.

## Current implementation boundary

The deterministic helpers in `backend/app/evidence_verification.py` compare DOI, title, publication year, and first-author metadata; validate typed relevance records; and combine independent check results.

The metadata result means **internal consistency of caller-supplied inputs only**. The reference record's provenance is not authenticated. A `metadata_consistent` result is not source identity verification, publication authentication, or evidence that the publication exists.

Quotation matching in `backend/app/quote_verification.py` verifies text occurrence only. It does not authenticate the source, prove that the supplied text came from the publication, verify contextual fidelity, or establish scientific support.

## Trust contracts

- Reviewer identity is represented by the `ReviewerIdentity` enum, not a free-form string.
- `unauthenticated_caller_claim` records only what the caller claims. It is never treated as a verified human review.
- `authenticated_session_record` is reserved and deliberately unavailable in this offline-only scope. Attempts to construct it through the local helper are rejected. A future authenticated service must issue it from a verified session and append-only audit record; caller-supplied session IDs are not accepted.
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
- `traceability_checks_passed_not_authentication`: reserved for the case where metadata is internally consistent, one exact quotation occurrence has an original-text offset, and an authenticated reviewer record exists. The current PR cannot produce the authenticated reviewer record, so this status is not currently reachable through the public helper.
- `traceability_incomplete`: at least one objective check failed (including metadata inconsistency or an ambiguous/non-literal quotation), or no relevance assessment was recorded. Human review cannot override these failures.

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

Tests use synthetic metadata and source-text fixtures. They validate deterministic comparison, receipt integrity, and trust-boundary semantics only. They do not demonstrate live DOI resolution, publisher verification, original-publication retrieval, authenticated user sessions, or scientific validity.

## Deferred work

A trusted source-provider adapter and authenticated reviewer session/audit integration are deferred. This PR performs no network retrieval, provider API calls, database changes, or application API wiring. Any future provider adapter must enforce provider allowlists, safe URL handling, bounded response sizes/timeouts, SSRF protections, provenance capture, and explicit unavailable/ambiguous outcomes before it can be enabled.


## Matching resource bounds

Quotation matching counts overlapping occurrences, not only non-overlapping matches. It retains at most two exact offsets while preserving the total occurrence count, because downstream review gates need only distinguish a unique location from ambiguity. Source text and excerpt inputs are limited to 1,000,000 characters by the deterministic verifier. The attachment excerpt-verification endpoint is rate-limited to five requests per ten minutes per client IP by the current process-local limiter; this is a single-replica protection, not a distributed quota.
