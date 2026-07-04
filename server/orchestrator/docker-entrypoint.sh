#!/usr/bin/env sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

# SOTTO orchestrator container entrypoint.
#
# Bring the database schema to head before the API serves any traffic, so the
# service never answers against an unmigrated store (config-and-secrets.md
# section 8). The store is synchronous, so an async DATABASE_URL (the documented
# sqlite+aiosqlite / postgresql+asyncpg forms) is normalized to its sync driver
# before Alembic runs; resolve_database_url supplies the SQLite default when
# DATABASE_URL is unset. Then hand off to the service (or any command passed in)
# with exec, so it becomes PID 1 and receives container signals directly.
set -e

python -c "from orchestrator.db import resolve_database_url, run_migrations, to_sync_url; run_migrations(to_sync_url(resolve_database_url()))"

exec "$@"
