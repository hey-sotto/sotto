// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.pairing

import android.content.Context
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeer
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.PairingTicket
import com.doyledit.sotto.transport.SidecarHost
import com.doyledit.sotto.transport.SidecarPairingClient
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** The step the pairing flow is on. */
enum class PairingPhase { EnterTicket, Connecting, Confirming, Paired }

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
)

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

    /** Record whether the SAS matched: on a match, finalize trust and save the peer. */
    fun confirm(matched: Boolean) {
        viewModelScope.launch {
            runCatching { pairingClient.confirm(matched) }
                .onSuccess {
                    if (matched) {
                        pendingPeer?.let(macPeerStore::save)
                        _state.update { it.copy(phase = PairingPhase.Paired) }
                    } else {
                        _state.update {
                            it.copy(phase = PairingPhase.EnterTicket, sas = null, ticket = "")
                        }
                    }
                }
                .onFailure { cause ->
                    _state.update { it.copy(phase = PairingPhase.EnterTicket, error = cause.message) }
                }
        }
    }

    companion object {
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
