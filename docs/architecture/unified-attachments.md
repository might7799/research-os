# Unified attachments

## Current release boundary

Research OS stores user-owned attachments in the existing application database. No new storage service or paid resource is provisioned. The current implementation is intentionally bounded:

- Maximum 2 MiB per file.
- Maximum 20 MiB stored per account.
- Accepted types: PDF, DOCX, UTF-8 text/Markdown/CSV, JPEG, PNG, GIF, and WebP.
- File signatures are checked; the filename extension must match the detected type.
- DOCX ZIP package structure and expanded size are checked without extracting files to disk.
- Attachments are isolated by authenticated user and may be scoped to a chat, workspace, claim, evidence record, search, or the user's general research area.
- Downloads are private and set `X-Content-Type-Options: nosniff`.
- Users can list and delete their own files.

## API

- `POST /api/attachments?scope_type=general` uploads the raw file body. Send the original name in the `X-File-Name` header and a bearer token.
- `GET /api/attachments?scope_type=chat&scope_id={id}` lists metadata only.
- `GET /api/attachments/{id}` downloads the file.
- `DELETE /api/attachments/{id}` permanently deletes it.

Valid scopes are `general`, `workspace`, `chat`, `claim`, `evidence`, and `search`. Scoped uploads are accepted only when the referenced record belongs to the authenticated user.

## Scientific and privacy boundary

Uploading a file stores it in the user's Research OS account. It does **not** automatically send its content to Gemini or another external model. The current release does not extract PDF/DOCX text, perform OCR, or include attachment content in SIRAJ prompts. Images are stored as files and are not yet interpreted. A future extraction/analysis stage must be explicitly initiated by the user and must preserve source provenance.

## Operational trade-off

Database-backed storage avoids ephemeral container files and a new paid object-storage dependency. It also consumes the existing PostgreSQL volume and database backups. The strict per-file and per-account caps are therefore deliberate. Before increasing them or supporting larger files, evaluate database growth, backup duration, restore behavior, and a durable object-storage option with verified zero-cost terms.

## Migration and rollback

PostgreSQL bootstrap creates the additive `attachments` table and index if absent. SQLite development bootstrap creates the equivalent table. No existing records are rewritten. Application rollback leaves the table and stored files untouched; do not drop the table as part of routine rollback.
