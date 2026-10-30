// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import android.content.Context
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.doyledit.sotto.transport.LocalSocketConnector
import com.doyledit.sotto.transport.MacPeerStore
import com.doyledit.sotto.transport.SidecarHost
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/**
 * Drives the model picker (issue #226): it reduces [ModelPickerIntent]s into an immutable
 * [ModelPickerUiState] exposed as a [StateFlow] (the MVI shape from CLAUDE.md).
 *
 * Loading fetches the catalog through [ModelsClient]: the installed models with their
 * verdicts, the model in use, the recommended model, and the evaluations link. Selecting a
 * model asks the Mac to switch the one model every turn runs on. Nothing is optimistic: the
 * model in use changes only to the tag the Mac confirms, so the phone never names a model the
 * Mac is not using; while the call runs, [ModelPickerUiState.switchingTo] marks the tapped
 * row without moving the in-use mark or the badge, and a confirmed switch re-reads the
 * catalog, since the pin and the release of the old model changed the resident set.
 * Downloading collects the pull
 * stream, folding each progress line into [ModelPickerUiState.download] so the UI renders a
 * progress row, and fires [ModelDownloadNotifier] once the pull completes.
 *
 * A failed operation surfaces as [ModelPickerUiState.error] rather than crashing the scope;
 * the picker stays usable and the local view resyncs on the next load.
 *
 * Each Mac reply names the model that answered it, and those reports ([servedModels]) set
 * the model in use directly: the model that actually answered wins over the last tap. A
 * report counts as a confirmed switch, so a load already in flight cannot undo it, and it
 * leaves a pending [ModelPickerUiState.switchingTo] alone.
 *
 * @property client the model-management port.
 * @property notifier posts the completion notification when a download finishes.
 * @param servedModels the tags the Mac reports serving replies with.
 */
