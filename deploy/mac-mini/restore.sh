#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
#
# Restore a backup written by backup.sh. Decrypts with the age IDENTITY (the
# private key kept off the mini) and unpacks node.key, trust.json, and the store
# into a target SOTTO_HOME. Test this on a spare Mac before you need it: a backup
# you have never restored is not a backup.
#
# Usage: ./restore.sh <backup.tar.age> <age-identity-file> [target-SOTTO_HOME]
set -euo pipefail

archive="${1:?usage: restore.sh <backup.tar.age> <age-identity-file> [target-SOTTO_HOME]}"
identity="${2:?the age identity (private key) file is required}"
target="${3:-$HOME/Library/Application Support/SOTTO}"

command -v age >/dev/null || { echo "restore.sh: 'age' not installed (brew install age)." >&2; exit 1; }
[[ -f "$archive" ]] || { echo "restore.sh: no such archive $archive" >&2; exit 1; }
[[ -f "$identity" ]] || { echo "restore.sh: no such identity $identity" >&2; exit 1; }

stage="$(mktemp -d -t sotto-restore)"
trap 'rm -rf "$stage"' EXIT
age -d -i "$identity" "$archive" | tar -C "$stage" -xf -

mkdir -p "$target/secrets" "$target/config"
chmod 700 "$target/secrets"
install -m 600 "$stage/node.key" "$target/secrets/node.key"
install -m 600 "$stage/trust.json" "$target/config/trust.json"
echo "restore.sh: restored node.key and trust.json into $target"

if [[ -f "$stage/store.sqlite" ]]; then
    install -m 600 "$stage/store.sqlite" "$target/sotto.db"
    echo "restore.sh: restored the SQLite store to $target/sotto.db (adjust DATABASE_URL if needed)"
elif [[ -f "$stage/store.sql" ]]; then
    echo "restore.sh: the Postgres dump is at $stage/store.sql; load it with:"
    echo "  psql \"\$DATABASE_URL\" < <copy the dump out first, this stage dir is temporary>"
    cp "$stage/store.sql" "$target/restored-store.sql"
    echo "  (a copy was placed at $target/restored-store.sql)"
fi

echo "restore.sh: done. The iroh identity is back, so paired devices keep working; no re-pairing."
