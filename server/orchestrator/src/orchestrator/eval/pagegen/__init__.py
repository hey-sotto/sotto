# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors
"""Generates the design-site evaluation pages from committed eval data (#413).

Renders `docs/evaluations.html` and `docs/evaluations-methodology.html` from the
committed baseline report by filling `<!-- SLOT:name -->` markers in the two
templates under `templates/`. The templates carry the approved design mock
verbatim; this package only ever fills their data slots, never restyles them.
"""

from __future__ import annotations
