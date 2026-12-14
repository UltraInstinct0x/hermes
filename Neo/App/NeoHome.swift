import HermesKit
import HermesPush
import SwiftUI

struct NeoHome: View {
    let workspace: BotWorkspace
    let roster: BotRoster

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

    private var searching: Bool { NeoSearchOrAsk.message(query) != nil }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                NeedsYouHub(workspace: workspace, pendingQuery: query)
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
            }
            .frame(maxWidth: 660, alignment: .leading)
            .padding(20)
            .frame(maxWidth: .infinity)
        }
        .neoComposer(workspace: workspace, place: .home, query: $query)
        .background(Theme.canvas)
        .navigationTitle("Home")
        .accessibilityIdentifier("neoHome")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        .toolbarVisibility(horizontalSizeClass == .compact ? .hidden : .automatic, for: .navigationBar)
        #endif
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

    private var botsHeader: some View {
        HStack(spacing: 0) {
            Text("Your Bots")
                .font(.title3.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
                .accessibilityIdentifier("neoHome.yourBots")
            Spacer(minLength: 8)
            #if os(iOS)
            Menu {
                GatewayMenuContent(workspace: workspace)
            } label: {
                headerIcon("server.rack")
            }
            .accessibilityLabel(Text("Gateway, \(workspace.bot.name)"))
            .accessibilityIdentifier("neoHome.gatewayMenu")

            Button {
                router?.sheet = .settings
            } label: {
                headerIcon("gearshape")
            }
            .accessibilityLabel("Settings")
            .accessibilityIdentifier("neoHome.settings")
            #endif
        }
        .buttonStyle(.plain)
    }

    #if os(iOS)
    private func headerIcon(_ symbol: String) -> some View {
        Image(systemName: symbol)
            .font(.body.weight(.medium))
            .foregroundStyle(Theme.secondaryText)
            .frame(width: 44, height: 44)
            .contentShape(Rectangle())
    }
    #endif

    private func botRow(_ bot: BotProfile) -> some View {
        let matchesBot = NeoSearchOrAsk.matches(query, in: bot.title, bot.name, bot.role)
        let matchingRows = matching(recent[bot.name] ?? [], all: matchesBot)
        let sessions = Array(matchingRows.lazy.filter { TaskFeedSource(source: $0.source) != .helper }.prefix(8))
        let subagents = Array(matchingRows.lazy.filter { TaskFeedSource(source: $0.source) == .helper }.prefix(6))
        let isOpen = searching ? !collapsedWhileSearching.contains(bot.name) : expanded.contains(bot.name)
        let shouldRead = (searching || isOpen) && roster.isConnected
        let visible = matchesBot || !sessions.isEmpty || !subagents.isEmpty
        return VStack(alignment: .leading, spacing: 4) {
            if visible {
                VStack(alignment: .leading, spacing: 4) {
                    botHeader(bot, isOpen: isOpen)
                    if isOpen {
                        VStack(alignment: .leading, spacing: 4) {
                            if !sessions.isEmpty { sessionRows("Recent sessions", sessions, bot: bot, symbol: "clock") }
                            if !subagents.isEmpty { sessionRows("Subagents", subagents, bot: bot, symbol: "person.2") }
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
            let rows = try await backend.recentSessions(limit: 20,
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
