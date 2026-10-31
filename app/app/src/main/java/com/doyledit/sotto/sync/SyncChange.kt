// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.sync

import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/** The iroh ALPN carrying sync sessions (docs/specs/sync.md section 2). */
const val SYNC_ALPN: String = "sotto/sync/1"

/** The wire protocol version this build speaks (sync.md section 5.1). */
const val SYNC_PROTOCOL_VERSION: Int = 1

/** The literal scope of an account-wide `tool_toggle` or `memory` row (sync.md 7.4). */
object SyncScope {
    /** The account-wide scope, as opposed to a project id. */
    const val GLOBAL: String = "global"
}

/** The five synced entities (docs/specs/sync.md section 1). */
enum class SyncEntity(
    /** The value carried in a change record's `entity` field. */
    val wire: String,
) {
    Project("project"),
    Chat("chat"),
    Message("message"),
    ToolToggle("tool_toggle"),
    Memory("memory"),
    ;

    companion object {
        /** The entity named by [wire], or null for one this build does not know. */
        fun fromWire(wire: String): SyncEntity? = entries.firstOrNull { it.wire == wire }
    }
}

/** Whether a change writes a record or tombstones it (sync.md section 4). */
enum class SyncOp(
    /** The value carried in a change record's `op` field. */
    val wire: String,
) {
    Upsert("upsert"),
    Delete("delete"),
    ;

    companion object {
        /** The op named by [wire], or null for one this build does not know. */
        fun fromWire(wire: String): SyncOp? = entries.firstOrNull { it.wire == wire }
    }
}

/**
 * The deterministic id of a `tool_toggle` row (docs/specs/sync.md section 3). Both devices
 * must name the same (scope, tool) pair identically or a toggle flipped on both sides would
 * duplicate instead of converging under last-write-wins.
 *
 * Arguments:
 *     scope: The literal [SyncScope.GLOBAL] or a project id.
 *     toolId: The tool's registry id, for example `send_sms`.
 *
 * Returns:
 *     The `tool:{scope}:{tool_id}` id.
 */
fun toolToggleId(
    scope: String,
    toolId: String,
): String = "tool:$scope:$toolId"

/**
 * One change record: the only shape that crosses the `sotto/sync/1` wire and the only shape
 * the phone mirror stores (docs/specs/sync.md section 4).
 *
 * Arguments:
 *     entity: Which of the five entities the record describes.
 *     id: The entity id (a UUIDv7, or the deterministic [toolToggleId] for a toggle).
 *     op: Whether the record writes or tombstones.
 *     updatedAt: The last-write-wins clock, Unix milliseconds stamped by the writer.
 *     updatedBy: The writer's `device_id` (its iroh endpoint id), the LWW tiebreaker. Blank
 *         on a local write the phone has not pushed yet: the phone learns its own endpoint id
 *         from the sidecar, so [SyncSession] stamps it on the way out (section 4).
 *     seq: The global sequence the Mac assigned, or null on a record the phone has not yet
 *         had acknowledged.
 *     fields: The per-entity payload (section 7), null on a delete.
 */
data class SyncChange(
    val entity: SyncEntity,
    val id: String,
    val op: SyncOp,
    val updatedAt: Long,
    val updatedBy: String,
    val seq: Long? = null,
    val fields: JsonObject? = null,
) {
    /** Whether this record is a tombstone rather than an upsert. */
    val isDelete: Boolean get() = op == SyncOp.Delete

    /**
     * Render the record in its section 4 wire form. `seq` and `fields` are omitted rather
     * than sent as null when they do not apply, matching the spec's examples and the Mac's
     * `Change.to_wire`.
     *
     * Returns:
     *     The JSON-ready object.
     */
    fun toWire(): JsonObject =
        buildJsonObject {
            put("entity", entity.wire)
            put("id", id)
            put("op", op.wire)
            put("updated_at", updatedAt)
            put("updated_by", updatedBy)
            seq?.let { put("seq", it) }
            if (!isDelete) put("fields", fields ?: JsonObject(emptyMap()))
        }

    /**
     * Whether this record beats [stored] under the last-write-wins rule (sync.md 4.1): the
     * higher `updated_at` wins, ties break on the higher `updated_by`, and anything beats a
     * record that is not there. The rule is whole-record and identical on both devices, so
     * arrival order never changes the outcome.
     *
     * Arguments:
     *     stored: The record currently held for this id, or null when there is none.
     *
     * Returns:
     *     True when this record should replace [stored].
     */
    fun wins(stored: SyncChange?): Boolean =
        when {
            stored == null -> true
            updatedAt != stored.updatedAt -> updatedAt > stored.updatedAt
            else -> updatedBy > stored.updatedBy
        }

    /**
     * Whether [other] is this very edit: the same record under the same clock and writer,
     * with the same content. `seq` is ignored, since a pushed record has none until the Mac
     * assigns it. A tie under [wins] cannot tell a push coming back from the Mac apart from
     * a different record stamped at the same instant; this can, which is how a dirty record
     * whose push landed (but whose ack was lost) is recognised and cleared (sync.md 5.6).
     *
     * Arguments:
     *     other: The record to compare against.
     *
     * Returns:
     *     True when the two describe the same edit.
     */
    fun isSameEditAs(other: SyncChange): Boolean =
        entity == other.entity &&
            id == other.id &&
            op == other.op &&
            updatedAt == other.updatedAt &&
            updatedBy == other.updatedBy &&
            fields == other.fields

    companion object {
        /**
         * Parse one change record from its wire form, or return null when this build cannot
         * use it. A malformed or forward-compatible record (an entity or op added by a newer
         * peer, a missing clock) is dropped rather than thrown, so one bad record in a batch
         * never tears the session down (sync.md section 13's additive-change rule).
         *
         * Arguments:
         *     wire: The decoded JSON object.
         *
         * Returns:
         *     The record, or null when it is unusable.
         *
         * Every return below is a guard clause dropping an unusable record, so the
         * `ReturnCount` limit is suppressed: folding five clear checks into one condition
         * would only make the parse harder to read.
         */
        @Suppress("ReturnCount")
        fun fromWire(wire: JsonObject): SyncChange? {
            val entity = wire["entity"]?.jsonPrimitive?.content?.let(SyncEntity::fromWire) ?: return null
            val op = wire["op"]?.jsonPrimitive?.content?.let(SyncOp::fromWire) ?: return null
            val id = wire["id"]?.jsonPrimitive?.content ?: return null
            val updatedAt = wire["updated_at"]?.jsonPrimitive?.longOrNull ?: return null
            val updatedBy = wire["updated_by"]?.jsonPrimitive?.content ?: return null
            return SyncChange(
                entity = entity,
                id = id,
                op = op,
                updatedAt = updatedAt,
                updatedBy = updatedBy,
                seq = wire["seq"]?.jsonPrimitive?.longOrNull,
                fields = if (op == SyncOp.Delete) null else wire["fields"]?.jsonObject,
            )
        }

        /** Read a `long` field from an entity payload, or [fallback] when it is absent. */
        fun longField(
            fields: JsonObject?,
            key: String,
            fallback: Long = 0L,
        ): Long = fields?.get(key)?.jsonPrimitive?.longOrNull ?: fallback
    }
}
