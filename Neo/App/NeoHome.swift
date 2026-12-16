import HermesKit
import HermesPush
import SwiftUI

struct NeoHome: View {
    let workspace: BotWorkspace
    let roster: BotRoster
    var showsBack = false

    @Environment(AppModel.self) private var app
    @Environment(WindowRouter.self) private var router: WindowRouter?
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var horizontalSizeClass
    #endif
    @State private var query = ""
    @State private var expanded: Set<String> = []
    @State private var collapsedWhileSearching: Set<String> = []
    @State private var recent: [String: [HermesSession]] = [:]
    @State private var failed: Set<String> = []
    /// Prototype: how many of a Bot's chats its row lists; Show More adds to it.
    @State private var shownChats: [String: Int] = [:]
    @State private var openedRun: String?
    /// Prototype: the waiting item docked above the Composer, answered by its Send.
    @State private var docked: NeoAsk?
    @State private var openedArtifact: LibraryEntry?
    @State private var previewing: LibraryEntry?
    @Environment(\.calendar) private var calendar

    private var searching: Bool { docked?.acceptsText != true && NeoSearchOrAsk.message(query) != nil }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                if !searching {
                    NeoAttentionList(workspace: workspace, limit: 3, docked: $docked,
                                     openArtifact: { openedArtifact = $0 }, openPreview: { previewing = $0 }) { openedRun = $0 }
                }
                runningNow
                botsHeader
                if !roster.hasLoaded {
                    if let problem = roster.state.problem {
                        ProblemHost(problem: problem, make: { problem in
                            roster.problemPresenter(for: problem) { action in
                                router?.perform(action, for: workspace, botMode: true)
                            }
                        }) { ProblemCard(presenter: $0, size: .screen) }
                    } else {
                        SkeletonRows(count: 3)
                    }
                }
                ForEach(roster.visibleBots) { bot in
                    botRow(bot)
                }
                ForEach(roster.groupRooms.rooms.filter { NeoSearchOrAsk.matches(query, in: $0.name) }) { room in
                    Button { workspace.pick(.group(room.id)) } label: {
                        Label(room.name, systemImage: "person.3")
                            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                    }
                    .buttonStyle(.plain)
                }
                #if os(iOS)
                NeoHeaderTapSurface()
                    .frame(height: 44)
                #endif
            }
            .frame(maxWidth: 660, alignment: .leading)
            .padding(20)
            .frame(maxWidth: .infinity)
            #if os(iOS)
            .background { NeoHeaderTapSurface() }
            #endif
        }
        #if os(iOS)
        .neoScreenHeader("Home", id: "neoHome.header", enabled: horizontalSizeClass == .compact, showsBack: showsBack) {
            NeoInlineGatewayActions(workspace: workspace, identifier: "neoHome")
        }
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .neoComposer(workspace: workspace, place: .home, query: $query)
        .environment(\.neoComposerAsk, docked.map { ask in
            var ask = ask
            ask.close = { docked = nil }
            return ask
        })
        .navigationDestination(item: $openedRun) { id in
            TaskFeedDetailView(model: app.taskFeed(for: workspace), workspace: workspace, entryID: id)
        }
        .navigationDestination(item: $openedArtifact) { item in
            LibraryArtifactPage(workspace: workspace, library: app.library(for: workspace), item: item)
        }
        .sheet(item: $previewing) { item in
            NeoMediaPreviewSheet(workspace: workspace, item: item, library: app.library(for: workspace))
        }
        .onAppear {
            app.taskFeed(for: workspace).start()
            app.library(for: workspace).start()
        }
        .onDisappear {
            app.taskFeed(for: workspace).stop()
            app.library(for: workspace).stop()
        }
        .background(Theme.canvas)
        .navigationTitle("Home")
        // `.contain` keeps every child's own identifier (the header, rows, the Composer's field).
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("neoHome")
        .onChange(of: searching) { _, searching in
            if !searching { collapsedWhileSearching.removeAll() }
        }
        .refreshable {
            await app.refreshLedger()
            await NeedsYouHub.refreshPhoneChanges()
            for bot in roster.visibleBots where expanded.contains(bot.name) { await read(bot.name) }
        }
        .task {
            while !Task.isCancelled {
                await app.refreshLedger()
                await NeedsYouHub.refreshPhoneChanges()
                do { try await Task.sleep(for: .seconds(30)) } catch { return }
            }
        }
    }

    @ViewBuilder
    private var botsHeader: some View {
        #if os(iOS)
        if horizontalSizeClass == .regular {
            NeoInlineHeader("Your Bots", id: "neoHome.botsSection") {
                NeoInlineGatewayActions(workspace: workspace, identifier: "neoHome")
            }
        } else {
            botsSectionTitle
        }
        #else
        botsSectionTitle
        #endif
    }

    private var botsSectionTitle: some View {
        Text("Your Bots")
            .font(.title3.weight(.semibold))
            .accessibilityAddTraits(.isHeader)
            .accessibilityIdentifier("neoHome.botsSection")
    }

    private func botRow(_ bot: BotProfile) -> some View {
        let matchesBot = NeoSearchOrAsk.matches(query, in: bot.title, bot.name, bot.role)
        let matchingRows = matching(recent[bot.name] ?? [], all: matchesBot)
        let allChats = matchingRows.filter { TaskFeedSource(source: $0.source) != .helper }
        let sessions = Array(allChats.prefix(shownChats[bot.name] ?? 8))
        // Prototype: subagents are work, so they show under Running now and in Tasks, not here.
        let subagents: [HermesSession] = []
        let isOpen = searching ? !collapsedWhileSearching.contains(bot.name) : expanded.contains(bot.name)
        let shouldRead = (searching || isOpen) && roster.isConnected
        // A Hermes that lists a Bot's chats (upstream's BotChats): the same chats as the Bots list.
        let listsChats = roster.chatsSupport != .unsupported
        let others = (roster.otherChats[bot.name] ?? [])
            .filter { matchesBot || NeoSearchOrAsk.matches(query, in: $0.displayTitle, $0.preview ?? "") }
        let shownOthers = Array(others.prefix(shownChats[bot.name] ?? 5))
        let visible = matchesBot || (listsChats ? !others.isEmpty : (!sessions.isEmpty || !subagents.isEmpty))
        return VStack(alignment: .leading, spacing: 4) {
            if visible {
                VStack(alignment: .leading, spacing: 4) {
                    botHeader(bot, isOpen: isOpen)
                    if isOpen, listsChats {
                        otherChatRows(shownOthers, total: others.count, bot: bot)
                            .padding(.horizontal, 12)
                            .padding(.bottom, 8)
                    } else if isOpen {
                        VStack(alignment: .leading, spacing: 4) {
                            if !sessions.isEmpty { sessionRows("Chats", sessions, bot: bot, symbol: "bubble.left") }
                            if allChats.count > sessions.count || (recent[bot.name]?.count ?? 0) >= loadLimit(bot.name) {
                                Button("Show More") {
                                    shownChats[bot.name] = (shownChats[bot.name] ?? 8) + 10
                                    Task { await read(bot.name) }
                                }
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(Theme.secondaryText)
                                .frame(minHeight: 44)
                                .buttonStyle(.plain)
                            }
                            if failed.contains(bot.name) {
                                Button("Couldn’t load sessions. Try again") { Task { await read(bot.name) } }
                                    .font(.subheadline)
                            } else if recent[bot.name] == nil {
                                SkeletonRows(count: 2)
                            } else if sessions.isEmpty && subagents.isEmpty {
                                Text("No recent sessions or subagents.")
                                    .font(.subheadline)
                                    .foregroundStyle(Theme.secondaryText)
                            }
                        }
                        .padding(.horizontal, 12)
                        .padding(.bottom, 8)
                    }
                }
                .surface(radius: Theme.Radius.card)
            }
        }
        .task(id: shouldRead) {
            guard shouldRead else { return }
            if roster.chatsSupport != .unsupported { roster.readOtherChats(of: bot.name) }
            if roster.chatsSupport != .supported { await read(bot.name) }
        }
    }

    private func botHeader(_ bot: BotProfile, isOpen: Bool) -> some View {
        let title = VisibleText.of(bot.title)
        return HStack(spacing: 0) {
            Button { workspace.pick(.bot(bot.name)) } label: {
                HStack(spacing: 10) {
                    BotFace(appearance: roster.appearance(for: bot), size: 30)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(title).font(.headline)
                        if let role = bot.role {
                            Text(VisibleText.of(role))
                                .font(.subheadline)
                                .foregroundStyle(Theme.secondaryText)
                                .lineLimit(2)
                        }
                    }
                    .multilineTextAlignment(.leading)
                    Spacer(minLength: 0)
                    Image(systemName: "bubble.left")
                        .foregroundStyle(Theme.secondaryText)
                        .accessibilityHidden(true)
                }
                .padding(.leading, 12)
                .padding(.vertical, 4)
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint("Opens Bot Chat")
            .accessibilityIdentifier("neoHome.bot.\(bot.name)")

            Button {
                if searching {
                    if isOpen { collapsedWhileSearching.insert(bot.name) } else { collapsedWhileSearching.remove(bot.name) }
                } else {
                    if isOpen { expanded.remove(bot.name) } else { expanded.insert(bot.name) }
                }
            } label: {
                // An accordion opens in place: it points down to open and up to close.
                Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Theme.secondaryText)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(isOpen ? Text("Hide sessions for \(title)") : Text("Show sessions for \(title)"))
            .accessibilityIdentifier("neoHome.bot.sessions.\(bot.name)")
        }
        .padding(.vertical, 4)
    }

    private func loadLimit(_ name: String) -> Int { (shownChats[name] ?? 8) + 12 }

    /// Prototype: every Bot's work running now (cards, routines, helpers), as Tasks lists it, so
    /// one place shows all of it. History stays in Tasks.
    @ViewBuilder
    private var runningNow: some View {
        let feed = app.taskFeed(for: workspace)
        let now = Date.now
        // What waits on the person is above, under Waiting on You.
        let entries = (TaskFeedSections.sections(feed.entries(app: app, now: now, calendar: calendar), now: now, calendar: calendar)
            .first { $0.0 == .now }?.1 ?? []).filter { !$0.waitsOnPerson }
        if !entries.isEmpty, !searching {
            VStack(alignment: .leading, spacing: 8) {
                Text("Running Now")
                    .font(.title3.weight(.semibold))
                    .accessibilityAddTraits(.isHeader)
                ForEach(entries) { entry in
                    TaskFeedRow(entry: entry, roster: workspace.roster, now: now) {
                        openedRun = entry.id
                    } openNeedsYou: {
                        feed.openNeedsYou()
                    } openChild: { _ in
                        openedRun = entry.id
                    }
                }
            }
            .accessibilityIdentifier("neoHome.running")
        }
    }

    private func matching(_ rows: [HermesSession], all: Bool) -> [HermesSession] {
        rows.filter { !$0.archived && (all || NeoSearchOrAsk.matches(query, in: $0.displayTitle, $0.preview)) }
    }

    private func sessionRows(_ title: LocalizedStringKey, _ rows: [HermesSession], bot: BotProfile, symbol: String) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(Theme.secondaryText)
                .accessibilityAddTraits(.isHeader)
            ForEach(rows, id: \.stableID) { session in
                Button {
                    if workspace.openCanonicalBotChat(session.id, lineageRoot: session.lineageRootID, profile: bot.name) == nil {
                        workspace.openLedgerChat(session, profile: bot.name)
                    }
                } label: {
                    HStack(spacing: 8) {
                        Label(VisibleText.of(session.displayTitle), systemImage: symbol)
                            .lineLimit(1)
                        Spacer(minLength: 8)
                        // When it was last active, as the desktop's agent list shows it.
                        Text(BoardCopy.ago(session.activityDate, now: .now))
                            .font(.footnote.monospacedDigit())
                            .foregroundStyle(Theme.tertiaryText)
                    }
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                }
                .buttonStyle(.plain)
            }
        }
    }

    /// A Bot's other chats, as the Bots list keeps them (`BotOtherChatRow`): newest first, then
    /// Show More, and New Chat, which Hermes makes only on the first send.
    private func otherChatRows(_ chats: [BotOtherChat], total: Int, bot: BotProfile) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(chats) { chat in
                let state = roster.chatState(bot.name, chat)
                Button { workspace.pick(.botChat(bot.name, chat.id)) } label: {
                    HStack(spacing: 8) {
                        Image(systemName: state.needsYou ? "hand.raised.fill" : (state.running ? "circle.dotted" : "bubble.left"))
                            .foregroundStyle(state.needsYou ? Theme.warning : Theme.secondaryText)
                            .frame(width: 20)
                            .accessibilityHidden(true)
                        Text(VisibleText.of(chat.displayTitle))
                            .font(state.unread.isUnread ? .body.weight(.semibold) : .body)
                            .lineLimit(1)
                        Spacer(minLength: 8)
                        if let time = chat.time {
                            Text(BoardCopy.ago(time, now: .now))
                                .font(.footnote.monospacedDigit())
                                .foregroundStyle(state.unread.isUnread ? Theme.primaryText : Theme.tertiaryText)
                        }
                    }
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(Text(VisibleText.of(chat.displayTitle)))
                .accessibilityValue(chat.time.map { Text(BoardCopy.ago($0, now: .now)) } ?? Text(""))
                .accessibilityIdentifier("neoHome.chat.\(chat.id)")
            }
            if total > chats.count {
                Button("Show \(min(10, total - chats.count)) More") {
                    shownChats[bot.name] = (shownChats[bot.name] ?? 5) + 10
                }
                .font(.subheadline.weight(.medium))
                .foregroundStyle(Theme.secondaryText)
                .frame(minHeight: 44)
                .buttonStyle(.plain)
            }
            if roster.otherChats[bot.name] == nil {
                SkeletonRows(count: 2)
            }
            if roster.chatsSupport == .supported {
                Button { workspace.startChat(with: bot.name) } label: {
                    Label("New Chat", systemImage: "square.and.pencil")
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .foregroundStyle(Theme.link)
                .accessibilityIdentifier("neoHome.newChat.\(bot.name)")
            }
        }
    }

    private func read(_ name: String) async {
        let backend = roster.backendClient
        do {
            // Hermes drops the subagent exclusion for profiles whose session lists show helpers.
            let rows = try await backend.recentSessions(limit: loadLimit(name),
                excludingSources: HomeRecentSessions.excludedSources + ["subagent"], profile: name)
            guard !Task.isCancelled else { return }
            let canonical = roster.bot(named: name)?.canonicalSession
            recent[name] = rows.filter { row in
                HomeRecentSessions.includes(row)
                    && canonical?.matches(sessionID: row.id, lineageRoot: row.lineageRootID) != true
            }
            failed.remove(name)
        } catch {
            if !Task.isCancelled { failed.insert(name) }
        }
    }
}

