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
    @Environment(\.calendar) private var calendar

    private var searching: Bool { NeoSearchOrAsk.message(query) != nil }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                NeedsYouHub(workspace: workspace, pendingQuery: query)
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
        .neoScreenHeader("Inbox", id: "neoHome.header", enabled: horizontalSizeClass == .compact, showsBack: showsBack) {
            NeoInlineGatewayActions(workspace: workspace, identifier: "neoHome")
        }
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .neoComposer(workspace: workspace, place: .home, query: $query)
        .navigationDestination(item: $openedRun) { id in
            TaskFeedDetailView(model: app.taskFeed(for: workspace), workspace: workspace, entryID: id)
        }
        .onAppear { app.taskFeed(for: workspace).start() }
        .onDisappear { app.taskFeed(for: workspace).stop() }
        .background(Theme.canvas)
        .navigationTitle("Home")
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
        let visible = matchesBot || !sessions.isEmpty || !subagents.isEmpty
        return VStack(alignment: .leading, spacing: 4) {
            if visible {
                VStack(alignment: .leading, spacing: 4) {
                    botHeader(bot, isOpen: isOpen)
                    if isOpen {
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
            await read(bot.name)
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
                Image(systemName: isOpen ? "chevron.down" : "chevron.right")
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
        let entries = TaskFeedSections.sections(feed.entries(app: app, now: now, calendar: calendar), now: now, calendar: calendar)
            .first { $0.0 == .now }?.1 ?? []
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
                    Label(VisibleText.of(session.displayTitle), systemImage: symbol)
                        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                }
                .buttonStyle(.plain)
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