class ModelPickerViewModel(
    private val client: ModelsClient = UnpairedModelsClient,
    private val notifier: ModelDownloadNotifier = ModelDownloadNotifier.NONE,
    servedModels: Flow<String> = ServedModels.reports,
) : ViewModel() {
    private val _state = MutableStateFlow(ModelPickerUiState())
    val state: StateFlow<ModelPickerUiState> = _state.asStateFlow()

    /**
     * Counts the switches the Mac has confirmed, plus the served-model reports, which confirm
     * what the Mac is using just as well. A load records it when it starts, and a catalog
     * that comes back after a newer confirmation does not touch the model in use:
     * its `active` was read before the switch, and taking it would show the previous model
     * while the Mac runs the new one. Read and written on the main thread only.
     */
    private var confirmedSwitches = 0

    init {
        viewModelScope.launch { servedModels.collect(::applyServed) }
    }

    fun onIntent(intent: ModelPickerIntent) {
        when (intent) {
            ModelPickerIntent.Load -> load()
            is ModelPickerIntent.SelectActive -> selectActive(intent.model)
            is ModelPickerIntent.Download -> download(intent.model)
        }
    }

    /**
     * Fetch the catalog. [retainError] keeps an error already on screen, so a resync that
     * follows a failed operation does not wipe the reason it failed.
     *
     * A catalog read before a newer confirmed switch is stale: its model in use and its
     * resident set both describe the Mac before the switch. It keeps both as they are and
     * reads the catalog once more, so the residency catches up with the switch. When
     * [refreshIfStale] is false (that follow-up read) a stale answer only keeps them.
     */
    private fun load(
        retainError: Boolean = false,
        refreshIfStale: Boolean = true,
    ) {
        _state.update { it.copy(isLoading = true, error = if (retainError) it.error else null) }
        val startedAfter = confirmedSwitches
        viewModelScope.launch {
            runCatching { client.catalog() }
                .onSuccess { catalog ->
                    val stale = startedAfter != confirmedSwitches
                    _state.update {
                        it.copy(
                            installed = catalog.models,
                            activeModel = if (stale) it.activeModel else catalog.active,
                            recommended = catalog.recommended,
                            evaluationsUrl = catalog.evaluationsUrl,
                            loaded = if (stale) it.loaded else catalog.loaded.map(LoadedModel::name).toSet(),
                            isLoading = stale && refreshIfStale,
                        )
                    }
                    if (stale && refreshIfStale) load(retainError = true, refreshIfStale = false)
                }
                .onFailure { surface(it, LOAD_FAILED) }
        }
    }

    private fun selectActive(model: String) {
        val current = _state.value
        // Re-picking the model in use is a no-op, and one switch runs at a time.
        if (model == current.activeModel || current.switchingTo != null) return
        // Not optimistic: the in-use mark and the badge keep the Mac's current model until
        // the Mac confirms the switch. Only the pending marker moves now.
        _state.update { it.copy(switchingTo = model, error = null) }
        viewModelScope.launch {
            runCatching { client.setActive(model) }
                .onSuccess { active ->
                    confirmedSwitches++
                    _state.update { it.copy(activeModel = active, switchingTo = null) }
                    // The switch pinned the new model and released the old one, so the
                    // resident set on screen is stale; read it again, as the Mac app does.
                    load()
                }
                .onFailure {
                    _state.update { state -> state.copy(switchingTo = null) }
                    surface(it, SWITCH_FAILED)
                    // Resync to the Mac's real active model, keeping the reason on screen.
                    load(retainError = true)
                }
        }
    }

    /**
     * Take [model] as the model in use. It is the newest truth about what answered, so it
     * counts as a confirmed switch: a catalog read that started before it is stale.
     */
    private fun applyServed(model: String) {
        confirmedSwitches++
        _state.update { it.copy(activeModel = model) }
    }

    private fun download(model: String) {
        // One pull at a time: a double tap would otherwise run two collections and notify twice.
        if (_state.value.download != null) return
        _state.update { it.copy(download = DownloadUiState(model = model), error = null) }
        viewModelScope.launch { collectPull(model) }
    }

    private suspend fun collectPull(model: String) {
        var sawSuccessLine = false
        var sawErrorLine = false
        var transportError: Throwable? = null
        client
            .pull(model)
            .catch { cause -> transportError = cause }
            .collect { progress ->
                if (progress.status == STATUS_ERROR) sawErrorLine = true
                if (progress.status == STATUS_SUCCESS) sawSuccessLine = true
                _state.update {
                    it.copy(
                        download =
                            it.download?.copy(
                                completed = progress.completed ?: it.download.completed,
                                total = progress.total ?: it.download.total,
                                status = progress.status,
                            ),
                    )
                }
            }
        val error = transportError
        if (error is CancellationException) throw error
        // api.md 6.1 ends the stream on a `success` or `error` line, so a stream carrying
        // neither was cut short (a dropped tunnel reads as a clean end of input). Treating
        // that as done would announce a model that is not on the mini.
        finishDownload(model, sawErrorLine || error != null || !sawSuccessLine)
    }

    private fun finishDownload(
        model: String,
        failed: Boolean,
    ) {
        _state.update { it.copy(download = null, error = if (failed) DOWNLOAD_FAILED else it.error) }
        if (!failed) {
            notifier.downloadComplete(model)
            load()
        }
    }

    private fun surface(
        failure: Throwable,
        fallback: String,
    ) {
        if (failure is CancellationException) throw failure
        _state.update { it.copy(isLoading = false, error = failure.message ?: fallback) }
    }

    companion object {
        private const val STATUS_ERROR = "error"
        private const val STATUS_SUCCESS = "success"
        private const val LOAD_FAILED = "Could not reach your Mac to load models."
        private const val SWITCH_FAILED = "Could not switch the active model."
        private const val DOWNLOAD_FAILED = "The download did not finish."

        /**
         * A [ViewModelProvider.Factory] that drives the picker over the real iroh transport:
         * the tunneling client dials the Mac through the in-process sidecar, and downloads
         * post a system notification on completion.
         *
         * The paired Mac is resolved per call rather than once here, because this ViewModel
         * is scoped to the never-popped conversation destination and would otherwise stay
         * stuck on the unpaired client for the whole process after a mid-session pairing.
         */
        fun transportFactory(context: Context): ViewModelProvider.Factory =
            viewModelFactory {
                initializer {
                    val app = context.applicationContext
                    ModelPickerViewModel(
                        client =
                            PairedModelsClient(
                                resolve = {
                                    MacPeerStore.forContext(app).load()?.let { macPeer ->
                                        TunnelingModelsClient(
                                            connector = LocalSocketConnector(SidecarHost.socketPath(app)),
                                            macPeer = macPeer,
                                        )
                                    }
                                },
                            ),
                        notifier = AndroidModelDownloadNotifier(app),
                    )
                }
            }
    }
}
