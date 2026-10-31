// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.util.Log
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.MutablePreferences
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.core.stringSetPreferencesKey
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.onEach
import kotlinx.coroutines.flow.retryWhen
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put
import java.io.IOException

/**
 * One tool's global toggle as the phone keeps it: the switch, when it was last edited and
 * the confirmation setting (docs/specs/sync.md section 7.4 `tool_toggle`). The timestamp is
 * what lets the phone and the Mac settle on the newest edit.
 *
 * Arguments:
 *     tool: The tool's canonical registry `name`.
 *     enabled: Whether the tool is switched on.
 *     updatedAt: When the toggle was last edited, in epoch milliseconds.
 *     confirm: `always`, `never` or `default` (the tool's built-in risk-tier policy).
 */
data class ToolToggle(
    val tool: String,
    val enabled: Boolean,
    val updatedAt: Long,
    val confirm: String = CONFIRM_DEFAULT,
) {
    companion object {
        /** Use the tool's built-in risk-tier confirmation policy. */
        const val CONFIRM_DEFAULT: String = "default"
    }
}

/**
 * Written through to the Mac when a Tools-screen toggle flips (docs/specs/tools.md
 * section 4.1). The Mac canonical `tool_policy` store is the source of truth; the phone
 * DataStore is a write-through cache, so every local edit is replicated to the Mac. The
 * binding is [com.doyledit.sotto.sync.SyncToolPolicyWriteThrough], which records the edit
 * as a `tool_toggle` change in the sync outbox (docs/specs/sync.md section 7.4); tests
 * supply a fake, and [NONE] is the no-op for a build with no sync graph.
 */
fun interface ToolPolicyWriteThrough {
    /**
     * Push one toggle edit to the Mac authority.
     *
     * Arguments:
     *     toggle: The stored toggle, carrying its edit time and confirm setting so the
     *         replicated row agrees with what the phone kept.
     */
    suspend fun write(toggle: ToolToggle)

    companion object {
        /** A write-through that does nothing, used until a Mac is paired. */
        val NONE: ToolPolicyWriteThrough = ToolPolicyWriteThrough { _ -> }
    }
}

/**
 * The phone's DataStore-backed mirror of the Mac's tool-enablement policy (docs/specs/
 * tools.md section 4.1). It is the persistent home of the Tools-screen toggles: an edit
 * survives a relaunch, and the tool loop reads it as its hard local veto.
 *
 * Each tool keeps a [ToolToggle] (state, edit time, confirm). A tool the phone never
 * touched has no toggle at all, which is how "turned off" and "never touched" stay apart.
 * The previous release stored only a set of enabled ids; on first run those ids become
 * enabled toggles stamped with the migration time, and nothing is recorded for any other
 * tool, so the first sync is the union of both sides ("on if on anywhere").
 *
 * Reads and writes:
 *
 *  - [isEnabled] is synchronous, since [ToolInvocationHandler] gates on it inside a
 *    non-suspending precheck. It answers from an in-memory [cached] snapshot kept
 *    current from the DataStore flow, defaulting to empty (fail closed) until the first
 *    read lands, so a tool is never callable before policy has loaded.
 *  - [toggles] is the observable per-tool snapshot; [enabledTools] is its enabled ids,
 *    which the Tools screen renders.
 *  - [setEnabled] persists an edit locally (optimistic), stamps it with the clock (never at
 *    or behind the edit it replaces, so it always wins last-write-wins), and writes it
 *    through to the Mac authority via [writeThrough]; a write-through failure leaves the
 *    local edit intact, matching the design's optimistic-local model.
 *  - [applyRemote] persists a toggle that arrived from the Mac, with no write-through, and
 *    [current] reads the stored toggles directly; both serve
 *    [com.doyledit.sotto.sync.ToolToggleSync], which owns the last-write-wins decision.
 *
 * Arguments:
 *     dataStore: The Preferences DataStore holding the toggles.
 *     scope: The scope the DataStore flow is collected on for the whole store lifetime.
 *     writeThrough: The Mac write-through binding; defaults to a no-op.
 *     now: The wall clock stamped on an edit and on the migration, in milliseconds.
 *     onMigrationFailure: Told when the first-run migration edit throws; the store still
 *         starts reading, since a failed migration must not leave the veto stuck empty.
 *     onReadFailure: Told when reading the DataStore throws an [IOException]. The store
 *         keeps serving the last toggles it read and reads again after a pause (1 s,
 *         doubling to about a minute), so a transient read error never freezes the veto for
 *         the rest of the process.
 */
