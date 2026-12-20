# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Entry point: ``python -m recognizer``. Binds loopback only, access log off."""

from __future__ import annotations

import logging

import uvicorn

from recognizer.app import create_app
from recognizer.config import BIND_HOST, Settings
from recognizer.engine import Engine


def uvicorn_config(settings: Settings, engine: Engine | None = None) -> uvicorn.Config:
    """The server config. Access logs stay off because they carry query strings."""
    return uvicorn.Config(
        create_app(settings, engine),
        host=BIND_HOST,
        port=settings.port,
        access_log=False,
        log_config=None,
        log_level="info",
        # Disk-free: no uvicorn reload, no proxy headers from a network that cannot exist.
        proxy_headers=False,
        server_header=False,
    )


def main() -> None:
    """Run the service until stopped."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.Server(uvicorn_config(Settings.from_env())).run()


if __name__ == "__main__":
    main()
