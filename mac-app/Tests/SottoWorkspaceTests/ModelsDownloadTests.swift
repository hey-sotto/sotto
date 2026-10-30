// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
@testable import SottoWorkspace
import Testing

/// The download half of the Models surface: progress, how a pull ends, and the rules
/// that keep one long transfer from becoming two.
@MainActor
@Suite("Models download")
struct ModelsDownloadTests {
    @Test("a download reports byte progress and installs the model when it succeeds")
    func downloadRunsToCompletion() async {
        let service = FakeModelsService()
        service.pullScript = [
            ModelPullProgress(status: "pulling manifest"),
            ModelPullProgress(status: "pulling 8eeb", total: 1000, completed: 500),
            ModelPullProgress(status: "success"),
        ]
        let model = ModelsModel(service: service)
        await model.load()
        service.catalog = makeCatalog([makeInstalledModel("gemma4:26b")])

        model.startDownload("gemma4:26b")
        await model.downloadTask?.value

        #expect(service.pulled == ["gemma4:26b"])
        let download = model.download
        #expect(download?.tag == "gemma4:26b")
        #expect(download?.state == .finished)
        #expect(download?.status == "success")
        // The freshly pulled model has to appear in the picker without a manual refresh.
        #expect(model.installed.map(\.name) == ["gemma4:26b"])
        #expect(model.errorMessage == nil)
    }

    @Test("progress carries the fraction the pane draws its bar from")
    func downloadCarriesFraction() async {
        let service = FakeModelsService()
        service.pullScript = [ModelPullProgress(status: "pulling 8eeb", total: 1000, completed: 250)]
        service.parksPull = true
        let model = ModelsModel(service: service)

        model.startDownload("gemma4:26b")
        await settle { model.download?.fraction != nil }

        #expect(model.download?.fraction == 0.25)
        #expect(model.download?.state == .running)
        service.finishPull()
        await model.downloadTask?.value
    }

    @Test("a terminal error line fails the download and says why, without a catalog read")
    func downloadFailsOnATerminalErrorLine() async {
        let service = FakeModelsService()
        service.pullScript = [
            ModelPullProgress(status: "pulling manifest"),
            ModelPullProgress(status: "error", error: "backend rejected pull of 'nope' (HTTP 404)"),
        ]
        let model = ModelsModel(service: service)
        let readsBefore = service.catalogCalls

        model.startDownload("nope")
        await model.downloadTask?.value

        #expect(model.download?.state == .failed)
        #expect(model.errorMessage == "backend rejected pull of 'nope' (HTTP 404)")
        // Nothing was installed, so nothing is worth re-reading.
        #expect(service.catalogCalls == readsBefore)
    }

    @Test("a download whose stream throws fails rather than sitting at running forever")
    func downloadFailsOnAThrownStream() async {
        let service = FakeModelsService()
        service.pullFailure = OrchestratorError.transport("connection reset")
        let model = ModelsModel(service: service)

        model.startDownload("gemma4:26b")
        await model.downloadTask?.value

        #expect(model.download?.state == .failed)
        #expect(model.errorMessage?.contains("connection reset") == true)
    }

    @Test("a stream that stops before success is a failed download, not a finished one")
    func downloadThatEndsWithoutSuccessFails() async {
        let service = FakeModelsService()
        service.pullScript = [ModelPullProgress(status: "pulling manifest")]
        let model = ModelsModel(service: service)

        model.startDownload("gemma4:26b")
        await model.downloadTask?.value

        // A pull ends with an explicit `success` line. A stream that just stops left a
        // partial model behind, and calling it finished would send the human to a
        // picker row that is not there.
        #expect(model.download?.state == .failed)
        #expect(model.errorMessage != nil)
    }

    @Test("a second download is refused while one is running")
    func oneDownloadAtATime() async {
        let service = FakeModelsService()
        service.parksPull = true
        let model = ModelsModel(service: service)
        model.startDownload("gemma4:26b")
        await settle { !service.pulled.isEmpty }

        model.startDownload("gemma4:31b")

        // Two concurrent multi-gigabyte pulls would fight for the same disk and the
        // same one-row progress display.
        #expect(service.pulled == ["gemma4:26b"])
        #expect(model.download?.tag == "gemma4:26b")
        service.finishPull()
        await model.downloadTask?.value
    }

