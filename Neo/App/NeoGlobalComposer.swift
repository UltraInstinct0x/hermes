import HermesKit
import SwiftUI
#if os(iOS)
import Combine
import UIKit
#endif

extension View {
    /// `context` names what is open on the screen (the Board's name), so a message to the default
    /// Bot says where it came from (`NeoSearchOrAsk.message(_:from:detail:to:)`).
    func neoComposer(workspace: BotWorkspace, place: NeoSearchOrAsk.Place, query: Binding<String>,
                     projectID: String? = nil, context: String? = nil, observesScroll: Bool = true,
                     create: (() -> Void)? = nil) -> some View {
        modifier(NeoComposerChrome(workspace: workspace, place: place, query: query, observesScroll: observesScroll,
                                   projectID: projectID, create: create))
            .environment(\.neoComposerContext, context)
    }
}

extension EnvironmentValues {
    /// What is open on the screen, for the Composer's message to the default Bot (every platform).
    @Entry var neoComposerContext: String?
}

private struct NeoComposerChrome: ViewModifier {
    let workspace: BotWorkspace
    let place: NeoSearchOrAsk.Place
    @Binding var query: String
    let observesScroll: Bool
    let projectID: String?
    let create: (() -> Void)?
    @FocusState private var focused: Bool
    #if os(iOS)
    @Environment(\.sidebarIsCompact) private var isCompact
    @Environment(\.neoNavChrome) private var chrome
    @Environment(\.neoComposerAsk) private var ask
    @State private var keyboardIsUp = false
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
            .scrollDismissesKeyboard(.interactively)
            .simultaneousGesture(TapGesture().onEnded { focused = false }, isEnabled: focused)
            .safeAreaInset(edge: .bottom, spacing: 0) {
                if let chrome {
                    VStack(spacing: 8) {
                        // Prototype: what waits on the person rises out of the Composer, whose Send answers it.
                        if let ask {
                            NeoAskDock(ask: ask)
                                .padding(.horizontal, NeoCompactComposer.horizontalPadding)
                        }
                        NeoCompactComposer(workspace: workspace, place: place, text: $query,
                                           focused: $focused, chrome: chrome, projectID: projectID, create: create)
                    }
                    .animation(Theme.snappy, value: ask?.id)
                }
            }
            .onDisappear {
                chrome?.setCollapsed(false)
            }
            .onChange(of: ask?.id) { _, id in
                if id != nil { chrome?.setCollapsed(false) }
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
            .scrollDismissesKeyboard(.interactively)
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
            #if os(iOS)
            .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillShowNotification)) { note in
                let frame = note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? CGRect ?? .zero
                keyboardIsUp = frame.height > 120
            }
            .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in
                keyboardIsUp = false
            }
            #endif
    }

    private var pill: some View {
        #if os(iOS)
        NeoSearchOrAskPill(workspace: workspace, place: place, text: $query, focused: $focused,
                           keyboardIsUp: keyboardIsUp, projectID: projectID)
            .frame(maxWidth: 660)
        #else
        NeoSearchOrAskPill(workspace: workspace, place: place, text: $query, focused: $focused, projectID: projectID)
            .frame(maxWidth: 660)
        #endif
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
    let activeButton: NeoCollapsedNavButton?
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
    static let horizontalPadding: CGFloat = 14
    static let verticalPadding: CGFloat = 6
    private static let spacing: CGFloat = 8

    let workspace: BotWorkspace
    let place: NeoSearchOrAsk.Place
    @Binding var text: String
    var focused: FocusState<Bool>.Binding
    let chrome: NeoNavChrome
    var projectID: String? = nil
    var create: (() -> Void)? = nil

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorSchemeContrast) private var contrast
    private var metrics = NeoCompactComposerMetrics()

    var body: some View {
        if chrome.presentation != .hidden || focused.wrappedValue {
            HStack(alignment: .bottom, spacing: Self.spacing) {
                if let button = chrome.activeButton {
                    button
                        .transition(.identity)
                }
                NeoSearchOrAskPill(workspace: workspace, place: place, text: $text, focused: focused,
                                   isCompact: true, keyboardIsUp: chrome.presentation == .hidden, projectID: projectID, create: create)
            }
            .padding(.horizontal, chrome.presentation == .expanded
                     ? Self.horizontalPadding + (metrics.rowHeight + Self.spacing) / 2 + ComposerSizing.compactControlInset
                     : Self.horizontalPadding)
            .padding(.vertical, Self.verticalPadding)
            .background {
                if chrome.presentation.showsComposerBackdrop(increaseContrast: contrast == .increased) {
                    NeoBottomSurface()
                        .ignoresSafeArea(.container, edges: chrome.presentation == .collapsed ? .bottom : [])
                }
            }
            .animation(reduceMotion ? nil : Theme.snappy, value: chrome.presentation)
            .transition(.identity)
        }
    }
}

