# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Audio and text never reach disk or logs, and the service makes no network calls."""

import builtins
import logging
import os
import socket
import tempfile
import threading
import time

import httpx

from recognizer.__main__ import uvicorn_config
from recognizer.app import create_app
from recognizer.config import Settings

from .conftest import OGG, URL, FakeEngine, chunks, ogg_utterance

SECRET = "zebra quokka 9931"
# The test client's own loggers are not the service; only service-side records count.
_CLIENT_LOGGERS = ("httpx", "httpcore")


def service_records(caplog):
    return [r for r in caplog.records if not r.name.startswith(_CLIENT_LOGGERS)]


def _tree(*roots: str) -> dict[str, tuple[float, int]]:
    seen = {}
    for root in roots:
        for base, _, files in os.walk(root):
            for f in files:
                p = os.path.join(base, f)
                st = os.stat(p)
                seen[p] = (st.st_mtime_ns, st.st_size)
    return seen


async def test_no_file_is_written_or_created_during_a_request(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    before = _tree(str(tmp_path))
    opened = []
    real_open = builtins.open

    def spy_open(file, mode="r", *a, **k):
        opened.append((str(file), mode))
        if any(c in mode for c in "wax+"):
            raise AssertionError(f"write open during a request: {file} {mode}")
        return real_open(file, mode, *a, **k)

    def banned(*a, **k):
        raise AssertionError("temp file API used during a request")

    for name in (
        "NamedTemporaryFile",
        "TemporaryFile",
        "SpooledTemporaryFile",
        "mkstemp",
        "mkdtemp",
    ):
        monkeypatch.setattr(tempfile, name, banned)
    real_os_open = os.open

    def spy_os_open(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND):
            raise AssertionError(f"os.open for writing during a request: {path}")
        return real_os_open(path, flags, *a, **k)

    app = create_app(Settings(), FakeEngine(SECRET))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://r") as c:
        monkeypatch.setattr(builtins, "open", spy_open)
        monkeypatch.setattr(os, "open", spy_os_open)
        r = await c.post(
            URL + "?response_format=verbose_json", content=chunks(ogg_utterance()), headers=OGG
        )
        assert r.status_code == 200
        assert r.json()["text"] == SECRET
    assert _tree(str(tmp_path)) == before


async def test_no_log_line_carries_audio_or_text(caplog):
    caplog.set_level(logging.DEBUG)
    data = ogg_utterance()
    app = create_app(Settings(), FakeEngine(SECRET))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://r") as c:
        r = await c.post(
            URL + "?prompt=" + SECRET.replace(" ", "+"), content=chunks(data), headers=OGG
        )
        assert r.status_code == 200
        # error paths too
        await c.post(URL, content=chunks(b"RIFF" + bytes(300)), headers=OGG)
    assert any(rec.name == "recognizer" for rec in service_records(caplog))  # we did log something
    recs = service_records(caplog)
    blob = "\n".join(rec.getMessage() for rec in recs) + "\n".join(
        str(rec.exc_text) + str(rec.args) for rec in recs
    )
    assert "zebra" not in blob and "quokka" not in blob
    assert "OggS" not in blob and data[200:240].hex() not in blob
    assert repr(data[200:220]) not in blob


async def test_no_network_calls(monkeypatch):
    def no_connect(self, *a, **k):
        raise AssertionError("network call from the recognizer service")

    monkeypatch.setattr(socket.socket, "connect", no_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", no_connect)
    monkeypatch.setattr(socket, "create_connection", no_connect)
    app = create_app(Settings(), FakeEngine())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://r") as c:
        r = await c.post(URL, content=chunks(ogg_utterance()), headers=OGG)
        assert r.status_code == 200


def test_uvicorn_config_is_loopback_with_no_access_log():
    cfg = uvicorn_config(Settings(), engine=FakeEngine())
    assert cfg.host == "127.0.0.1"
    assert cfg.access_log is False
    assert cfg.log_config is None
    assert cfg.proxy_headers is False


def test_real_server_binds_loopback_and_never_logs_the_query(caplog):
    import uvicorn

    caplog.set_level(logging.DEBUG)
    cfg = uvicorn_config(Settings(port=0), engine=FakeEngine(SECRET))
    server = uvicorn.Server(cfg)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        host, port = server.servers[0].sockets[0].getsockname()[:2]
        assert host == "127.0.0.1"
        r = httpx.post(
            f"http://127.0.0.1:{port}{URL}?prompt=zebra+quokka+9931",
            content=ogg_utterance(),
            headers=OGG,
        )
        assert r.status_code == 200
    finally:
        server.should_exit = True
        thread.join(5)
    recs = service_records(caplog)
    assert any(r.name.startswith("uvicorn") for r in recs)  # the server did log (startup)
    blob = "\n".join(rec.getMessage() for rec in recs)
    assert "zebra" not in blob and "quokka" not in blob and "prompt=" not in blob
