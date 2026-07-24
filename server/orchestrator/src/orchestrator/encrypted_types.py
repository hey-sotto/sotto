# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""SQLAlchemy column types that transparently encrypt sensitive fields at rest.

These are the field-level half of the client-side-encrypted store (issue #311).
Whole-database encryption (SQLCipher) was rejected: it needs a patched SQLite
build (``pysqlcipher3``), a native dependency SOTTO does not ship, and it does not
cover the Postgres deployment at all. Field-level encryption on the sensitive
columns is pure-Python, portable across both dialects, and leaves indexes and
foreign keys on identifier and timestamp columns intact so the store's queries
(ordered by ``created_at``, filtered by ``chat_id``) are unaffected.

The types delegate all cryptography to :mod:`orchestrator.crypto`, which owns the
in-RAM session key. When encryption is off (the default) they pass values through
unchanged, so an existing plaintext deployment behaves exactly as before and the
generated DDL is identical (``EncryptedText`` renders as ``TEXT``, ``EncryptedJSON``
as ``JSON``), keeping Alembic autogenerate diff-free.

On read a value is decrypted only when encryption is enabled and the value carries
the envelope marker. Gating on the enabled flag is load-bearing: when encryption is
off, plaintext that happens to start with the ``sotto:enc:v1:`` marker (a user could
type it) is returned verbatim rather than mistaken for ciphertext, and a legacy
plaintext row written before encryption was enabled still reads back. When encryption
is on, every value written is wrapped, so a genuine envelope always decrypts; the only
residual in-band ambiguity is a pre-encryption legacy row whose plaintext coincidentally
begins with the marker, which the operator's re-key/restore migration (epic #309) covers.

Integrity note: values are sealed with no associated data (AAD), so GCM authenticates
the bytes of each field but not its row or column. An attacker with raw at-rest access
could relocate one ciphertext into another row/column and it would still decrypt. This
does not weaken the confidentiality goal of issue #311 (unreadable at rest) and is left
as a follow-up: binding AAD to ``table||column||id`` needs row context the TypeDecorator
bind hook does not carry, so it belongs with the panic/sync work in the epic.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import JSON, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator

from orchestrator import crypto


class EncryptedText(TypeDecorator):
    """A ``TEXT`` column whose value is AES-256-GCM encrypted at rest when enabled.

    Stores plaintext when encryption is off. When on, the bound value is sealed into
    a versioned envelope; a locked key fails the write loud (no silent plaintext).
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, _dialect: Dialect) -> str | None:
        if value is None:
            return None
        if crypto.encryption_enabled():
            return crypto.encrypt(value)
        return value

    def process_result_value(self, value: str | None, _dialect: Dialect) -> str | None:
        if value is None:
            return None
        if crypto.encryption_enabled() and crypto.is_envelope(value):
            return crypto.decrypt(value)
        return value


class EncryptedJSON(TypeDecorator):
    """A ``JSON`` column whose value is encrypted at rest when enabled.

    When encryption is off the value is stored as native JSON, exactly as a plain
    ``JSON`` column. When on, the value is serialized to canonical JSON, encrypted,
    and stored as a JSON string scalar (an opaque envelope), so the ciphertext is
    valid in a Postgres ``json`` column and a SQLite ``TEXT`` column alike. A locked
    key fails the write loud.

    Serialization uses sorted keys and compact separators so the same object always
    yields the same plaintext before encryption, keeping the round-trip stable.
    """

    impl = JSON
    cache_ok = True

    def process_bind_param(self, value: Any, _dialect: Dialect) -> Any:
        if value is None:
            return None
        if crypto.encryption_enabled():
            return crypto.encrypt(json.dumps(value, sort_keys=True, separators=(",", ":")))
        return value

    def process_result_value(self, value: Any, _dialect: Dialect) -> Any:
        if value is None:
            return None
        if crypto.encryption_enabled() and isinstance(value, str) and crypto.is_envelope(value):
            return json.loads(crypto.decrypt(value))
        return value
