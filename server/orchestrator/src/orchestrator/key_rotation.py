# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Rotate the store key with a verified re-encrypt (issue #468, step 2 of #372).

``POST /v1/rotate-key`` rewrites every sealed column from the old key to the new one in
ONE database transaction (:meth:`orchestrator.store.ChatStore.rotate_sealed`), verifies
the result before it commits, and rolls the whole thing back on any failure. This module
holds the pieces around that transaction:

- the rotation flag and the in-flight request counter the quiesce gate in ``main`` uses
  (:func:`begin`, :func:`end`, :func:`in_progress`, :func:`drain`, :func:`wait_idle`);
- the key switch (:func:`switch_key`): the one place the held key changes after a commit,
  under a lock an unlock shares, so an unlock proven before the commit can never put the
  old key back;
- the canary helpers both stores share (:func:`reseal_canary`);
- the SQLite pre-rotation copy (:func:`rotate_store`): a ``VACUUM INTO`` file beside the
  store, sealed with the OLD key. It must never outlive a proven rotation, so
  :func:`discard_copy_after_unlock` deletes it at the first unlock that opens the live
  canary (or ``POST /v1/rotate-key/confirm`` does, for a phone that proved the new key), and
  :func:`warn_if_copy_pending` names it on every start until then. The file itself is the
  pending state, so a restart in between changes nothing.

Nothing here logs or returns key material.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from orchestrator import crypto

if TYPE_CHECKING:
    from orchestrator.store import ChatStore

logger = logging.getLogger(__name__)

# The copy sits beside the database file under this suffix. Only this exact name is ever
# created or deleted by this feature.
COPY_SUFFIX = ".pre-rotation"
_TMP_SUFFIX = ".tmp"

# How long a rotation waits for requests already in flight before it gives up.
DRAIN_TIMEOUT_S = 30.0

# How long it then waits for detached sync writes and background store threads.
IDLE_TIMEOUT_S = 10.0


class RotationFailedError(Exception):
    """The re-encrypt or its verification failed; the transaction was rolled back.

    The message carries no key, plaintext or ciphertext.
    """


class RotationAbortedError(Exception):
    """A lock check refused the rotation (the orchestrator was locked meanwhile)."""


class RotationInProgressError(Exception):
    """An unlock met a rotation, or a key switch that happened after it began."""


# --- The rotation flag and in-flight tracking ------------------------------------------

_state_lock = threading.Lock()
_active = False
# Touched only on the event loop thread (the gate middleware and drain), so no lock.
_inflight = 0
_drained: asyncio.Event | None = None

# Held by :func:`switch_key` and by an unlock while it holds a key, so the two never
# interleave. ``_generation`` counts committed key switches.
key_switch_lock = threading.Lock()
_generation = 0
# Serializes writing the pre-rotation copy against deleting it.
_copy_lock = threading.Lock()


def begin() -> bool:
    """Claim the rotation. Only one runs at a time.

    Returns:
        True when this call started it, False when another rotation is running.
    """
    global _active
    with _state_lock:
        if _active:
            return False
        _active = True
        return True


def end() -> None:
    """Release the rotation, reopening the gate."""
    global _active
    with _state_lock:
        _active = False


def lift_stale_sealing_pause() -> bool:
    """Lift a sealing pause that no running rotation owns.

    The rotation pauses sealing after it claimed the flag and resumes it in its release,
    so a pause with the flag down is left over from a resume that failed. The check and
    the lift run under the flag's lock, and :func:`begin` takes the same lock, so this can
    never lift the pause of a rotation that holds the gate.

    Returns:
        True when a stale pause was lifted (logged once), False otherwise.
    """
    with _state_lock:
        if _active or not crypto.sealing_paused():
            return False
        crypto.resume_sealing()
    logger.error("lifted a sealing pause left over from a rotation that is no longer running")
    return True


def in_progress() -> bool:
    """Return whether a rotation is running (the gate refuses, background work stands down)."""
    return _active


def request_started() -> None:
    """Count a request that passed the gate. Called on the event loop, with no await after
    the :func:`in_progress` check, so a rotation that begins next sees it in :func:`drain`.
    """
    global _inflight
    _inflight += 1


def request_finished() -> None:
    """Uncount a finished request and wake a rotation waiting for the drain."""
    global _inflight
    _inflight -= 1
    if _inflight <= 0 and _drained is not None:
        _drained.set()


async def drain() -> bool:
    """Wait for every counted request to finish, up to :data:`DRAIN_TIMEOUT_S`.

    Returns:
        True when nothing is in flight, False when the wait timed out.
    """
    global _drained
    if _inflight <= 0:
        return True
    event = _drained = asyncio.Event()
    try:
        await asyncio.wait_for(event.wait(), DRAIN_TIMEOUT_S)
    except TimeoutError:
        return False
    finally:
        _drained = None
    return True


