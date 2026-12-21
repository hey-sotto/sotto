// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import SwiftUI

/// The Models section of the workspace: what the mini has installed on the left, and
/// what the open one is (plus the one button that makes it the model every turn runs
/// on) on the right.
///
/// All the behavior lives in `ModelsModel`; this is the rendering plus the view-local
/// state a download needs (the tag being typed into the pull sheet).
public struct ModelsPane: View {
    @ObservedObject private var model: ModelsModel
    @State private var isDownloading = false
    @State private var tagDraft = ""
    /// Built once and reused, not once per body evaluation: `PackagedBaselines()` lists
    /// its bundled directory and JSON-decodes every baseline it finds, and a default
    /// argument re-evaluates on every recomposition (an eval run's progress lines fire
    /// several a second), which turned that disk read into a per-frame cost.
    private let baselines = PackagedBaselines()
    private let transcription: MacTranscriptionModel?

    /// Creates the pane over its model.
    ///
    /// - Parameters:
    ///   - model: The Ollama models model.
    ///   - transcription: The Mac transcription switch, or nil to leave it out (a preview).
    public init(model: ModelsModel, transcription: MacTranscriptionModel? = nil) {
        self.model = model
        self.transcription = transcription
    }

    public var body: some View {
        HStack(spacing: 0) {
            modelList
                .frame(width: 300)
                .background(SottoColor.surface0)
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            ModelDetailView(model: model, baselines: baselines)
                .frame(maxWidth: .infinity)
        }
        .background(SottoColor.surface0)
        .task {
            await model.load()
        }
        // The model in use or a verdict may have changed elsewhere (the phone, the CLI)
        // while the app was in the background, and the pane must name what turns run on.
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            Task { await model.reload() }
        }
        .sheet(isPresented: $isDownloading) {
            downloadSheet
        }
    }

    // MARK: - The list

    private var modelList: some View {
        VStack(spacing: 0) {
            Button {
                tagDraft = ""
                isDownloading = true
            } label: {
                Label("Download a model", systemImage: "arrow.down.circle")
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .foregroundStyle(SottoColor.amber)
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            // Disabled rather than hidden while one runs, so the reason is visible.
            .disabled(model.download?.isRunning == true)

            if let headerText = model.headerText {
                inUseHeader(headerText)
                    .padding(.horizontal, 16)
                    .padding(.bottom, 10)
            }

            Divider().overlay(SottoColor.slateDim.opacity(0.4))

            if model.rows.isEmpty {
                if model.phase == .loading {
                    ProgressView()
                        .controlSize(.small)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    emptyList
                }
            } else {
                ScrollView {
                    VStack(spacing: 2) {
                        ForEach(model.rows) { modelRow in
                            row(modelRow)
                        }
                    }
                    .padding(8)
                }
            }

            if let evaluationsURL = model.evaluationsURL {
                Link(destination: evaluationsURL) {
                    Label("Compare all evaluated models", systemImage: "arrow.up.right.square")
                        .font(SottoFont.body(size: 11))
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .foregroundStyle(SottoColor.amber)
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
            }

            if let transcription {
                Divider().overlay(SottoColor.slateDim.opacity(0.4))
                MacTranscriptionSection(model: transcription)
            }

            if let download = model.download {
                Divider().overlay(SottoColor.slateDim.opacity(0.4))
                ModelDownloadRow(
                    download: download,
                    onCancel: model.cancelDownload,
                    onDismiss: model.dismissDownload
                )
            }
        }
    }

    /// Names the model every turn runs on, in one line. Only drawn once the first
    /// catalog read lands, so it never shows a dot beside nothing.
    private func inUseHeader(_ text: String) -> some View {
        HStack(spacing: 6) {
            Circle()
                .fill(SottoColor.amber)
                .frame(width: 6, height: 6)
            Text(text)
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
                .lineLimit(1)
            Spacer(minLength: 0)
        }
    }

    private var emptyList: some View {
        VStack(spacing: 8) {
            Text("No models installed")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
            Text("Download one to give the brain something to think with.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slateDim)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(.horizontal, 16)
    }

    /// One selectable row. A tap rather than a `Button` selects it, because the row
    /// for a model that is not installed carries its own `Download` button, and a
    /// button inside a button's label does not reliably get its own clicks.
    private func row(_ modelRow: ModelRow) -> some View {
        let isSelected = model.selection == modelRow.tag
        return ModelListRow(
            row: modelRow,
            resident: model.resident(modelRow.tag),
            isSelected: isSelected,
            isDownloading: model.download?.isRunning == true,
            onDownload: { model.startDownload(modelRow.tag) }
        )
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        .onTapGesture { model.select(modelRow.tag) }
        .background(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(isSelected ? SottoColor.amber.opacity(0.3) : Color.clear)
        )
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(isSelected ? [.isButton, .isSelected] : [.isButton])
        .accessibilityAction { model.select(modelRow.tag) }
        .contextMenu {
            // Absent on the row in use (there is nothing to switch to) and on a model
            // that is not on this Mac (it cannot be pinned until it is downloaded).
            if modelRow.installed != nil, !modelRow.isInUse {
                Button("Use this model") {
                    Task { await model.use(modelRow.tag) }
                }
                .disabled(model.phase == .switching)
            }
        }
    }

    // MARK: - Downloading

    private var downloadSheet: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Download a model")
                .font(SottoFont.heading(size: 16))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            Text("The backend tag to pull, for example gemma4:26b. It downloads to this Mac.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slate)
            TextField("model:tag", text: $tagDraft)
                .textFieldStyle(.roundedBorder)
                .font(SottoFont.body(size: 12))
            HStack {
                Spacer()
                Button("Cancel") { isDownloading = false }
                Button("Download") {
                    let tag = tagDraft
                    isDownloading = false
                    model.startDownload(tag)
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
                .disabled(tagDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 420)
        .background(SottoColor.surface0)
        .preferredColorScheme(.dark)
    }
}

#Preview {
    ModelsPane(model: ModelsModel(service: PreviewModelsService()))
        .frame(width: 900, height: 620)
        .preferredColorScheme(.dark)
}

/// A canned `ModelsService` so the pane previews with no orchestrator: the recommended
/// model is not installed, one installed model is in use and evaluated, and one is not.
private struct PreviewModelsService: ModelsService {
    func catalog() async throws -> ModelCatalog {
        ModelCatalog(
            models: [
                InstalledModel(
                    name: "gemma4:31b-mlx",
                    size: 19_800_000_000,
                    modifiedAt: "2026-04-02T10:00:00Z",
                    evaluation: ModelEvaluation(
                        verdict: "comparable",
                        summary: "Comparable to the recommended model"
                    )
                ),
                InstalledModel(name: "qwen3.8:27b-mlx", size: 17_200_000_000, modifiedAt: "2026-04-02T10:00:00Z"),
            ],
            active: "gemma4:31b-mlx",
            recommended: "gemma4:26b-mlx",
            evaluationsURL: URL(string: "https://example.invalid/evaluations.html")!,
            loaded: [ResidentModel(name: "gemma4:31b-mlx", sizeVRAM: 19_100_000_000)]
        )
    }

    func setActive(_ model: String) async throws -> String {
        model
    }

    func pull(_: String) -> AsyncThrowingStream<ModelPullProgress, Error> {
        AsyncThrowingStream { continuation in
            continuation.yield(ModelPullProgress(status: "pulling manifest"))
            continuation.finish()
        }
    }

    func evaluate(_: EvalRunRequest) -> AsyncThrowingStream<EvalEvent, Error> {
        AsyncThrowingStream { $0.finish() }
    }
}
