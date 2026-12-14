import HermesKit
import SwiftUI

extension View {
    func neoComposer(workspace: BotWorkspace, place: NeoSearchOrAsk.Place, query: Binding<String>,
                     observesScroll: Bool = true, create: (() -> Void)? = nil) -> some View {
        modifier(NeoComposerChrome(workspace: workspace, place: place, query: query, observesScroll: observesScroll,
                                   create: create))
    }
}

private struct NeoComposerChrome: ViewModifier {
    let workspace: BotWorkspace
    let place: NeoSearchOrAsk.Place
    @Binding var query: String
    let observesScroll: Bool
    let create: (() -> Void)?
    @FocusState private var focused: Bool
    #if os(iOS)
    @Environment(\.sidebarIsCompact) private var isCompact
    @Environment(\.neoNavChrome) private var chrome
    #else
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var collapsed = false
    @State private var reference: CGFloat = 0
    #endif

    func body(content: Content) -> some View {
        #if os(iOS)
        if isCompact {
            Group {
                if observesScroll { content.modifier(NeoListComposerScroll()) } else { content }
            }
            .scrollDismissesKeyboard(.immediately)
            .simultaneousGesture(TapGesture().onEnded { focused = false }, isEnabled: focused)
            .safeAreaInset(edge: .bottom, spacing: 0) {
                if let chrome {
                    NeoCompactComposer(workspace: workspace, place: place, text: $query,
                                       focused: $focused, chrome: chrome, create: create)
                        .background {
                            if chrome.presentation != .hidden || focused {
                                NeoBottomSurface()
                                    .ignoresSafeArea(.container, edges: chrome.presentation == .collapsed ? .bottom : [])
                            }
                        }
                }
            }
            .onDisappear {
                chrome?.setCollapsed(false)
            }
        } else if !place.onlyAsks {
            regularComposer(content: content)
        } else {
            content
        }
        #else
        regularComposer(content: content)
        #endif
    }

    private func regularComposer(content: Content) -> some View {
        content
            .scrollDismissesKeyboard(.immediately)
            #if os(macOS)
            .onScrollGeometryChange(for: CGFloat.self, of: position) { _, value in
                guard abs(value - reference) > 18 || (value <= 1 && value < reference) else { return }
                if !focused && query.isEmpty { collapsed = value > reference }
                self.reference = value
            }
            #endif
            .safeAreaInset(edge: .bottom, spacing: 0) {
                HStack {
                    #if os(macOS)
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
                        pill
                    }
                    #else
                    pill
                    #endif
                }
                .frame(maxWidth: 660)
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .frame(maxWidth: .infinity)
                .background(Theme.canvas)
                #if os(macOS)
                .animation(reduceMotion ? nil : Theme.snappy, value: collapsed)
                #endif
            }
    }

    private var pill: some View {
        NeoSearchOrAskPill(workspace: workspace, place: place, text: $query, focused: $focused)
            .frame(maxWidth: 660)
    }

    #if os(macOS)
    private nonisolated func position(_ geometry: ScrollGeometry) -> CGFloat {
        max(0, geometry.contentOffset.y + geometry.contentInsets.top)
    }
    #endif
}

#if os(iOS)
struct NeoNavChrome {
    let presentation: NeoNavPresentation
    let isCollapsed: Bool
    let setCollapsed: (Bool) -> Void
}

extension EnvironmentValues {
    @Entry var neoNavChrome: NeoNavChrome?
}

struct NeoBottomSurface: View {
    var fadesAtTop = true
    @Environment(\.colorSchemeContrast) private var contrast

