# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Panic/lock control: drop the in-RAM key, close the stores, block turns (issue #312).

A re-entrant lock that instantly revokes the Mac's ability to read the store. The
store is built once at import and nothing closes it on the request path, so a panic
needs its own plumbing to, in one step and with no restart:

1. Drop the in-RAM session key (:func:`orchestrator.crypto.lock`), so the encrypted
   column types can no longer decrypt or encrypt anything.
2. Regenerate the sync ``epoch`` (sync.md section 8), so the paired phone sees an
   epoch it never synced against on the next ``hello`` and forces a ``full_resync``.
   This is the safety net against a lock/restore silently rewinding ``seq``.
3. Close the durable store engines, releasing the open database connections so the
   encrypted volume the store lives on can be unmounted (``diskutil apfs lockVolume``,
   invoked by the mac-app supervisor or an OS panic script, epic #309) without a busy
   file handle, and forget the prompt assembler's memo of user-message notes, which
   holds hashes of their content.
4. Mark the orchestrator locked, so every turn is refused with a 503 until it is
   unlocked again.

This module owns two pieces of process-global state, mirroring
:mod:`orchestrator.crypto`:

- ``_locked``: the panic flag, set by :func:`lock` and cleared by :func:`unlock`. A
  panic is a hard stop regardless of whether field-level encryption is on. The
  request path does not read it directly: it reads :func:`is_locked`, which also
  reports an encrypted store that holds no key (a boot without ``SOTTO_STORE_KEY``).
- the registered ``_closers`` and ``_epoch_bumpers``: the store teardown and the
  sync-epoch regeneration :func:`lock` and :func:`unlock` run. ``main`` registers
  the process stores at import; a test registers doubles.

The trigger is owned by the mac-app supervisor (a local, loopback control-plane
call, not peer traffic); the HTTP surface lives in :mod:`orchestrator.main`.

Documented residual (threat-model.md section 7): an in-flight turn already holds
plaintext in RAM and cannot be scrubbed. A panic stops all *new* reads and writes;
it does not reach into a request that already decrypted its context. Closing the
engines does not interrupt a query already in flight either. The lock is the floor,
not a guarantee that no plaintext survives the moment of panic.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from orchestrator import crypto

logger = logging.getLogger(__name__)

# Process-global state, module-level for the same reason crypto's is: the request
# path resolves "am I locked" with no handle to thread through, and startup wiring
# registers the store teardown once.
_locked: bool = False
_closers: list[Callable[[], None]] = []
_epoch_bumpers: list[Callable[[], str]] = []


def register_closer(close: Callable[[], None]) -> None:
    """Register a store teardown to run on lock (issue #312).

    Arguments:
        close: A zero-argument callable that releases one store's resources
            (typically ``SqlChatStore.close`` and friends, which dispose the
            engine). It must be safe to call when the store is already gone.
    """
    _closers.append(close)


def register_epoch_bumper(bump: Callable[[], str]) -> None:
    """Register a sync-epoch regeneration to run on lock and unlock (issue #312).

    Arguments:
        bump: A zero-argument callable that regenerates the sync store's epoch and
            returns the new value (typically ``SyncStore.bump_epoch``), so a
            lock/restore forces the phone to full-resync (sync.md section 8).
    """
    _epoch_bumpers.append(bump)


def is_locked() -> bool:
    """Return whether the orchestrator is currently locked.

    Locked means a panic is in effect, or the store is encrypted and no session key
    is held. The second case covers a process that booted with encryption on and no
    ``SOTTO_STORE_KEY``: nothing ever called :func:`lock`, yet every encrypted read
    would fail, so it must report ``orchestrator_locked`` for the phone to deliver
    the key. It is derived from the crypto state rather than stored, so it follows
    whatever setup left behind and clears the moment a key is held again.

    Returns:
        True after :func:`lock` and until :func:`unlock`, or while encryption is on
        with no key held, so the request path can refuse turns with a 503.
    """
    return _locked or (crypto.encryption_enabled() and not crypto.is_unlocked())


def lock() -> None:
    """Panic: mark locked, bump the epoch, drop the key, close the stores.

    The locked flag is set first, before the key is dropped or any engine is
    disposed, so an inbound turn that races the panic is refused with a clean 503 at
    the edge rather than reaching a half-torn-down store and surfacing an opaque 500.
    The panic runs in a worker thread and does not itself pass through the request
    middleware, so flipping the flag early only affects other in-flight requests,
    which is the intent.

    The remaining steps are ordered so each still has what it needs: the epoch is
    regenerated while the store is still reachable, the key is dropped, then the
    engines are disposed to release the database file for the volume to unmount.
    Every registered callback is guarded here, so a single store's teardown failing
    (a disposed engine, a vanished file) cannot abort the panic and leave the key
    resident; on a panic, completing the teardown beats propagating one failure.

    Idempotent: locking an already-locked orchestrator re-runs the teardown
    harmlessly and stays locked.
    """
    global _locked
    _locked = True
    _run_all(_epoch_bumpers, "sync epoch bump")
    crypto.lock()
    _run_all(_closers, "store close")
    _run_all([_forget_turn_notes], "turn-note memo clear")


def _forget_turn_notes() -> None:
    """Drop the prompt assembler's memo of user-message notes.

    The memo keys each note on a hash of the message's content, and a guess can
    confirm a short message from its hash, so it must not outlive a panic. After the
    unlock the memo refills from new turns; a miss costs one cold turn.
    """
    # Imported here: the agent sits above this module, which main imports early.
    from orchestrator.agent import forget_turn_notes

    forget_turn_notes()


def unlock(key: bytes | None = None) -> None:
    """Restore: hold the key again, regenerate the epoch, clear the locked flag.

    The epoch is bumped on restore as well as on lock (sync.md section 8): a lock
    followed by a mount and restore is exactly the "store restored" event that can
    rewind ``seq``, so the phone must full-resync against the new epoch. Disposing an
    engine on lock does not make it unusable; SQLAlchemy reconnects lazily once the
    volume is remounted, so no store rebuild is needed here.

    Arguments:
        key: The 32-byte session key to hold again, or None to only clear the lock
            (valid when field-level encryption is off, config-and-secrets.md).

    Raises:
        SessionKeyUnavailableError: When encryption is enabled but no key is held
            and none was supplied, so clearing the lock would leave every turn
            failing to decrypt. The orchestrator stays locked in that case.
        ValueError: When ``key`` is supplied but is not exactly 32 bytes.
    """
    was_locked = is_locked()
    if key is not None:
        crypto.unlock(key)
    if crypto.encryption_enabled() and not crypto.is_unlocked():
        raise crypto.SessionKeyUnavailableError(
            "cannot unlock: store encryption is on but no session key is held; "
            "supply the key from the paired phone to unlock"
        )
    # The epoch bump is strict on restore, unlike the swallow-and-continue posture of
    # lock: a lock/restore is the seq-rewinding event section 8 guards against, so if
    # the epoch cannot be regenerated the orchestrator stays locked and the failure
    # surfaces, rather than resuming service against a store the phone will not
    # full-resync.
    try:
        for bump in _epoch_bumpers:
            bump()
    except Exception:
        # A boot-locked process has no panic flag, so the key this call just held is
        # all that makes it unlocked: drop it again so the process stays locked.
        if key is not None and was_locked:
            crypto.lock()
        raise
    global _locked
    _locked = False


def bump_epoch() -> None:
    """Regenerate the sync epoch now, strictly (a key rotation, issue #468).

    Runs the same registered bumpers as :func:`lock` and :func:`unlock`, so the phone
    sees an epoch it never synced against and full-resyncs (sync.md section 8). Unlike
    :func:`lock` a failure propagates: the caller decides what a failed bump means.

    Raises:
        Exception: Whatever a registered bumper raised.
    """
    for bump in _epoch_bumpers:
        bump()


def _run_all(callbacks: list[Callable[[], object]], what: str) -> None:
    """Run every registered callback, logging and swallowing individual failures.

    A panic must complete even if one store's teardown raises (its file already
    vanished, its engine already disposed), so a failure is logged and the remaining
    callbacks still run.

    Arguments:
        callbacks: The registered callbacks to run.
        what: A short label for the log line on failure.
    """
    for callback in callbacks:
        try:
            callback()
        except Exception:  # a single teardown failure must not abort the panic
            logger.warning("panic %s failed, continuing", what, exc_info=True)


def reset_for_test() -> None:
    """Reset the process panic state to the default (unlocked, no callbacks).

    Test-only helper so a test that locks the orchestrator or registers doubles does
    not leak that state into the next test.
    """
    global _locked
    _locked = False
    _closers.clear()
    _epoch_bumpers.clear()
