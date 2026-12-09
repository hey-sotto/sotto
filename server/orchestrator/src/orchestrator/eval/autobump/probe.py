# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The production switcher probe (#53, spec section 11 step 4).

`health_loaded` reads the orchestrator's peer-exempt `/health/ready` on loopback.
`complete_one_token` sends a one-token chat completion through the orchestrator's own route
(`POST /v1/chat/completions`, `model: "sotto"`, `max_tokens: 1`, `store: false`), so an
orchestrator that is up but cannot serve a turn fails the check. The route refuses a request with
no `X-Sotto-Peer` header, so the probe stamps the Mac's own endpoint id, read from the local
sidecar's `hello` exactly as the mac-app does (`SidecarPeerIdentity`). That keeps the peer check
armed; `SOTTO_ALLOW_MISSING_PEER` is never needed. Both calls are loopback-only, never follow a
redirect and return False on any error, so the switcher reads a failure as "not verified".
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from orchestrator.eval.autobump.services import Http, UrllibHttp, _NoRedirect, _require_loopback
from orchestrator.model.tags import canonical_tag
from orchestrator.sidecar.client import SidecarClient

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 120.0
SOCKET_TIMEOUT = 5.0

PostJson = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]


def post_json(
    url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
) -> dict[str, Any]:
    """POST JSON to a loopback URL and decode the JSON object that comes back.

    Arguments:
        url: An http URL whose host is loopback.
        headers: Extra request headers.
        payload: The JSON body.
        timeout: Seconds to wait.

    Returns:
        The decoded object.

    Raises:
        ValueError: The URL is not plain http to a loopback host, or the answer is not an object.
    """
    _require_loopback(url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    with opener.open(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("the answer is not a JSON object")
    return data


def sidecar_peer_id(socket_path: Path) -> Callable[[], str]:
    """Build a function that reads the Mac's own endpoint id from the local sidecar.

    Arguments:
        socket_path: The sidecar's control socket.

    Returns:
        A function returning the lowercase hex node id (it connects on each call).
    """

    async def read() -> str:
        client = SidecarClient(socket_path, connect_timeout=SOCKET_TIMEOUT, reconnect=False)
        try:
            return await client.own_device_id()
        finally:
            await client.aclose()

    return lambda: asyncio.run(read())


class LoopbackProbe:
    """The switcher's `Probe`, over the local orchestrator.

    Arguments:
        orchestrator_url: The orchestrator base URL, for example `http://127.0.0.1:8000`.
        http: The JSON GET client.
        post: The JSON POST function.
        peer_id: Returns the peer id to stamp (the Mac's own endpoint id).
        timeout: Seconds to wait for each call.
    """

    def __init__(
        self,
        orchestrator_url: str,
        *,
        http: Http | None = None,
        post: PostJson = post_json,
        peer_id: Callable[[], str],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        _require_loopback(orchestrator_url)
        self._orch = orchestrator_url.rstrip("/")
        self._http = http or UrllibHttp()
        self._post = post
        self._peer_id = peer_id
        self._timeout = timeout

    def health_loaded(self, model: str) -> bool:
        """Report whether `/health/ready` shows `model` as `loaded`."""
        try:
            data = self._http.get_json(f"{self._orch}/health/ready", self._timeout)
            info = data.get("model")
            return bool(
                data.get("status") == "ready"
                and isinstance(info, dict)
                and info.get("state") == "loaded"
                and info.get("ready") is True
                and canonical_tag(str(info.get("name"))) == canonical_tag(model)
            )
        except Exception:
            log.info("probe: the orchestrator is not ready")
            return False

    def complete_one_token(self, model: str) -> bool:
        """Report whether the orchestrator answers a one-token completion.

        Arguments:
            model: The model the switch verified (the orchestrator picks its own selected model;
                a mismatch is caught by `health_loaded`).

        Returns:
            True when the route answers with at least one choice.
        """
        try:
            data = self._post(
                f"{self._orch}/v1/chat/completions",
                {"X-Sotto-Peer": self._peer_id()},
                {
                    "model": "sotto",
                    "messages": [{"role": "user", "content": "ok"}],
                    "max_tokens": 1,
                    "stream": False,
                    "store": False,
                },
                self._timeout,
            )
            choices = data.get("choices")
            return isinstance(choices, list) and len(choices) > 0
        except Exception:
            log.info("probe: the one-token completion failed")
            return False
