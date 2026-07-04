# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Packaged data fixtures shipped with the orchestrator.

Currently the labeled recall-quality corpus (``memory_recall.json``) the memory
recall harness scores against (docs/specs/testing.md section 9b, issue #82). Shipping
it as package data means the harness reads the identical fixture from a source
checkout or an installed wheel.
"""