    @Test("a blank tag is refused before a request goes out")
    func blankTagIsRefused() {
        let service = FakeModelsService()
        let model = ModelsModel(service: service)

        model.startDownload("   ")

        #expect(service.pulled.isEmpty)
        #expect(model.download == nil)
    }

    @Test("cancelling a download tears the stream down and marks it cancelled")
    func cancellingADownload() async {
        let service = FakeModelsService()
        service.parksPull = true
        let model = ModelsModel(service: service)
        model.startDownload("gemma4:26b")
        await settle { !service.pulled.isEmpty }

        model.cancelDownload()
        await model.downloadTask?.value

        #expect(service.pullTerminated)
        #expect(model.download?.state == .cancelled)
        // A download the human stopped is not a failure worth an error banner.
        #expect(model.errorMessage == nil)
    }

    @Test("dismissing clears a finished download but leaves a running one alone")
    func dismissingADownload() async {
        let service = FakeModelsService()
        service.parksPull = true
        let model = ModelsModel(service: service)
        model.startDownload("gemma4:26b")
        await settle { !service.pulled.isEmpty }

        model.dismissDownload()
        #expect(model.download != nil)

        service.emit(ModelPullProgress(status: "success"))
        service.finishPull()
        await model.downloadTask?.value
        model.dismissDownload()

        #expect(model.download == nil)
    }

    @Test("a download can be started again once the previous one has ended")
    func aFinishedDownloadReleasesTheSlot() async {
        let service = FakeModelsService()
        service.pullScript = [ModelPullProgress(status: "success")]
        let model = ModelsModel(service: service)
        model.startDownload("gemma4:26b")
        await model.downloadTask?.value

        model.startDownload("gemma4:31b")
        await model.downloadTask?.value

        #expect(service.pulled == ["gemma4:26b", "gemma4:31b"])
    }

    @Test("the model a download just installed is the one the detail pane opens")
    func aFinishedDownloadOpensTheNewModel() async {
        let service = FakeModelsService()
        service.pullScript = [ModelPullProgress(status: "success")]
        // A fresh mini: the recommended model is the one in use, and it is not on disk.
        service.catalog = makeCatalog(active: "gemma4:26b", recommended: "gemma4:26b")
        let model = ModelsModel(service: service)
        await model.load()
        #expect(model.selectedRow?.installed == nil)
        service.catalog = makeCatalog(
            [makeInstalledModel("gemma4:26b")],
            active: "gemma4:26b",
            recommended: "gemma4:26b"
        )

        model.startDownload("gemma4:26b")
        await model.downloadTask?.value

        // The first model on a fresh mini arrives this way, and leaving the detail on
        // "No model open" would hide the Use button the whole surface exists for.
        #expect(model.selection == "gemma4:26b")
        #expect(model.selectedRow?.installed?.name == "gemma4:26b")
    }

    @Test("byte counts belong to the layer that reported them, not to the download")
    func byteCountsResetBetweenPhases() async {
        let service = FakeModelsService()
        service.pullScript = [ModelPullProgress(status: "pulling 8eeb", total: 1000, completed: 900)]
        service.parksPull = true
        let model = ModelsModel(service: service)
        model.startDownload("gemma4:26b")
        await settle { model.download?.fraction == 0.9 }
        #expect(model.download?.fraction == 0.9)

        service.emit(ModelPullProgress(status: "verifying sha256 digest"))
        await settle { model.download?.status == "verifying sha256 digest" }

        // Carrying 900/1000 into the verify phase would park the bar at 90% and claim
        // a measurement the backend stopped making.
        #expect(model.download?.fraction == nil)
        #expect(model.download?.status == "verifying sha256 digest")
        service.finishPull()
        await model.downloadTask?.value
    }
}