struct NeoCompactComposerMetrics: DynamicProperty {
    @ScaledMetric(relativeTo: .body) private var lineHeight: CGFloat = 24
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var sizing: ComposerSizing { ComposerSizing(dynamicTypeSize) }
    var rowHeight: CGFloat { sizing.compactRowHeight(lineHeight: lineHeight) }
}
#endif

struct NeoSearchOrAskPill: View {
    let workspace: BotWorkspace
    let place: NeoSearchOrAsk.Place
    @Binding var text: String
    var focused: FocusState<Bool>.Binding
    var isCompact = false
    var keyboardIsUp = false
    let projectID: String?
    var create: (() -> Void)? = nil
    @Environment(\.neoComposerContext) private var contextDetail
    @Environment(\.neoComposerAsk) private var ask
    @State private var showsModelPicker = false
    #if os(iOS)
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var selection: TextSelection?
    @State private var dictation = DictationController()
    @State private var dictationTask: Task<Void, Never>?
    @State private var isFinishingDictation = false
    @State private var showsMicrophoneDenied = false
    private var metrics = NeoCompactComposerMetrics()
    private var showsDictate: Bool { focused.wrappedValue && keyboardIsUp }
    private var sizing: ComposerSizing { metrics.sizing }
    #else
    private var sizing: ComposerSizing { .large }
    #endif

    init(workspace: BotWorkspace, place: NeoSearchOrAsk.Place, text: Binding<String>,
         focused: FocusState<Bool>.Binding, isCompact: Bool = false, keyboardIsUp: Bool = false,
         projectID: String? = nil, create: (() -> Void)? = nil) {
        self.workspace = workspace
        self.place = place
        _text = text
        self.focused = focused
        self.isCompact = isCompact
        self.keyboardIsUp = keyboardIsUp
        self.projectID = projectID
        self.create = create
    }

    private var defaultBot: BotProfile? {
        place == .chats || projectID != nil ? nil : workspace.roster?.defaultBot
    }

    private var target: NeoSearchOrAsk.ComposerTarget? {
        place.composerTarget(hasDefaultBot: defaultBot != nil, projectID: projectID)
    }

    private var modelConversation: ConversationModel? {
        guard let target, target.supportsModelPicker else { return nil }
        if case .projectChat(let id) = target { return workspace.projectDraft(for: id) }
        return workspace.draft
    }
    private var showsNew: Bool { isCompact || place == .home || place == .chats }
    private var hasSendInput: Bool {
        #if os(iOS)
        NeoSearchOrAsk.hasSendInput(text, dictationIsListening: dictation.state == .listening)
        #else
        NeoSearchOrAsk.hasSendInput(text, dictationIsListening: false)
        #endif
    }
    private var showsTalk: Bool {
        #if os(iOS)
        if dictation.isActive || isFinishingDictation { return false }
        #endif
        return !hasSendInput && (isCompact || !place.opensManagementChat)
    }
    private var prompt: LocalizedStringKey {
        if let ask, ask.acceptsText { return "\(ask.placeholder)" }
        if case .projectChat = target { return "Start a chat in this project" }
        if let defaultBot { return "Search or ask \(defaultBot.title)" }
        return "Search or ask Hermes"
    }

