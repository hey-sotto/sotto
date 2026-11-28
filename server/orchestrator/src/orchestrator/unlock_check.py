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

import logging

from orchestrator import crypto, key_rotation
from orchestrator.store import ChatStore

logger = logging.getLogger(__name__)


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

    With a well-formed canary the key must open it, or else open EVERY sampled sealed row
    and at least one (a consistent store whose canary body was corrupted, which then counts
    as damaged). A store mixing rows under two keys is not that: its canary pins the key,
    so a retired key that opens only some rows is refused. With none, or a damaged one
    (not a well-formed envelope, so no key could ever open it), the key is proven against the
    store's real sealed values: it is accepted when ANY sample opens (GCM makes one open
    a full proof, and a store that lived through a key change holds rows under both) and
    refused only when samples exist and none opens. A store with no sealed value at all
    adopts. A damaged canary is replaced once the key is proven, by a compare-and-swap, so a racing
    unlock that lost is held to the winner's canary like the insert-if-absent loser.

    Arguments:
        store: The chat store holding the canary row and the sealed columns.
        key: The offered 32-byte session key (length already validated).

    Raises:
        KeyMismatchError: When the key does not open the canary or any sealed value.
    """
    canary = store.read_canary()
    damaged = canary is not None and not crypto.is_well_formed_envelope(canary)
    if canary is not None and not damaged:
        if _opens(key, canary):
            return
        # A well-formed canary that does not open is a wrong key or a corrupted body.
        # Only the rows can tell them apart. A key that opens every sampled row, and at
        # least one, is the store's key and the canary is what broke. A key that opens
        # only some is a retired key over a mixed store: the canary decides, and it said no.
        samples = store.sealed_samples()
        if not samples or not all(_opens(key, sample) for sample in samples):
            raise KeyMismatchError("the offered key does not match this store's data")
        damaged = True
    else:
        samples = store.sealed_samples()
    if samples:
        opened = sum(1 for sample in samples if _opens(key, sample))
        if opened == 0:
            raise KeyMismatchError("the offered key does not match this store's data")
        if opened < len(samples):
            logger.warning(
                "unlock: %d of %d sampled sealed values did not open under the offered key; "
                "the store holds data sealed under another key",
                len(samples) - opened,
                len(samples),
            )
    envelope = crypto.encrypt_with_key(key, crypto.CANARY_PLAINTEXT)
    if damaged:
        logger.warning("unlock: replacing a damaged store canary after proving the offered key")
        if key_rotation.in_progress():
            # No repair lands inside a rotation: it reseals the canary in its own transaction.
            raise key_rotation.RotationInProgressError
        if store.replace_canary_if(canary, envelope):
            return
        # Another unlock repaired it first. Hold this key to what it wrote.
        winner = store.read_canary()
        if winner is None or not _opens(key, winner):
            raise KeyMismatchError("the offered key does not match this store's data")
        return
    if store.write_canary(envelope):
        return
    # Another unlock wrote a canary after the read above. Hold this key to it.
    winner = store.read_canary()
    if winner is None or not _opens(key, winner):
        raise KeyMismatchError("the offered key does not match this store's data")
