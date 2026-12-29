# PostgreSQL backups — zero-cost recovery path

## Current production state

The Railway PostgreSQL service has no registered volume backups and no backup schedules. Railway's native manual and scheduled volume backups are Pro features; this repository must not enable them while the project budget is zero. Point-in-time recovery is also currently disabled.

## Free GitHub Actions path

This repository includes an encrypted backup workflow:

- Scheduled daily at 03:20 UTC and manually triggerable.
- Uses a public Railway PostgreSQL connection string supplied as a GitHub Actions secret. A private `.railway.internal` hostname is not reachable from GitHub-hosted runners.
- Creates a PostgreSQL 18 custom-format dump.
- Restores the dump into a separate disposable PostgreSQL service container and verifies that public tables exist.
- Encrypts the dump with GPG AES-256 before artifact upload. Raw database dumps are never uploaded.
- Uploads the encrypted dump and SHA-256 checksum as a 30-day GitHub Actions artifact.

### One-time configuration required

In GitHub, open the repository's **Settings → Secrets and variables → Actions**, then add:

1. `RESEARCH_OS_BACKUP_DATABASE_URL`: the Railway PostgreSQL **public** connection URL. Do not use the private `.railway.internal` URL.
2. `RESEARCH_OS_BACKUP_PASSPHRASE`: a strong, unique passphrase. Keep a separate offline copy; without it the encrypted backups cannot be decrypted.

Do not paste either value into an issue, pull request, chat, or source file. The workflow never prints them.

### Restore procedure

1. Download the encrypted artifact from a successful backup workflow run.
2. Verify its checksum with `sha256sum -c research-os-postgres-backup.dump.gpg.sha256`.
3. Decrypt it with `gpg --batch --pinentry-mode loopback --passphrase "$RESEARCH_OS_BACKUP_PASSPHRASE" --output research-os.dump --decrypt research-os-postgres-backup.dump.gpg`.
4. Restore into a **new, empty PostgreSQL database**, not over the live production database:
   `pg_restore --exit-on-error --no-owner --no-acl --dbname="$NEW_DATABASE_URL" research-os.dump`.
5. Run application health checks and verify critical tables and row counts before considering a cutover.

## Limits and honest status

- The workflow is code-complete but no production backup has been created yet.
- It will skip backup creation with a warning until both GitHub secrets are configured.
- The first successful run must be inspected and its restore validation confirmed before this risk is considered closed.
- GitHub artifact retention is 30 days; this is a rolling recovery window, not a permanent archive or PITR.
- No Railway setting, production database, credential, or application deployment is changed by these files.