    var body: some View {
        #if os(iOS)
        VStack(spacing: 6) {
            if dictation.isActive {
                DictationRow(dictation: dictation, onCancel: cancelDictation,
                             onDone: { finishDictation() }, onLanguage: { finishDictation(restart: true) })
                    .padding(10)
                    .composerSurface(sizing: sizing)
            } else if let problem = dictation.failure {
                DictationFailureRow(problem: problem, onRetry: startDictation, onDismiss: dictation.dismissFailure)
                    .padding(10)
                    .composerSurface(sizing: sizing)
            }
            composerControls
        }
        .animation(reduceMotion ? nil : Theme.snappy, value: showsDictate)
        .animation(reduceMotion ? nil : Theme.snappy, value: dictation.isActive)
        .onChange(of: dictation.state) { _, state in
            if state == .denied { showsMicrophoneDenied = true }
        }
        .modifier(PermissionOffAlert(pane: .microphone, isPresented: $showsMicrophoneDenied,
                                     fallback: String(localized: "You can keep typing.")))
        .onChange(of: workspace.id) { cancelDictation() }
        .onDisappear(perform: cancelDictation)
        #else
        composerControls
        #endif
    }

    private var composerControls: some View {
        controls
            .padding(isCompact ? ComposerSizing.compactControlInset : 0)
            .composerSurface(sizing: sizing)
            .sheet(isPresented: $showsModelPicker) {
                if let conversation = modelConversation {
                    ModelPickerView(conversation: conversation, workspace: workspace) { showsModelPicker = false }
                        .presentationDetents([.medium, .large])
                        .presentationDragIndicator(.visible)
                }
            }
            .task(id: modelConversation != nil) {
                if modelConversation != nil, workspace.modelOptions == nil {
                    await workspace.loadModelOptions()
                }
            }
    }

    /// The model a new session starts on, named in **+** (the picker moved there from above the
    /// field); an open project's reasoning effort sits next to it.
    @ViewBuilder
    private var modelItems: some View {
        if let conversation = modelConversation {
            Section {
                Button {
                    focused.wrappedValue = false
                    showsModelPicker = true
                } label: {
                    Label(String(localized: "Model: \(modelTitle(conversation))"), systemImage: "cpu")
                }
                .accessibilityIdentifier("neoNav.composer.model")
                if case .projectChat = target {
                    Menu {
                        Picker("Reasoning", selection: Binding(get: { conversation.effectiveEffort },
                                                               set: { conversation.reasoningEffort = $0 })) {
                            Text("Auto").tag(nil as ReasoningEffort?)
                            ForEach(conversation.offeredEfforts) { level in
                                Text(EffortMenu.title(for: level)).tag(Optional(level))
                            }
                        }
                        .pickerStyle(.inline)
                    } label: {
                        Label(conversation.effectiveEffort.map { String(localized: "Think: \(EffortMenu.title(for: $0))") }
                              ?? String(localized: "Think: Auto"), systemImage: "lightbulb")
                    }
                    .accessibilityIdentifier("neoNav.composer.effort")
                }
            }
        }
    }

    private func modelTitle(_ conversation: ConversationModel) -> String {
        if let model = conversation.model { return ModelNames.display(model.model) }
        return workspace.defaultModelName.map(ModelNames.display) ?? String(localized: "Default")
    }

    /// **+** outside compact iOS: the model while a new session is the target, and chat creation
    /// where the screen offers it.
    private var showsRegularMenu: Bool {
        modelConversation != nil || (showsNew && workspace.roster != nil)
    }

