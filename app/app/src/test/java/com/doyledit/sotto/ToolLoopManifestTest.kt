// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory

/** Pins the foreground-service types the manifest declares (issue #438). */
class ToolLoopManifestTest {
    private val android = "http://schemas.android.com/apk/res/android"

    // Gradle runs unit tests with the module directory as the working directory.
    private val root: Element =
        DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
            .newDocumentBuilder()
            .parse(File("src/main/AndroidManifest.xml"))
            .documentElement

    private fun service(name: String): Element =
        (0 until root.getElementsByTagName("service").length)
            .map { root.getElementsByTagName("service").item(it) as Element }
            .first { it.getAttributeNS(android, "name") == name }

    private fun permissions(): Set<String> =
        (0 until root.getElementsByTagName("uses-permission").length)
            .map { (root.getElementsByTagName("uses-permission").item(it) as Element).getAttributeNS(android, "name") }
            .toSet()

    @Test
    fun toolLoopServiceDeclaresSpecialUseWithItsSubtype() {
        val service = service(".ToolLoopService")
        assertEquals("specialUse", service.getAttributeNS(android, "foregroundServiceType"))
        val property =
            (0 until service.getElementsByTagName("property").length)
                .map { service.getElementsByTagName("property").item(it) as Element }
                .first { it.getAttributeNS(android, "name") == "android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE" }
        assertNotNull(property)
        assertTrue(property.getAttributeNS(android, "value").contains("paired Mac"))
    }

    @Test
    fun requestsSpecialUseAndDropsDataSync() {
        val granted = permissions()
        assertTrue("android.permission.FOREGROUND_SERVICE_SPECIAL_USE" in granted)
        assertFalse("android.permission.FOREGROUND_SERVICE_DATA_SYNC" in granted)
    }

    @Test
    fun wakeWordServiceStillDeclaresMicrophone() {
        assertEquals("microphone", service(".WakeWordService").getAttributeNS(android, "foregroundServiceType"))
        assertTrue("android.permission.FOREGROUND_SERVICE_MICROPHONE" in permissions())
    }
}
