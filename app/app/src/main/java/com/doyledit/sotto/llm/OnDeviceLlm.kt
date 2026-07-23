// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.llm

import kotlinx.coroutines.flow.Flow

/**
 * The narrow seam between Sotto and whatever runtime executes the edge model on the phone.
 *
 * Keeping the seam this small is what lets the fallback's routing, prompting, and stream
 * envelope be unit-tested off-device: the only untestable part is the one implementation
 * that talks to the native runtime, exactly as the on-device speech engines are structured.
 */
interface OnDeviceLlm {
    /** Whether a turn can be served right now (the model bundle is installed). */
    fun isReady(): Boolean

    /**
     * Generate a reply to [prompt], emitting fragments as they are produced so the reply
     * renders (and speaks) while it is still being written.
     *
     * The flow completes when generation ends and throws when the runtime fails; callers
     * are responsible for turning that into a terminal stream event.
     *
     * @param prompt the fully rendered prompt, including the open model turn.
     * @return a cold flow of generated text fragments, in order.
     */
    fun generate(prompt: String): Flow<String>
}
