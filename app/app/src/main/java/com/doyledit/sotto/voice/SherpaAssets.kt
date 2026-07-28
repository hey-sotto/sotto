// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import android.content.res.AssetManager

/**
 * Verify every asset exists before handing paths to sherpa. sherpa aborts the whole process
 * natively (uncatchable) when a model file is missing, so this turns a missing asset into an
 * ordinary Kotlin exception the caller can catch and degrade from. Shared by the on-device
 * speech engines, none of which ship their models in the repo (see
 * `scripts/fetch-sherpa-models.sh`).
 *
 * Arguments:
 *     assets: The asset manager the model paths are resolved against.
 *     paths: The asset paths that must all be present.
 */
internal fun requireAssets(
    assets: AssetManager,
    vararg paths: String,
) {
    for (path in paths) {
        check(runCatching { assets.open(path).close() }.isSuccess) { "missing asset: $path" }
    }
}
