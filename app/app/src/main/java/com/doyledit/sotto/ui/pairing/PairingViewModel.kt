// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.pairing

import android.content.Context
import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.PairingException
import com.doyledit.sotto.transport.PairingTicket
import com.doyledit.sotto.transport.SidecarHost
import com.doyledit.sotto.transport.SidecarPairingClient
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** The step the pairing flow is on. */
enum class PairingPhase {
    EnterTicket,
    Connecting,

    /** The six digits are on screen and the user has not answered yet. */
    Confirming,

    /**
     * This phone confirmed; the call is in flight until the Mac answers and trust commits. There is
     * no way out: `pair.cancel` after `pair.confirm` retracts nothing, so leaving is not supported.
     */
    WaitingForPeer,

    Paired,

    /** The wait ended without trust: the peer rejected, the window expired, or the link failed. */
    Failed,
}

/**
 * The pairing screen state (the MVI shape from CLAUDE.md).
 *
 * @property phase the current step.
 * @property ticket the ticket text the user scanned or pasted.
 * @property sas the 6-digit code to compare with the Mac, once connected.
 * @property error a message when the last step failed, else null.
 */
data class PairingUiState(
    val phase: PairingPhase = PairingPhase.EnterTicket,
    val ticket: String = "",
    val sas: String? = null,
    val error: String? = null,
) {
    /**
     * True only while a "yes" is in flight: Back (top bar and system) must do nothing. A "no" is
     * irrevocable and safe, so it never holds the user.
     */
    val leaveBlocked: Boolean
        get() = phase == PairingPhase.WaitingForPeer
}

/**
 * Drives SAS pairing: accept the Mac's ticket to derive the short auth string, then
 * on the user's confirmation finalize mutual trust and persist the paired
 * [MacPeer] so the conversation transport dials it thereafter (transport spec 6).
 */
