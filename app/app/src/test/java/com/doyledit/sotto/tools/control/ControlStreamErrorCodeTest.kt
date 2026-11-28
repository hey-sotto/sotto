// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools.control

import com.doyledit.sotto.transport.DuplexStream
import com.doyledit.sotto.transport.SidecarConnector
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

/** A control dial failure carries the sidecar's fixed error code, never only its text (issue #464). */
class ControlStreamErrorCodeTest {
    private class FakeConnector(private val reply: String) : SidecarConnector {
        override suspend fun open() = DuplexStream(ByteArrayInputStream(reply.toByteArray()), ByteArrayOutputStream())
    }

    @Test
    fun anUnpairedPhoneThrowsNotPaired() {
        val client = SidecarControlStreamClient(FakeConnector(""), ioDispatcher = Dispatchers.Unconfined)
        val opener = sidecarControlStreamOpener(client) { null }
        val failure = assertThrows(ControlStreamException::class.java) { runBlocking { opener.open() } }
        assertEquals("not_paired", failure.code)
    }

    @Test
    fun aSidecarRefusalCarriesItsErrorCode() {
        val reply = """{"id":"1","ok":false,"error":{"code":"dial_timeout","message":"no answer"}}""" + "\n"
        val client = SidecarControlStreamClient(FakeConnector(reply), ioDispatcher = Dispatchers.Unconfined)
        val failure = assertThrows(ControlStreamException::class.java) { runBlocking { client.open("mac1") } }
        assertEquals("dial_timeout", failure.code)
    }
}
