# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Frozen entry point: the same function ``python -m recognizer`` runs."""

import multiprocessing

from recognizer.__main__ import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
