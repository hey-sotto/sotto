// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import OrchestratorClient
import SottoDesign
import SwiftUI

/// The Chats section of the workspace: the conversation list on the left, the open
/// transcript and the compose box on the right.
///
/// The list has three sections: Pinned, Recents, and a collapsed "Voice commands (N)"
/// holding the hidden voice chats, each newest activity first.
///
/// All the behavior lives in `ChatsModel`; this is the rendering plus the small bits of
/// view-local state a list needs (which chat a rename sheet is editing, which one a
/// delete confirmation is about, and whether the voice section is open).
public struct ChatsPane: View {
    @ObservedObject private var model: ChatsModel
    @State private var renaming: Chat?
    @State private var renameText = ""
    @State private var deleting: Chat?
    @State private var showsVoiceCommands = false

    /// Creates the pane over its model.
    public init(model: ChatsModel) {
        self.model = model
    }

    public var body: some View {
        HStack(spacing: 0) {
            chatList
                .frame(width: 260)
                .background(SottoColor.surface0)
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            conversation
                .frame(maxWidth: .infinity)
        }
        .background(SottoColor.surface0)
        .task {
            await model.load()
        }
        .sheet(item: $renaming) { chat in
            renameSheet(chat)
        }
        .confirmationDialog(
            "Delete this chat?",
            isPresented: Binding(get: { deleting != nil }, set: {
                if !$0 {
                    deleting = nil
                }
            }),
            presenting: deleting
        ) { chat in
            Button("Delete", role: .destructive) {
                deleting = nil
                Task { await model.delete(chatID: chat.id) }
            }
            Button("Cancel", role: .cancel) { deleting = nil }
        } message: { chat in
            Text("\"\(ChatListRow.displayTitle(chat))\" and its messages and notes are removed from the Mac.")
        }
    }

    // MARK: - The list

    private var chatList: some View {
        VStack(spacing: 0) {
            Button {
                model.startNewChat()
            } label: {
                Label("New chat", systemImage: "square.and.pencil")
                    .font(SottoFont.body(size: 12, weight: .semibold))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .foregroundStyle(SottoColor.amber)
            .padding(.horizontal, 16)
            .padding(.vertical, 12)

            Divider().overlay(SottoColor.slateDim.opacity(0.4))

            if !model.hasListedChats {
                emptyList
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 2) {
                        section("Pinned", chats: model.pinnedChats)
                        section("Recents", chats: model.recentChats)
                        voiceCommandsSection
                    }
                    .padding(8)
                }
            }
        }
    }

    @ViewBuilder
    private func section(_ title: String, chats: [Chat]) -> some View {
        if !chats.isEmpty {
            sectionHeading(title)
            ForEach(chats) { chat in
                row(chat)
            }
        }
    }

    private func sectionHeading(_ title: String) -> some View {
        Text(title)
            .font(SottoFont.body(size: 11, weight: .semibold))
            .foregroundStyle(SottoColor.slate)
            .padding(.horizontal, 10)
            .padding(.top, 10)
            .padding(.bottom, 4)
            .sottoHeading()
    }

    /// The hidden voice chats, behind one collapsed row at the bottom of the list.
    @ViewBuilder private var voiceCommandsSection: some View {
        if model.voiceCommandsCount > 0 {
            Button {
                showsVoiceCommands.toggle()
            } label: {
                HStack(spacing: 6) {
                    Text(ChatsModel.voiceCommandsTitle(count: model.voiceCommandsCount))
                        .font(SottoFont.body(size: 11, weight: .semibold))
                    Spacer(minLength: 0)
                    Image(systemName: showsVoiceCommands ? "chevron.down" : "chevron.right")
                        .font(.system(size: 10, weight: .semibold))
                        .accessibilityHidden(true)
                }
                .foregroundStyle(SottoColor.slate)
                .padding(.horizontal, 10)
                .padding(.top, 10)
                .padding(.bottom, 4)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(showsVoiceCommands ? "Expanded" : "Collapsed")
            if showsVoiceCommands {
                ForEach(model.voiceChats) { chat in
                    row(chat)
                }
            }
        }
    }

    private var emptyList: some View {
        VStack(spacing: 8) {
            Text("No chats yet")
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.slate)
            Text("Say something below to start one.")
                .font(SottoFont.body(size: 11))
                .foregroundStyle(SottoColor.slateDim)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(.horizontal, 16)
    }

    private func row(_ chat: Chat) -> some View {
        let isSelected = model.selection == chat.id
        return Button {
            Task { await model.select(chat.id) }
        } label: {
            ChatListRow(chat: chat, isSelected: isSelected, detail: model.projectName(for: chat))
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
            ChatRowMenu(
                model: model,
                chat: chat,
                onRename: {
                    renameText = chat.title ?? ""
                    renaming = chat
                },
                onDelete: { deleting = chat }
            )
        }
    }

    private func renameSheet(_ chat: Chat) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Rename chat")
                .font(SottoFont.heading(size: 16))
                .foregroundStyle(SottoColor.mint)
                .sottoHeading()
            TextField("Title", text: $renameText)
                .textFieldStyle(.roundedBorder)
                .font(SottoFont.body(size: 13))
            HStack {
                Spacer()
                Button("Cancel") { renaming = nil }
                Button("Rename") {
                    let title = renameText
                    renaming = nil
                    Task { await model.rename(chatID: chat.id, title: title) }
                }
                .buttonStyle(.borderedProminent)
                .tint(SottoColor.amber)
            }
        }
        .padding(20)
        .frame(width: 360)
        .background(SottoColor.surface0)
        .preferredColorScheme(.dark)
    }

    // MARK: - The conversation

    private var conversation: some View {
        VStack(spacing: 0) {
            if model.transcript.isEmpty {
                SectionPlaceholder(
                    systemImage: "bubble.left.and.bubble.right",
                    title: "Start a conversation",
                    blurb: "Everything you say stays on this Mac and your phone."
                )
            } else {
                ChatTranscriptView(entries: model.transcript)
            }
            if let message = model.errorMessage {
                errorBanner(message)
            }
            Divider().overlay(SottoColor.slateDim.opacity(0.4))
            ChatComposer(
                draft: $model.draft,
                isStreaming: model.phase == .streaming,
                canSend: model.canSend,
                onSend: model.send,
                onStop: model.cancelTurn
            )
        }
    }

    private func errorBanner(_ message: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(SottoColor.peach)
            Text(message)
                .font(SottoFont.body(size: 12))
                .foregroundStyle(SottoColor.mint)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(SottoColor.peach.opacity(0.12))
    }
}

