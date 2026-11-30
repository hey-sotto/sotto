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

    /** The user said "no" and the reject call is in flight, so a second tap cannot send another. */
    Rejecting,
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
    /** True while a decision is in flight: Back (top bar and system) must do nothing. */
    val leaveBlocked: Boolean
        get() = phase == PairingPhase.WaitingForPeer || phase == PairingPhase.Rejecting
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
                    _state.update {
                        it.copy(phase = PairingPhase.EnterTicket, error = cause.message)
                    }
                }
        }
    }

    /**
     * Record whether the SAS matched. A match moves to [PairingPhase.WaitingForPeer] and a "no" to
     * [PairingPhase.Rejecting], both at once and until the call returns, because the sidecar answers
     * only after the Mac's decision lands. The job is never cancelled, so a late success after the
     * user is still on the screen saves the Mac.
     *
     * Open gap: if the process dies mid-wait and the Mac confirms late, the sidecar trusts the Mac
     * but [MacPeerStore] has no record. No reconciliation exists.
     */
    fun confirm(matched: Boolean) {
        if (_state.value.phase != PairingPhase.Confirming) return
        val inFlight = if (matched) PairingPhase.WaitingForPeer else PairingPhase.Rejecting
        _state.update { it.copy(phase = inFlight, error = null) }
        viewModelScope.launch {
            runCatching { pairingClient.confirm(matched) }
                .onSuccess {
                    if (matched) {
                        pendingPeer?.let(macPeerStore::save)
                        _state.update { it.copy(phase = PairingPhase.Paired) }
                    } else {
                        resetToEntry()
                    }
                }
                .onFailure { cause ->
                    if (cause is CancellationException) throw cause
                    when {
                        // The sidecar answers a "no" with pairing_mismatch: expected, not a fault.
                        !matched && (cause as? PairingException)?.code == MISMATCH -> resetToEntry()
                        else -> {
                            log("pairing confirm failed: ${cause.message}")
                            _state.update {
                                it.copy(phase = PairingPhase.Failed, error = describe(cause))
                            }
                        }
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

    private fun describe(cause: Throwable): String =
        when ((cause as? PairingException)?.code) {
            MISMATCH -> PEER_DID_NOT_CONFIRM
            EXPIRED, BAD_PARAMS -> PAIRING_EXPIRED
            else -> LOST_CONTACT
        }

    private fun log(message: String) {
        runCatching { Log.w(TAG, message) }
    }

    companion object {
        private const val TAG = "PairingViewModel"
        private const val MISMATCH = "pairing_mismatch"
        private const val EXPIRED = "pairing_expired"
        private const val BAD_PARAMS = "bad_params"

        /**
         * Shown when the Mac said no, said the numbers differ, or its window ended. The sidecar
         * reports all three as `pairing_mismatch`, so one line covers them.
         */
        const val PEER_DID_NOT_CONFIRM =
            "The other device did not confirm in time, or said the numbers did not match. " +
                "Start pairing again."

        /** Shown when this phone's own pairing window ended (`bad_params`, `pairing_expired`). */
        const val PAIRING_EXPIRED = "The pairing window ended. Start pairing again."

        /** Shown for any transport fault; the raw text is logged, never displayed. */
        const val LOST_CONTACT = "Lost contact with the pairing service. Try again."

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
