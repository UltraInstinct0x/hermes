import HermesKit
import SwiftUI

extension View {
    func neoComposer(workspace: BotWorkspace, place: NeoSearchOrAsk.Place, query: Binding<String>) -> some View {
        modifier(NeoComposerChrome(workspace: workspace, place: place, query: query))
    }
}

private struct NeoComposerChrome: ViewModifier {
    let workspace: BotWorkspace
    let place: NeoSearchOrAsk.Place
    @Binding var query: String
    @FocusState private var focused: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var collapsed = false
    @State private var reference: CGFloat = 0

    func body(content: Content) -> some View {
        content
            .scrollDismissesKeyboard(.immediately)
            .onScrollGeometryChange(for: CGFloat.self, of: position) { _, value in
                guard abs(value - reference) > 18 || (value <= 1 && value < reference) else { return }
                if !focused && query.isEmpty { collapsed = value > reference }
                self.reference = value
            }
            .safeAreaInset(edge: .bottom, spacing: 0) {
                HStack {
                    if collapsed && query.isEmpty {
                        Spacer()
                        Button {
                            collapsed = false
                            focused = true
                        } label: {
                            Image(systemName: "magnifyingglass")
                                .frame(width: 44, height: 44)
                                .contentShape(Circle())
                        }
                        .buttonStyle(.plain)
                        .glassEffect(.regular, in: Circle())
                        .accessibilityLabel("Show Composer")
                    } else {
                        NeoSearchOrAskPill(workspace: workspace, place: place, text: $query, focused: $focused)
                            .frame(maxWidth: 660)
                    }
                }
                .frame(maxWidth: 660)
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .frame(maxWidth: .infinity)
                .background(Theme.canvas)
                .animation(reduceMotion ? nil : Theme.snappy, value: collapsed)
            }
    }

    private nonisolated func position(_ geometry: ScrollGeometry) -> CGFloat {
        max(0, geometry.contentOffset.y + geometry.contentInsets.top)
    }
}

struct NeoSearchOrAskPill: View {
    let workspace: BotWorkspace
    let place: NeoSearchOrAsk.Place
    @Binding var text: String
    var focused: FocusState<Bool>.Binding

    private var defaultBot: BotProfile? {
        place == .chats ? nil : workspace.roster?.defaultBot
    }
    private var hasText: Bool { NeoSearchOrAsk.message(text) != nil }
    private var prompt: LocalizedStringKey {
        if let defaultBot { return "Search or ask \(defaultBot.title)" }
        return "Search or ask Hermes"
    }

    var body: some View {
        HStack(spacing: 4) {
            if place == .home || place == .chats, let roster = workspace.roster {
                creationMenu(roster)
            }
            TextField(prompt, text: $text)
                .textFieldStyle(.plain)
                .focused(focused)
                .submitLabel(.send)
                .onSubmit(send)
                .padding(.leading, (place == .home || place == .chats) && workspace.roster != nil ? 0 : 16)
                .frame(minHeight: 44)
                .accessibilityIdentifier("neoNav.searchOrAsk")
                .accessibilityHint(sendHint)
            if !text.isEmpty {
                Button { text = "" } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(Theme.tertiaryText)
                        .frame(width: 36, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Clear search")
                .accessibilityIdentifier("neoNav.searchOrAsk.clear")
            }
            #if os(iOS)
            if focused.wrappedValue {
                Button { focused.wrappedValue = false } label: {
                    Image(systemName: "keyboard.chevron.compact.down")
                        .foregroundStyle(Theme.secondaryText)
                        .frame(width: 36, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Hide Keyboard")
                .accessibilityIdentifier("neoNav.searchOrAsk.hideKeyboard")
            }
            #endif
            Button {
                if hasText { send() } else { talk() }
            } label: {
                Image(systemName: hasText || place.opensManagementChat ? "arrow.up" : "waveform")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(Theme.inkForeground)
                    .frame(width: 36, height: 36)
                    .background(Circle().fill(Theme.ink))
                    .frame(width: 44, height: 44)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .disabled(!canSend || (place.opensManagementChat && !hasText))
            .accessibilityLabel(hasText || place.opensManagementChat ? "Send" : "Talk")
            .padding(.trailing, 4)
        }
        .glassEffect(.regular, in: Capsule())
    }

    private var canSend: Bool {
        if place == .chats { return true }
        if let roster = workspace.roster { return defaultBot != nil && roster.isConnected }
        return !place.opensManagementChat
    }

    private var sendHint: String {
        if place == .chats { return String(localized: "Searches chats and Library as you type. Send starts a new chat.") }
        if place.opensManagementChat {
            return String(localized: "Filters this screen as you type. Send opens an auto-archived chat with the default Bot.")
        }
        return String(localized: "Filters this screen as you type. Send asks the default Bot.")
    }

    private func creationMenu(_ roster: BotRoster) -> some View {
        Menu {
            Button("New Bot", systemImage: "plus") { roster.isCreatingBot = true }
                .disabled(!roster.isConnected)
            if roster.groupRooms.isAvailable {
                Button("New Group Chat", systemImage: "person.3") { roster.isCreatingGroup = true }
                    .disabled(!roster.isConnected || roster.visibleBots.count < 2)
            }
        } label: {
            Image(systemName: "plus")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(Theme.secondaryText)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("New")
        .accessibilityIdentifier("neoNav.composer.new")
    }

    private func send() {
        guard canSend, let message = NeoSearchOrAsk.message(text) else { return }
        text = ""
        focused.wrappedValue = false
        if let roster = workspace.roster, let defaultBot {
            if place.opensManagementChat {
                workspace.openManagementChat(message, profile: defaultBot.name)
            } else {
                workspace.sidebarMode = .bots
                workspace.pick(.bot(defaultBot.name))
                roster.conversation(for: defaultBot.name).sendComposerText(message)
            }
        } else {
            workspace.startNewChat()
            let draft: ConversationModel = workspace.draft
            if place == .library, !draft.draft.isEmpty || !draft.attachments.isEmpty || !draft.files.isEmpty
                || !draft.skills.isEmpty || draft.draftCommand != nil || !draft.replyingTo.isEmpty {
                draft.sendComposerText(message)
            } else {
                draft.draft = message
                draft.send()
            }
        }
    }

    private func talk() {
        focused.wrappedValue = false
        if let defaultBot {
            workspace.sidebarMode = .bots
            workspace.pick(.bot(defaultBot.name))
        } else {
            workspace.startNewChat()
        }
        workspace.voiceModeRequested = true
    }
}
