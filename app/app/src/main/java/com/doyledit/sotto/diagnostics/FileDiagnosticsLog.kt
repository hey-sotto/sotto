// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.settings.ClearableStore
import com.doyledit.sotto.settings.PreferenceBackend
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.io.File
import java.util.concurrent.atomic.AtomicLong

/**
 * A [DiagnosticsLog] over a JSON-lines file plus an in-memory list.
 *
 * Writes are batched off the caller's thread: [record] only appends to memory and arms a timer, and
 * a writer coroutine on [scope] (production passes `Dispatchers.IO`) appends the pending lines at
 * most every [flushEveryMillis], or at once after [flushEveryEvents] new events. Retention is
 * [maxEvents] and [maxAgeMillis], whichever bites first; memory is pruned on every record, and the
 * file is rewritten atomically on the next flush when a prune dropped anything. A line that does
 * not parse (a power cut mid-append) is skipped on load.
 *
 * Every file operation, the flush and [clear] included, runs under one mutex and takes its batch
 * inside it, so a flush that was already scheduled when [clear] ran finds nothing to write and
 * cannot re-create the erased file.
 *
 * Arguments:
 *     file: The JSON-lines file, `diagnostics.jsonl` in the files directory.
 *     prefs: Holds the enabled flag (`diagnostics_prefs`).
 *     scope: Runs the loader and the writer; supply an IO-dispatched scope in production.
 *     clock: Wall-clock milliseconds, for age retention.
 *     flushEveryMillis: The longest a recorded event waits before reaching the file.
 *     flushEveryEvents: How many unwritten events trigger an immediate flush.
 *     maxEvents: The most events kept.
 *     maxAgeMillis: The oldest an event may be before it is dropped.
 *     ioDispatcher: Runs [clear]'s file work, so a caller on the main thread is safe.
 */
