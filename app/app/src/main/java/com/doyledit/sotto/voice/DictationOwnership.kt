// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.voice

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

/**
 * Which voice surface owns the shared dictation engine right now (issue #440).
 *
 * The in-app voice mode and the wake overlay can both be composed at once, and both loops drive
 * the one [VoiceEngines.dictation]. Left alone, each loop reads the other's finals: the overlay's
 * spoken answer to a confirmation question would arrive at the in-app loop as a new chat turn.
 * So a surface is shown with [show] and hidden with [hide], and the most recently shown visible
 * surface is the [owner]. A surface that does not own the engine sees no state, opens no mic, and
 * cannot cancel the owner's capture (see [OwnedDictation]). Hiding the owner returns ownership to
 * the surface shown before it, which is why this is a stack and not a single slot.
 *
 * Every change of owner cancels the engine first, so nothing the old owner heard (a live capture
 * or an unconsumed final) reaches the new one. The new owner reopens its own mic.
 *
 * Arguments:
 *     engine: The shared engine, cancelled on each change of owner.
 */
class DictationOwnership(
    private val engine: DictationEngine,
) {
    private val lock = Any()
    private val stack = ArrayList<Any>()
    private val _owner = MutableStateFlow<Any?>(null)

    /** The token of the surface that owns the engine, or null when none is shown. */
    val owner: StateFlow<Any?> = _owner.asStateFlow()

    /**
     * Mark [surface] shown. It becomes the owner, ahead of any surface shown earlier, unless
     * [onTop] is false.
     *
     * A surface recreated by a configuration change (rotation, dark mode, font scale, locale) was
     * not newly summoned by the owner, so it joins [onTop] = false: below every surface already
     * shown, and the owner when none is. It then never takes the engine from a shown overlay or
     * cancels the overlay's capture or spoken question, and it reopens its own mic when the
     * overlay goes. A surface already in the stack keeps its place.
     *
     * Arguments:
     *     surface: The surface's identity token.
     *     onTop: Whether it takes ownership from the surfaces shown before it.
     */
    fun show(
        surface: Any,
        onTop: Boolean = true,
    ) {
        synchronized(lock) {
            if (onTop) {
                stack.remove(surface)
                stack.add(surface)
            } else if (surface !in stack) {
                stack.add(0, surface)
            }
            publish()
        }
    }

    /**
     * Mark [surface] hidden or gone. If it owned the engine, the surface shown before it does again.
     *
     * Arguments:
     *     surface: The surface's identity token.
     */
    fun hide(surface: Any) {
        synchronized(lock) { if (stack.remove(surface)) publish() }
    }

    /** Whether [surface] owns the engine right now. */
    fun owns(surface: Any): Boolean = _owner.value === surface

    private fun publish() {
        val top = stack.lastOrNull()
        if (top === _owner.value) return
        // Close whatever the old owner left running, and clear its unconsumed final, first.
        engine.cancel()
        _owner.value = top
    }
}

/**
 * One surface's view of the shared [DictationEngine]. While the surface owns the engine it is the
 * engine; otherwise its [state] is blank and [start], [stop] and [cancel] do nothing, so a hidden
 * or covered surface never consumes a final, opens a mic, or cancels the owner's capture.
 *
 * [state] follows the engine inline (an unconfined collector, republished after every [start],
 * [stop] and [cancel]), so a reader that starts a capture and waits on [state] never sees the state
 * from before the start. A consumer that acts on a final should still check [owns], since
 * ownership can change between the final and the read.
 *
 * Arguments:
 *     engine: The shared engine.
 *     ownership: The arbiter for the engine.
 *     surface: This surface's identity token, the one it passes to [DictationOwnership.show].
 *     scope: Where [state] is mirrored; cancelling it stops the mirroring.
 */
class OwnedDictation(
    private val engine: DictationEngine,
    private val ownership: DictationOwnership,
    private val surface: Any,
    scope: CoroutineScope,
) : DictationEngine {
    private val _state = MutableStateFlow(view(engine.state.value, ownership.owns(surface)))
    override val state: StateFlow<DictationState> = _state.asStateFlow()

    private val _owning = MutableStateFlow(ownership.owns(surface))

    /** Whether this surface owns the engine, as a flow for a composition to observe. */
    val owning: StateFlow<Boolean> = _owning.asStateFlow()

    init {
        // Unconfined, so the mirror follows the engine inline instead of a dispatch later: a reader
        // that starts a capture and then waits on [state] (a spoken confirmation) must not see the
        // state from before the start.
        scope.launch(Dispatchers.Unconfined) {
            combine(engine.state, ownership.owner) { dictation, owner -> dictation to (owner === surface) }
                .collect { (dictation, owns) ->
                    _state.value = view(dictation, owns)
                    _owning.value = owns
                }
        }
    }

    /** Whether this surface owns the engine at this instant (not the mirrored value). */
    val owns: Boolean get() = ownership.owns(surface)

    override fun start(
        handsFree: Boolean,
        contactBias: Boolean,
    ) {
        if (owns) engine.start(handsFree, contactBias)
        republish()
    }

    override fun stop() {
        if (owns) engine.stop()
        republish()
    }

    override fun cancel() {
        if (owns) engine.cancel()
        republish()
    }

    /** Bring the mirrored state level with the engine right now, whatever the collector has seen. */
    private fun republish() {
        _state.value = view(engine.state.value, owns)
    }

    override suspend fun awaitReleased() {
        engine.awaitReleased()
    }

    private companion object {
        fun view(
            dictation: DictationState,
            owns: Boolean,
        ): DictationState = if (owns) dictation else DictationState()
    }
}
