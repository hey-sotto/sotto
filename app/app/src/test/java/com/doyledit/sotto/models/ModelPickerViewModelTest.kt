// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.models

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.IOException

/**
 * Unit tests for [ModelPickerViewModel]: loading folds the catalog into state, selecting a
 * model changes the model in use only once the Mac confirms it, and a download streams
 * progress, fires the completion notifier once, and refreshes the catalog. Failures surface
 * as [ModelPickerUiState.error] without crashing the scope. These are the `test:ci`
 * assertions for the app half of issue #226.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ModelPickerViewModelTest {
    private val dispatcher = StandardTestDispatcher()

    @Before
    fun setUp() {
        Dispatchers.setMain(dispatcher)
    }

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    private class FakeClient : ModelsClient {
        var catalog =
            ModelCatalog(
                models =
                    listOf(
                        InstalledModel("gemma4:26b"),
                        InstalledModel(
                            "gemma4:31b",
                            evaluation = ModelEvaluation("weaker", "Usable, weaker than the recommended model"),
                        ),
                    ),
                active = "gemma4:26b",
                recommended = "gemma4:26b-mlx",
                evaluationsUrl = EVALUATIONS_URL,
                loaded = listOf(LoadedModel("gemma4:26b")),
            )
        var catalogError: Throwable? = null
        var setActiveError: Throwable? = null
        var lastSetActive: String? = null

        /** What the Mac confirms; null echoes the requested tag. */
        var confirmed: String? = null
        var pull: Flow<PullProgress> = flowOf(PullProgress("success"))
        var pullCount = 0

        /** When set, a catalog read answers with what the Mac said at call time, then waits. */
        var catalogGate: CompletableDeferred<Unit>? = null

        /** When set, a switch waits on it before the Mac confirms. */
        var setActiveGate: CompletableDeferred<Unit>? = null
        var setActiveCount = 0
        var catalogCount = 0

        override suspend fun catalog(): ModelCatalog {
            catalogCount++
            catalogError?.let { throw it }
            val answer = catalog
            catalogGate?.await()
            return answer
        }

        override suspend fun setActive(model: String): String {
            setActiveCount++
            setActiveGate?.await()
            setActiveError?.let { throw it }
            lastSetActive = model
            val active = confirmed ?: model
            // The Mac's next catalog names the model it switched to, resident.
            catalog = catalog.copy(active = active, loaded = listOf(LoadedModel(active)))
            return active
        }

        override fun pull(model: String): Flow<PullProgress> {
            pullCount++
            return pull
        }
    }

    private class RecordingNotifier : ModelDownloadNotifier {
        val completed = mutableListOf<String>()

        override fun downloadComplete(model: String) {
            completed += model
        }
    }

    @Test
    fun loadFoldsTheCatalogIntoState() =
        runTest(dispatcher) {
            val vm = ModelPickerViewModel(FakeClient())

            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()

            val state = vm.state.value
            assertEquals(listOf("gemma4:26b", "gemma4:31b"), state.installed.map(InstalledModel::name))
            assertEquals("gemma4:26b", state.activeModel)
            assertTrue(state.isLoaded("gemma4:26b"))
            assertFalse(state.isLoading)
            assertNull(state.error)
        }

    @Test
    fun loadFoldsRecommendedAndTheEvaluationsLink() =
        runTest(dispatcher) {
            val vm = ModelPickerViewModel(FakeClient())

            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()

            val state = vm.state.value
            assertEquals("gemma4:26b-mlx", state.recommended)
            assertEquals(EVALUATIONS_URL, state.evaluationsUrl)
            // The recommended model leads even though it is not installed, then the rest.
            assertEquals(listOf("gemma4:26b-mlx", "gemma4:26b", "gemma4:31b"), state.rows.map { it.tag })
            assertEquals(
                "Usable, weaker than the recommended model",
                state.rows.first { it.tag == "gemma4:31b" }.verdictLine,
            )
        }

    @Test
    fun selectActiveKeepsTheOldModelUntilTheMacConfirms() =
        runTest(dispatcher) {
            val client = FakeClient()
            val vm = ModelPickerViewModel(client)
            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()

            vm.onIntent(ModelPickerIntent.SelectActive("gemma4:31b"))
            // Not optimistic: before the call resolves the in-use model and the badge still
            // name what the Mac is using; only the pending marker moves.
            assertEquals("gemma4:26b", vm.state.value.activeModel)
            assertEquals("gemma4:26b", vm.state.value.activeLabel)
            assertEquals("gemma4:31b", vm.state.value.switchingTo)
            assertTrue(vm.state.value.rows.first { it.tag == "gemma4:26b" }.inUse)
            advanceUntilIdle()

            assertEquals("gemma4:31b", client.lastSetActive)
            assertEquals("gemma4:31b", vm.state.value.activeModel)
            assertNull(vm.state.value.switchingTo)
        }

    @Test
    fun aLoadThatStartedBeforeAConfirmedSwitchCannotUndoIt() =
        runTest(dispatcher) {
            val client = FakeClient()
            val vm = ModelPickerViewModel(client)
            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()

            // A load is in flight, holding the Mac's answer from before the switch.
            val staleLoad = CompletableDeferred<Unit>()
            client.catalogGate = staleLoad
            vm.onIntent(ModelPickerIntent.Load)
            runCurrent()

            vm.onIntent(ModelPickerIntent.SelectActive("gemma4:31b"))
            advanceUntilIdle()
            assertEquals("gemma4:31b", vm.state.value.activeModel)

            // The stale read lands last, still naming the previous model.
            staleLoad.complete(Unit)
            advanceUntilIdle()

            assertEquals("gemma4:31b", vm.state.value.activeModel)
            assertEquals("gemma4:31b", vm.state.value.activeLabel)
            assertFalse(vm.state.value.isLoading)
        }

    @Test
    fun aStaleLoadKeepsTheResidentSetAndReadsOnceMore() =
        runTest(dispatcher) {
            val reports = MutableSharedFlow<String>(extraBufferCapacity = 4)
            val client = FakeClient()
            val vm = ModelPickerViewModel(client = client, servedModels = reports)
            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()
            assertEquals(setOf("gemma4:26b"), vm.state.value.loaded)

            // A load is in flight, holding a resident set from before the Mac switched.
            client.catalog = client.catalog.copy(loaded = emptyList())
            val staleLoad = CompletableDeferred<Unit>()
            client.catalogGate = staleLoad
            vm.onIntent(ModelPickerIntent.Load)
            runCurrent()

            // A reply names the model the Mac switched to (from the Mac app, say), so its
            // next catalog names that model, resident.
            client.catalog =
                client.catalog.copy(active = "gemma4:31b", loaded = listOf(LoadedModel("gemma4:31b")))
            reports.emit("gemma4:31b")
            advanceUntilIdle()
            // The follow-up read is held, so the stale answer is seen on its own.
            val freshLoad = CompletableDeferred<Unit>()
            client.catalogGate = freshLoad
            staleLoad.complete(Unit)
            advanceUntilIdle()

            assertEquals("gemma4:31b", vm.state.value.activeModel)
            assertEquals(setOf("gemma4:26b"), vm.state.value.loaded)
            assertTrue(vm.state.value.isLoading)
            assertEquals(3, client.catalogCount)

            freshLoad.complete(Unit)
            advanceUntilIdle()

            assertEquals("gemma4:31b", vm.state.value.activeModel)
            assertEquals(setOf("gemma4:31b"), vm.state.value.loaded)
            assertFalse(vm.state.value.isLoading)
            assertEquals(3, client.catalogCount)
        }

    @Test
    fun aConfirmedSwitchRereadsTheResidentSet() =
        runTest(dispatcher) {
            val client = FakeClient()
            val vm = ModelPickerViewModel(client)
            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()
            assertEquals(setOf("gemma4:26b"), vm.state.value.loaded)

            vm.onIntent(ModelPickerIntent.SelectActive("gemma4:31b"))
            advanceUntilIdle()

            // The switch pinned the new model and released the old one; the sheet says so.
            assertEquals(setOf("gemma4:31b"), vm.state.value.loaded)
            assertEquals("gemma4:31b", vm.state.value.activeModel)
            assertEquals(2, client.catalogCount)
            assertFalse(vm.state.value.isLoading)
        }

    @Test
    fun aRepeatedServedModelStillCorrectsTheBadge() =
        runTest(dispatcher) {
            val reports = MutableSharedFlow<String>(extraBufferCapacity = 4)
            val client = FakeClient().apply { catalog = catalog.copy(active = "a") }
            val vm = ModelPickerViewModel(client = client, servedModels = reports)
            runCurrent()

            reports.emit("a")
            vm.onIntent(ModelPickerIntent.SelectActive("b"))
            advanceUntilIdle()
            assertEquals("b", vm.state.value.activeModel)

            // The model that actually answered wins over the last tap.
            reports.emit("a")
            advanceUntilIdle()

            assertEquals("a", vm.state.value.activeModel)
        }

    @Test
    fun aLoadThatStartedBeforeAServedReportCannotUndoIt() =
        runTest(dispatcher) {
            val reports = MutableSharedFlow<String>(extraBufferCapacity = 4)
            val client = FakeClient().apply { catalog = catalog.copy(active = "a") }
            val vm = ModelPickerViewModel(client = client, servedModels = reports)
            runCurrent()

            // A load is in flight, holding the Mac's answer from before the reply.
            val staleLoad = CompletableDeferred<Unit>()
            client.catalogGate = staleLoad
            vm.onIntent(ModelPickerIntent.Load)
            runCurrent()

            // The Mac answered with b, so its next catalog names b.
            client.catalog = client.catalog.copy(active = "b")
            reports.emit("b")
            advanceUntilIdle()
            assertEquals("b", vm.state.value.activeModel)

            staleLoad.complete(Unit)
            advanceUntilIdle()

            assertEquals("b", vm.state.value.activeModel)
            assertFalse(vm.state.value.isLoading)
        }

    @Test
    fun aServedReportLeavesAPendingSwitchAlone() =
        runTest(dispatcher) {
            val reports = MutableSharedFlow<String>(extraBufferCapacity = 4)
            val client = FakeClient()
            val vm = ModelPickerViewModel(client = client, servedModels = reports)
            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()
            val pending = CompletableDeferred<Unit>()
            client.setActiveGate = pending

            vm.onIntent(ModelPickerIntent.SelectActive("gemma4:31b"))
            runCurrent()
            reports.emit("gemma4:26b-mlx")
            runCurrent()

            assertEquals("gemma4:26b-mlx", vm.state.value.activeModel)
            assertEquals("gemma4:31b", vm.state.value.switchingTo)

            pending.complete(Unit)
            advanceUntilIdle()
            assertEquals("gemma4:31b", vm.state.value.activeModel)
            assertNull(vm.state.value.switchingTo)
        }

    @Test
    fun aSecondSelectWhileOneIsPendingIsIgnored() =
        runTest(dispatcher) {
            val client = FakeClient()
            val vm = ModelPickerViewModel(client)
            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()
            val pending = CompletableDeferred<Unit>()
            client.setActiveGate = pending

            vm.onIntent(ModelPickerIntent.SelectActive("gemma4:31b"))
            runCurrent()
            vm.onIntent(ModelPickerIntent.SelectActive("gemma4:26b-mlx"))
            pending.complete(Unit)
            advanceUntilIdle()

            assertEquals(1, client.setActiveCount)
            assertEquals("gemma4:31b", client.lastSetActive)
            assertEquals("gemma4:31b", vm.state.value.activeModel)
            assertNull(vm.state.value.switchingTo)
        }

    @Test
    fun selectingTheModelInUseSendsNothing() =
        runTest(dispatcher) {
            val client = FakeClient()
            val vm = ModelPickerViewModel(client)
            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()

            vm.onIntent(ModelPickerIntent.SelectActive("gemma4:26b"))
            advanceUntilIdle()

            assertNull(client.lastSetActive)
            assertNull(vm.state.value.switchingTo)
        }

    @Test
    fun selectActiveSendsATagAndKeepsTheConfirmedTag() =
        runTest(dispatcher) {
            // The Mac answers with the model now in use; that echo, not the request, is
            // what the chip shows, so the phone and the Mac name the same model.
            val client = FakeClient().apply { confirmed = "gemma4:31b-mlx" }
            val vm = ModelPickerViewModel(client)

            vm.onIntent(ModelPickerIntent.SelectActive("gemma4:31b"))
            advanceUntilIdle()

            assertEquals("gemma4:31b", client.lastSetActive)
            assertEquals("gemma4:31b-mlx", vm.state.value.activeModel)
            assertEquals("gemma4:31b-mlx", vm.state.value.activeLabel)
        }

    @Test
    fun downloadStreamsProgressNotifiesOnceAndRefreshes() =
        runTest(dispatcher) {
            val client = FakeClient()
            client.pull =
                flowOf(
                    PullProgress("downloading", total = 100, completed = 60),
                    PullProgress("success", total = 100, completed = 100),
                )
            val notifier = RecordingNotifier()
            val vm = ModelPickerViewModel(client, notifier)

            vm.onIntent(ModelPickerIntent.Download("gemma4:31b"))
            advanceUntilIdle()

            assertEquals(listOf("gemma4:31b"), notifier.completed)
            assertNull("the download row clears when the pull completes", vm.state.value.download)
            // The catalog is refreshed after a completed pull.
            assertEquals("gemma4:26b", vm.state.value.activeModel)
        }

    @Test
    fun downloadFailureSurfacesAnErrorAndDoesNotNotify() =
        runTest(dispatcher) {
            val client = FakeClient()
            client.pull = flow { throw IOException("link dropped") }
            val notifier = RecordingNotifier()
            val vm = ModelPickerViewModel(client, notifier)

            vm.onIntent(ModelPickerIntent.Download("gemma4:31b"))
            advanceUntilIdle()

            assertTrue(notifier.completed.isEmpty())
            assertNull(vm.state.value.download)
            assertEquals("The download did not finish.", vm.state.value.error)
        }

    @Test
    fun downloadErrorLineSurfacesAnErrorAndDoesNotNotify() =
        runTest(dispatcher) {
            val client = FakeClient()
            client.pull = flowOf(PullProgress("pulling"), PullProgress("error"))
            val notifier = RecordingNotifier()
            val vm = ModelPickerViewModel(client, notifier)

            vm.onIntent(ModelPickerIntent.Download("gemma4:31b"))
            advanceUntilIdle()

            assertTrue(notifier.completed.isEmpty())
            assertEquals("The download did not finish.", vm.state.value.error)
        }

    @Test
    fun downloadThatEndsWithoutASuccessLineFailsAndDoesNotNotify() =
        runTest(dispatcher) {
            // A dropped tunnel ends the ndjson stream at end-of-input with no terminal line
            // and no exception. api.md 6.1 guarantees a `success` or `error` line, so a
            // stream carrying neither is an aborted pull, never a completed one.
            val client = FakeClient()
            client.pull = flowOf(PullProgress("downloading", total = 100, completed = 40))
            val notifier = RecordingNotifier()
            val vm = ModelPickerViewModel(client, notifier)

            vm.onIntent(ModelPickerIntent.Download("gemma4:31b"))
            advanceUntilIdle()

            assertTrue("a truncated pull never notifies", notifier.completed.isEmpty())
            assertEquals("The download did not finish.", vm.state.value.error)
            assertNull(vm.state.value.download)
        }

    @Test
    fun aSecondDownloadIsIgnoredWhileOneIsRunning() =
        runTest(dispatcher) {
            val client = FakeClient()
            val notifier = RecordingNotifier()
            val vm = ModelPickerViewModel(client, notifier)

            // Both intents land before the first collection is dispatched, so the guard is
            // the only thing stopping a double-tap from pulling twice and notifying twice.
            vm.onIntent(ModelPickerIntent.Download("gemma4:31b"))
            vm.onIntent(ModelPickerIntent.Download("gemma4:31b"))
            advanceUntilIdle()

            assertEquals("only one pull is started", 1, client.pullCount)
            assertEquals(listOf("gemma4:31b"), notifier.completed)
        }

    @Test
    fun switchFailureKeepsItsErrorThroughTheResync() =
        runTest(dispatcher) {
            val client = FakeClient().apply { setActiveError = IOException("no such model") }
            val vm = ModelPickerViewModel(client)

            vm.onIntent(ModelPickerIntent.SelectActive("gemma4:70b"))
            assertNull("nothing moves before the Mac answers", vm.state.value.activeModel)
            advanceUntilIdle()

            // The resync restores the Mac's real active model, and the reason the switch
            // failed survives it rather than being cleared by the reload.
            assertEquals("gemma4:26b", vm.state.value.activeModel)
            assertEquals("no such model", vm.state.value.error)
            assertNull(vm.state.value.switchingTo)
        }

    @Test
    fun loadFailureSurfacesAnError() =
        runTest(dispatcher) {
            val client = FakeClient().apply { catalogError = IOException("offline") }
            val vm = ModelPickerViewModel(client)

            vm.onIntent(ModelPickerIntent.Load)
            advanceUntilIdle()

            assertFalse(vm.state.value.isLoading)
            assertEquals("offline", vm.state.value.error)
        }

    private companion object {
        const val EVALUATIONS_URL = "https://sotto.doyled-it.com/evaluations.html"
    }
}