    var body: some View {
        Group {
            if fadesAtTop {
                LinearGradient(stops: [
                    .init(color: .clear, location: 0),
                    .init(color: Theme.canvas.opacity(contrast == .increased ? 0.60 : 0.15), location: 0.30),
                    .init(color: Theme.canvas.opacity(contrast == .increased ? 0.96 : 0.75), location: 0.65),
                    .init(color: Theme.canvas, location: 1)
                ], startPoint: .top, endPoint: .bottom)
            } else {
                Theme.canvas
            }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}

struct NeoCompactComposer: View {
    static let iconSize: CGFloat = 44
    static let horizontalPadding: CGFloat = 14
    static let verticalPadding: CGFloat = 6
    private static let expandedHorizontalPadding: CGFloat = 46

    let workspace: BotWorkspace
    let place: NeoSearchOrAsk.Place
    @Binding var text: String
    var focused: FocusState<Bool>.Binding
    let chrome: NeoNavChrome
    var create: (() -> Void)? = nil

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        if chrome.presentation != .hidden || focused.wrappedValue {
            HStack(alignment: .bottom, spacing: 8) {
                if chrome.presentation == .collapsed {
                    Color.clear
                        .frame(width: Self.iconSize, height: Self.iconSize)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                        .transition(.identity)
                }
                NeoSearchOrAskPill(workspace: workspace, place: place, text: $text, focused: focused,
                                   isCompact: true, create: create)
            }
            .padding(.horizontal, chrome.presentation == .expanded ? Self.expandedHorizontalPadding : Self.horizontalPadding)
            .padding(.vertical, Self.verticalPadding)
            .animation(reduceMotion ? nil : Theme.snappy, value: chrome.isCollapsed)
            .transition(.identity)
        }
    }
}
#endif

struct NeoSearchOrAskPill: View {
    let workspace: BotWorkspace
    let place: NeoSearchOrAsk.Place
    @Binding var text: String
    var focused: FocusState<Bool>.Binding
    var isCompact = false
    var create: (() -> Void)? = nil

    private var defaultBot: BotProfile? {
        place == .chats ? nil : workspace.roster?.defaultBot
    }
    private var hasText: Bool { NeoSearchOrAsk.message(text) != nil }
    private var showsNew: Bool { isCompact || place == .home || place == .chats }
    private var showsTalk: Bool { !hasText && (isCompact || !place.opensManagementChat) }
    private var prompt: LocalizedStringKey {
        if let defaultBot { return "Search or ask \(defaultBot.title)" }
        return "Search or ask Hermes"
    }

    var body: some View {
        HStack(spacing: 4) {
            #if os(iOS)
            if isCompact {
                compactMenu
            } else if showsNew, let roster = workspace.roster {
                creationMenu(roster)
            }
            #else
            if showsNew, let roster = workspace.roster {
                creationMenu(roster)
            }
            #endif
            TextField(prompt, text: $text)
                .textFieldStyle(.plain)
                .focused(focused)
                .submitLabel(.send)
                .onSubmit(send)
                .padding(.leading, isCompact || (showsNew && workspace.roster != nil) ? 0 : 16)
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
                Image(systemName: showsTalk ? "waveform" : "arrow.up")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(Theme.inkForeground)
                    .frame(width: 36, height: 36)
                    .background(Circle().fill(Theme.ink))
                    .frame(width: 44, height: 44)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .disabled(!canSend && !(isCompact && showsTalk && workspace.roster == nil)
                      || (!showsTalk && !hasText))
            .accessibilityLabel(showsTalk ? "Talk" : "Send")
            .padding(.trailing, 4)
        }
        .padding(.vertical, isCompact ? 3 : 0)
        .padding(.horizontal, isCompact ? 3 : 0)
        .glassEffect(.regular, in: Capsule())
    }

    private var canSend: Bool {
        if place == .chats { return true }
        if let roster = workspace.roster { return defaultBot != nil && roster.isConnected }
        return !place.opensManagementChat
    }

    private var sendHint: String {
        if place == .chats { return String(localized: "Searches chats and Library as you type. Send starts a new chat.") }
        if place.onlyAsks && place != .skills { return String(localized: "Send asks the default Bot.") }
        if place.opensManagementChat {
            return String(localized: "Filters this screen as you type. Send opens an auto-archived chat with the default Bot.")
        }
        return String(localized: "Filters this screen as you type. Send asks the default Bot.")
    }

    private func creationMenu(_ roster: BotRoster) -> some View {
        Menu {
            creationItems(roster)
        } label: {
            newIcon
        }
        .buttonStyle(.plain)
        .accessibilityLabel("New")
        .accessibilityIdentifier("neoNav.composer.new")
    }