#Preview {
    ChatsPane(model: ChatsModel(service: PreviewChatsService()))
        .frame(width: 900, height: 560)
        .preferredColorScheme(.dark)
}

/// A canned `ChatsService` so the pane previews with no orchestrator.
private struct PreviewChatsService: ChatsService {
    func chats() async throws -> [Chat] {
        [
            Chat(id: "a", projectID: "p1", title: "Launch checklist", createdAt: 1_751_049_605, pinned: true),
            Chat(id: "b", projectID: nil, title: nil, createdAt: 1_750_949_605),
            Chat(id: "c", projectID: nil, title: "Set a timer", createdAt: 1_750_849_605, origin: "wake", hidden: true),
        ]
    }

    func messages(chatID: String) async throws -> [Message] {
        [
            Message(
                id: "m1",
                chatID: chatID,
                role: "user",
                content: "What's left before the launch?",
                createdAt: 1_751_049_605
            ),
            Message(
                id: "m2",
                chatID: chatID,
                role: "assistant",
                content: "Three open items: copy review, the pricing page, and final QA.",
                createdAt: 1_751_049_607
            ),
        ]
    }

    func projects() async throws -> [Project] {
        [Project(id: "p1", name: "Launch", instructions: nil, toolOverrides: [:], createdAt: 1_751_049_605)]
    }

    func renameChat(id: String, title: String?) async throws -> Chat {
        Chat(id: id, projectID: nil, title: title, createdAt: 1_751_049_605)
    }

    func updateChat(
        id: String,
        pinned: Bool?,
        hidden: Bool?,
        shared: Bool?,
        projectID: String?
    ) async throws -> Chat {
        Chat(
            id: id,
            projectID: projectID,
            title: "Launch checklist",
            createdAt: 1_751_049_605,
            hidden: hidden ?? false,
            pinned: pinned ?? false,
            shared: shared ?? false
        )
    }

    func warmChat(id _: String) async throws {}

    func deleteChat(id _: String) async throws {}

    func stream(_: ChatCompletionRequest) -> AsyncThrowingStream<ChatStreamEvent, Error> {
        AsyncThrowingStream { continuation in
            continuation.yield(.delta("A preview never reaches the brain."))
            continuation.yield(.finished(reason: "stop"))
            continuation.finish()
        }
    }
}