    private var controls: some View {
        HStack(spacing: 4) {
            #if os(iOS)
            if isCompact {
                compactMenu
            } else if showsRegularMenu {
                creationMenu
            }
            #else
            if showsRegularMenu {
                creationMenu
            }
            #endif
            searchField
                .textFieldStyle(.plain)
                .focused(focused)
                .submitLabel(.send)
                .onSubmit(send)
                .padding(.leading, isCompact || showsRegularMenu ? 0 : 16)
                .frame(minHeight: sizing.hitTarget)
                .accessibilityIdentifier("neoNav.searchOrAsk")
                .accessibilityHint(sendHint)
            if !text.isEmpty {
                Button { text = "" } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(Theme.tertiaryText)
                        .frame(width: sizing.buttonDiameter, height: sizing.hitTarget)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Clear search")
                .accessibilityIdentifier("neoNav.searchOrAsk.clear")
            }
            #if os(iOS)
            if showsDictate {
                Button(action: startDictation) {
                    ComposerMicGlyph()
                        .frame(width: sizing.hitTarget, height: sizing.hitTarget)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(dictation.isActive)
                .accessibilityLabel("Dictate")
                .accessibilityIdentifier("neoNav.searchOrAsk.dictate")
            }
            #endif
            Button {
                if showsTalk { talk() } else { send() }
            } label: {
                Image(systemName: showsTalk ? "waveform" : "arrow.up")
                    .composerGlyph(16, weight: .semibold)
                    .foregroundStyle(Theme.inkForeground)
                    .composerButtonFrame()
                    .background(Circle().fill(Theme.ink))
                    .frame(width: sizing.hitTarget, height: sizing.hitTarget)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .disabled(!canSend && !(isCompact && showsTalk && workspace.roster == nil)
                      || (!showsTalk && !hasSendInput))
            #if os(iOS)
            .disabled(isFinishingDictation)
            #endif
            .accessibilityLabel(showsTalk ? "Talk" : "Send")
            .accessibilityIdentifier("neoNav.searchOrAsk.submit")
            .padding(.trailing, isCompact ? 0 : 4)
        }
        #if os(iOS)
        .frame(minHeight: isCompact ? metrics.rowHeight - 2 * ComposerSizing.compactControlInset : nil)
        #endif
    }

    private var searchField: some View {
        #if os(iOS)
        TextField(prompt, text: $text, selection: $selection)
        #else
        TextField(prompt, text: $text)
        #endif
    }

    #if os(iOS)
    private func startDictation() {
        guard !dictation.isActive, !isFinishingDictation else { return }
        dictationTask?.cancel()
        dictation.contextualStrings = SpeechVocabulary.words(workspace: workspace, conversation: nil)
        dictation.locale = TalkPreferences.language
        dictationTask = Task {
            guard !Task.isCancelled else { return }
            await dictation.start(onInterruption: { finishDictation() })
        }
    }

    private func finishDictation(restart: Bool = false, sendAfter: Bool = false) {
        guard !isFinishingDictation else { return }
        isFinishingDictation = true
        dictationTask?.cancel()
        dictationTask = Task {
            let words = await dictation.finish()
            guard !Task.isCancelled else { return }
            let range: Range<String.Index>
            if let selection, case .selection(let selected) = selection.indices, !words.isEmpty {
                range = selected
            } else {
                range = text.endIndex..<text.endIndex
            }
            text = NeoSearchOrAsk.insertingDictation(words, in: text, replacing: range)
            selection = nil
            isFinishingDictation = false
            if restart { startDictation() }
            if sendAfter { send() }
        }
    }

    private func cancelDictation() {
        dictationTask?.cancel()
        dictationTask = nil
        isFinishingDictation = false
        if dictation.state != .idle { dictation.cancel() }
    }
    #endif

    private var canSend: Bool {
        if case .projectChat = target { return workspace.roster?.isConnected == true || workspace.client != nil }
        if place == .chats { return true }
        if let roster = workspace.roster { return defaultBot != nil && roster.isConnected }
        return !place.opensManagementChat
    }

    private var sendHint: String {
        if case .projectChat = target { return String(localized: "Send starts a new chat in this project.") }
        if place == .chats { return String(localized: "Searches chats and Library as you type. Send starts a new chat.") }
        if place.onlyAsks && place != .skills { return String(localized: "Send asks the default Bot.") }
        if place.opensManagementChat {
            return String(localized: "Filters this screen as you type. Send opens an auto-archived chat with the default Bot.")
        }
        return String(localized: "Filters this screen as you type. Send asks the default Bot.")
    }

    private var creationMenu: some View {
        Menu {
            modelItems
            if showsNew, let roster = workspace.roster {
                Section { creationItems(roster) }
            }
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
    private struct CatalogRequest: Equatable {
        let gateway: UUID
        let profile: String?
    }

    private func attachmentProfile(for target: NeoSearchOrAsk.ComposerTarget) -> String? {
        switch target {
        case .newChat, .projectChat: workspace.bot.profileName
        case .botChat, .managementChat: defaultBot?.name
        }
    }

    private var compactMenu: some View {
        let request = workspace.roster?.isConnected == true ? target.map {
            CatalogRequest(gateway: workspace.id, profile: attachmentProfile(for: $0))
        } : nil
        return Menu {
            modelItems
            if let target {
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
            if projectID == nil {
                Button("New Project", systemImage: "plus") { workspace.projects.editing = .new(folder: nil) }
            }
        case .newAutomation:
            if let create {
                Button("New Automation", systemImage: "plus", action: create)
            }
        case nil:
            EmptyView()
        }
    }

    private func openAttachment(_ action: NeoComposerAction) {
        guard let target, let conversation = openChat(for: target) else { return }
        focused.wrappedValue = false
        if action == .skills || action == .commands {
            guard conversation.draft.isEmpty, conversation.draftCommand == nil else {
                workspace.composerFocusRequest = conversation.id
                return
            }
        } else if conversation.draft.isEmpty, conversation.draftCommand == nil {
            conversation.draft = NeoSearchOrAsk.message(text) ?? ""
            if case .projectChat = target { text = "" }
        }
        conversation.neoComposerAction = action
    }
    #endif

    private func openChat(for target: NeoSearchOrAsk.ComposerTarget) -> ConversationModel? {
        switch target {
        case .newChat:
            workspace.startNewChat()
            return workspace.draft
        case .projectChat(let id):
            let projectDraft = workspace.projectDraft(for: id)
            workspace.sidebarMode = .chats
            workspace.startNewChat(inProject: id, fromHome: true)
            workspace.draft.pickModel(projectDraft.model)
            workspace.draft.reasoningEffort = projectDraft.reasoningEffort
            return workspace.draft
        case .botChat:
            guard let roster = workspace.roster, let defaultBot else { return nil }
            workspace.sidebarMode = .bots
            workspace.pick(.bot(defaultBot.name))
            return roster.conversation(for: defaultBot.name)
        case .managementChat:
            guard let defaultBot else { return nil }
            // A used draft is replaced by a fresh one; the model picked in + goes with the message.
            let picked = workspace.draft.model
            let chat = workspace.startManagementChat(profile: defaultBot.name)
            if let picked, chat.model != picked { chat.pickModel(picked) }
            return chat
        }
    }

    private var newIcon: some View {
        Image(systemName: "plus")
            .composerGlyph(16, weight: .semibold)
            .foregroundStyle(Theme.secondaryText)
            .composerButtonFrame()
            .background(Theme.controlFill.opacity(isCompact ? 1 : 0), in: Circle())
            .frame(width: sizing.hitTarget, height: sizing.hitTarget)
            .contentShape(Rectangle())
    }

    private func send() {
        // Prototype: while something is docked, Send answers it, as a chat's Composer answers its card.
        if let ask, ask.acceptsText, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            let answer = text
            Task {
                if await ask.answer(answer) {
                    text = ""
                    focused.wrappedValue = false
                }
            }
            return
        }
        guard canSend, hasSendInput else { return }
        #if os(iOS)
        guard !isFinishingDictation else { return }
        if dictation.isActive {
            finishDictation(sendAfter: true)
            return
        }
        #endif
        guard let target, let message = NeoSearchOrAsk.message(text, from: place, detail: contextDetail, to: target) else { return }
        text = ""
        focused.wrappedValue = false
        guard let chat = openChat(for: target) else { return }
        switch target {
        case .botChat, .managementChat:
            chat.sendComposerText(message)
        case .newChat, .projectChat:
            if place == .library, !chat.draft.isEmpty || !chat.attachments.isEmpty || !chat.files.isEmpty
                || !chat.skills.isEmpty || chat.draftCommand != nil || !chat.replyingTo.isEmpty {
                chat.sendComposerText(message)
            } else {
                chat.draft = message
                chat.send()
            }
        }
    }

    private func talk() {
        focused.wrappedValue = false
        if let target, case .projectChat = target {
            _ = openChat(for: target)
        } else if let defaultBot {
            workspace.sidebarMode = .bots
            workspace.pick(.bot(defaultBot.name))
        } else {
            workspace.startNewChat()
        }
        workspace.voiceModeRequested = true
    }
}
