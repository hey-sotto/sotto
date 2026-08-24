// SPDX-License-Identifier: AGPL-3.0-or-later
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

    /// Creates the pane over its model.
    public init(model: ModelsModel) {
        self.model = model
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

            routingBanner
                .padding(.horizontal, 16)
                .padding(.bottom, 10)

            Divider().overlay(SottoColor.slateDim.opacity(0.4))

            if model.installed.isEmpty {
                emptyList
            } else {
                ScrollView {
                    VStack(spacing: 2) {
                        ForEach(model.installed) { installed in
                            row(installed)
                        }
                    }
                    .padding(8)
                }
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

    /// Says which way the brain is currently choosing a model, in one line.
    ///
    /// Worth its own line because the two modes behave differently under load: with a
    /// pin every turn runs on one warm model, without one the router still moves
    /// between the fast and quality tiers.
    private var routingBanner: some View {
        HStack(spacing: 6) {
            Circle()
                .fill(model.isRouting ? SottoColor.teal : SottoColor.amber)
                .frame(width: 6, height: 6)
            Text(model.isRouting ? "Routing between tiers" : "Running \(model.active ?? "")")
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

    private func row(_ installed: InstalledModel) -> some View {
        let isSelected = model.selection == installed.name
        return Button {
            model.select(installed.name)
        } label: {
            ModelListRow(
                model: installed,
                isActive: model.active == installed.name,
                resident: model.resident(installed.name),
                isSelected: isSelected
            )
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .background(
            RoundedRectangle(cornerRadius: 7, style: .continuous)
                .fill(isSelected ? SottoColor.amber.opacity(0.3) : Color.clear)
        )
        .accessibilityAddTraits(isSelected ? [.isSelected] : [])
        .contextMenu {
            Button("Use this model") {
                Task { await model.use(installed.name) }
            }
            .disabled(model.active == installed.name)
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

/// A canned `ModelsService` so the pane previews with no orchestrator.
private struct PreviewModelsService: ModelsService {
    func catalog() async throws -> ModelCatalog {
        ModelCatalog(
            models: [
                InstalledModel(name: "gemma4:26b", size: 17_200_000_000, modifiedAt: "2026-04-02T10:00:00Z"),
                InstalledModel(name: "gemma4:31b", size: 19_800_000_000, modifiedAt: "2026-04-02T10:00:00Z"),
                InstalledModel(name: "embeddinggemma:300m", size: 620_000_000, modifiedAt: nil),
            ],
            active: "gemma4:26b",
            loaded: [ResidentModel(name: "gemma4:26b", sizeVRAM: 16_100_000_000)]
        )
    }

    func setActive(_ model: String?) async throws -> String? {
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
