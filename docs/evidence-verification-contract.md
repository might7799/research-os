# Conservative evidence verification contract

## Purpose

Research OS must keep three questions separate:

1. **Bibliographic consistency:** do the claimed metadata fields agree with a separately supplied reference record?
2. **Quotation occurrence:** does the excerpt occur in extracted text from a traceable source file?
3. **Claim relevance:** has a reviewer explicitly assessed whether the passage supports, partially supports, contradicts, is neutral to, or falls outside the claim?

Passing one check never implies that another check passed.

## Current implementation boundary

The deterministic helpers in backend/app/evidence_verification.py compare DOI, title, publication year, and first-author metadata; validate explicit relevance-review records; and combine independent check results.

The metadata comparison is deliberately named **metadata consistency**, not source authentication. Its reference record is caller-supplied and its provenance is not authenticated by this module. No network retrieval, provider API, DOI resolution, or publisher-site request is performed. A future provider adapter must be separately reviewed and tested before its response can be treated as a trusted reference.

Quotation matching remains separate in backend/app/quote_verification.py. It verifies occurrence in supplied extracted text, not publication authenticity, context, or scientific support.

The relevance helper records a human review or an explicitly labelled automated suggestion. It does not infer semantic relevance from the excerpt. An automated suggestion is not an independent scientific judgment.

## Status semantics

- metadata_consistent: DOI, normalized title, year, and first author agree; source authenticity remains unverified.
- partial_metadata_match: at least two comparable fields agree, but required identity fields are missing.
- metadata_mismatch: one or more comparable fields conflict.
- not_verifiable: insufficient comparable metadata.
- traceability_checks_passed_not_authentication: metadata is consistent, one exact quotation occurrence has a source-text offset, and a human relevance review exists. This is not source authentication or a scientific-validity/truth verdict.
- traceability_incomplete: at least one of those gates did not pass.

## Non-negotiable invariants

- Never infer source authenticity from caller-supplied metadata.
- Never infer quotation presence from the excerpt itself.
- A normalized match without original-text offsets cannot pass the exact-location gate.
- An automated relevance suggestion is not counted as a human review.
- Never infer claim relevance from text matching.
- Never convert a supporting relation into a truth verdict.
- Preserve contradictory and out-of-scope review outcomes.
- Do not mutate evidence relation or claim truth automatically.

## Validation scope

The tests use synthetic, clearly local metadata fixtures and controlled quote-result records. They validate comparison and gate semantics only. They do not demonstrate live DOI resolution, publisher verification, original-publication retrieval, or scientific validity.

## Deferred work

A trusted source-provider adapter and its integration tests are deferred while Issue #42 prohibits automatic source fetching and production changes. Any later adapter must enforce provider allowlists, safe URL handling, bounded response sizes/timeouts, SSRF protections, provenance capture, and explicit unavailable/ambiguous outcomes before it can be enabled.
