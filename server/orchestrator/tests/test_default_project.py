# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the implicit default project, which must survive a process restart."""

from __future__ import annotations

import contextlib
import threading
from dataclasses import replace

import pytest

from orchestrator import main
from orchestrator.store import InMemoryChatStore, Page, Project, ProjectId


@pytest.fixture
def fresh_store(monkeypatch: pytest.MonkeyPatch) -> InMemoryChatStore:
    """Swap the process store for an empty in-memory one with no cached default.

    Returns:
        The fresh store backing the app for this test.
    """
    fresh = InMemoryChatStore()
    monkeypatch.setattr("orchestrator.main.store", fresh)
    monkeypatch.setattr("orchestrator.main._default_project_id", None)
    return fresh


def _backdate(store: InMemoryChatStore, project_id: ProjectId, created_at: float) -> None:
    """Set a project's creation time, since the in-memory store stamps it on create.

    Arguments:
        store: The in-memory store holding the project.
        project_id: The project to backdate.
        created_at: The Unix timestamp to record.
    """
    # Private access: ChatStore.create_project takes no created_at, so the row is restamped here.
    store._projects[project_id] = replace(store._projects[project_id], created_at=created_at)


def _project_count(store: InMemoryChatStore) -> int:
    """Count every project the store holds, across all pages.

    Arguments:
        store: The store to count.

    Returns:
        The number of projects.
    """
    total = 0
    cursor: str | None = None
    while True:
        page = store.list_projects(limit=50, cursor=cursor)
        total += len(page.items)
        if page.next_cursor is None:
            return total
        cursor = page.next_cursor


def test_default_project_reuses_existing_after_restart(fresh_store: InMemoryChatStore) -> None:
    """A restart resolves to the oldest default project instead of creating another.

    Arguments:
        fresh_store: The empty store the app is pointed at.
    """
    older = fresh_store.create_project("default")
    newer = fresh_store.create_project("default")
    _backdate(fresh_store, older.id, 1_000.0)
    _backdate(fresh_store, newer.id, 2_000.0)
    before = _project_count(fresh_store)

    resolved = main._default_project()

    assert resolved.id == older.id
    assert _project_count(fresh_store) == before


def test_default_project_created_when_absent(fresh_store: InMemoryChatStore) -> None:
    """With no default project in the store, the first resolution creates one.

    Arguments:
        fresh_store: The empty store the app is pointed at.
    """
    created = main._default_project()

    assert created.name == main.DEFAULT_PROJECT_NAME
    assert fresh_store.get_project(created.id) is not None
    assert _project_count(fresh_store) == 1


def test_default_project_finds_oldest_across_pages(
    fresh_store: InMemoryChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The oldest default is found beyond the first page, so the walk follows cursors.

    The page size is shrunk so 62 projects span several pages, and the oldest default
    (last in newest-first order) only appears on a page after the first.

    Arguments:
        fresh_store: The empty store the app is pointed at.
        monkeypatch: Pytest fixture used to shrink the page size and count page reads.
    """
    monkeypatch.setattr("orchestrator.main._DEFAULT_LOOKUP_PAGE_SIZE", 10)
    oldest = fresh_store.create_project("default")
    _backdate(fresh_store, oldest.id, 1_000.0)
    for index in range(60):
        other = fresh_store.create_project(f"home {index}")
        _backdate(fresh_store, other.id, 2_000.0 + index)
    newer = fresh_store.create_project("default")
    _backdate(fresh_store, newer.id, 3_000.0)

    real_list_projects = fresh_store.list_projects
    page_reads: list[str | None] = []

    def counting_list_projects(limit: int = 50, cursor: str | None = None) -> Page[Project]:
        page_reads.append(cursor)
        return real_list_projects(limit=limit, cursor=cursor)

    monkeypatch.setattr(fresh_store, "list_projects", counting_list_projects)

    assert main._default_project().id == oldest.id
    assert len(page_reads) > 1
    assert page_reads[0] is None
    assert all(cursor is not None for cursor in page_reads[1:])


def test_default_project_concurrent_first_turns_create_one(
    fresh_store: InMemoryChatStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two threads resolving the default on an empty store create exactly one project.

    Each thread reads the empty project listing and then waits at a two-party barrier,
    so without the lock both would see nothing and each would create its own default.
    With the lock the second thread cannot read until the first has finished, so the
    barrier simply times out and is ignored.

    Arguments:
        fresh_store: The empty store the app is pointed at.
        monkeypatch: Pytest fixture used to hold each lookup at the barrier.
    """
    real_list_projects = fresh_store.list_projects
    rendezvous = threading.Barrier(2)

    def paused_list_projects(limit: int = 50, cursor: str | None = None) -> Page[Project]:
        page = real_list_projects(limit=limit, cursor=cursor)
        with contextlib.suppress(threading.BrokenBarrierError):
            rendezvous.wait(timeout=0.5)
        return page

    monkeypatch.setattr(fresh_store, "list_projects", paused_list_projects)
    resolved: list[str] = []

    def resolve() -> None:
        resolved.append(main._default_project().id)

    threads = [threading.Thread(target=resolve) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert len(resolved) == 2
    assert resolved[0] == resolved[1]
    assert _project_count(fresh_store) == 1


def test_default_project_is_cached_in_process(fresh_store: InMemoryChatStore) -> None:
    """Repeat resolutions in one process return the same project without creating one.

    Arguments:
        fresh_store: The empty store the app is pointed at.
    """
    first = main._default_project()
    second = main._default_project()

    assert first.id == second.id
    assert _project_count(fresh_store) == 1
