// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.llm

import java.io.File

/**
 * Where the on-device edge model lives on the phone, and whether it is usable yet.
 *
 * The bundle is several gigabytes, so it is neither committed nor packed into the APK: it
 * is installed into the app's private files directory, today by sideloading and later by
 * the download flow in #226. Everything else about the fallback keys off [isInstalled], so
 * a phone without the bundle simply behaves as it did before the fallback existed.
 *
 * The tag is a constant in the app, named once here rather than spread through the code.
 * This model only ever answers on the phone: the Mac never serves it, and a turn it answers
 * never reports a served model, so a local answer never changes the Mac model badge.
 */
object EdgeModel {
    /** The on-device model's tag. */
    const val DEFAULT_TAG: String = "gemma4:e4b"

    /** The subdirectory of the app's files dir that holds installed model bundles. */
    const val DIRECTORY: String = "models"

    /**
     * The suffix an in-progress install writes under. Installers (the sideload recipe in
     * `app/README.md` and, later, the download flow in #226) copy to `<bundle>.task.part`
     * and rename on completion, so an interrupted copy leaves only the marker and the real
     * name never names a truncated file. The marker is rejected on its own account too, so
     * a leftover from a failed install cannot mask a stale bundle as ready.
     */
    const val PARTIAL_SUFFIX: String = ".part"

    private const val EXTENSION = ".task"

    /**
     * Map a model tag onto the bundle file name, since a tag may carry characters (`:`)
     * that are legal in a tag but awkward in a path.
     *
     * @param tag The model tag, for example `gemma4:e4b`.
     * @return the bundle file name for that tag.
     */
    fun fileName(tag: String): String = tag.replace(':', '-') + EXTENSION

    /**
     * Resolve the bundle path for [tag] under [filesDir].
     *
     * @param filesDir The app's private files directory.
     * @param tag The model tag to resolve.
     * @return the file the runtime loads the model from, whether or not it exists.
     */
    fun bundle(
        filesDir: File,
        tag: String = DEFAULT_TAG,
    ): File = File(File(filesDir, DIRECTORY), fileName(tag))

    /**
     * Whether [tag]'s bundle is present, non-empty, and not mid-install. Handing the
     * runtime a truncated bundle aborts the process natively (no catchable exception), so
     * this guard, plus the write-then-rename install protocol [PARTIAL_SUFFIX] documents,
     * is what keeps a half-copied model from crashing the app.
     *
     * @param filesDir The app's private files directory.
     * @param tag The model tag to check.
     * @return true when the fallback can serve a turn.
     */
    fun isInstalled(
        filesDir: File,
        tag: String = DEFAULT_TAG,
    ): Boolean {
        val bundle = bundle(filesDir, tag)
        return bundle.isFile && bundle.length() > 0 && !File(bundle.path + PARTIAL_SUFFIX).exists()
    }
}
