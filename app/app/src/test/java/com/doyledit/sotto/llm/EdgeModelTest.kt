// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.llm

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/**
 * The edge bundle is sideloaded (and, once #226 lands, downloaded) rather than shipped in
 * the APK, so "is the fallback usable at all" is a filesystem question. These pin the
 * layout and the availability rule the fallback routing depends on.
 */
class EdgeModelTest {
    @get:Rule val temp = TemporaryFolder()

    @Test
    fun mapsTheConfiguredTagOntoASafeFileName() {
        assertEquals("gemma4-e4b.task", EdgeModel.fileName("gemma4:e4b"))
        assertEquals("gemma4-e4b-it-int4.task", EdgeModel.fileName("gemma4:e4b-it-int4"))
    }

    @Test
    fun resolvesTheBundleUnderTheModelsDirectory() {
        val bundle = EdgeModel.bundle(temp.root, "gemma4:e4b")

        assertEquals("gemma4-e4b.task", bundle.name)
        assertEquals(EdgeModel.DIRECTORY, bundle.parentFile?.name)
        assertEquals(temp.root, bundle.parentFile?.parentFile)
    }

    @Test
    fun reportsMissingUntilTheBundleIsInstalled() {
        assertFalse(EdgeModel.isInstalled(temp.root))

        val bundle = EdgeModel.bundle(temp.root)
        bundle.parentFile?.mkdirs()
        bundle.writeText("not empty")

        assertTrue(EdgeModel.isInstalled(temp.root))
    }

    @Test
    fun treatsAnInProgressInstallAsMissing() {
        // The install protocol writes to `<name>.part` and renames, so a truncated bundle is
        // never visible under its real name. Handing one to the runtime aborts natively.
        val bundle = EdgeModel.bundle(temp.root)
        bundle.parentFile?.mkdirs()
        bundle.writeText("not empty")
        File(bundle.path + EdgeModel.PARTIAL_SUFFIX).writeText("still downloading")

        assertFalse(EdgeModel.isInstalled(temp.root))
    }

    @Test
    fun treatsAHalfWrittenBundleAsMissing() {
        val bundle = EdgeModel.bundle(temp.root)
        bundle.parentFile?.mkdirs()
        bundle.createNewFile()

        assertFalse("a zero-byte file is an interrupted download, not a model", EdgeModel.isInstalled(temp.root))
    }
}
