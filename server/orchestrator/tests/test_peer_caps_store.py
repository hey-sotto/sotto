# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The phone's last ``caps.report`` is kept in the chat store (sealed with it) across a restart."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import text

from orchestrator import crypto
from orchestrator.sql_store import SqlChatStore, build_store
from orchestrator.store import ChatStore, InMemoryChatStore, PeerCaps

KEY = bytes(range(32))


@pytest.fixture(params=["memory", "sql"])
def any_store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ChatStore]:
    if request.param == "memory":
        yield InMemoryChatStore()
        return
    store = build_store(f"sqlite+pysqlite:///{tmp_path / 'caps.db'}")
    assert isinstance(store, SqlChatStore)
    yield store
    store.close()


def test_a_saved_report_loads_back(any_store: ChatStore) -> None:
    any_store.save_peer_caps(
        "peer-a", PeerCaps(granted=["alarms", "sms"], requestable=["phone_call"], shizuku=True)
    )
    assert any_store.load_peer_caps() == {
        "peer-a": PeerCaps(granted=["alarms", "sms"], requestable=["phone_call"], shizuku=True)
    }


def test_a_newer_report_replaces_the_peers_older_one(any_store: ChatStore) -> None:
    any_store.save_peer_caps("peer-a", PeerCaps(granted=["alarms"], requestable=[], shizuku=False))
    any_store.save_peer_caps("peer-a", PeerCaps(granted=[], requestable=[], shizuku=False))
    any_store.save_peer_caps("peer-b", PeerCaps(granted=["sms"], requestable=[], shizuku=False))
    loaded = any_store.load_peer_caps()
    assert set(loaded) == {"peer-a", "peer-b"}
    assert loaded["peer-a"].granted == []


def test_nothing_saved_loads_empty(any_store: ChatStore) -> None:
    assert any_store.load_peer_caps() == {}


def test_the_sql_store_seals_the_report_and_keeps_it_across_a_reopen(tmp_path: Path) -> None:
    url = f"sqlite+pysqlite:///{tmp_path / 'sealed.db'}"
    crypto.configure(enabled=True)
    crypto.unlock(KEY)
    try:
        store = build_store(url)
        assert isinstance(store, SqlChatStore)
        store.save_peer_caps("peer-a", PeerCaps(granted=["alarms"], requestable=[], shizuku=False))
        with store._engine.begin() as conn:
            raw = conn.execute(text("SELECT caps FROM peer_caps")).scalar_one()
        assert "alarms" not in raw
        assert "sotto:enc:v1:" in raw
        store.close()
        reopened = build_store(url)
        assert isinstance(reopened, SqlChatStore)
        assert reopened.load_peer_caps()["peer-a"].granted == ["alarms"]
        reopened.close()
    finally:
        crypto.reset_for_test()
