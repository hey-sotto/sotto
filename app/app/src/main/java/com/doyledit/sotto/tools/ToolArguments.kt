// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull

/**
 * Small typed readers over a tool call's already-validated arguments (docs/specs/tools.md
 * section 3.3). The orchestrator validates arguments against the descriptor before dispatch,
 * so these are a defense-in-depth re-parse on the phone: they return null on a missing,
 * blank, or wrong-typed field so each [DeviceToolExecutor] can name its own
 * [ToolOutcome.Failed] `bad_arguments` reason rather than crash on a malformed frame. Every
 * native executor shares them so the parsing rules (a JSON null is not the string "null", a
 * blank string is absent) stay identical across tools.
 */
internal object ToolArguments {
    /** The arguments as a JSON object, or null when the frame is not an object. */
    fun asObject(arguments: JsonElement): JsonObject? = arguments as? JsonObject

    /** A non-blank string field, or null when it is absent, JSON null, blank, or not a string. */
    fun JsonObject.string(key: String): String? =
        (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull?.takeIf(String::isNotBlank)

    /** An integer field, or null when it is absent, JSON null, quoted, or not an integer. */
    fun JsonObject.int(key: String): Int? = (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.intOrNull

    /** A boolean field, or null when it is absent, JSON null, quoted, or not a boolean. */
    fun JsonObject.bool(key: String): Boolean? = (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.booleanOrNull
}
