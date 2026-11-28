// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.storekey

/** An in-memory vault with the pending slot, recording what happened to it in order. */
internal class RotatingFakeVault(
    var active: ByteArray? = ByteArray(32) { 1 },
    var pending: ByteArray? = null,
    private val events: MutableList<String> = mutableListOf(),
    /** Runs inside the promote, before the swap, so a test can cancel or fail it mid-way. */
    var promoteHook: (suspend () -> Unit)? = null,
    /** Thrown by [peekPendingKey], as a Keystore that is not ready would. */
    var peekPendingFault: Throwable? = null,
) : KeyVault {
    private var generated = 0

    override suspend fun loadOrCreateStoreKey(): ByteArray = (active ?: error("no key")).copyOf()

    override suspend fun peekStoreKey(): ByteArray? = active?.copyOf()

    override suspend fun install(key: ByteArray) = error("not used")

    override suspend fun peekPendingKey(): ByteArray? {
        peekPendingFault?.let { throw it }
        return pending?.copyOf()
    }

    override suspend fun beginRotation(): ByteArray {
        check(pending == null)
        generated++
        val key = ByteArray(32) { (100 + generated).toByte() }
        pending = key.copyOf()
        events += "begin"
        return key
    }

    override suspend fun promotePending() {
        promoteHook?.invoke()
        active = checkNotNull(pending)
        pending = null
        events += "promote"
    }

    override suspend fun discardPending() {
        pending = null
        events += "discard"
    }
}

internal class FakeRotationState(
    override var confirmOwed: Boolean = false,
    override var backupOwed: Boolean = false,
    override var pendingPeer: String? = null,
    override var owedPeer: String? = null,
    private val events: MutableList<String>? = null,
) : RotationStateStore {
    override fun owePromotion(confirm: Boolean) {
        events?.add("owe")
        super.owePromotion(confirm)
    }
}

/** A [StoreUnlockClient] answering from a script, recording each key offered. */
internal class ScriptedUnlockClient(
    private val readiness: Readiness = Readiness.Locked,
    private val answers: MutableList<UnlockResult> = mutableListOf(),
) : StoreUnlockClient {
    val offered = mutableListOf<String>()

    override suspend fun readiness(): Readiness = readiness

    override suspend fun unlock(keyB64: String): UnlockResult {
        offered += keyB64
        return answers.removeFirstOrNull() ?: UnlockResult.Failed
    }
}

internal fun b64(key: ByteArray): String = java.util.Base64.getEncoder().encodeToString(key)
