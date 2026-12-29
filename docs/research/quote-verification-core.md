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
rather than silently selecting one.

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
outside the application. The result is currently returned for that request only;
it is not persisted as an audit record and does not change the evidence status.
The frontend is not yet integrated.