async def wait_idle(*waiters: Callable[[], Awaitable[None]]) -> bool:
    """Wait for detached work to finish, up to :data:`IDLE_TIMEOUT_S` in all.

    Arguments:
        *waiters: Callables returning an awaitable that completes when one source of
            detached store writes (the sync hub, background store threads) is idle.

    Returns:
        True when every source went idle, False when the wait timed out.
    """
    try:
        await asyncio.wait_for(asyncio.gather(*(w() for w in waiters)), IDLE_TIMEOUT_S)
    except TimeoutError:
        return False
    return True


def generation() -> int:
    """Return how many key switches have committed (an unlock compares it before and after)."""
    return _generation


def switch_key(new_key: bytes, *, hold: bool = True) -> None:
    """Switch the held key after a commit and let writers seal again, as one step.

    Blocking (it takes :data:`key_switch_lock`); run it in a worker thread.

    Arguments:
        new_key: The key the store is now sealed under.
        hold: Whether to hold it. False under a panic lock, where no key may be held.
    """
    global _generation
    with key_switch_lock:
        try:
            if hold:
                crypto.unlock(new_key)
        finally:
            # Bumped even when holding fails: an unlock that proved the OLD key before the
            # commit must not put it back over the new store.
            _generation += 1
        crypto.resume_sealing()


def reset_for_test() -> None:
    """Clear the rotation flag and the in-flight counter (test-only)."""
    global _active, _inflight, _drained, _generation
    _active = False
    _inflight = 0
    _drained = None
    _generation = 0


# --- The canary --------------------------------------------------------------------------


def reseal_canary(existing: str | None, old_key: bytes, new_key: bytes) -> str:
    """Return the canary envelope under ``new_key``, after checking the old one.

    A well-formed canary must open under ``old_key`` (a rotation that cannot prove the
    old key refuses). A missing or damaged one is simply replaced, as unlock would.

    Arguments:
        existing: The stored canary, or None.
        old_key: The key the store is sealed under.
        new_key: The key to seal the canary under.

    Returns:
        The new canary envelope, already opened once under ``new_key``.

    Raises:
        RotationFailedError: When the existing canary does not open under ``old_key``, or
            the new one does not open under ``new_key``.
    """
    if existing is not None and crypto.is_well_formed_envelope(existing):
        try:
            crypto.decrypt_with_key(old_key, existing)
        except crypto.DecryptError as exc:
            raise RotationFailedError("the store canary does not open under the old key") from exc
    envelope = crypto.encrypt_with_key(new_key, crypto.CANARY_PLAINTEXT)
    check_canary(envelope, new_key)
    return envelope


def check_canary(envelope: str | None, key: bytes) -> None:
    """Raise unless ``envelope`` is the canary sealed under ``key``.

    Arguments:
        envelope: The canary as stored.
        key: The key it must open under.

    Raises:
        RotationFailedError: When it is missing, malformed, or does not open under ``key``.
    """
    try:
        opened = crypto.decrypt_with_key(key, envelope) if envelope is not None else None
    except crypto.DecryptError as exc:
        raise RotationFailedError("the rewritten canary does not open under the new key") from exc
    if opened != crypto.CANARY_PLAINTEXT:
        raise RotationFailedError("the rewritten canary does not open under the new key")


# --- The pre-rotation copy ---------------------------------------------------------------


def copy_path(store: ChatStore) -> Path | None:
    """Return where this store's pre-rotation copy lives, or None when it has no file.

    Arguments:
        store: The chat store.

    Returns:
        ``<database file>.pre-rotation`` for a SQLite store, else None (the in-memory
        store, and Postgres, which relies on the transaction alone).
    """
    database = store.database_file()
    if database is None:
        return None
    return database.with_name(database.name + COPY_SUFFIX)


def rotate_store(
    store: ChatStore,
    old_key: bytes,
    new_key: bytes,
    *,
    before_copy: Callable[[], None] | None = None,
    before_commit: Callable[[], None] | None = None,
) -> dict[str, int]:
    """Copy the SQLite file, then run the verified re-encrypt transaction.

    The copy is written to a private temporary name and moved into place, so a crash
    never leaves a half-written file under the real name, and an older pending copy (a
    rotation with no unlock since) is replaced rather than kept. When the rotation
    fails the copy made for it is removed again, since the store is unchanged.

    Arguments:
        store: The chat store to rotate.
        old_key: The 32-byte key the store is sealed under (already checked against RAM).
        new_key: The 32-byte key to seal it under.
        before_copy: Called first, before the store is touched; may raise to abort.
        before_commit: Called inside the transaction after verification; may raise to
            abort.

    Returns:
        The number of values rewritten per sealed column.

    Raises:
        RotationFailedError: When the rewrite or its verification failed.
        RotationAbortedError: When ``before_commit`` refused the commit.
    """
    if before_copy is not None:
        before_copy()
    copy = copy_path(store)
    if copy is not None:
        with _copy_lock:
            _write_copy(store, copy)
    try:
        return store.rotate_sealed(old_key, new_key, before_commit=before_commit)
    except BaseException:
        if copy is not None:
            with _copy_lock:
                _delete_copy(copy, "after a failed rotation")
        raise


