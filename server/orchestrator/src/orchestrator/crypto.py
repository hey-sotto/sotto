# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Client-side store encryption: an in-RAM session key and an AEAD envelope.

The mini holds only ciphertext at rest. The decryption key is supplied per session
by the paired phone (over the sidecar control stream) and held here in process
memory only, never written to disk; a lock (panic) drops it. This is the load-bearing
constraint from epic #309: the Mac must decrypt to run inference and memory recall
each turn, so "ciphertext at rest" means the key lives in RAM for the session and is
gone the moment the process exits or the operator locks it.

This module owns two pieces of process-global state:

- ``_enabled``: whether field-level store encryption is on. When off (the default,
  backward-compatible posture) the encrypted column types pass plaintext through and
  the store behaves exactly as before.
- ``_key``: the 32-byte session key, or ``None`` when locked. Held only here, only in
  RAM. There is no accessor that returns it and no code path that persists it.

The envelope is AES-256-GCM with a fresh random 96-bit nonce per call, serialized as
``sotto:enc:v1:`` + base64(nonce || ciphertext || tag). The version marker lets a
future scheme migration coexist and lets the column types tell an encrypted value
from a legacy plaintext one. GCM authenticates, so a wrong key or tampered ciphertext
fails loud on decrypt rather than returning garbage.