#if os(iOS)
struct NeoInlineHeader<Title: View, Actions: View>: View {
    let title: Title
    let id: String
    let showsBack: Bool
    let actions: Actions
    @Environment(\.dismiss) private var dismiss

    init(id: String, showsBack: Bool = false, @ViewBuilder title: () -> Title, @ViewBuilder actions: () -> Actions) {
        self.title = title()
        self.id = id
        self.showsBack = showsBack
        self.actions = actions()
    }

    var body: some View {
        HStack(spacing: 0) {
            if showsBack {
                Button { dismiss() } label: { NeoHeaderIcon("chevron.backward") }
                    .accessibilityLabel("Back")
                    .accessibilityIdentifier("\(id).back")
            }
            title
                .font(.title3.weight(.semibold))
                .layoutPriority(1)
                .accessibilityAddTraits(.isHeader)
                .accessibilityIdentifier(id)
            Spacer(minLength: 8)
            actions
        }
        .frame(minHeight: 44)
        .buttonStyle(.plain)
    }
}

extension NeoInlineHeader where Title == Text {
    init(_ title: LocalizedStringKey, id: String, showsBack: Bool = false, @ViewBuilder actions: () -> Actions) {
        self.init(id: id, showsBack: showsBack, title: { Text(title) }, actions: actions)
    }
}

