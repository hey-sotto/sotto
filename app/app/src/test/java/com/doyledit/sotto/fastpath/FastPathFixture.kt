// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import java.time.LocalTime

/** Loads the shared data file the Gradle build copies in as a test resource. */
object FastPathFixture {
    val contract: FastPathContract by lazy {
        FastPathContract.parse(resourceText("/fast-path.json") ?: error("fast-path.json missing"))
    }

    val matcher: FastPathMatcher by lazy { FastPathMatcher(contract) }

    val replies: FastPathReplies by lazy { FastPathReplies(contract) }

    /** The held-out file's text, or null while the lead has not added it. */
    fun heldOutText(): String? = resourceText("/fast-path-heldout.json")

    /** The clocks the grammar corpus is proven at, so no alarm hour depends on one `now`. */
    val clocks: List<LocalTime> =
        listOf(LocalTime.of(0, 0), LocalTime.of(6, 30), LocalTime.of(12, 0), LocalTime.of(18, 45))

    private fun resourceText(path: String): String? =
        FastPathFixture::class.java.getResourceAsStream(path)?.use { it.readBytes().toString(Charsets.UTF_8) }
}
