#!/usr/bin/env bash
set -euo pipefail

: "${DATABASE_URL:?DATABASE_URL is required}"
: "${VERIFY_DATABASE_URL:?VERIFY_DATABASE_URL must point to a separate disposable database}"
: "${BACKUP_PASSPHRASE:?BACKUP_PASSPHRASE is required}"

OUTPUT_FILE="${OUTPUT_FILE:-$PWD/research-os-postgres-$(date -u +%Y%m%dT%H%M%SZ).dump.gpg}"
mkdir -p "$(dirname "$OUTPUT_FILE")"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

python - <<'PY'
import os
from urllib.parse import urlsplit

def identity(value):
    parsed = urlsplit(value)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise SystemExit("Database URL must be a valid PostgreSQL URL")
    try:
        port = parsed.port or 5432
    except ValueError:
        raise SystemExit("Database URL has an invalid port")
    host = parsed.hostname.lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        host = "loopback"
    return host, port, parsed.path.lstrip("/")

verify_host, verify_port, verify_database = identity(os.environ["VERIFY_DATABASE_URL"])
source_identity = identity(os.environ["DATABASE_URL"])

# The only accepted target is the dedicated CI restore database. It must be
# empty before restore, and pg_restore must never use --clean/--if-exists.
if verify_host != "loopback":
    raise SystemExit("Refusing restore: verification database host must be loopback")
if verify_port != 5432:
    raise SystemExit("Refusing restore: verification database must use local port 5432")
if verify_database != "restore_verify":
    raise SystemExit("Refusing restore: verification database must be exactly restore_verify")
if source_identity == (verify_host, verify_port, verify_database):
    raise SystemExit("Refusing to restore a backup into the source database")
PY

docker run --rm --network host \
  -e DATABASE_URL \
  -e VERIFY_DATABASE_URL \
  -v "$TMP_DIR:/backup" \
  postgres:18-alpine sh -euc '
    # Refuse to touch a database that is not empty. This is checked inside
    # PostgreSQL immediately before restore; no destructive clean option is used.
    object_count="$(psql "$VERIFY_DATABASE_URL" -Atqc "
      SELECT COUNT(*)
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname NOT IN ('"'"'pg_catalog'"'"', '"'"'information_schema'"'"')
        AND n.nspname NOT LIKE '"'"'pg_%'"'"'
        AND c.relkind IN ('"'"'r'"'"', '"'"'p'"'"', '"'"'v'"'"', '"'"'m'"'"', '"'"'S'"'"', '"'"'f'"'"')
    ")"
    schema_count="$(psql "$VERIFY_DATABASE_URL" -Atqc "
      SELECT COUNT(*)
      FROM pg_namespace
      WHERE nspname NOT IN ('"'"'pg_catalog'"'"', '"'"'information_schema'"'"', '"'"'public'"'"')
        AND nspname NOT LIKE '"'"'pg_%'"'"'
    ")"
    if [ "$object_count" != "0" ] || [ "$schema_count" != "0" ]; then
      echo "Refusing restore: restore_verify must be an empty disposable database" >&2
      exit 1
    fi

    pg_dump "$DATABASE_URL" --format=custom --no-owner --no-acl --file=/backup/source.dump
    pg_restore --list /backup/source.dump >/dev/null
    pg_restore --exit-on-error --no-owner --no-acl \
      --dbname="$VERIFY_DATABASE_URL" /backup/source.dump
    table_count="$(psql "$VERIFY_DATABASE_URL" -Atqc \
      "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = current_schema()")"
    test "$table_count" -gt 0
  '

printf '%s' "$BACKUP_PASSPHRASE" | gpg --batch --yes --pinentry-mode loopback --passphrase-fd 0 \
  --symmetric --cipher-algo AES256 \
  --output "$OUTPUT_FILE" "$TMP_DIR/source.dump"

printf '%s' "$BACKUP_PASSPHRASE" | gpg --batch --yes --pinentry-mode loopback --passphrase-fd 0 \
  --decrypt --output "$TMP_DIR/decrypted.dump" "$OUTPUT_FILE"
cmp "$TMP_DIR/source.dump" "$TMP_DIR/decrypted.dump"
sha256sum "$OUTPUT_FILE" > "$OUTPUT_FILE.sha256"

printf 'Encrypted backup created and archive restore validated: %s\n' "$OUTPUT_FILE"