private struct NeoScreenHeader<Title: View, Actions: View>: ViewModifier {
    let header: NeoInlineHeader<Title, Actions>
    let enabled: Bool
    let observesScroll: Bool
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var visibility = NeoHeaderVisibility()

    func body(content: Content) -> some View {
        if enabled {
            VStack(spacing: 0) {
                if visibility.isVisible {
                    header
                        .padding(.horizontal, 16)
                        .background(Theme.canvas)
                        .zIndex(1)
                        .transition(.move(edge: .top).combined(with: .opacity))
                }
                Group {
                    if observesScroll { content.modifier(NeoHeaderScroll()) } else { content }
                }
                .environment(\.neoHeaderInteraction, NeoHeaderInteraction(begin: { visibility.begin(at: $0) },
                             rebase: { visibility.rebase(at: $0) },
                             scroll: { visibility.scroll(to: $0) }, end: { visibility.end() }, toggle: { visibility.toggle() }))
                .background {
                    NeoHeaderTapSurface(toggle: { visibility.toggle() })
                }
            }
            .animation(reduceMotion ? nil : .easeInOut(duration: 0.2), value: visibility.isVisible)
            .toolbarVisibility(.hidden, for: .navigationBar)
        } else {
            content
        }
    }
}

extension EnvironmentValues {
    @Entry var neoHeaderInteraction: NeoHeaderInteraction?
}

