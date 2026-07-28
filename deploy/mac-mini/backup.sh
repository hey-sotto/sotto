#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Encrypted backup of the recovery-critical state: the iroh identity key
# (node.key), the trust store (trust.json), and the canonical store. Losing the
# iroh key forces re-pairing every device, so this is mandatory and must restore
# on a machine other than the mini (restore.sh). Encrypted to an age recipient
# whose PRIVATE key is kept OFF the mini, so a stolen backup reveals nothing.
#
# Run from cron or a launchd calendar interval, or by hand. Sources sotto-mini.env.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_file="$here/sotto-mini.env"
if [[ ! -f "$env_file" ]]; then
    echo "backup.sh: $env_file not found (copy sotto-mini.env.example)." >&2
    exit 1
fi
# shellcheck disable=SC1090
set -a; source "$env_file"; set +a

: "${SOTTO_HOME:?}" "${SOTTO_BACKUP_DIR:?set SOTTO_BACKUP_DIR}" "${SOTTO_BACKUP_AGE_RECIPIENT:?set SOTTO_BACKUP_AGE_RECIPIENT}"
command -v age >/dev/null || { echo "backup.sh: 'age' not installed (brew install age)." >&2; exit 1; }

if [[ ! -d "$SOTTO_BACKUP_DIR" ]]; then
    echo "backup.sh: backup dir $SOTTO_BACKUP_DIR is not mounted; refusing to write to the boot disk." >&2
    exit 1
fi

stage="$(mktemp -d -t sotto-backup)"
trap 'rm -rf "$stage"' EXIT

# The two small, irreplaceable secrets.
cp "$SOTTO_HOME/secrets/node.key" "$stage/node.key"
cp "$SOTTO_HOME/config/trust.json" "$stage/trust.json"

# The canonical store. A SQLite URL points at a file; back it up with the sqlite3
# .backup command so it is consistent under concurrent writes. A Postgres URL is
# dumped with pg_dump.
db_url="${DATABASE_URL:-}"
if [[ "$db_url" == sqlite* ]]; then
    db_path="${db_url#*://}"; db_path="/${db_path#/}"   # strip scheme, keep the absolute path
    db_path="${db_path%%\?*}"                            # drop any ?query
    sqlite3 "$db_path" ".backup '$stage/store.sqlite'"
elif [[ "$db_url" == postgresql* ]]; then
    pg_dump "$db_url" >"$stage/store.sql"
else
    echo "backup.sh: unrecognized DATABASE_URL scheme; backing up secrets only" >&2
fi

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$SOTTO_BACKUP_DIR/sotto-backup-$stamp.tar.age"
tar -C "$stage" -cf - . | age -r "$SOTTO_BACKUP_AGE_RECIPIENT" -o "$out"
chmod 600 "$out"
echo "backup.sh: wrote $out ($(du -h "$out" | cut -f1))"
