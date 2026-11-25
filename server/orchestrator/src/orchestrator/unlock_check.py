# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Prove an offered store key before unlock holds it (issue #372).

``POST /v1/unlock`` used to accept any 32-byte key, so a wrong key surfaced later as
GCM failures on reads. :func:`prove_offered_key` runs first: it opens the store's
sealed canary with the offered key, or, on a store that predates the canary, proves the
key against one real sealed row before writing a canary. It uses
:func:`orchestrator.crypto.decrypt_with_key`, so the process-global key is never set
and the lock never cleared until the key is proven.

A wrong key can never write a canary. The canary is written only after the key opened
the canary or a sealed row, or when the store holds no sealed value at all.

Failure posture: a store error while reading or writing the canary propagates. The
caller has not unlocked yet, so the process stays locked (fail closed) and the route
answers through the app's normal error handlers.
"""

from __future__ import annotations

from orchestrator import crypto
from orchestrator.store import ChatStore


class KeyMismatchError(Exception):
    """The offered key does not open this store's sealed data.

    The message carries no key or ciphertext material.
    """


def _opens(key: bytes, envelope: str) -> bool:
    """Return whether ``key`` opens ``envelope``.

    Arguments:
        key: The offered 32-byte key.
        envelope: A ``sotto:enc:v1:`` envelope.

    Returns:
        True when it authenticates, False on a wrong key or damaged envelope.
    """
    try:
        crypto.decrypt_with_key(key, envelope)
    except crypto.DecryptError:
        return False
    return True


def prove_offered_key(store: ChatStore, key: bytes) -> None:
    """Prove ``key`` against the store, adopting a canary on first use.

    Arguments:
        store: The chat store holding the canary row and the sealed columns.
        key: The offered 32-byte session key (length already validated).

    Raises:
        KeyMismatchError: When the key does not open the canary or a sealed row.
    """
    canary = store.read_canary()
    if canary is not None:
        if not _opens(key, canary):
            raise KeyMismatchError("the offered key does not match this store's data")
        return
    sample = store.sealed_sample()
    if sample is not None and not _opens(key, sample):
        raise KeyMismatchError("the offered key does not match this store's data")
    envelope = crypto.encrypt_with_key(key, crypto.CANARY_PLAINTEXT)
    if store.write_canary(envelope):
        return
    # Another unlock wrote a canary after the read above. Hold this key to it.
    winner = store.read_canary()
    if winner is None or not _opens(key, winner):
        raise KeyMismatchError("the offered key does not match this store's data")