struct NeoHeaderInteraction {
    let begin: (Double) -> Void
    let rebase: (Double) -> Void
    let scroll: (Double) -> Void
    let end: () -> Void
    let toggle: () -> Void
}

struct NeoHeaderScroll: ViewModifier {
    var enabled = true
    @Environment(\.neoHeaderInteraction) private var interaction

    func body(content: Content) -> some View {
        content
            .onScrollPhaseChange { previous, phase, context in
                guard enabled else { return }
                let position = NeoScrollSample(context.geometry).position
                switch phase {
                case .tracking: interaction?.begin(position)
                case .interacting:
                    if previous != .tracking { interaction?.begin(position) }
                case .decelerating: break
                default: interaction?.end()
                }
            }
            .onScrollGeometryChange(for: NeoScrollSample.self, of: NeoScrollSample.init) { old, new in
                guard enabled else { return }
                if new.hasSameLayout(as: old) {
                    interaction?.scroll(new.position)
                } else {
                    interaction?.rebase(new.position)
                }
            }
            .onChange(of: enabled) {
                if !enabled { interaction?.end() }
            }
    }
}

struct NeoHeaderTapSurface: View {
    @Environment(\.neoHeaderInteraction) private var interaction
    @Environment(\.horizontalSizeClass) private var sizeClass
    var toggle: (() -> Void)?

    var body: some View {
        if sizeClass == .compact, let toggle = toggle ?? interaction?.toggle {
            Color.clear
                .contentShape(Rectangle())
                .onTapGesture(perform: toggle)
                .accessibilityHidden(true)
        }
    }
}

struct NeoHeaderIcon: View {
    let symbol: String

    init(_ symbol: String) { self.symbol = symbol }

    var body: some View {
        Image(systemName: symbol)
            .font(.body.weight(.medium))
            .foregroundStyle(Theme.secondaryText)
            .frame(width: 44, height: 44)
            .contentShape(Rectangle())
    }
}

