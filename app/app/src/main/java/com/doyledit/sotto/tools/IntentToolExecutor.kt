// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.content.Context
import android.content.Intent
import android.net.Uri
import com.doyledit.sotto.tools.ToolArguments.string
import kotlinx.coroutines.CancellationException
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * Launches the Android intents behind the low-risk navigation tools (docs/specs/tools.md
 * section 6, `open_app`, `start_navigation`, `share_content`). The on-device implementation
 * resolves and starts real intents; unit tests supply a fake so the executor's parsing and
 * mapping run without an Android runtime. None of these need a runtime permission.
 */
interface AppIntents {
    /**
     * Launch the installed app named or identified by [app].
     *
     * Returns:
     *     True when an app was resolved and launched, false when none matched.
     */
    fun openApp(app: String): Boolean

    /** Start turn-by-turn navigation to [destination]. */
    fun navigate(destination: String)

    /** Share [content] through the Android share sheet. */
    fun share(content: String)
}

/**
 * The on-device executor for `open_app`, `start_navigation`, and `share_content` (docs/specs/
 * tools.md section 6). It routes on the tool `name`, validates each tool's one string argument,
 * and drives [AppIntents]. It reports [ToolOutcome.Ok] on a launched intent, and
 * [ToolOutcome.Failed] on a malformed argument, an unsupported tool, a launch error, or when
 * `open_app` resolves no matching app. A no-match is `Failed` (`app_not_found`), not
 * `Unavailable`: the `open_app` capability itself is present, only the named target is missing,
 * so the model must stay able to retry with a corrected name rather than lose the tool for the
 * turn (docs/specs/tools.md section 3.6, where `unavailable` drops the tool to tier two).
 *
 * Arguments:
 *     intents: The intent-launching seam.
 */
class IntentToolExecutor(private val intents: AppIntents) : DeviceToolExecutor {
    override suspend fun execute(
        tool: String,
        arguments: JsonElement,
    ): ToolOutcome {
        val obj = ToolArguments.asObject(arguments) ?: return ToolOutcome.Failed("bad_arguments", "expected an object")
        return when (tool) {
            "open_app" -> openApp(obj.string("app"))
            "start_navigation" -> navigate(obj.string("destination"))
            "share_content" -> share(obj.string("content"))
            else -> ToolOutcome.Failed("unsupported_tool", "intent executor does not run '$tool'")
        }
    }

    private fun openApp(app: String?): ToolOutcome {
        if (app == null) return ToolOutcome.Failed("bad_arguments", "missing 'app'")
        return runCatching {
            if (intents.openApp(app)) {
                ToolOutcome.Ok(buildJsonObject { put("opened", true) })
            } else {
                ToolOutcome.Failed("app_not_found", "No installed app matched '$app'.")
            }
        }.getOrElse { mapFailure(it, "The app could not be opened.") }
    }

    private fun navigate(destination: String?): ToolOutcome {
        if (destination == null) return ToolOutcome.Failed("bad_arguments", "missing 'destination'")
        return runCatching {
            intents.navigate(destination)
            ToolOutcome.Ok(buildJsonObject { put("navigating", true) })
        }.getOrElse { mapFailure(it, "Navigation could not be started.") }
    }

    private fun share(content: String?): ToolOutcome {
        if (content == null) return ToolOutcome.Failed("bad_arguments", "missing 'content'")
        return runCatching {
            intents.share(content)
            ToolOutcome.Ok(buildJsonObject { put("shared", true) })
        }.getOrElse { mapFailure(it, "The content could not be shared.") }
    }

    private fun mapFailure(
        failure: Throwable,
        fallback: String,
    ): ToolOutcome {
        if (failure is CancellationException || failure !is Exception) throw failure
        return ToolOutcome.Failed("intent_failed", failure.message ?: fallback)
    }

    companion object {
        /**
         * Build the production executor from a [context], launching real intents. Registered
         * under `open_app`, `start_navigation`, and `share_content` in the tool-loop graph.
         *
         * Arguments:
         *     context: Any context; the application context is used.
         */
        fun fromContext(context: Context): IntentToolExecutor {
            return IntentToolExecutor(PlatformAppIntents(context.applicationContext))
        }
    }
}

/**
 * The on-device [AppIntents]. `openApp` resolves a launch intent by package id first, then by a
 * case-insensitive display-name match over the launchable apps; navigation uses the
 * `google.navigation` geo scheme; share uses an `ACTION_SEND` chooser. All intents carry
 * `FLAG_ACTIVITY_NEW_TASK` because they start from a non-activity (service) context. Not
 * unit-tested (it needs a real package manager); the executor's logic is tested through the fake.
 */
private class PlatformAppIntents(private val context: Context) : AppIntents {
    override fun openApp(app: String): Boolean {
        val pm = context.packageManager
        val byPackage = pm.getLaunchIntentForPackage(app)
        val intent = byPackage ?: resolveByName(app) ?: return false
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        context.startActivity(intent)
        return true
    }

    private fun resolveByName(name: String): Intent? {
        val pm = context.packageManager
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val match =
            pm.queryIntentActivities(launcher, 0).firstOrNull {
                it.loadLabel(pm).toString().equals(name, ignoreCase = true)
            } ?: return null
        return pm.getLaunchIntentForPackage(match.activityInfo.packageName)
    }

    override fun navigate(destination: String) {
        val uri = Uri.parse("google.navigation:q=" + Uri.encode(destination))
        val intent = Intent(Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        context.startActivity(intent)
    }

    override fun share(content: String) {
        val send =
            Intent(Intent.ACTION_SEND).apply {
                type = "text/plain"
                putExtra(Intent.EXTRA_TEXT, content)
            }
        val chooser = Intent.createChooser(send, null).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        context.startActivity(chooser)
    }
}
