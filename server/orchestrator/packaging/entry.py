# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Frozen entry point: the same function the ``sotto-orchestrator`` script runs."""

import multiprocessing

from orchestrator.main import run

if __name__ == "__main__":
    multiprocessing.freeze_support()
    run()