@Suppress("TooManyFunctions") // the store's API plus its private JSON codec and migration
class ToolPolicyStore(
    private val dataStore: DataStore<Preferences>,
    scope: CoroutineScope,
    private val writeThrough: ToolPolicyWriteThrough = ToolPolicyWriteThrough.NONE,
    private val now: () -> Long = System::currentTimeMillis,
    private val onMigrationFailure: (Throwable) -> Unit = ::logMigrationFailure,
    private val onReadFailure: (Throwable) -> Unit = ::logReadFailure,
) : ToolPolicy {
    private val mutableToggles = MutableStateFlow<Map<String, ToolToggle>>(emptyMap())
    private val mutableEnabledTools = MutableStateFlow<Set<String>>(emptySet())

    /** Every recorded toggle by tool id, kept current from the DataStore. */
    val toggles: StateFlow<Map<String, ToolToggle>> = mutableToggles.asStateFlow()

    /** The enabled tool ids the Tools screen renders, kept current from the DataStore. */
    val enabledTools: StateFlow<Set<String>> = mutableEnabledTools.asStateFlow()

    @Volatile
    private var cached: Set<String> = emptySet()

    // Held across a local edit's store write AND its write-through, so a sync reconcile that
    // takes it (withPolicyLock) never sees a tap that is in the store but not yet in the mirror.
    private val policyLock = Mutex()

    init {
        scope.launch {
            var consecutiveReadFailures = 0
            try {
                dataStore.edit { prefs -> migrate(prefs) }
            } catch (failure: IOException) {
                // Keep going: the collector below must still run, and the next edit retries.
                onMigrationFailure(failure)
            }
            dataStore.data
                .map { prefs -> decode(prefs[TOGGLES]) }
                // A successful read ends a run of failures, so the backoff below restarts.
                .onEach { consecutiveReadFailures = 0 }
                // A read error must not end the collector, or the veto would stay frozen on
                // whatever it last saw until the process died. Keep the last toggles, say so,
                // and read again after a pause that doubles (per consecutive failure) up to
                // about a minute, so a file that stays unreadable does not log every second.
                .retryWhen { cause, _ ->
                    if (cause !is IOException) return@retryWhen false
                    onReadFailure(cause)
                    val doublings = consecutiveReadFailures.coerceAtMost(MAX_READ_RETRY_DOUBLINGS)
                    consecutiveReadFailures += 1
                    delay(READ_RETRY_DELAY_MILLIS shl doublings)
                    true
                }.collect { map ->
                    val enabled = map.values.filter { it.enabled }.mapTo(mutableSetOf()) { it.tool }
                    cached = enabled
                    mutableToggles.value = map
                    mutableEnabledTools.value = enabled
                }
        }
    }

    /** Whether [tool] is currently policy-enabled on this phone (the synchronous veto). */
    override fun isEnabled(tool: String): Boolean = tool in cached

    /**
     * Flip [tool]'s enablement, stamping the edit, persisting locally and writing through.
     *
     * The local edit persists first (optimistic), then the stored toggle (with its
     * existing confirm setting kept) is pushed to the Mac authority. A write-through
     * failure is swallowed so a transient dropped link never loses the user's local edit;
     * the reconciling sync retries later (tools.md 4.1).
     *
     * Arguments:
     *     tool: The tool's canonical registry `name`.
     *     enabled: The new enablement.
     */
    suspend fun setEnabled(
        tool: String,
        enabled: Boolean,
    ) = policyLock.withLock {
        var written: ToolToggle? = null
        dataStore.edit { prefs ->
            migrate(prefs)
            val map = decode(prefs[TOGGLES]).toMutableMap()
            val stored = map[tool]
            val confirm = stored?.confirm ?: ToolToggle.CONFIRM_DEFAULT
            // Never stamp at or behind the edit being replaced: a remote edit from a clock
            // running ahead, or two taps in one millisecond, would otherwise tie or lose LWW
            // against what the user was looking at.
            val stamp = stored?.let { maxOf(now(), it.updatedAt + 1) } ?: now()
            val toggle = ToolToggle(tool, enabled, stamp, confirm)
            map[tool] = toggle
            prefs[TOGGLES] = encode(map)
            written = toggle
        }
        written?.let { toggle -> writeThroughBestEffort(toggle) }
        Unit
    }

    /**
     * Run [block] while no local edit is between its store write and its write-through.
     * [setEnabled] and [clearAll] hold this lock across both steps, so a sync reconcile that
     * reads the store, checks the mirror and applies under it sees every local edit either
     * nowhere or in both places. Inside [block], call only the non-locking reads and writes
     * ([current], [applyRemote]); calling [setEnabled] or [clearAll] there would deadlock.
     *
     * Arguments:
     *     block: The read, decide and apply sequence to run.
     *
     * Returns:
     *     What [block] returns.
     */
    suspend fun <T> withPolicyLock(block: suspend () -> T): T = policyLock.withLock { block() }

    /**
     * Best effort: a dropped link must not lose the optimistic local edit, but a cancellation
     * is not a write-through failure and must propagate to tear down the scope cleanly
     * (structured concurrency).
     */
    private suspend fun writeThroughBestEffort(toggle: ToolToggle) {
        runCatching { writeThrough.write(toggle) }
            .exceptionOrNull()
            ?.let { failure -> if (failure is CancellationException) throw failure }
    }

    /**
     * Persist a toggle that arrived from the Mac, exactly as given and without writing it
     * back (it is already the Mac's record, so echoing it would only loop).
     *
     * The [replaces] guard runs inside the same DataStore edit that writes, so the decision
     * to overwrite is made against the stored toggle at that instant: a local edit that
     * lands between a caller's read and this write cannot be overwritten by an older remote.
     *
     * Arguments:
     *     toggle: The remote toggle, with the remote's edit time and confirm setting.
     *     replaces: Whether [toggle] should replace the stored toggle (null when the tool
     *         has none). Defaults to always.
     *
     * Returns:
     *     True when the toggle was stored, false when the guard refused it.
     */
    suspend fun applyRemote(
        toggle: ToolToggle,
        replaces: (stored: ToolToggle?) -> Boolean = { true },
    ): Boolean {
        var applied = false
        dataStore.edit { prefs ->
            migrate(prefs)
            val map = decode(prefs[TOGGLES]).toMutableMap()
            if (!replaces(map[toggle.tool])) return@edit
            map[toggle.tool] = toggle
            prefs[TOGGLES] = encode(map)
            applied = true
        }
        return applied
    }

    /**
     * Read every stored toggle straight from the DataStore, migrating first if the legacy
     * set is still there. Unlike [toggles], this never answers from a snapshot that has not
     * loaded yet, which is what the sync reconciliation needs: comparing against an empty
     * not-yet-loaded map would read every tool as never touched. An unchanged edit does not
     * rewrite the file.
     *
     * It reads through a DataStore edit, so it can fail the way a write can: it throws the
     * [IOException] of a failed read, or of a failed write when the legacy set still needs
     * migrating. Callers must treat it like any other edit.
     *
     * Returns:
     *     The stored toggles by tool id.
     */
    suspend fun current(): Map<String, ToolToggle> = decode(dataStore.edit { prefs -> migrate(prefs) }[TOGGLES])

    /**
     * Disable every tool, the settings data reset's half of the erase.
     *
     * Every tool the store has a toggle for, plus [alsoTools], is recorded as an explicit
     * off (confirm `default`) stamped now, never at or behind the edit it replaces, and each
     * is written through. An empty store would read as "never touched", and the next sync
     * would then re-apply the Mac's older "on" rows; a recorded off beats them on both sides
     * instead (default deny).
     *
     * It goes through the DataStore rather than deleting the file, because this store is a
     * process singleton whose [cached] veto is fed from a flow: a file deleted underneath it
     * would leave every previously enabled tool callable until the process died, which is the
     * opposite of what erasing asks for.
     *
     * Arguments:
     *     alsoTools: Tools with a record elsewhere (the sync mirror) to record off as well.
     *
     * Returns:
     *     The off toggles it recorded.
     */
    suspend fun clearAll(alsoTools: Set<String> = emptySet()): List<ToolToggle> {
        return policyLock.withLock { clearAllLocked(alsoTools) }
    }

    /**
     * [clearAll] for a caller that already holds [withPolicyLock], so the erase can read the
     * mirror, clear the store and reset the mirror as one step. Calling it without the lock
     * would let a reconcile see the offs in the store before they reach the mirror.
     *
     * Arguments:
     *     alsoTools: Tools with a record elsewhere (the sync mirror) to record off as well.
     *
     * Returns:
     *     The off toggles it recorded.
     */
    internal suspend fun clearAllLocked(alsoTools: Set<String>): List<ToolToggle> {
        // A Mutex has no owner check, so this cannot prove the caller is the holder, only
        // that someone is; it still catches the plain mistake of calling it unlocked.
        check(policyLock.isLocked) { "clearAllLocked needs the caller to hold withPolicyLock" }
        var written: List<ToolToggle> = emptyList()
        dataStore.edit { prefs ->
            migrate(prefs)
            val stored = decode(prefs[TOGGLES])
            val stamp = now()
            val offs =
                (stored.keys + alsoTools).associateWith { tool ->
                    val after = stored[tool]?.let { maxOf(stamp, it.updatedAt + 1) } ?: stamp
                    ToolToggle(tool, false, after)
                }
            prefs[TOGGLES] = encode(offs)
            written = offs.values.toList()
        }
        written.forEach { toggle -> writeThroughBestEffort(toggle) }
        return written
    }

    /**
     * Move the legacy enabled-id set into toggles, once. Each id becomes an enabled toggle
     * stamped with the migration time; no other tool is recorded.
     */
    private fun migrate(prefs: MutablePreferences) {
        if (prefs[TOGGLES] != null) return
        val legacy = prefs[LEGACY_ENABLED_TOOLS] ?: return
        val stamped = now()
        prefs[TOGGLES] = encode(legacy.associateWith { ToolToggle(it, true, stamped) })
        prefs.remove(LEGACY_ENABLED_TOOLS)
    }

    private fun encode(map: Map<String, ToolToggle>): String =
        buildJsonObject {
            for ((tool, toggle) in map) {
                put(
                    tool,
                    buildJsonObject {
                        put("enabled", toggle.enabled)
                        put("updated_at", toggle.updatedAt)
                        put("confirm", toggle.confirm)
                    },
                )
            }
        }.toString()

    private fun decode(raw: String?): Map<String, ToolToggle> {
        val root = raw?.let { runCatching { Json.parseToJsonElement(it).jsonObject }.getOrNull() }
        return root?.mapNotNull { (tool, value) -> toToggle(tool, value) }?.toMap() ?: emptyMap()
    }

    private fun toToggle(
        tool: String,
        value: JsonElement,
    ): Pair<String, ToolToggle>? {
        // A malformed entry is treated as absent: nothing here may throw, or the collector dies.
        val obj = value as? JsonObject
        val enabled = (obj?.get("enabled") as? JsonPrimitive)?.booleanOrNull
        val updatedAt = (obj?.get("updated_at") as? JsonPrimitive)?.longOrNull
        val rawConfirm = (obj?.get("confirm") as? JsonPrimitive)?.takeIf { it !is JsonNull }?.content
        val confirm = rawConfirm?.takeIf { it in CONFIRM_VALUES } ?: ToolToggle.CONFIRM_DEFAULT
        return if (enabled == null || updatedAt == null) null else tool to ToolToggle(tool, enabled, updatedAt, confirm)
    }

    companion object {
        /**
         * The DataStore file under the app's files dir. The settings data reset keeps it and
         * rewrites it to explicit offs ([clearAll]), so those survive until they sync.
         */
        const val FILE_NAME: String = "tool_policy.preferences_pb"

        private val CONFIRM_VALUES = setOf("always", "never", ToolToggle.CONFIRM_DEFAULT)
        private const val TAG = "ToolPolicyStore"

        /** The first pause before re-reading after a failed DataStore read: 1 s. */
        private const val READ_RETRY_DELAY_MILLIS: Long = 1_000L

        /** How many times the read retry pause doubles: 1 s up to 64 s. */
        private const val MAX_READ_RETRY_DOUBLINGS: Int = 6

        private fun logReadFailure(failure: Throwable) {
            // android.util.Log is absent on a plain JVM; never let logging fail the store.
            runCatching { Log.w(TAG, "tool policy read failed; keeping the last toggles", failure) }
        }

        private fun logMigrationFailure(failure: Throwable) {
            // android.util.Log is absent on a plain JVM; never let logging fail the store.
            runCatching { Log.w(TAG, "tool policy migration failed; reading the store as is", failure) }
        }

        private val LEGACY_ENABLED_TOOLS = stringSetPreferencesKey("enabled_tools")
        private val TOGGLES = stringPreferencesKey("tool_toggles")
    }
}