struct NeoHeaderIconLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.icon
            .font(.body.weight(.medium))
            .foregroundStyle(Theme.secondaryText)
            .frame(width: 44, height: 44)
            .contentShape(Rectangle())
    }
}

struct NeoInlineGatewayActions: View {
    let workspace: BotWorkspace
    let identifier: String
    @Environment(WindowRouter.self) private var router: WindowRouter?

    var body: some View {
        Menu {
            GatewayMenuContent(workspace: workspace)
        } label: {
            NeoHeaderIcon("server.rack")
        }
        .accessibilityLabel(Text("Gateway, \(workspace.bot.name)"))
        .accessibilityHint("Switch Hermes gateways")
        .accessibilityIdentifier("\(identifier).gatewayMenu")

        Button { router?.sheet = .settings } label: { NeoHeaderIcon("gearshape") }
            .accessibilityLabel("Settings")
            .accessibilityIdentifier("\(identifier).settings")
    }
}

extension View {
    func neoScreenHeader<Actions: View>(_ title: LocalizedStringKey, id: String, enabled: Bool,
                                       showsBack: Bool = false, observesScroll: Bool = true,
                                       @ViewBuilder actions: () -> Actions) -> some View {
        neoScreenHeader(id: id, enabled: enabled, showsBack: showsBack, observesScroll: observesScroll,
                        title: { Text(title) }, actions: actions)
    }

    func neoScreenHeader<Title: View, Actions: View>(id: String, enabled: Bool,
                                                    showsBack: Bool = false, observesScroll: Bool = true,
                                                    @ViewBuilder title: () -> Title, @ViewBuilder actions: () -> Actions) -> some View {
        modifier(NeoScreenHeader(header: NeoInlineHeader(id: id, showsBack: showsBack, title: title, actions: actions),
                                 enabled: enabled, observesScroll: observesScroll))
    }

    func neoScreenHeader(_ title: LocalizedStringKey, id: String, enabled: Bool, showsBack: Bool = false) -> some View {
        neoScreenHeader(title, id: id, enabled: enabled, showsBack: showsBack) { EmptyView() }
    }
}

struct NeoHeaderListTapRow: View {
    @Environment(\.neoHeaderInteraction) private var interaction

    var body: some View {
        if interaction != nil {
            NeoHeaderTapSurface()
                .frame(height: 44)
                .listRowBackground(Color.clear)
                .listRowSeparator(.hidden)
                .listRowInsets(EdgeInsets())
        }
    }
}
#endif


// MARK: - Prototype: what needs the person, the human side of Tasks

/// Waiting on You and For Your Information, as Home and Needs You show them (prototype
/// `neo-inbox-prototype`). Each waiting item is one compact row: what it is, who asks, how long
/// it has waited and what it holds up. A tap docks it above the Composer (`NeoAsk`), where a pick
/// or the typed words answer it, as in a chat.
struct NeoAttentionList: View {
    let workspace: BotWorkspace
    /// Home shows the first few and a link to the rest; Needs You shows all.
    var limit: Int?
    /// Approvals and questions waiting in chats. Needs You keeps its own cards for them, with
    /// their safety rules; Home lists them and opens their chat.
    var includesChatRequests = true
    @Binding var docked: NeoAsk?
    var openArtifact: (LibraryEntry) -> Void = { _ in }
    var openPreview: (LibraryEntry) -> Void = { _ in }
    let openRun: (String) -> Void

    @Environment(AppModel.self) private var app
    @Environment(\.calendar) private var calendar

    enum Item: Identifiable {
        case board(BoardRequest)
        case widget(WidgetRequest)
        case followUp(BoardFollowUp)
        case chat(LedgerRow)

        var id: String {
            switch self {
            case .chat(let row): "l\(row.requestID)"
            case .board(let request): "b\(request.id.board)/\(request.id.card)"
            case .widget(let request): "w\(request.id.widget)"
            case .followUp(let followUp): "f\(followUp.id.board)/\(followUp.id.card)"
            }
        }

        var isQuestion: Bool {
            if case .followUp = self { return false }
            return true
        }

        var date: Date? {
            switch self {
            case .chat(let row): Date(timeIntervalSince1970: row.createdAt)
            case .board(let request): request.askedAt
            case .widget(let request): request.createdAt
            case .followUp(let followUp): followUp.card.completedAt ?? followUp.card.createdAt
            }
        }
    }

    private var items: [Item] {
        let chats = includesChatRequests ? (app.needsYou.snapshot?.open ?? []).map(Item.chat) : []
        let all = chats + app.needsYouBoard.requests.map(Item.board) + app.needsYouWidgets.requests.map(Item.widget)
            + app.needsYouBoard.followUps.map(Item.followUp)
        // Questions before stopped work, then longest waiting first: a Bot asking is blocked on the
        // person; a stopped card waits on a decision that can come later.
        return all.sorted { a, b in
            if a.isQuestion != b.isQuestion { return a.isQuestion }
            return (a.date ?? .distantFuture) < (b.date ?? .distantFuture)
        }
    }

