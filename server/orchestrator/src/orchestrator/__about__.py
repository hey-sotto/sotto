# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Single source of truth for the package version.

Keeping the version in one module lets both the package metadata and the
running application report an identical value.
"""

__version__: str = "0.35.1"
