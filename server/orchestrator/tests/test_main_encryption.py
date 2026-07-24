# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Startup wiring for store encryption (issue #311).

The memory stack builder fails loud when recall is configured on while the store
is encrypted, so a deployment cannot silently run plaintext-derived embeddings
against an encrypted store.
"""

from __future__ import annotations

import pytest

from orchestrator import crypto, main


@pytest.fixture(autouse=True)
def _reset_crypto_state():
    yield
    crypto.reset_for_test()


def test_build_memory_stack_rejects_recall_under_encryption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOTTO_MEMORY_ENABLED", "1")
    crypto.configure(enabled=True)
    with pytest.raises(crypto.RecallUnderEncryptionError):
        main._build_memory_stack()


def test_build_memory_stack_ok_with_recall_off_under_encryption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOTTO_MEMORY_ENABLED", "0")
    monkeypatch.setenv("DATABASE_URL", "memory")
    crypto.configure(enabled=True)
    store, retriever = main._build_memory_stack()
    assert retriever is None
    assert store is not None