    /// What Bots sent the person today: results to read, nothing to answer.
    private var forYourInformation: [TaskFeedEntry] {
        let feed = app.taskFeed(for: workspace)
        let now = Date.now
        return feed.entries(app: app, now: now, calendar: calendar).filter { entry in
            guard case .sent = entry.outcome, let ended = entry.endedAt ?? entry.startedAt else { return false }
            return calendar.isDate(ended, inSameDayAs: now)
        }
    }

    var body: some View {
        let items = items
        let shown = limit.map { Array(items.prefix($0)) } ?? items
        let fyi = Array(forYourInformation.prefix(limit ?? 20))
        VStack(alignment: .leading, spacing: 20) {
            if !items.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    sectionTitle("Waiting on You", count: items.count)
                    ForEach(shown) { item in
                        row(item)
                    }
                    if items.count > shown.count {
                        Button("All \(items.count) in Needs You") { app.taskFeed(for: workspace).openNeedsYou() }
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(Theme.secondaryText)
                            .frame(minHeight: 44)
                            .buttonStyle(.plain)
                    }
                }
            }
            let made = madeToday
            if !made.isEmpty || !fyi.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    sectionTitle("For Your Information", count: nil)
                    if !made.isEmpty { madeStrip(made) }
                    ForEach(fyi) { entry in
                        TaskFeedRow(entry: entry, roster: workspace.roster, now: .now) {
                            openRun(entry.id)
                        } openNeedsYou: {} openChild: { _ in openRun(entry.id) }
                    }
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("attention")
        // Answered elsewhere (its sheet, the Watch, another device): put the dock away.
        .onChange(of: items.map(\.id)) { _, ids in
            if let id = docked?.id, !ids.contains(id) { docked = nil }
        }
    }

    private func sectionTitle(_ title: LocalizedStringKey, count: Int?) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(title)
                .font(.title3.weight(.semibold))
            if let count {
                Text("\(count)")
                    .font(.subheadline.weight(.semibold).monospacedDigit())
                    .foregroundStyle(Theme.warning)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }

    // MARK: Row

    private func row(_ item: Item) -> some View {
        let parts = describe(item)
        let isDocked = docked?.id == item.id
        return Button {
            withAnimation(Theme.snappy) { docked = isDocked ? nil : ask(for: item) }
        } label: {
            // The same header as the item's card in Needs You.
            NeedsYouTaskHeader(title: parts.title, symbol: parts.symbol, tint: parts.tint, kind: parts.kind, since: item.date) {
                    Text(parts.question)
                        .font(.subheadline)
                        .foregroundStyle(Theme.secondaryText)
                        .lineLimit(isDocked ? 1 : 2)
                    let outputs = made(by: item)
                    if !outputs.isEmpty {
                        HStack(spacing: 6) {
                            ForEach(outputs.prefix(4)) { entry in
                                LibraryRowThumbnail(item: entry, preview: library.previews.content(for: entry))
                                    .modifier(LibraryPreviewLoading(workspace: workspace, library: library, item: entry))
                            }
                            Text(outputs.count == 1 ? String(localized: "1 file to look at") : String(localized: "\(outputs.count) files to look at"))
                                .font(.footnote)
                                .foregroundStyle(Theme.secondaryText)
                        }
                        .padding(.vertical, 2)
                    }
                    if let holds = parts.holds {
                        Label(holds, systemImage: "arrow.turn.down.right")
                            .font(.footnote)
                            .foregroundStyle(Theme.secondaryText)
                            .lineLimit(1)
                    }
                    Text(parts.source)
                        .font(.footnote)
                        .foregroundStyle(Theme.tertiaryText)
                        .lineLimit(1)
            }
            .multilineTextAlignment(.leading)
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: Theme.Radius.card, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: Theme.Radius.card, style: .continuous)
                    .strokeBorder(isDocked ? parts.tint : .clear, lineWidth: 1.5)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint(isDocked ? "Puts it away" : "Shows it above the Composer to answer")
        .accessibilityIdentifier("attention.\(item.id)")
    }

    // MARK: What work made

    private var library: LibraryModel { app.library(for: workspace) }

    private func sessionID(of item: Item) -> String? {
        switch item {
        case .chat(let row): row.chatSessionID
        case .board(let request): request.card.sessionID
        case .widget(let request): request.sessionID
        case .followUp(let followUp): followUp.card.sessionID
        }
    }

    /// What the asking chat or card run made: the things the answer is about.
    private func made(by item: Item) -> [LibraryEntry] {
        guard let session = sessionID(of: item) else { return [] }
        return library.index.items.filter { $0.sessionID == session && !$0.fromPerson && $0.kind != .link }
    }

    /// Files, artifacts and pictures Bots made in the last day, what waits on the person first.
    private var madeToday: [LibraryEntry] {
        let waiting = Set(items.compactMap(sessionID(of:)))
        let since = Date.now.addingTimeInterval(-86_400)
        let recent = library.index.items.filter { entry in
            !entry.fromPerson && entry.kind != .link && (entry.at ?? .distantPast) > since
        }
        return Array(recent.sorted { a, b in
            let aw = waiting.contains(a.sessionID), bw = waiting.contains(b.sessionID)
            if aw != bw { return aw }
            return (a.at ?? .distantPast) > (b.at ?? .distantPast)
        }.prefix(10))
    }

    private func madeStrip(_ entries: [LibraryEntry]) -> some View {
        let feed = app.taskFeed(for: workspace).entries(app: app, now: .now, calendar: calendar)
        return ScrollView(.horizontal) {
            HStack(alignment: .top, spacing: 10) {
                ForEach(entries) { entry in
                    VStack(alignment: .leading, spacing: 6) {
                        LibraryGridCard(workspace: workspace, library: library, item: entry) { open(entry) }
                        link(for: entry, feed: feed)
                    }
                    .frame(width: 172)
                }
            }
            .padding(.horizontal, 20)
        }
        .scrollIndicators(.hidden)
        .padding(.horizontal, -20)
        .accessibilityIdentifier("attention.made")
    }

    /// Where it came from: the question waiting on it, else the task that made it.
    @ViewBuilder
    private func link(for entry: LibraryEntry, feed: [TaskFeedEntry]) -> some View {
        if let item = items.first(where: { sessionID(of: $0) == entry.sessionID }) {
            Button {
                withAnimation(Theme.snappy) { docked = ask(for: item) }
            } label: {
                Label(String(localized: "Needs you · \(describe(item).title)"), systemImage: "hand.raised.fill")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Theme.warning)
                    .lineLimit(1)
                    .frame(minHeight: 32)
            }
            .buttonStyle(.plain)
            .accessibilityHint("Shows the question above the Composer")
        } else if let task = feed.first(where: { $0.sessionID == entry.sessionID }) {
            Button { openRun(task.id) } label: {
                Label(VisibleText.of(task.title), systemImage: "arrow.turn.down.right")
                    .font(.caption)
                    .foregroundStyle(Theme.secondaryText)
                    .lineLimit(1)
                    .frame(minHeight: 32)
            }
            .buttonStyle(.plain)
            .accessibilityHint("Opens the task that made it")
        }
    }

    private func open(_ entry: LibraryEntry) {
        switch entry.kind {
        case .artifact: openArtifact(entry)
        case .link: break
        // Looked at in place, over Home: opening its chat would leave Home and the ask behind.
        case .picture, .video, .file: openPreview(entry)
        }
    }

    private struct Parts {
        var symbol: String
        var tint: Color
        var title: String
        var kind: String
        var question: String
        var holds: String?
        var source: String
    }

    private func botName(_ profile: String?) -> String {
        guard let profile else { return "Hermes" }
        return workspace.roster?.visibleBots.first { $0.name == profile }.map { VisibleText.of($0.title) } ?? profile
    }

    private func describe(_ item: Item) -> Parts {
        switch item {
        case .chat(let row):
            let bot = botName(row.profile)
            let isApproval = row.kind == "approval"
            let prompt = row.prompt.flatMap { $0.isEmpty ? nil : VisibleText.of($0) }
            return Parts(symbol: isApproval ? "checkmark.shield" : "questionmark.bubble", tint: Theme.warning,
                         title: isApproval ? String(localized: "Approve a command") : String(localized: "A question in chat"),
                         kind: isApproval ? String(localized: "\(bot) needs your approval") : String(localized: "\(bot) asks"),
                         question: prompt ?? String(localized: "Open the chat to see it."), source: bot)
        case .board(let request):
            let bot = botName(request.card.assignee)
            let holds = request.blocks.isEmpty ? nil
                : String(localized: "Holds up \(request.blocks.map(\.title).formatted(.list(type: .and)))")
            return Parts(symbol: "questionmark.bubble", tint: Theme.warning, title: request.card.title,
                         kind: String(localized: "\(bot) asks"), question: request.question, holds: holds,
                         source: [bot, request.boardName ?? request.id.board].joined(separator: " · "))
        case .widget(let request):
            let bot = request.botName ?? botName(request.bot)
            let isApproval = request.type == "approval"
            return Parts(symbol: isApproval ? "checkmark.shield" : "list.bullet.circle", tint: Theme.warning,
                         title: request.title ?? request.question ?? String(localized: "Question"),
                         kind: isApproval ? String(localized: "\(bot) needs your approval") : String(localized: "\(bot) asks"),
                         question: request.isPrivate ? String(localized: "Private request") : (request.question ?? ""),
                         source: bot)
        case .followUp(let followUp):
            let bot = botName(followUp.card.assignee)
            let kind: String = switch followUp.kind {
            case .stopped(let tries?): String(localized: "Stopped after \(tries) tries")
            case .stopped(nil): String(localized: "Stopped")
            case .triage: String(localized: "Triage")
            case .review: String(localized: "Waiting for your approval")
            }
            return Parts(symbol: followUp.kind == .review ? "checkmark.seal" : "exclamationmark.circle",
                         tint: followUp.kind == .review ? Theme.warning : Theme.danger, title: followUp.card.title, kind: kind,
                         question: followUp.card.lastFailureError ?? followUp.card.latestSummary ?? "",
                         source: [bot, followUp.boardName ?? followUp.id.board].joined(separator: " · "))
        }
    }

    // MARK: The ask

    private func ask(for item: Item) -> NeoAsk {
        var ask = baseAsk(for: item)
        ask.preview = mediaPreview(made(by: item))
        return ask
    }

    /// The run's files and pictures, side by side in the dock, each opening where Library opens it.
    private func mediaPreview(_ entries: [LibraryEntry]) -> AnyView? {
        guard !entries.isEmpty else { return nil }
        return AnyView(
            ScrollView(.horizontal) {
                HStack(alignment: .top, spacing: 8) {
                    ForEach(entries) { entry in
                        LibraryGridCard(workspace: workspace, library: library, item: entry) { open(entry) }
                            .frame(width: 136)
                    }
                }
            }
            .scrollIndicators(.hidden)
            .accessibilityIdentifier("askDock.media")
        )
    }

    private func baseAsk(for item: Item) -> NeoAsk {
        let workspaces = Array(app.workspaces.values)
        let parts = describe(item)
        switch item {
        case .chat(let row):
            // Answered in its chat, where the whole command, its risk and Face ID are (neo-requests.md).
            return NeoAsk(id: item.id, symbol: parts.symbol, title: parts.kind, subject: parts.source,
                          question: parts.question, acceptsText: false, placeholder: "") { _ in false } open: {
                if let conversation = app.needsYou.openLocalChat(row, app: app, window: nil), row.kind == "approval" {
                    Task { await app.needsYou.openApproval(row, in: conversation) }
                }
            }
        case .board(let request):
            let bot = botName(request.card.assignee)
            return NeoAsk(id: item.id, title: String(localized: "\(bot) is waiting for you"), subject: request.card.title,
                          question: request.question, choices: request.options,
                          placeholder: String(localized: "Answer \(bot)")) { answer in
                let sent = await app.needsYouBoard.answer(request, text: answer, workspaces: workspaces)
                if sent { docked = nil }
                return sent
            } open: {
                app.taskFeed(for: workspace).openCard(.init(board: request.id.board, id: request.id.card, projectID: nil))
            }
        case .widget(let request):
            // Only what the Needs You card answers inline gets picks; approvals, forms, private and
            // signed widgets are answered in their chat (neo-requests.md, Widget questions).
            let options: [String] = if case .inline = request.answering { request.options } else { [] }
            return NeoAsk(id: item.id, symbol: parts.symbol, title: parts.kind, subject: parts.title,
                          question: parts.question, choices: options, acceptsText: false,
                          placeholder: "") { answer in
                guard let index = request.options.firstIndex(of: answer) else { return false }
                let sent = await app.needsYouWidgets.answer(request, option: index, app: app)
                if sent { docked = nil }
                return sent
            } open: {
                app.needsYouWidgets.openChat(request, app: app, window: nil)
            }
        case .followUp(let followUp):
            var choices: [String] = []
            if followUp.canRetry { choices.append(String(localized: "Retry")) }
            if followUp.canMarkDone { choices.append(String(localized: "Mark Done")) }
            return NeoAsk(id: item.id, symbol: parts.symbol, title: parts.kind, subject: parts.title,
                          question: parts.question, choices: choices, acceptsText: false,
                          placeholder: "") { answer in
                guard choices.contains(answer) else { return false }
                await app.needsYouBoard.move(followUp, to: answer == String(localized: "Retry") ? "ready" : "done", workspaces: workspaces)
                docked = nil
                return true
            } open: {
                app.taskFeed(for: workspace).openCard(.init(board: followUp.id.board, id: followUp.id.card, projectID: followUp.projectID))
            }
        }
    }
}


/// A file or picture a run made, looked at over Home without leaving it (prototype).
struct NeoMediaPreviewSheet: View {
    let workspace: BotWorkspace
    let item: LibraryEntry
    let library: LibraryModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let preview = library.previews.content(for: item)
        NavigationStack {
            Group {
                switch preview {
                case .image(let image, _)?:
                    Image(platformImage: image)
                        .resizable()
                        .scaledToFit()
                        .padding(24)
                case .text(let lines)?:
                    ScrollView {
                        Text(verbatim: lines.joined(separator: "\n"))
                            .font(.callout.monospaced())
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(20)
                    }
                default:
                    LibraryPreviewCanvas(item: item, preview: preview)
                        .clipShape(RoundedRectangle(cornerRadius: Theme.Radius.card))
                        .padding(24)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Theme.canvas)
            .navigationTitle(VisibleText.of(item.title))
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
        .presentationDetents([.medium, .large])
        .modifier(LibraryPreviewLoading(workspace: workspace, library: library, item: item))
    }
}