The canonical key delivery (phone over the transport) is wired separately; this module
exposes :func:`unlock` for that handler to call and :func:`configure_from_env` for the
local/dev bring-up path (``SOTTO_STORE_ENCRYPTION`` and an optional base64
``SOTTO_STORE_KEY``).
"""

from __future__ import annotations

import base64
import hmac
import os
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# Wire marker prefixing every ciphertext envelope. The ``v1`` names the scheme
# (AES-256-GCM, 96-bit nonce) so a later scheme can be introduced without
# ambiguity and so a stored value can be told apart from a legacy plaintext one.
ENVELOPE_PREFIX = "sotto:enc:v1:"

# AES-256 key length and GCM nonce length, in bytes.
_KEY_LEN = 32
_NONCE_LEN = 12
_TAG_LEN = 16

# Environment names for the local bring-up path. The canonical key source is the
# phone over the transport; these exist so a developer can run the encrypted store
# without the phone in the loop. ``SOTTO_STORE_KEY`` is base64 of 32 raw bytes.
ENCRYPTION_ENABLED_ENV = "SOTTO_STORE_ENCRYPTION"
STORE_KEY_ENV = "SOTTO_STORE_KEY"

# The fixed plaintext sealed into the store canary (issue #372). It is not a secret: the
# canary proves a key, it does not hide anything.
CANARY_PLAINTEXT = "sotto-store-canary-v1"

_TRUE_FLAGS = frozenset({"1", "true", "yes", "on"})


class SessionKeyUnavailableError(RuntimeError):
    """Raised when encryption is on but no session key is held (locked).

    This is the fail-loud posture: rather than silently persisting plaintext or
    returning ciphertext it cannot open, the store surfaces that the key has not
    been supplied for this session yet, or was dropped by a lock.
    """


class SealingPausedError(RuntimeError):
    """Raised by :func:`encrypt` while a key rotation rewrites the store (issue #468).

    A writer that seals during the rewrite would use the old key and could commit after
    the key switch, leaving a value nothing opens. Refusing the seal makes that writer
    fail loudly and retryably instead. The message carries no key or value.
    """


class RecallUnderEncryptionError(RuntimeError):
    """Raised when memory recall is enabled while the store is encrypted.

    The ``memory_vec`` embeddings are derived from plaintext and leak meaning even
    though the source rows are ciphertext, so recall is not safe to run against an
    encrypted store until the vector index itself is encrypted (issue #311). Rather
    than silently downgrade the security posture, the orchestrator fails loud at
    startup and the operator must turn ``SOTTO_MEMORY_ENABLED`` off.
    """


class DecryptError(RuntimeError):
    """Raised when a ciphertext cannot be authenticated and decrypted.

    A wrong key or a tampered or truncated envelope both land here: GCM's
    authentication tag fails, so decryption never returns unauthenticated bytes.
    """


# Process-global state. Module-level rather than a class instance because the
# encrypted column types resolve it at bind/result time with no handle to thread
# through, exactly as the peer-header and memory switches are read globally.
_enabled: bool = False
_key: bytes | None = None
_sealing_paused: bool = False


def configure(*, enabled: bool) -> None:
    """Set whether field-level store encryption is on.

    Does not touch the held key: a deployment may enable encryption before the key
    arrives (the fail-closed, locked state) and unlock later.

    Arguments:
        enabled: Whether the encrypted column types encrypt on write and require a
            key on read.
    """
    global _enabled
    _enabled = enabled


def configure_from_env() -> None:
    """Configure encryption from the environment (local/dev bring-up).

    Reads ``SOTTO_STORE_ENCRYPTION`` (the on/off flag) and, when set, the optional
    base64 ``SOTTO_STORE_KEY`` to unlock immediately. Encryption on with no key is a
    valid locked state: the key may instead arrive from the phone over the transport.
    """
    configure(enabled=os.environ.get(ENCRYPTION_ENABLED_ENV, "").strip().lower() in _TRUE_FLAGS)
    raw_b64 = os.environ.get(STORE_KEY_ENV, "").strip()
    if raw_b64:
        unlock_from_b64(raw_b64)


def encryption_enabled() -> bool:
    """Return whether field-level store encryption is on.

    Returns:
        True when the encrypted column types encrypt at rest.
    """
    return _enabled


def generate_key() -> bytes:
    """Return a fresh cryptographically random 32-byte session key.

    Returns:
        32 bytes suitable as an AES-256 key.
    """
    return secrets.token_bytes(_KEY_LEN)


def unlock(raw: bytes) -> None:
    """Hold a session key in RAM for the process (never persisted).

    Arguments:
        raw: The 32-byte AES-256 key, typically supplied by the paired phone.

    Raises:
        ValueError: If the key is not exactly 32 bytes.
    """
    if len(raw) != _KEY_LEN:
        raise ValueError(f"session key must be {_KEY_LEN} bytes, got {len(raw)}")
    global _key
    _key = bytes(raw)


def unlock_from_b64(raw_b64: str) -> None:
    """Hold a session key supplied as base64 of 32 raw bytes.

    Arguments:
        raw_b64: Base64 (standard alphabet) encoding of the 32-byte key.

    Raises:
        ValueError: If the decoded key is not exactly 32 bytes or is not valid base64.
    """
    try:
        raw = base64.b64decode(raw_b64, validate=True)
    except (ValueError, base64.binascii.Error) as exc:  # type: ignore[attr-defined]
        raise ValueError("SOTTO_STORE_KEY is not valid base64") from exc
    unlock(raw)


def lock() -> None:
    """Drop the held session key (panic/lock).

    After this call the store is fail-closed: any encrypt or decrypt raises
    :class:`SessionKeyUnavailableError` until a key is supplied again. In-flight
    turns already holding plaintext in memory cannot be scrubbed; this stops all
    future reads and writes.
    """
    global _key
    _key = None


def is_unlocked() -> bool:
    """Return whether a session key is currently held.

    Returns:
        True when encrypt/decrypt can run, False when locked.
    """
    return _key is not None


def key_matches(candidate: bytes) -> bool:
    """Return whether ``candidate`` equals the held session key, in constant time.

    The held key has no accessor on purpose; rotation (issue #468) needs to know that
    the caller really holds it, and nothing more.

    Arguments:
        candidate: The key a caller offered.

    Returns:
        True only when a key is held and ``candidate`` is byte-for-byte equal to it.
    """
    key = _key
    return key is not None and hmac.compare_digest(key, candidate)


def pause_sealing() -> None:
    """Make :func:`encrypt` refuse until :func:`resume_sealing` (a key rotation, #468)."""
    global _sealing_paused
    _sealing_paused = True


def resume_sealing() -> None:
    """Let :func:`encrypt` seal again. Idempotent."""
    global _sealing_paused
    _sealing_paused = False


def sealing_paused() -> bool:
    """Return whether :func:`encrypt` is refusing because a key rotation is rewriting."""
    return _sealing_paused


def _require_key() -> bytes:
    """Return the held key or fail loud when locked.

    Returns:
        The 32-byte session key.

    Raises:
        SessionKeyUnavailableError: When no key is held.
    """
    key = _key
    if key is None:
        raise SessionKeyUnavailableError(
            "store encryption is enabled but no session key is held; "
            "the key must be supplied by the paired phone (or SOTTO_STORE_KEY) this session"
        )
    return key


def encrypt(plaintext: str) -> str:
    """Encrypt a UTF-8 string into a versioned AES-256-GCM envelope.

    Arguments:
        plaintext: The value to protect.

    Returns:
        ``sotto:enc:v1:`` + base64(nonce || ciphertext || tag).

    Raises:
        SealingPausedError: While a key rotation is rewriting the store.
        SessionKeyUnavailableError: When encryption is enabled but locked.
    """
    if _sealing_paused:
        raise SealingPausedError("the store key is being rotated; retry shortly")
    return encrypt_with_key(_require_key(), plaintext)


def encrypt_with_key(key: bytes, plaintext: str) -> str:
    """Encrypt a UTF-8 string under an explicit key, without holding it.

    Arguments:
        key: The 32-byte AES-256 key to seal with.
        plaintext: The value to protect.

    Returns:
        ``sotto:enc:v1:`` + base64(nonce || ciphertext || tag).
    """
    nonce = secrets.token_bytes(_NONCE_LEN)
    sealed = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return ENVELOPE_PREFIX + base64.b64encode(nonce + sealed).decode("ascii")


def is_envelope(value: str) -> bool:
    """Return whether a stored string is one of this module's ciphertext envelopes.

    Arguments:
        value: A stored column value.

    Returns:
        True when the value carries the envelope marker (so it must be decrypted).
    """
    return value.startswith(ENVELOPE_PREFIX)


def is_well_formed_envelope(value: str) -> bool:
    """Return whether a string is a structurally valid envelope (case-sensitive prefix).

    Checks the marker, strict base64, and at least a nonce plus a GCM tag of bytes. It
    says nothing about the key: a stray plaintext that merely starts with the marker
    fails here, so it is never taken as evidence about a key (issue #372).

    Arguments:
        value: A stored string.

    Returns:
        True when the value could be an envelope this module produced.
    """
    if not value.startswith(ENVELOPE_PREFIX):
        return False
    try:
        blob = base64.b64decode(value[len(ENVELOPE_PREFIX) :], validate=True)
    except ValueError:
        return False
    return len(blob) >= _NONCE_LEN + _TAG_LEN


def decrypt(token: str) -> str:
    """Decrypt a versioned envelope produced by :func:`encrypt`.

    Arguments:
        token: The ``sotto:enc:v1:`` envelope string.

    Returns:
        The original UTF-8 plaintext.

    Raises:
        SessionKeyUnavailableError: When encryption is enabled but locked.
        DecryptError: When the key is wrong or the envelope is tampered or malformed.
    """
    return decrypt_with_key(_require_key(), token)


def decrypt_with_key(key: bytes, token: str) -> str:
    """Decrypt an envelope under an explicit key, without holding it.

    Lets unlock prove an offered key before the process-global key is set (issue #372).

    Arguments:
        key: The 32-byte AES-256 key to try.
        token: The ``sotto:enc:v1:`` envelope string.

    Returns:
        The original UTF-8 plaintext.

    Raises:
        DecryptError: When the key is wrong or the envelope is tampered or malformed.
    """
    body = token[len(ENVELOPE_PREFIX) :]
    try:
        blob = base64.b64decode(body, validate=True)
        nonce, sealed = blob[:_NONCE_LEN], blob[_NONCE_LEN:]
        return AESGCM(key).decrypt(nonce, sealed, None).decode("utf-8")
    except (InvalidTag, ValueError) as exc:
        raise DecryptError("could not decrypt store value (wrong key or tampered data)") from exc


def assert_recall_safe(memory_enabled: bool) -> None:
    """Fail loud when memory recall is on under an encrypted store (issue #311).

    Recall reads the ``memory_vec`` index, whose embeddings are plaintext-derived
    and leak meaning, so it must stay off (``SOTTO_MEMORY_ENABLED=false``) while the
    store is encrypted, unless and until the vector index is encrypted too. This is
    checked at startup so a misconfiguration cannot silently weaken the posture.

    Arguments:
        memory_enabled: Whether request-time memory recall is configured on.

    Raises:
        RecallUnderEncryptionError: When encryption and recall are both on.
    """
    if _enabled and memory_enabled:
        raise RecallUnderEncryptionError(
            "SOTTO_MEMORY_ENABLED cannot be on while store encryption is enabled: "
            "memory embeddings are plaintext-derived and would leak meaning at rest"
        )


def reset_for_test() -> None:
    """Reset the process crypto state to the default (disabled, locked).

    Test-only helper so a test that toggles encryption or unlocks a key does not
    leak that state into the next test.
    """
    global _enabled, _key, _sealing_paused
    _enabled = False
    _key = None
    _sealing_paused = False