@Suppress("LongParameterList", "TooManyFunctions") // Signature fixed by the plan; the log API plus its file steps.
class FileDiagnosticsLog(
    private val file: File,
    private val prefs: PreferenceBackend,
    private val scope: CoroutineScope,
    private val clock: () -> Long,
    private val flushEveryMillis: Long = 5_000,
    private val flushEveryEvents: Int = 50,
    private val maxEvents: Int = 5_000,
    private val maxAgeMillis: Long = 7 * 24 * 3_600_000L,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) : DiagnosticsLog,
    ClearableStore {
    private val state = Any()
    private val fileLock = Mutex()
    private val memory = ArrayDeque<DiagnosticsEvent>()
    private val pending = ArrayList<DiagnosticsEvent>()
    private var rewriteNeeded = false
    private var timer: Job? = null

    // Bumped by every clear, under [state]. A producer holding an event across a clear presents the
    // value it read, so a pre-clear event is refused whatever the wall clock says.
    private val clearCount = AtomicLong(0)
    override val clears: Long get() = clearCount.get()

    private val enabledFlow = MutableStateFlow(prefs.boolean(KEY_ENABLED, true))
    override val enabled: StateFlow<Boolean> = enabledFlow

    // Reads the file once, off the caller's thread. Events recorded before it finishes sit in
    // memory ahead of the file's events, and are merged in time order when it lands.
    private val loader: Job = scope.launch { load() }

    override fun record(event: DiagnosticsEvent) = add(event, clearsAtStart = null)

    override fun recordUnlessCleared(
        event: DiagnosticsEvent,
        clears: Long,
    ) = add(event, clearsAtStart = clears)

    private fun add(
        event: DiagnosticsEvent,
        clearsAtStart: Long?,
    ) {
        if (!enabledFlow.value) return
        runCatching {
            val flushNow: Boolean
            synchronized(state) {
                if (clearsAtStart != null && clearsAtStart != clearCount.get()) return
                memory.addLast(event)
                pending.add(event)
                if (pruneLocked()) rewriteNeeded = true
                flushNow = pending.size >= flushEveryEvents
                if (!flushNow && timer == null) timer = scope.launch { timedFlush() }
            }
            if (flushNow) scope.launch { flush() }
        }
    }

    override fun setEnabled(on: Boolean) {
        prefs.putBoolean(KEY_ENABLED, on)
        enabledFlow.value = on
    }

    override suspend fun snapshot(): List<DiagnosticsEvent> {
        loader.join()
        return synchronized(state) {
            if (pruneLocked()) rewriteNeeded = true
            memory.toList()
        }
    }

    override suspend fun exportText(): String = DiagnosticsText.render(snapshot())

    override suspend fun clear() {
        // One unit that a cancelled caller (a screen left mid-clear) cannot split: either the file
        // and memory both go, or neither does. A cancellation point between the file delete and the
        // memory wipe would leave erased events in memory, to be rewritten to disk by the next flush.
        withContext(NonCancellable) {
            loader.join()
            fileLock.withLock {
                // Streaks still pending in the producers would otherwise be written into the emptied
                // log. Discarded first, so a flush racing the wipe below is wiped with the rest.
                LinkEventCollapser.discardFor(this@FileDiagnosticsLog)
                // The file goes before memory: nothing can flush while this holds the lock, so a
                // death between the two cannot bring the old file back on the next launch.
                // Disk work: the screen calls this from the main thread, so it hops off it here.
                withContext(ioDispatcher) {
                    file.delete()
                    DiagnosticsFileIo.sweepLeftovers(file)
                }
                synchronized(state) {
                    clearCount.incrementAndGet()
                    memory.clear()
                    pending.clear()
                    rewriteNeeded = false
                }
            }
        }
    }

    /** Write whatever is pending now. Call when the app stops so a short session is not lost. */
    suspend fun flush() {
        loader.join()
        fileLock.withLock {
            val batch: List<DiagnosticsEvent>
            val rewrite: Boolean
            val all: List<DiagnosticsEvent>
            synchronized(state) {
                timer = null
                val pruned = pruneLocked()
                batch = pending.toList()
                pending.clear()
                rewrite = rewriteNeeded || pruned
                rewriteNeeded = false
                all = if (rewrite) memory.toList() else emptyList()
            }
            runCatching {
                when {
                    rewrite -> DiagnosticsFileIo.rewrite(file, all)
                    batch.isNotEmpty() -> DiagnosticsFileIo.append(file, batch)
                }
            }.onFailure {
                // Memory still holds everything, so the next flush's rewrite repairs a failed
                // rewrite and a lost append alike.
                synchronized(state) { rewriteNeeded = true }
            }
        }
    }

    /** Request a [flush] without suspending, for lifecycle callbacks. */
    fun flushAsync() {
        scope.launch { flush() }
    }

    private suspend fun timedFlush() {
        delay(flushEveryMillis)
        flush()
    }

    private suspend fun load() {
        // Safe: every write joins the loader first, so none has started under the temp prefix.
        DiagnosticsFileIo.sweepLeftovers(file)
        val fromFile = runCatching { DiagnosticsFileIo.read(file) }.getOrDefault(emptyList())
        fileLock.withLock {
            synchronized(state) {
                val early = memory.toList()
                memory.clear()
                memory.addAll((fromFile + early).sortedBy { it.atMillis })
                // A file that held stale or surplus lines is trimmed on the next flush.
                if (pruneLocked() || fromFile.size > memory.size - early.size) rewriteNeeded = true
            }
        }
    }

    // Drops events past the age or count limit. Returns true when anything went. Call under [state].
    private fun pruneLocked(): Boolean {
        var dropped = false
        val cutoff = clock() - maxAgeMillis
        // Not just the head: a clock set backwards can record an old event behind a newer one.
        if (memory.any { it.atMillis < cutoff }) {
            memory.removeAll { it.atMillis < cutoff }
            dropped = true
        }
        while (memory.size > maxEvents) {
            memory.removeFirst()
            dropped = true
        }
        return dropped
    }

    companion object {
        /** The log file's name in the app's files directory; the eraser deletes it by this name. */
        const val FILE_NAME = "diagnostics.jsonl"

        /** The preference file holding the enabled flag; the eraser clears it by this name. */
        const val PREFS_FILE = "diagnostics_prefs"

        private const val KEY_ENABLED = "enabled"
    }
}
