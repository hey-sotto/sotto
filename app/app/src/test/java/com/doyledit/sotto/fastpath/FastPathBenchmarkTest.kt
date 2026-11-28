// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalTime

/** A JVM guard: the matcher must stay far inside the fast path's latency budget. */
class FastPathBenchmarkTest {
    @Test
    fun matcher_p99_stays_well_under_the_budget() {
        val contract = FastPathFixture.contract
        val matcher = FastPathFixture.matcher
        val texts = contract.positives.map { it.text } + contract.nearMisses.map { it.text }
        val clock = LocalTime.of(9, 0)
        repeat(3) { texts.forEach { matcher.match(it, emptySet(), clock) } }
        val nanos = LongArray(texts.size)
        texts.forEachIndexed { i, text ->
            val start = System.nanoTime()
            matcher.match(text, emptySet(), clock)
            nanos[i] = System.nanoTime() - start
        }
        nanos.sort()
        val p99Ms = nanos[(nanos.size * 99 / 100).coerceAtMost(nanos.size - 1)] / 1_000_000.0
        assertTrue("p99 was $p99Ms ms", p99Ms < LIMIT_MS)
    }

    private companion object {
        const val LIMIT_MS = 20.0
    }
}
