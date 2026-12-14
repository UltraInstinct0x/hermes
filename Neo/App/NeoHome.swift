import HermesKit
import HermesPush
import SwiftUI

struct NeoHome: View {
    let workspace: BotWorkspace
    let roster: BotRoster

    @Environment(AppModel.self) private var app
    @Environment(WindowRouter.self) private var router: WindowRouter?
    @State private var query = ""
    @State private var expanded: Set<String> = []
    @State private var recent: [String: [HermesSession]] = [:]
    @State private var failed: Set<String> = []

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                NeedsYouHub(workspace: workspace, pendingQuery: query)
                Text("Your Bots")
                    .font(.title3.weight(.semibold))
                    .accessibilityAddTraits(.isHeader)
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
        .toolbar {
            ToolbarItem(placement: .topBarLeading) {
                Menu {
                    GatewayMenuContent(workspace: workspace)
                } label: {
                    Label(workspace.bot.name, systemImage: "server.rack")
                }
                .accessibilityLabel(Text("Gateway, \(workspace.bot.name)"))
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button("Settings", systemImage: "gearshape") { router?.sheet = .settings }
            }
        }
        #endif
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

    private func botRow(_ bot: BotProfile) -> some View {
        let searching = NeoSearchOrAsk.message(query) != nil
        let matchesBot = NeoSearchOrAsk.matches(query, in: bot.title, bot.name, bot.role)
        let matchingRows = matching(recent[bot.name] ?? [], all: matchesBot)
        let sessions = Array(matchingRows.lazy.filter { TaskFeedSource(source: $0.source) != .helper }.prefix(8))
        let subagents = Array(matchingRows.lazy.filter { TaskFeedSource(source: $0.source) == .helper }.prefix(6))
        let isOpen = expanded.contains(bot.name) || searching
        let visible = matchesBot || !sessions.isEmpty || !subagents.isEmpty
        return VStack(alignment: .leading, spacing: 4) {
            if visible {
                DisclosureGroup(isExpanded: Binding(get: { isOpen }, set: { open in
                    if open { expanded.insert(bot.name) } else { expanded.remove(bot.name) }
                })) {
                    VStack(alignment: .leading, spacing: 4) {
                        if matchesBot {
                            Button { workspace.pick(.bot(bot.name)) } label: {
                                Label("Bot Chat", systemImage: "bubble.left")
                                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                            }
                            .buttonStyle(.plain)
                        }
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
                    .padding(.leading, 12)
                } label: {
                    HStack(spacing: 10) {
                        BotFace(appearance: roster.appearance(for: bot), size: 30)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(VisibleText.of(bot.title)).font(.headline)
                            if let role = bot.role {
                                Text(VisibleText.of(role)).font(.subheadline).foregroundStyle(Theme.secondaryText)
                            }
                        }
                        Spacer(minLength: 0)
                    }
                    .frame(minHeight: 44)
                }
                .accessibilityIdentifier("neoHome.bot.\(bot.name)")
                .padding(12)
                .surface(radius: Theme.Radius.card)
            }
        }
        .task(id: isOpen && roster.isConnected) {
            guard isOpen, roster.isConnected else { return }
            await read(bot.name)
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
            let rows = try await backend.recentSessions(limit: 20, profile: name)
            guard !Task.isCancelled else { return }
            let canonical = roster.bot(named: name)?.canonicalSession
            recent[name] = rows.filter { row in
                canonical?.matches(sessionID: row.id, lineageRoot: row.lineageRootID) != true
            }
            failed.remove(name)
        } catch {
            if !Task.isCancelled { failed.insert(name) }
        }
    }
}
