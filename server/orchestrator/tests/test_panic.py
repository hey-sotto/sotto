# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Unit tests for the panic/lock controller (issue #312).

A panic drops the in-RAM session key, regenerates the sync epoch (forcing the phone
to full-resync), closes the durable store engines, and marks the orchestrator locked
so turns are refused until it is unlocked. These exercise the controller against
lightweight doubles so no HTTP or real database is needed.
"""

from __future__ import annotations

import pytest

from orchestrator import crypto, panic


@pytest.fixture(autouse=True)
def _reset_state() -> None:
    """Reset the module-global panic and crypto state around every test."""
    panic.reset_for_test()
    crypto.reset_for_test()
    yield
    panic.reset_for_test()
    crypto.reset_for_test()


def test_starts_unlocked() -> None:
    """A fresh process is not locked."""
    assert panic.is_locked() is False


def test_lock_drops_key_closes_and_marks_locked() -> None:
    """Lock drops the key, runs every closer, bumps the epoch, and locks."""
    crypto.configure(enabled=True)
    crypto.unlock(crypto.generate_key())
    calls: list[str] = []
    panic.register_closer(lambda: calls.append("close-a"))
    panic.register_closer(lambda: calls.append("close-b"))
    panic.register_epoch_bumper(lambda: calls.append("bump") or "epoch")

    panic.lock()

    assert panic.is_locked() is True
    assert crypto.is_unlocked() is False
    assert set(calls) == {"close-a", "close-b", "bump"}


def test_lock_marks_locked_before_running_closers() -> None:
    """The locked flag flips before the key drop and teardown, so an inbound turn
    racing the panic fails closed with a clean 503 rather than hitting a
    half-torn-down store and surfacing an opaque 500 (issue #312 review)."""
    seen: list[bool] = []
    panic.register_closer(lambda: seen.append(panic.is_locked()))

    panic.lock()

    assert seen == [True]


def test_lock_bumps_epoch_before_closing_the_store() -> None:
    """The epoch is regenerated while the store is still reachable, then it closes."""
    order: list[str] = []
    panic.register_epoch_bumper(lambda: order.append("bump") or "epoch")
    panic.register_closer(lambda: order.append("close"))

    panic.lock()

    assert order == ["bump", "close"]


def test_lock_is_resilient_to_a_failing_closer() -> None:
    """A closer that raises does not abort the panic: it still locks and drops key."""
    crypto.configure(enabled=True)
    crypto.unlock(crypto.generate_key())
    survived: list[str] = []
    panic.register_closer(lambda: (_ for _ in ()).throw(RuntimeError("engine gone")))
    panic.register_closer(lambda: survived.append("ran"))

    panic.lock()

    assert panic.is_locked() is True
    assert crypto.is_unlocked() is False
    assert survived == ["ran"]


def test_lock_is_idempotent() -> None:
    """Locking an already-locked orchestrator stays locked and re-runs teardown."""
    closes: list[int] = []
    panic.register_closer(lambda: closes.append(1))

    panic.lock()
    panic.lock()

    assert panic.is_locked() is True
    assert len(closes) == 2


def test_unlock_holds_key_bumps_epoch_and_clears_lock() -> None:
    """Unlock restores the key, bumps the epoch again, and clears the locked flag."""
    crypto.configure(enabled=True)
    key = crypto.generate_key()
    crypto.unlock(key)
    bumps: list[str] = []
    panic.register_epoch_bumper(lambda: bumps.append("bump") or "epoch")

    panic.lock()
    assert panic.is_locked() is True
    panic.unlock(key)

    assert panic.is_locked() is False
    assert crypto.is_unlocked() is True
    # Bumped once on lock and once on restore (sync.md section 8).
    assert bumps == ["bump", "bump"]


def test_unlock_stays_locked_if_epoch_bump_fails() -> None:
    """A restore whose epoch bump fails must not resume serving: the full_resync
    safety net (sync.md section 8) would be defeated, so the lock holds and the
    failure surfaces rather than being swallowed (issue #312 review)."""
    panic.register_epoch_bumper(lambda: (_ for _ in ()).throw(RuntimeError("db locked")))
    panic.lock()

    with pytest.raises(RuntimeError):
        panic.unlock()

    assert panic.is_locked() is True


def test_unlock_without_key_when_encryption_off() -> None:
    """With encryption off, unlock only clears the flag; no key is required."""
    panic.lock()
    panic.unlock()
    assert panic.is_locked() is False


def test_unlock_requires_a_key_under_encryption() -> None:
    """With encryption on and no key held, unlock refuses and stays locked."""
    crypto.configure(enabled=True)
    crypto.unlock(crypto.generate_key())
    panic.lock()

    with pytest.raises(crypto.SessionKeyUnavailableError):
        panic.unlock()

    assert panic.is_locked() is True


def test_reset_for_test_clears_callbacks_and_flag() -> None:
    """The test reset drops registered callbacks and the locked flag."""
    panic.register_closer(lambda: None)
    panic.register_epoch_bumper(lambda: "epoch")
    panic.lock()

    panic.reset_for_test()

    ran: list[str] = []
    panic.register_closer(lambda: ran.append("only-new"))
    panic.lock()
    assert ran == ["only-new"]


def test_lock_forgets_the_turn_note_memo() -> None:
    """The memo holds hashes of user messages; a panic must not leave them behind."""
    from orchestrator import agent
    from orchestrator.turn_notes import turn_note_key

    agent._DEFAULT_TURN_NOTES.put(turn_note_key("chat-1", 0, "call mom"), "[Sotto: note]")
    panic.lock()
    assert len(agent._DEFAULT_TURN_NOTES) == 0


def test_encrypted_store_without_a_key_is_locked_with_no_panic() -> None:
    """Encryption on and no key held is locked even though no panic ever ran."""
    crypto.configure(enabled=True)

    assert panic.is_locked() is True


def test_encrypted_store_with_a_key_is_not_locked() -> None:
    """Encryption on with a key held is not locked."""
    crypto.configure(enabled=True)
    crypto.unlock(crypto.generate_key())

    assert panic.is_locked() is False


def test_boot_locked_unlock_stays_locked_if_epoch_bump_fails() -> None:
    """A boot-locked unlock whose epoch bump fails stays locked and drops the key."""
    crypto.configure(enabled=True)
    panic.register_epoch_bumper(lambda: (_ for _ in ()).throw(RuntimeError("db locked")))

    with pytest.raises(RuntimeError):
        panic.unlock(crypto.generate_key())

    assert panic.is_locked() is True
    assert crypto.is_unlocked() is False


def test_panic_unlock_with_key_stays_locked_if_epoch_bump_fails() -> None:
    """A panic unlock that supplies a key and fails the epoch bump stays locked."""
    crypto.configure(enabled=True)
    crypto.unlock(crypto.generate_key())
    panic.register_epoch_bumper(lambda: (_ for _ in ()).throw(RuntimeError("db locked")))
    panic.lock()

    with pytest.raises(RuntimeError):
        panic.unlock(crypto.generate_key())

    assert panic.is_locked() is True
