// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/** A [DiagnosticsLog] that keeps what it is given, for producer tests. */
class RecordingDiagnosticsLog : DiagnosticsLog {
    val events = mutableListOf<DiagnosticsEvent>()
    override val enabled: StateFlow<Boolean> = MutableStateFlow(true)

    val links: List<LinkEvent> get() = events.filterIsInstance<LinkEvent>()

    override fun record(event: DiagnosticsEvent) {
        events += event
    }

    override fun recordUnlessCleared(
        event: DiagnosticsEvent,
        clears: Long,
    ) {
        if (clears == this.clears) record(event)
    }

    override fun setEnabled(on: Boolean) = Unit

    override suspend fun snapshot(): List<DiagnosticsEvent> = events.toList()

    override var clears: Long = 0L
        private set

    override suspend fun clear() {
        clears++
        events.clear()
    }

    override suspend fun exportText(): String = ""
}

/** A [DeviceContextSource] with a fixed answer. */
val FakeDeviceContext =
    DeviceContextSource { DeviceContext(NetworkKind.WIFI, screenOn = true, dozing = false, batterySaver = false) }
