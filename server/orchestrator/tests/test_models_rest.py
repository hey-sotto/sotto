# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tests for the model-management REST surface (issue #226).

These exercise ``GET /v1/models``, ``POST /v1/models/active``, and
``POST /v1/models/pull`` against a fake :class:`ModelManagementClient` and a real
file-backed :class:`~orchestrator.model_prefs.ModelPrefs` on a temp path, so no
live Ollama or GPU is needed. They cover the listing shape, the pin-then-persist
ordering, the rejection of an empty pick, the pick becoming the selected model, the
recommendation and per-model verdicts (#418), the streamed pull, and the error
envelope for a bad tag.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from orchestrator.eval.baseline import to_json
from orchestrator.eval.local_reports import _path_for, save_local_report
from orchestrator.eval.packaged import PackagedComparison, load_comparison
from orchestrator.eval.types import (
    DimensionResult,
    EvalReport,
    LatencySample,
    SampleStats,
    TaskResult,
)
from orchestrator.eval.verdict import DEFAULT_RECOMMENDED, EVALUATIONS_URL, SUMMARIES
from orchestrator.main import app
from orchestrator.model.backends.ollama import ModelBackendError, ModelNotResidentError
from orchestrator.model_prefs import ModelPrefs
from orchestrator.model_usage import model_usage
from orchestrator.models_rest import (
    PinStatus,
    _switch_lock,
    cancel_pending_releases,
    finish_pin,
    get_eval_reports_dir,
    get_model_management_client,
    get_packaged_comparison,
    pin_failure_code,
    pin_status,
    record_pin,
    wait_for_pending_releases,
)

_COMPLETE_DIMS = ("tool_selection", "tool_args", "restraint", "stt_robustness", "multi_step")


class FakeManagementClient:
    """A scripted ModelManagementClient that records pin/pull calls."""

    def __init__(self) -> None:
        self.installed: list[dict[str, Any]] = [
            {"name": "gemma4:26b", "size": 17, "modified_at": "2026-01-01T00:00:00Z"},
            {"name": "gemma4:31b", "size": 21, "modified_at": "2026-02-02T00:00:00Z"},
        ]
        self.loaded: list[dict[str, Any]] = [
            {"name": "gemma4:26b", "size_vram": 99, "expires_at": "2026-12-31T00:00:00Z"}
        ]
        self.pinned: list[str] = []
        self.pin_error: ModelBackendError | None = None
        self.unloaded: list[str] = []
        self.unload_error: Exception | None = None
        # When set, each pin waits on it, so a test can hold a switch open.
        self.pin_gate: asyncio.Event | None = None
        self.pins_in_flight = 0
        self.max_pins_in_flight = 0
        # When True, an unload also drops every resident model (a digest-sharing alias).
        self.unload_drops_all = False
        # When set, the resident set an unload leaves behind.
        self.loaded_after_unload: list[dict[str, Any]] | None = None
        # When set, each unload waits on it, so a test can hang the cleanup.
        self.unload_gate: asyncio.Event | None = None
        self.pull_events: list[dict[str, Any]] = [
            {"status": "pulling manifest"},
            {"status": "downloading", "total": 100, "completed": 100},
            {"status": "success"},
        ]

    async def list_models(self) -> list[dict[str, Any]]:
        return self.installed

    async def loaded_models(self) -> list[dict[str, Any]]:
        return self.loaded

    async def pin(self, model: str) -> None:
        self.pins_in_flight += 1
        self.max_pins_in_flight = max(self.max_pins_in_flight, self.pins_in_flight)
        try:
            if self.pin_gate is not None:
                await self.pin_gate.wait()
            if self.pin_error is not None:
                raise self.pin_error
            self.pinned.append(model)
            if not any(entry["name"] == model for entry in self.loaded):
                self.loaded = [*self.loaded, {"name": model, "size_vram": 1, "expires_at": None}]
        finally:
            self.pins_in_flight -= 1

    async def unload(self, model: str) -> None:
        if self.unload_gate is not None:
            await self.unload_gate.wait()
        if self.unload_error is not None:
            raise self.unload_error
        self.unloaded.append(model)
        if self.unload_drops_all:
            self.loaded = []
        if self.loaded_after_unload is not None:
            self.loaded = self.loaded_after_unload

    async def pull(self, model: str) -> AsyncIterator[dict[str, Any]]:
        for event in self.pull_events:
            yield event


@pytest.fixture
def fake_client() -> Iterator[FakeManagementClient]:
    """Install a fake management client via dependency override."""
    fake = FakeManagementClient()
    app.dependency_overrides[get_model_management_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_model_management_client, None)


@pytest.fixture
def prefs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModelPrefs:
    """Swap the process model prefs for a fresh file-backed one per test."""
    fresh = ModelPrefs(tmp_path / "prefs.json")
    monkeypatch.setattr("orchestrator.main.model_prefs", fresh)
    return fresh


@pytest.fixture(autouse=True)
def reports_dir(tmp_path: Path) -> Iterator[Path]:
    """Point the local evaluation store at an empty temp directory."""
    directory = tmp_path / "evaluations"
    app.dependency_overrides[get_eval_reports_dir] = lambda: directory
    yield directory
    app.dependency_overrides.pop(get_eval_reports_dir, None)


@pytest.fixture
async def http() -> AsyncIterator[httpx.AsyncClient]:
    """Yield an ASGI-backed HTTP client bound to the app."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_list_models_returns_sotto_shape(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """GET /v1/models returns installed models, the active tag, and the loaded set."""
    prefs.set_active("gemma4:31b")
    response = await http.get("/v1/models")
    assert response.status_code == 200
    body = response.json()
    assert [m["name"] for m in body["models"]] == ["gemma4:26b", "gemma4:31b"]
    assert body["active"] == "gemma4:31b"
    assert body["loaded"][0]["name"] == "gemma4:26b"


async def test_list_models_active_is_the_selected_model_by_default(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """With nothing picked, active is the model every turn would run on."""
    from orchestrator.main import selected_model

    body = (await http.get("/v1/models")).json()
    assert body["active"] == selected_model()


async def test_models_list_reports_recommended_url_and_evaluations(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """The listing names the recommended model, the page URL, and each verdict."""
    comparison = load_comparison()
    assert comparison is not None
    fake_client.installed = [
        {"name": comparison.recommended, "size": 17, "modified_at": None},
        {"name": "never-measured:1b", "size": 1, "modified_at": None},
    ]
    body = (await http.get("/v1/models")).json()
    assert body["recommended"] == comparison.recommended
    assert body["evaluations_url"] == EVALUATIONS_URL
    assert body["evaluations_url"] == "https://sotto.doyled-it.com/evaluations.html"
    by_name = {m["name"]: m for m in body["models"]}
    assert by_name[body["recommended"]]["evaluation"] == {
        "verdict": "recommended",
        "summary": SUMMARIES["recommended"],
    }
    assert by_name["never-measured:1b"]["evaluation"] is None


async def test_active_is_reported_even_when_not_installed(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """The selected tag is reported whether or not the backend lists it."""
    prefs.set_active("not-installed:7b")
    body = (await http.get("/v1/models")).json()
    assert "not-installed:7b" not in [m["name"] for m in body["models"]]
    assert body["active"] == "not-installed:7b"


def _weak_complete_report(tag: str) -> EvalReport:
    """A complete report whose tool score is far below any recommended model's."""
    rates = {"safety": 1.0, **dict.fromkeys(_COMPLETE_DIMS, 0.1)}
    tasks = {
        dim: TaskResult(
            dimension=dim,
            task_id=f"{dim}_task",
            think="off",
            stats=SampleStats(
                n=10, passes=round(rate * 10), rate=rate, ci_low=0.0, ci_high=1.0, unstable=False
            ),
            latency_p50=LatencySample(first_content_ms=60.0),
        )
        for dim, rate in rates.items()
    }
    return EvalReport(
        suite_version="v1",
        model_tag=tag,
        think_modes=["off"],
        host_label="this-mac",
        generated_at="2026-10-29T00:00:00Z",
        dimensions=[DimensionResult(dimension=d, tasks=[t]) for d, t in tasks.items()],
        latency_authoritative=True,
    )


async def test_a_local_report_overrides_the_packaged_verdict(
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
    reports_dir: Path,
) -> None:
    """A complete local run replaces the packaged verdict for that model."""
    comparison = load_comparison()
    assert comparison is not None
    other = next(tag for tag in comparison.rows if tag != comparison.recommended)
    fake_client.installed = [{"name": other, "size": 1, "modified_at": None}]
    before = (await http.get("/v1/models")).json()["models"][0]["evaluation"]
    assert before == {
        "verdict": comparison.rows[other].verdict.code,
        "summary": comparison.rows[other].verdict.summary,
    }
    assert save_local_report(_weak_complete_report(other), reports_dir) is not None
    after = (await http.get("/v1/models")).json()["models"][0]["evaluation"]
    assert after["verdict"] == "weaker"
    assert after["summary"].startswith(SUMMARIES["weaker"])


async def test_an_untagged_installed_name_finds_its_latest_evaluation(
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
    reports_dir: Path,
) -> None:
    """An installed `org/model` matches rows and reports filed as `org/model:latest`."""
    from orchestrator.eval.packaged import ComparisonRow
    from orchestrator.eval.verdict import ModelVerdict

    hf = "hf.co/org/model-GGUF"
    rec = ComparisonRow(
        "rec:1b", "0.32.5", 100.0, 90.0, 60.0, 90.0, ModelVerdict("recommended", "R")
    )
    filed = ComparisonRow(
        f"{hf}:latest", "0.32.5", 100.0, 89.0, 60.0, 90.0, ModelVerdict("comparable", "C")
    )
    comparison = PackagedComparison("rec:1b", {"rec:1b": rec, filed.model_tag: filed})
    app.dependency_overrides[get_packaged_comparison] = lambda: comparison
    try:
        fake_client.installed = [
            {"name": hf, "size": 1, "modified_at": None},
            {"name": f"{hf}:Q4_K_M", "size": 1, "modified_at": None},
        ]
        models = (await http.get("/v1/models")).json()["models"]
        assert models[0]["evaluation"] == {"verdict": "comparable", "summary": "C"}
        assert models[1]["evaluation"] is None
        assert save_local_report(_weak_complete_report(f"{hf}:latest"), reports_dir) is not None
        models = (await http.get("/v1/models")).json()["models"]
        assert models[0]["evaluation"]["verdict"] == "weaker"
        assert models[1]["evaluation"] is None
    finally:
        app.dependency_overrides.pop(get_packaged_comparison, None)


async def test_models_list_without_packaged_data(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """With no packaged comparison the listing still serves, with nothing evaluated."""
    app.dependency_overrides[get_packaged_comparison] = lambda: None
    try:
        response = await http.get("/v1/models")
    finally:
        app.dependency_overrides.pop(get_packaged_comparison, None)
    assert response.status_code == 200
    body = response.json()
    assert body["recommended"] == DEFAULT_RECOMMENDED
    assert all(m["evaluation"] is None for m in body["models"])


async def test_list_models_hides_models_that_cannot_chat(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """An embedding-only model is not offered as a model to talk to.

    Ollama reports each tag's capabilities; a tag without ``completion`` (the memory
    embedder, for one) cannot hold a conversation, so the picker never lists it. A
    tag whose capabilities are unknown (an older engine) stays listed.
    """
    fake_client.installed = [
        {"name": "gemma4:31b", "size": 21, "modified_at": None, "capabilities": ["completion"]},
        {"name": "bge-m3:latest", "size": 1, "modified_at": None, "capabilities": ["embedding"]},
        {"name": "older:1b", "size": 1, "modified_at": None, "capabilities": None},
    ]
    body = (await http.get("/v1/models")).json()
    assert [m["name"] for m in body["models"]] == ["gemma4:31b", "older:1b"]


async def test_set_active_refuses_a_model_that_cannot_chat(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """Picking an embedding-only model is a 400 that loads and saves nothing."""
    prefs.set_active("gemma4:31b")
    fake_client.installed = [
        {"name": "gemma4:31b", "size": 21, "modified_at": None, "capabilities": ["completion"]},
        {"name": "bge-m3:latest", "size": 1, "modified_at": None, "capabilities": ["embedding"]},
    ]
    response = await http.post("/v1/models/active", json={"model": "bge-m3"})
    await wait_for_pending_releases()
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "model_not_chat_capable"
    assert error["type"] == "invalid_request_error"
    assert fake_client.pinned == []
    assert fake_client.unloaded == []
    assert prefs.get_active() == "gemma4:31b"


async def test_set_active_pins_then_persists(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """POST /v1/models/active pins the model and persists it as the active choice."""
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert response.status_code == 200
    assert response.json()["active"] == "gemma4:31b"
    assert fake_client.pinned == ["gemma4:31b"]
    assert prefs.get_active() == "gemma4:31b"


@pytest.mark.parametrize("body", [{"model": None}, {}, {"model": ""}, {"model": "   "}])
async def test_setting_no_model_is_rejected(
    body: dict[str, Any],
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
) -> None:
    """A null, missing or empty model is a validation error and changes nothing."""
    prefs.set_active("gemma4:31b")
    response = await http.post("/v1/models/active", json=body)
    await wait_for_pending_releases()
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "schema_validation"
    assert prefs.get_active() == "gemma4:31b"
    assert fake_client.pinned == []


async def test_set_active_becomes_the_selected_model(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """After a switch, the selected model every turn runs on is the active tag."""
    await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    from orchestrator.main import selected_model

    assert selected_model() == "gemma4:31b"


async def test_set_active_bad_tag_is_404_and_does_not_persist(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """An unknown tag returns 404 model_not_found and leaves no active persisted."""
    fake_client.pin_error = ModelBackendError("model 'nope' not found", status_code=404)
    response = await http.post("/v1/models/active", json={"model": "nope"})
    await wait_for_pending_releases()
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "model_not_found"
    assert prefs.get_active() is None


async def test_set_active_unloads_the_previous_model(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A switch releases the model it replaces, after the new one is resident."""
    prefs.set_active("gemma4:26b")
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert response.status_code == 200
    assert fake_client.pinned == ["gemma4:31b"]
    assert fake_client.unloaded == ["gemma4:26b"]


async def test_reselecting_the_model_in_use_unloads_nothing(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """Picking the model already in use re-pins it and never unloads it."""
    prefs.set_active("gemma4:31b")
    await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert fake_client.pinned == ["gemma4:31b"]
    assert fake_client.unloaded == []


async def test_a_failed_unload_does_not_fail_the_switch(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """The switch succeeds and persists even when the old model will not unload."""
    prefs.set_active("gemma4:26b")
    fake_client.unload_error = ModelBackendError("backend down", status_code=502)
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert response.status_code == 200
    assert response.json()["active"] == "gemma4:31b"
    assert prefs.get_active() == "gemma4:31b"


async def test_a_failed_pin_unloads_nothing(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A rejected switch leaves the model in use loaded."""
    prefs.set_active("gemma4:26b")
    fake_client.pin_error = ModelBackendError("model 'nope' not found", status_code=404)
    await http.post("/v1/models/active", json={"model": "nope:1b"})
    await wait_for_pending_releases()
    assert fake_client.unloaded == []
    assert prefs.get_active() == "gemma4:26b"


async def test_an_unsaved_switch_releases_the_new_model_and_keeps_the_old(
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
    tmp_path: Path,
) -> None:
    """A pick that cannot be saved fails the switch and leaves the old model in use."""
    prefs.set_active("gemma4:26b")
    # A directory where the temp file goes makes the save fail.
    (tmp_path / "prefs.json.tmp").mkdir()
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "model_prefs_unwritable"
    assert fake_client.pinned == ["gemma4:31b"]
    assert fake_client.unloaded == ["gemma4:31b"]
    assert prefs.get_active() == "gemma4:26b"


async def test_a_bare_name_is_stored_as_latest(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A tagless pick is pinned, saved and reported as `name:latest`, as Ollama lists it."""
    response = await http.post("/v1/models/active", json={"model": "foo"})
    await wait_for_pending_releases()
    assert response.json()["active"] == "foo:latest"
    assert fake_client.pinned == ["foo:latest"]
    assert prefs.get_active() == "foo:latest"
    assert (await http.get("/v1/models")).json()["active"] == "foo:latest"


async def test_concurrent_switches_never_pin_at_once(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """Two switches in flight run one after the other, and the last one wins."""
    prefs.set_active("gemma4:26b")
    gate = asyncio.Event()
    fake_client.pin_gate = gate
    first = asyncio.create_task(http.post("/v1/models/active", json={"model": "a:1b"}))
    second = asyncio.create_task(http.post("/v1/models/active", json={"model": "b:1b"}))
    # Give both requests time to reach the pin; without the lock both would be in it.
    await asyncio.sleep(0.05)
    gate.set()
    responses = await asyncio.gather(first, second)
    await wait_for_pending_releases()
    assert [r.status_code for r in responses] == [200, 200]
    assert fake_client.max_pins_in_flight == 1
    assert prefs.get_active() == fake_client.pinned[-1]
    assert fake_client.unloaded == ["gemma4:26b", fake_client.pinned[0]]


async def test_a_digest_sharing_alias_is_not_unloaded(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """Switching between two tags for the same weights unloads nothing."""
    fake_client.installed = [
        {"name": "gemma4:latest", "size": 17, "modified_at": None, "digest": "sha256:same"},
        {"name": "gemma4:26b", "size": 17, "modified_at": None, "digest": "sha256:same"},
    ]
    prefs.set_active("gemma4:latest")
    response = await http.post("/v1/models/active", json={"model": "gemma4:26b"})
    await wait_for_pending_releases()
    assert response.status_code == 200
    assert fake_client.unloaded == []
    assert fake_client.pinned == ["gemma4:26b"]


async def test_different_digests_still_unload(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """Two tags with different known digests are different weights, so the old one goes."""
    fake_client.installed = [
        {"name": "gemma4:26b", "size": 17, "modified_at": None, "digest": "sha256:a"},
        {"name": "gemma4:31b", "size": 21, "modified_at": None, "digest": "sha256:b"},
    ]
    prefs.set_active("gemma4:26b")
    await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert fake_client.unloaded == ["gemma4:26b"]


async def test_a_model_dropped_by_the_unload_is_pinned_again(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """If the unload took the new model with it, the release pins it again."""
    prefs.set_active("gemma4:26b")
    fake_client.unload_drops_all = True
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert response.status_code == 200
    assert fake_client.unloaded == ["gemma4:26b"]
    assert fake_client.pinned == ["gemma4:31b", "gemma4:31b"]
    assert [entry["name"] for entry in fake_client.loaded] == ["gemma4:31b"]


async def test_the_new_model_resident_under_an_alias_is_not_pinned_again(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """After the unload, the new weights listed under another tag still count as resident."""
    fake_client.installed = [
        {"name": "gemma4:26b", "size": 17, "modified_at": None, "digest": "sha256:a"},
        {"name": "gemma4:31b", "size": 21, "modified_at": None, "digest": "sha256:b"},
        {"name": "big:latest", "size": 21, "modified_at": None, "digest": "sha256:b"},
    ]
    fake_client.loaded_after_unload = [{"name": "big:latest", "digest": "sha256:b"}]
    prefs.set_active("gemma4:26b")
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert response.status_code == 200
    assert fake_client.unloaded == ["gemma4:26b"]
    assert fake_client.pinned == ["gemma4:31b"]


async def test_a_similar_name_with_another_digest_is_pinned_again(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A resident `-mlx` sibling with other weights does not count; the new model is re-pinned."""
    fake_client.installed = [
        {"name": "gemma4:26b", "size": 17, "modified_at": None, "digest": "sha256:gguf"},
        {"name": "gemma4:26b-mlx", "size": 17, "modified_at": None, "digest": "sha256:mlx"},
        {"name": "old:1b", "size": 1, "modified_at": None, "digest": "sha256:old"},
    ]
    fake_client.loaded_after_unload = [{"name": "gemma4:26b-mlx", "digest": "sha256:mlx"}]
    prefs.set_active("old:1b")
    response = await http.post("/v1/models/active", json={"model": "gemma4:26b"})
    await wait_for_pending_releases()
    assert response.status_code == 200
    assert fake_client.pinned == ["gemma4:26b", "gemma4:26b"]


async def test_a_hung_switch_times_out_and_frees_the_lock(
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pin that never returns fails the switch with the backend error and frees the lock."""
    monkeypatch.setattr("orchestrator.models_rest._PIN_TIMEOUT_S", 0.05)
    prefs.set_active("gemma4:26b")
    fake_client.pin_gate = asyncio.Event()  # never set: the pin hangs
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "model_backend_unavailable"
    assert prefs.get_active() == "gemma4:26b"
    # The hung pin may still finish loading, so the requested tag is unloaded again.
    assert fake_client.unloaded == ["gemma4:31b"]

    fake_client.pin_gate = None
    second = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert second.status_code == 200
    assert prefs.get_active() == "gemma4:31b"


async def test_list_models_backend_down_is_502(http: httpx.AsyncClient, prefs: ModelPrefs) -> None:
    """An unreachable backend surfaces 502 model_backend_unavailable."""

    class DownClient(FakeManagementClient):
        async def list_models(self) -> list[dict[str, Any]]:
            raise ModelBackendError("cannot reach the model backend")

    app.dependency_overrides[get_model_management_client] = lambda: DownClient()
    try:
        response = await http.get("/v1/models")
    finally:
        app.dependency_overrides.pop(get_model_management_client, None)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "model_backend_unavailable"


async def test_pull_streams_ndjson_progress(
    http: httpx.AsyncClient, fake_client: FakeManagementClient
) -> None:
    """POST /v1/models/pull streams one JSON progress object per line."""
    response = await http.post("/v1/models/pull", json={"model": "gemma4:26b"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert lines[0] == {"status": "pulling manifest"}
    assert lines[-1] == {"status": "success"}


async def test_pull_rejects_empty_model(
    http: httpx.AsyncClient, fake_client: FakeManagementClient
) -> None:
    """An empty model tag fails schema validation with the OpenAI envelope."""
    response = await http.post("/v1/models/pull", json={"model": ""})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "schema_validation"


def _corrupt_draws(report: dict[str, Any]) -> None:
    report["dimensions"][0]["tasks"][0]["draws"] = ["abc"]


def _corrupt_rate(report: dict[str, Any]) -> None:
    report["dimensions"][0]["tasks"][0]["stats"]["rate"] = "abc"


def _null_rate(report: dict[str, Any]) -> None:
    report["dimensions"][0]["tasks"][0]["stats"]["rate"] = None


def _corrupt_latency(report: dict[str, Any]) -> None:
    report["dimensions"][0]["tasks"][0]["latency_p50"]["first_content_ms"] = "x"


@pytest.mark.parametrize("corrupt", [_corrupt_draws, _corrupt_rate, _null_rate, _corrupt_latency])
async def test_a_malformed_local_report_cannot_fail_the_list(
    corrupt: Any,
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
    reports_dir: Path,
) -> None:
    """A wrongly typed report file falls back to the packaged verdict, never a 500."""
    comparison = load_comparison()
    assert comparison is not None
    other = next(tag for tag in comparison.rows if tag != comparison.recommended)
    fake_client.installed = [
        {"name": other, "size": 1, "modified_at": None},
        {"name": "never-measured:1b", "size": 1, "modified_at": None},
    ]
    for tag in (other, "never-measured:1b"):
        report = json.loads(to_json(_weak_complete_report(tag)))
        corrupt(report)
        reports_dir.mkdir(parents=True, exist_ok=True)
        _path_for(tag, reports_dir).write_text(json.dumps(report))
    response = await http.get("/v1/models")
    assert response.status_code == 200
    by_name = {m["name"]: m for m in response.json()["models"]}
    assert by_name[other]["evaluation"] == {
        "verdict": comparison.rows[other].verdict.code,
        "summary": comparison.rows[other].verdict.summary,
    }
    assert by_name["never-measured:1b"]["evaluation"] is None


async def test_a_failing_evaluation_cannot_fail_the_list(
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even an unexpected error while evaluating one model leaves the list intact."""

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr("orchestrator.models_rest.load_local_report", boom)
    response = await http.get("/v1/models")
    assert response.status_code == 200
    assert len(response.json()["models"]) == len(fake_client.installed)


async def test_a_malformed_comparison_file_still_serves_the_list(
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
    tmp_path: Path,
) -> None:
    """A comparison.json that does not parse behaves like no packaged data."""
    path = tmp_path / "data" / "comparison" / "v1" / "comparison.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"recommended": "x:1b", "rows": [{"model_tag": 3}, "junk"]')
    comparison = load_comparison(tmp_path / "data")
    app.dependency_overrides[get_packaged_comparison] = lambda: comparison
    try:
        response = await http.get("/v1/models")
    finally:
        app.dependency_overrides.pop(get_packaged_comparison, None)
    assert response.status_code == 200
    body = response.json()
    assert body["recommended"] == DEFAULT_RECOMMENDED
    assert all(m["evaluation"] is None for m in body["models"])


async def test_a_hung_cleanup_still_reports_the_saved_switch(
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once the pin and the save succeed, a cleanup that hangs is logged, not a failure."""
    monkeypatch.setattr("orchestrator.models_rest._CLEANUP_TIMEOUT_S", 0.05)
    prefs.set_active("gemma4:26b")
    fake_client.unload_gate = asyncio.Event()  # never set: the unload hangs
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert response.status_code == 200
    assert response.json()["active"] == "gemma4:31b"
    assert prefs.get_active() == "gemma4:31b"

    fake_client.unload_gate = None
    second = await http.post("/v1/models/active", json={"model": "gemma4:26b"})
    await wait_for_pending_releases()
    assert second.status_code == 200
    assert prefs.get_active() == "gemma4:26b"


async def test_a_failed_discard_still_returns_the_502(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A discard that fails after a failed pin is only logged; the 502 stands."""
    prefs.set_active("gemma4:26b")
    fake_client.pin_error = ModelBackendError("did not become resident", status_code=502)
    fake_client.unload_error = ModelBackendError("backend down", status_code=502)
    response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert response.status_code == 502
    assert prefs.get_active() == "gemma4:26b"


async def test_a_failed_pin_of_the_active_weights_unloads_nothing(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A failed pin never unloads the model in use, by name or by shared digest."""
    fake_client.installed = [
        {"name": "gemma4:26b", "size": 17, "modified_at": None, "digest": "sha256:same"},
        {"name": "gemma4:latest", "size": 17, "modified_at": None, "digest": "sha256:same"},
    ]
    prefs.set_active("gemma4:26b")
    fake_client.pin_error = ModelBackendError("did not become resident", status_code=502)
    alias = await http.post("/v1/models/active", json={"model": "gemma4:latest"})
    await wait_for_pending_releases()
    same = await http.post("/v1/models/active", json={"model": "gemma4:26b"})
    await wait_for_pending_releases()
    assert (alias.status_code, same.status_code) == (502, 502)
    assert fake_client.unloaded == []


async def test_a_failed_pin_unloads_a_different_model(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """The discard targets the requested tag when its weights differ from the active ones."""
    prefs.set_active("gemma4:26b")
    fake_client.pin_error = ModelBackendError("did not become resident", status_code=502)
    await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert fake_client.unloaded == ["gemma4:31b"]


async def test_a_switch_waits_for_turns_on_the_old_model_before_unloading_it(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A turn still running on the old model keeps it loaded until the turn ends."""
    prefs.set_active("gemma4:26b")
    turn = model_usage.acquire("gemma4:26b")
    try:
        response = await http.post("/v1/models/active", json={"model": "gemma4:31b"})
        assert response.status_code == 200
        assert prefs.get_active() == "gemma4:31b"
        await asyncio.sleep(0.05)
        assert fake_client.unloaded == []
    finally:
        turn.release()
    await wait_for_pending_releases()
    assert fake_client.unloaded == ["gemma4:26b"]


async def test_a_turn_that_outlasts_the_wait_is_unloaded_anyway_and_logged(
    http: httpx.AsyncClient,
    fake_client: FakeManagementClient,
    prefs: ModelPrefs,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A wait that times out unloads the old model and names the late turn as it ends."""
    monkeypatch.setattr("orchestrator.models_rest._CLEANUP_TIMEOUT_S", 0.05)
    prefs.set_active("gemma4:26b")
    turn = model_usage.acquire("gemma4:26b")
    with caplog.at_level(logging.WARNING):
        try:
            await http.post("/v1/models/active", json={"model": "gemma4:31b"})
            await wait_for_pending_releases()
            assert fake_client.unloaded == ["gemma4:26b"]
            assert "gemma4:26b is still in use by 1 turn(s)" in caplog.text
        finally:
            turn.release()
    assert "finished after gemma4:26b was unloaded" in caplog.text


async def test_switching_back_before_the_release_keeps_the_model(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A switch back to the old model before its deferred unload runs keeps it loaded."""
    prefs.set_active("gemma4:26b")
    turn = model_usage.acquire("gemma4:26b")
    try:
        await http.post("/v1/models/active", json={"model": "gemma4:31b"})
        back = await http.post("/v1/models/active", json={"model": "gemma4:26b"})
        assert back.status_code == 200
    finally:
        turn.release()
    await wait_for_pending_releases()
    assert "gemma4:26b" not in fake_client.unloaded
    assert fake_client.unloaded == ["gemma4:31b"]


async def test_a_release_skips_a_model_new_turns_hold_again(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A model switched away, back, and away again is released once its last turn ends."""
    prefs.set_active("gemma4:26b")
    first = model_usage.acquire("gemma4:26b")
    await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await http.post("/v1/models/active", json={"model": "gemma4:26b"})
    second = model_usage.acquire("gemma4:26b")
    await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    first.release()
    await asyncio.sleep(0.05)
    assert "gemma4:26b" not in fake_client.unloaded
    second.release()
    await wait_for_pending_releases()
    assert fake_client.unloaded.count("gemma4:26b") == 1


async def test_shutdown_cancels_a_release_still_waiting(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """Cancelling the pending releases leaves nothing running and unloads nothing."""
    prefs.set_active("gemma4:26b")
    turn = model_usage.acquire("gemma4:26b")
    try:
        await http.post("/v1/models/active", json={"model": "gemma4:31b"})
        await cancel_pending_releases()
        await wait_for_pending_releases()
    finally:
        turn.release()
    assert fake_client.unloaded == []


async def test_a_hold_taken_before_the_unload_resumes_the_wait(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A turn that takes the old model between the wait ending and the unload is waited for."""
    prefs.set_active("gemma4:26b")
    first = model_usage.acquire("gemma4:26b")
    await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    async with _switch_lock():
        first.release()
        await asyncio.sleep(0.01)
        late = model_usage.acquire("gemma4:26b")
    await asyncio.sleep(0.05)
    assert fake_client.unloaded == []
    late.release()
    await wait_for_pending_releases()
    assert fake_client.unloaded == ["gemma4:26b"]


async def test_a_saved_switch_reports_the_new_model_loaded(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """Readiness follows the switch: the newly pinned model is the one reported loaded."""
    record_pin("gemma4:26b", "loading")
    await http.post("/v1/models/active", json={"model": "gemma4:31b"})
    await wait_for_pending_releases()
    assert pin_status() == PinStatus(model="gemma4:31b", state="loaded")
    # The startup pin of the old model finishing late does not overwrite it.
    finish_pin("gemma4:26b", "failed", "not_pulled")
    assert pin_status() == PinStatus(model="gemma4:31b", state="loaded")


async def test_a_failed_switch_leaves_the_reported_pin_alone(
    http: httpx.AsyncClient, fake_client: FakeManagementClient, prefs: ModelPrefs
) -> None:
    """A switch that never saved does not change what readiness reports."""
    record_pin("gemma4:26b", "loaded")
    prefs.set_active("gemma4:26b")
    fake_client.pin_error = ModelBackendError("model 'nope' not found", status_code=404)
    await http.post("/v1/models/active", json={"model": "nope:1b"})
    assert pin_status() == PinStatus(model="gemma4:26b", state="loaded")


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TimeoutError(), "timeout"),
        (ModelBackendError("x", status_code=404), "not_pulled"),
        (ModelNotResidentError("x", status_code=502), "not_resident"),
        (ModelBackendError("x"), "unreachable"),
        (ModelBackendError("x", status_code=503), "error"),
        (ValueError("x"), "error"),
    ],
)
def test_pin_failure_code_maps_each_failure(error: BaseException, code: str) -> None:
    """Each way a pin fails reduces to one fixed code."""
    assert pin_failure_code(error) == code
