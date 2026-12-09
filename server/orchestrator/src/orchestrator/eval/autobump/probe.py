# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The production switcher probe (#53, spec section 11 step 4).

`health_loaded` reads the orchestrator's peer-exempt `/health/ready` on loopback. The one-token
completion goes to Ollama's own loopback `/api/generate` with `num_predict: 1`, not through the
orchestrator: the orchestrator's completion route needs the `X-Sotto-Peer` header that only the
sidecar stamps, and forging one from a local process would defeat the check that route exists to
make. The engine answering a one-token generation for the recommended model is the part of the
spec's check that the swap can break. Both calls are loopback-only, never follow a redirect and
return False on any error, so the switcher reads a failure as "not verified".
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from orchestrator.eval.autobump.services import Http, UrllibHttp
from orchestrator.model.tags import canonical_tag

log = logging.getLogger(__name__)

_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_TIMEOUT = 60.0

PostJson = Callable[[str, dict[str, Any], float], dict[str, Any]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


def _require_loopback(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in _LOOPBACK:
        raise ValueError("only loopback http URLs are allowed")


def post_json(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    """POST JSON to a loopback URL and decode the JSON object that comes back.

    Arguments:
        url: An http URL whose host is loopback.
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
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("the answer is not a JSON object")
    return data


class LoopbackProbe:
    """The switcher's `Probe`, over the local orchestrator and Ollama.

    Arguments:
        orchestrator_url: The orchestrator base URL, for example `http://127.0.0.1:8000`.
        ollama_url: The Ollama base URL.
        http: The JSON GET client.
        post: The JSON POST function.
        timeout: Seconds to wait for each call.
    """

    def __init__(
        self,
        orchestrator_url: str,
        ollama_url: str,
        *,
        http: Http | None = None,
        post: PostJson = post_json,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        _require_loopback(orchestrator_url)
        _require_loopback(ollama_url)
        self._orch = orchestrator_url.rstrip("/")
        self._ollama = ollama_url.rstrip("/")
        self._http = http or UrllibHttp()
        self._post = post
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
        """Report whether Ollama answers a one-token generation for `model`."""
        try:
            data = self._post(
                f"{self._ollama}/api/generate",
                {
                    "model": model,
                    "prompt": "ok",
                    "stream": False,
                    "think": False,
                    "options": {"num_predict": 1},
                },
                self._timeout,
            )
            return isinstance(data.get("response"), str) and data.get("done") is True
        except Exception:
            log.info("probe: the one-token completion failed")
            return False