    @ViewBuilder
    private func creationItems(_ roster: BotRoster) -> some View {
        Button("New Bot", systemImage: "plus") { roster.isCreatingBot = true }
            .disabled(!roster.isConnected)
        if roster.groupRooms.isAvailable {
            Button("New Group Chat", systemImage: "person.3") { roster.isCreatingGroup = true }
                .disabled(!roster.isConnected || roster.visibleBots.count < 2)
        }
    }

    #if os(iOS)
    private var attachmentTarget: NeoSearchOrAsk.AttachmentTarget? {
        place.attachmentTarget(hasDefaultBot: defaultBot != nil)
    }

    private struct CatalogRequest: Equatable {
        let gateway: UUID
        let profile: String?
    }

    private func attachmentProfile(for target: NeoSearchOrAsk.AttachmentTarget) -> String? {
        target == .newChat ? workspace.bot.profileName : defaultBot?.name
    }

    private var compactMenu: some View {
        let request = workspace.roster?.isConnected == true ? attachmentTarget.map {
            CatalogRequest(gateway: workspace.id, profile: attachmentProfile(for: $0))
        } : nil
        return Menu {
            if let target = attachmentTarget {
                let usesGateway = target == .botChat || workspace.roster?.isConnected == true
                let profile = attachmentProfile(for: target)
                NeoComposerMenuItems(
                    supportsImages: usesGateway || workspace.capabilities?.features.sessionChatStreaming == true,
                    showsGatewayFile: target != .botChat && usesGateway,
                    showsCatalog: usesGateway && !workspace.slashCatalog(profile: profile).skills.isEmpty,
                    perform: openAttachment
                )
            } else {
                Text("Select a default Bot to attach files here.")
            }
            compactShortcuts
        } label: {
            newIcon
        }
        .menuIndicator(.hidden)
        .buttonStyle(.plain)
        .accessibilityLabel("Attachments and actions")
        .accessibilityIdentifier("neoNav.composer.new")
        .task(id: request) {
            guard let request, let roster = workspace.roster, roster.isConnected else { return }
            workspace.slashCatalog(profile: request.profile).load(roster: roster, profile: request.profile)
        }
    }

    @ViewBuilder
    private var compactShortcuts: some View {
        switch place.composerShortcut {
        case .chatCreation:
            Section {
                if let roster = workspace.roster {
                    creationItems(roster)
                } else {
                    Button("New Chat", systemImage: "square.and.pencil") {
                        focused.wrappedValue = false
                        workspace.startNewChat()
                    }
                }
            }
        case .newCard:
            Button("New Card", systemImage: "plus") { create?() }.disabled(create == nil)
        case .newProject:
            Button("New Project", systemImage: "plus") { workspace.projects.editing = .new(folder: nil) }
        case .newAutomation:
            if let create {
                Button("New Automation", systemImage: "plus", action: create)
            }
        case nil:
            EmptyView()
        }
    }

    private func openAttachment(_ action: NeoComposerAction) {
        guard let target = attachmentTarget else { return }
        focused.wrappedValue = false
        let conversation: ConversationModel
        switch target {
        case .newChat:
            workspace.startNewChat()
            conversation = workspace.draft
        case .botChat:
            guard let roster = workspace.roster, let defaultBot else { return }
            workspace.sidebarMode = .bots
            workspace.pick(.bot(defaultBot.name))
            conversation = roster.conversation(for: defaultBot.name)
        case .managementChat:
            guard let defaultBot else { return }
            conversation = workspace.startManagementChat(profile: defaultBot.name)
        }
        if action == .skills || action == .commands {
            guard conversation.draft.isEmpty, conversation.draftCommand == nil else {
                workspace.composerFocusRequest = conversation.id
                return
            }
        } else if conversation.draft.isEmpty, conversation.draftCommand == nil {
            conversation.draft = NeoSearchOrAsk.message(text) ?? ""
        }
        conversation.neoComposerAction = action
    }
    #endif

    private var newIcon: some View {
        Image(systemName: "plus")
            .font(.system(size: 16, weight: .semibold))
            .foregroundStyle(Theme.secondaryText)
            .frame(width: 36, height: 36)
            .background(Theme.controlFill.opacity(isCompact ? 1 : 0), in: Circle())
            .frame(width: 44, height: 44)
            .contentShape(Rectangle())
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
