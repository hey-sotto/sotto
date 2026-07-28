# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Unit tests for the client-side store encryption primitive (issue #311).

These cover the in-RAM session key and the AES-256-GCM envelope in isolation from
the store: the key never has a disk path, encrypt/decrypt round-trips, a wrong key
fails to open ciphertext, and encrypt/decrypt fail loud while locked.
"""

from __future__ import annotations

import base64

import pytest

from orchestrator import crypto


@pytest.fixture(autouse=True)
def _reset_crypto_state():
    """Restore the process crypto state after each test.

    The session key and the enabled flag are process globals; a test that unlocks
    or enables them must not leak into the next.
    """
    yield
    crypto.reset_for_test()


def _key() -> bytes:
    """A deterministic 32-byte test key."""
    return bytes(range(32))


def test_new_session_key_generates_32_bytes() -> None:
    raw = crypto.generate_key()
    assert isinstance(raw, bytes)
    assert len(raw) == 32


def test_encrypt_round_trips_under_a_key() -> None:
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    token = crypto.encrypt("hello, world")
    assert token != "hello, world"
    assert token.startswith(crypto.ENVELOPE_PREFIX)
    assert crypto.decrypt(token) == "hello, world"


def test_encrypt_is_nondeterministic() -> None:
    """A fresh random nonce per call means identical plaintext yields distinct tokens."""
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    assert crypto.encrypt("same") != crypto.encrypt("same")


def test_decrypt_with_wrong_key_fails() -> None:
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    token = crypto.encrypt("secret")
    crypto.unlock(bytes([0xFF]) * 32)
    with pytest.raises(crypto.DecryptError):
        crypto.decrypt(token)


def test_encrypt_while_locked_fails_loud() -> None:
    crypto.configure(enabled=True)
    assert not crypto.is_unlocked()
    with pytest.raises(crypto.SessionKeyUnavailableError):
        crypto.encrypt("no key held")


def test_decrypt_while_locked_fails_loud() -> None:
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    token = crypto.encrypt("held briefly")
    crypto.lock()
    assert not crypto.is_unlocked()
    with pytest.raises(crypto.SessionKeyUnavailableError):
        crypto.decrypt(token)


def test_lock_drops_the_key() -> None:
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    assert crypto.is_unlocked()
    crypto.lock()
    assert not crypto.is_unlocked()


def test_unlock_rejects_wrong_length_key() -> None:
    with pytest.raises(ValueError):
        crypto.unlock(b"too short")


def test_unlock_from_b64() -> None:
    raw = _key()
    crypto.configure(enabled=True)
    crypto.unlock_from_b64(base64.b64encode(raw).decode("ascii"))
    assert crypto.is_unlocked()


def test_configure_from_env_reads_flag_and_key(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _key()
    monkeypatch.setenv("SOTTO_STORE_ENCRYPTION", "1")
    monkeypatch.setenv("SOTTO_STORE_KEY", base64.b64encode(raw).decode("ascii"))
    crypto.configure_from_env()
    assert crypto.encryption_enabled()
    assert crypto.is_unlocked()


def test_configure_from_env_enabled_without_key_stays_locked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Encryption on with no key is a valid, locked, fail-closed state (key arrives later)."""
    monkeypatch.setenv("SOTTO_STORE_ENCRYPTION", "1")
    monkeypatch.delenv("SOTTO_STORE_KEY", raising=False)
    crypto.configure_from_env()
    assert crypto.encryption_enabled()
    assert not crypto.is_unlocked()


def test_disabled_is_the_default() -> None:
    crypto.reset_for_test()
    assert not crypto.encryption_enabled()


def test_assert_recall_safe_raises_when_both_on() -> None:
    crypto.configure(enabled=True)
    with pytest.raises(crypto.RecallUnderEncryptionError):
        crypto.assert_recall_safe(memory_enabled=True)


def test_assert_recall_safe_ok_when_encryption_off() -> None:
    crypto.configure(enabled=False)
    crypto.assert_recall_safe(memory_enabled=True)  # no raise


def test_assert_recall_safe_ok_when_recall_off() -> None:
    crypto.configure(enabled=True)
    crypto.assert_recall_safe(memory_enabled=False)  # no raise


def test_session_key_is_never_written_to_disk(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key lives only in RAM: unlocking touches no file under the data dirs."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    crypto.configure(enabled=True)
    crypto.unlock(_key())
    crypto.encrypt("data")
    # No file anywhere under the fake home should contain the raw key bytes.
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert _key() not in path.read_bytes()