def _write_copy(store: ChatStore, copy: Path) -> None:
    """Write ``copy`` as a private ``VACUUM INTO`` snapshot, atomically."""
    tmp = copy.with_name(copy.name + _TMP_SUFFIX)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        store.snapshot_to(tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, copy)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _delete_copy(copy: Path, when: str) -> bool:
    """Delete exactly ``copy`` if it is a regular file, loudly on any problem.

    Arguments:
        copy: The path this feature created.
        when: Names the moment in the log line.

    Returns:
        True when the file is gone, False when it was kept or could not be removed.
    """
    if not os.path.lexists(copy):
        return True
    if copy.is_symlink() or not copy.is_file():
        logger.warning(
            "the pre-rotation copy slot %s is not a regular file; leaving it alone", copy
        )
        return False
    try:
        os.unlink(copy)
    except OSError:
        logger.error(
            "could not delete the pre-rotation copy %s %s; it is sealed with the OLD key, "
            "so remove it by hand",
            copy,
            when,
            exc_info=True,
        )
        return False
    return True


def canary_opens(store: ChatStore, key: bytes) -> bool:
    """Return whether the store's live canary opens under ``key``."""
    canary = store.read_canary()
    if canary is None:
        return False
    try:
        return crypto.decrypt_with_key(key, canary) == crypto.CANARY_PLAINTEXT
    except crypto.DecryptError:
        return False


def held_key_is_stale(store: ChatStore) -> bool:
    """Return whether the held key is provably the wrong key for the store.

    False when no key is held. A canary that opens under the held key vouches for it
    (GCM authenticated, whatever it decrypts to, as in ``prove_offered_key``), so False.
    Otherwise the sealed rows decide, by the same rule unlock uses. Past a well-formed
    canary that fails, the key is stale when sampled rows exist and it does not open every
    one (a retired key over a mixed store). With a missing or non-envelope canary the
    adoption rule applies: the key is stale only when samples exist and it opens none. A
    store with no sealed row has nothing to prove against, so the key is kept.

    Arguments:
        store: The chat store.
    """
    if not crypto.is_unlocked():
        return False
    canary = store.read_canary()
    well_formed = canary is not None and crypto.is_well_formed_envelope(canary)
    if canary is not None and well_formed:
        try:
            crypto.decrypt(canary)
        except crypto.DecryptError:
            pass
        else:
            return False
    samples = store.sealed_samples()
    if not samples:
        return False
    opens = [_held_key_opens(sample) for sample in samples]
    return not all(opens) if well_formed else not any(opens)


def _held_key_opens(sample: str) -> bool:
    """Return whether the held key opens ``sample``."""
    try:
        crypto.decrypt(sample)
    except crypto.DecryptError:
        return False
    return True


def discard_copy_after_unlock(store: ChatStore, key: bytes | None = None) -> bool:
    """Delete the pre-rotation copy once a proven key shows the rotation took.

    Called after ``POST /v1/unlock`` accepted a key and by :func:`confirm_rotation`. It
    does nothing while a rotation is running (the copy is what that rotation is
    protected by). With ``key`` it also requires the live canary to open under it.
    Deletion is best effort and loud: a failure is logged at error level and never
    raised, so an unlock is not undone by it.

    Arguments:
        store: The chat store.
        key: The key that was proven, or None to skip the canary re-check.

    Returns:
        True when no copy remains afterwards, False when one was kept (a rotation is
        running, the key does not open the canary, or the delete failed).
    """
    copy = copy_path(store)
    if copy is None:
        return True
    with _copy_lock:
        if in_progress():
            return False
        if not os.path.lexists(copy):
            return True
        if key is not None and not canary_opens(store, key):
            return False
        deleted = _delete_copy(copy, "after the new key was proven")
    if deleted:
        logger.info("deleted the pre-rotation copy %s: the new key opened the store", copy)
    return deleted


def warn_if_copy_pending(store: ChatStore) -> None:
    """Log a warning naming the pre-rotation copy when one is still on disk (every start).

    Arguments:
        store: The chat store.
    """
    copy = copy_path(store)
    if copy is not None and os.path.lexists(copy):
        logger.warning(
            "a pre-rotation copy of the store is still on disk at %s, sealed with the OLD key. "
            "Confirm or unlock with the new key to delete it, or restore from it and discard "
            "the new key.",
            copy,
        )
