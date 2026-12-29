# External-agent collaboration v1 — manual bridge

## Status

This is the first no-cost vertical slice of the external-agent collaboration room. It supports prompt export and researcher-mediated response import. It does **not** call Gemini, OpenAI, Anthropic, or any other provider API. It does call the Research OS API to persist the manually imported response.

## User workflow

1. Open a task in the internal collaboration room.
2. Generate and copy a bounded research brief for an external agent.
3. Submit that brief through the external platform using the researcher's own access.
4. Paste the returned response into the room with the provider label, agent label, optional model label, role, and source references.
5. Review the imported response and its references before reusing any content in the evidence ledger.

## API contract

`POST /api/agent-tasks/{task_id}/external-responses` accepts:

- `provider`: researcher-declared provider label (1–80 characters).
- `agent_name`: researcher-declared agent label (1–120 characters).
- `model`: optional researcher-declared model label (up to 120 characters).
- `role`: `research`, `methodological_review`, `adversarial_review`, `literature_search`, or `other`.
- `content`: manually pasted response (1–12,000 characters).
- `sources`: up to 20 text references, each 1–2,000 characters.

The endpoint requires the authenticated owner of the task. It appends an `external_agent_response` event to the existing tenant-scoped task event log; no new database table is introduced. Imports are rate-limited.

## Trust and security boundaries

- Provider, agent, model, and source labels are user-declared and unverified.
- Imported response content is marked `untrusted_external_input`.
- References are stored as text only. Research OS does not fetch, resolve, or authenticate them in this version.
- React renders imported content as text; it is not interpreted as HTML.
- Imported content is not automatically sent to internal agents, promoted to evidence, or treated as a verified claim.
- The API response explicitly reports `provider_api_called: false`; this means no external provider was called. The Research OS API is still used to save the response.
- Task ownership is checked on every import; another user's task returns not found.
- The feature makes no model calls and incurs no provider API cost; the Research OS API stores the user-submitted response.

## Current limitations

- No live provider API adapters or real-time multi-platform messaging.
- No automated DOI, URL, publisher, or citation validation.
- No cryptographic proof that a named provider or model produced the pasted text.
- No automatic semantic agreement or adjudication between internal and external agents.
- The researcher must inspect the imported response and verify its cited sources independently.

## Next steps

1. Add a typed source-reference model with provenance states and source verification links.
2. Add a reviewed export packet containing only explicitly selected task context and evidence.
3. Design provider adapters behind a server-side gateway with per-provider permissions, quotas, timeouts, redaction, and cost ceilings.
4. Enable live API connections only when a genuinely free/authorized route is confirmed and the owner approves any cost or data-sharing implications.
5. Add cross-provider independence tests; different provider names alone do not prove independent evidence or reasoning.

## Acceptance tests

- Authenticated owner can import an external response and see it in the room timeline.
- Another user cannot import into or read the task.
- Blank, oversized, invalid-role, and excessive-source payloads are rejected.
- Imported source strings and provider labels are marked unverified.
- The room reports manual-only mode and zero external API calls.
- Switching tasks clears unsent external response drafts and generated prompts.