class PairingViewModel(
    private val pairingClient: SidecarPairingClient,
    private val macPeerStore: MacPeerStore,
) : ViewModel() {
    private val _state = MutableStateFlow(PairingUiState())
    val state: StateFlow<PairingUiState> = _state.asStateFlow()

    private var pendingPeer: MacPeer? = null

    /**
     * The one place the Back decision lives. The screen sends both system Back and the top bar
     * through it, so a JVM test covers the decision. The wiring itself has no UI test (the project
     * has no Compose test setup). Returns true when leaving is allowed (and the caller should
     * leave), false while a "yes" is in flight.
     */
    fun requestLeave(): Boolean = !_state.value.leaveBlocked

    fun onTicketChanged(ticket: String) {
        _state.update { it.copy(ticket = ticket, error = null) }
    }

    /**
     * Accept a ticket read off the Mac's QR code (transport spec 4.1) and start the
     * handshake with it. A scan is a completed entry, so it carries straight into
     * [connect] rather than waiting for a tap on text the user never typed. A repeat
     * scan while a handshake is already running is ignored, since the Mac's offer is
     * single-use (spec 4.4).
     */
    fun onTicketScanned(ticket: String) {
        if (_state.value.phase != PairingPhase.EnterTicket) return
        onTicketChanged(ticket)
        connect()
    }

    /** Accept the entered ticket: dial the Mac and surface the SAS to confirm. */
    fun connect() {
        val ticket = _state.value.ticket.trim()
        if (ticket.isEmpty() || _state.value.phase == PairingPhase.Connecting) return
        // A ticket that does not decode carries no MacPeer to persist, and pairing is the
        // only source of one (transport spec 5), so it is refused here rather than after
        // the handshake has already committed trust on both sides.
        val peer = runCatching { PairingTicket.decode(ticket) }.getOrNull()
        if (peer == null) {
            _state.update { it.copy(error = "That code is not a Sotto pairing code.") }
            return
        }
        pendingPeer = peer
        _state.update { it.copy(phase = PairingPhase.Connecting, error = null) }
        viewModelScope.launch {
            runCatching { pairingClient.accept(ticket) }
                .onSuccess { accepted ->
                    _state.update { it.copy(phase = PairingPhase.Confirming, sas = accepted.sas) }
                }
                .onFailure { cause ->
                    if (cause is CancellationException) throw cause
                    log("pairing accept failed: ${cause.message}")
                    _state.update {
                        it.copy(phase = PairingPhase.EnterTicket, error = describe(cause, afterConfirmSent = false))
                    }
                }
        }
    }

    /**
     * Record whether the SAS matched. A "yes" moves to [PairingPhase.WaitingForPeer] until the call
     * returns, because the sidecar answers only after the Mac's decision lands. The job is never
     * cancelled, so a late success after the user is still on the screen saves the Mac.
     *
     * A "no" is irrevocable and safe: it returns to the entry at once and the reject call finishes
     * in the background (it can run until the peer's window ends). Its result is only logged, so it
     * can never land in a later attempt.
     *
     * Open gap: if the process dies mid-wait and the Mac confirms late, the sidecar trusts the Mac
     * but [MacPeerStore] has no record. No reconciliation exists.
     */
    fun confirm(matched: Boolean) {
        if (_state.value.phase != PairingPhase.Confirming) return
        if (!matched) {
            resetToEntry()
            viewModelScope.launch {
                runCatching { pairingClient.confirm(false) }
                    .onFailure { cause ->
                        if (cause is CancellationException) throw cause
                        // pairing_mismatch is the expected answer to a "no"; nothing to show.
                        log("pairing reject finished: ${cause.message}")
                    }
            }
            return
        }
        _state.update { it.copy(phase = PairingPhase.WaitingForPeer, error = null) }
        viewModelScope.launch {
            runCatching { pairingClient.confirm(true) }
                .onSuccess {
                    pendingPeer?.let(macPeerStore::save)
                    _state.update { it.copy(phase = PairingPhase.Paired) }
                }
                .onFailure { cause ->
                    if (cause is CancellationException) throw cause
                    log("pairing confirm failed: ${cause.message}")
                    _state.update {
                        it.copy(phase = PairingPhase.Failed, error = describe(cause, afterConfirmSent = true))
                    }
                }
        }
    }

    /** Leave a failed attempt and start again from the code entry. */
    fun retry() {
        if (_state.value.phase != PairingPhase.Failed) return
        resetToEntry()
    }

    private fun resetToEntry() {
        pendingPeer = null
        _state.update { PairingUiState() }
    }

    private fun describe(
        cause: Throwable,
        afterConfirmSent: Boolean,
    ): String =
        when ((cause as? PairingException)?.code) {
            MISMATCH -> PEER_DID_NOT_CONFIRM
            EXPIRED, BAD_PARAMS -> PAIRING_EXPIRED
            ALREADY_PAIRING -> ALREADY_PAIRING_MESSAGE
            DIAL_TIMEOUT -> COULD_NOT_REACH
            else -> if (afterConfirmSent) MAY_HAVE_FINISHED else LOST_CONTACT
        }

    private fun log(message: String) {
        runCatching { Log.w(TAG, message) }
    }

    companion object {
        private const val TAG = "PairingViewModel"
        private const val MISMATCH = "pairing_mismatch"
        private const val EXPIRED = "pairing_expired"
        private const val BAD_PARAMS = "bad_params"
        private const val ALREADY_PAIRING = "already_pairing"
        private const val DIAL_TIMEOUT = "dial_timeout"

        /**
         * Shown when the Mac said no, said the numbers differ, or its window ended. The sidecar
         * reports all three as `pairing_mismatch`, so one line covers them.
         */
        const val PEER_DID_NOT_CONFIRM =
            "The other device did not confirm in time, or said the numbers did not match. " +
                "Start pairing again."

        /** Shown when this phone's own pairing window ended (`bad_params`, `pairing_expired`). */
        const val PAIRING_EXPIRED = "The pairing window ended. Start pairing again."

        /** Shown when another pairing already holds the sidecar. */
        const val ALREADY_PAIRING_MESSAGE = "A pairing is already open. Wait for it to end, then try again."

        /** Shown when the other device could not be dialed (`dial_timeout`). */
        const val COULD_NOT_REACH =
            "Could not reach the other device. Check that it is on and nearby, then try again."

        /** Shown for a transport fault before this phone confirmed; the raw text is logged only. */
        const val LOST_CONTACT = "Lost contact with the pairing service. Try again."

        /** Shown for a fault after the confirm was sent: the Mac may have committed. */
        const val MAY_HAVE_FINISHED =
            "The pairing may or may not have finished. Check Settings before trying again."

        fun factory(context: Context): ViewModelProvider.Factory =
            viewModelFactory {
                initializer {
                    PairingViewModel(
                        SidecarPairingClient(LocalSocketConnector(SidecarHost.socketPath(context))),
                        MacPeerStore.forContext(context),
                    )
                }
            }
    }
}
