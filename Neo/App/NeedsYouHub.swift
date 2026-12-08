import HermesKit
import HermesPush
import SwiftUI

struct NeedsYouHub: View {
    @Environment(AppModel.self) private var app
    @Environment(WindowRouter.self) private var router: WindowRouter?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.calendar) private var calendar

    private enum Item: Identifiable {
        enum ID: Hashable {
            case pending, caughtUp, uncheckedSources, waiting, history
            case day(RequestHistory.Day)
            case card(LedgerRow.ID)
            case chat(UUID, String)
            case group(UUID, String)
            case unlinked(UUID)
        }

        case pending(Int), caughtUp, uncheckedSources, waiting, history
        case day(RequestHistory.Day)
        case card(LedgerRow, date: Date, pending: Bool)
        case chat(BotWorkspace, HermesSession)
        case group(BotWorkspace, GroupRoom)
        case unlinked(BotWorkspace)

        var id: ID {
            switch self {
            case .pending: .pending
            case .caughtUp: .caughtUp
            case .uncheckedSources: .uncheckedSources
            case .waiting: .waiting
            case .history: .history
            case .day(let day): .day(day)
            case .card(let row, _, _): .card(row.id)
            case .chat(let workspace, let session): .chat(workspace.id, session.stableID)
            case .group(let workspace, let room): .group(workspace.id, room.id)
            case .unlinked(let workspace): .unlinked(workspace.id)
            }
        }
    }

    private var feed: NeedsYouFeed { app.needsYou }
    private var workspaces: [BotWorkspace] { app.bots.compactMap { app.workspaces[$0.id] } }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                if let snapshot = feed.snapshot {
                    ForEach(items(open: snapshot.open)) { item in
                        content(for: item)
                    }
                    if feed.moreHistory, !(snapshot.sources ?? []).isEmpty {
                        Button("Load earlier", systemImage: "clock") {
                            Task { await feed.loadEarlier(workspaces) }
                        }
                        .cardButton()
                        .disabled(feed.loadingHistory)
                    }
                } else {
                    SkeletonRows(count: 3)
                }
            }
            .animation(reduceMotion ? nil : Theme.cardMotion, value: feed.snapshot?.open.map(\.id))
            .frame(maxWidth: 660, alignment: .leading)
            .padding(20)
            .frame(maxWidth: .infinity)
        }
        .background(Theme.canvas)
        .navigationTitle("Needs You")
        .accessibilityIdentifier("needsYou.hubContent")
        .refreshable { await app.refreshLedger() }
        .task {
            while !Task.isCancelled {
                await app.refreshLedger()
                do { try await Task.sleep(for: .seconds(30)) } catch { return }
            }
        }
    }

    private func items(open: [LedgerRow]) -> [Item] {
        let chats = workspaces.flatMap { workspace in
            let sessions = workspace.allSessions.compactMap { session -> Item? in
                guard workspace.matches(.needsYou, key: session.stableID),
                      !feed.represents(session, in: workspace, app: app) else { return nil }
                return .chat(workspace, session)
            }
            let groups = (workspace.roster?.groupRooms.rooms ?? []).compactMap { room -> Item? in
                workspace.matches(.needsYou, room: room) ? .group(workspace, room) : nil
            }
            return sessions + groups
        }
        let pending = open.map {
            Item.card($0, date: Date(timeIntervalSince1970: $0.createdAt), pending: true)
        }
        let unlinked = workspaces.filter { $0.roster == nil }
        var items: [Item] = [.pending(pending.count + chats.count)]
        if feed.hasUncheckedSources { items.append(.uncheckedSources) }
        items += unlinked.map(Item.unlinked)
        items += pending
        if pending.isEmpty, chats.isEmpty, unlinked.isEmpty, !feed.hasUncheckedSources { items.append(.caughtUp) }
        if !chats.isEmpty { items += [.waiting] + chats }
        items.append(.history)
        let now = Date.now
        let byDay = Dictionary(grouping: feed.hubHistory) {
            RequestHistory.Day(date: $0.date, now: now, calendar: calendar)
        }
        for day in RequestHistory.Day.allCases {
            guard let entries = byDay[day] else { continue }
            items.append(.day(day))
            items += entries.map { .card($0.row, date: $0.date, pending: false) }
        }
        return items
    }

    @ViewBuilder
    private func content(for item: Item) -> some View {
        switch item {
        case .pending(let count):
            Text("Waiting for you · \(count)")
                .font(.title3.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
        case .caughtUp:
            Label("All caught up", systemImage: "checkmark.circle")
                .font(.subheadline)
                .foregroundStyle(Theme.secondaryText)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
                .surface(radius: Theme.Radius.card)
                .accessibilityIdentifier("needsYou.caughtUp")
        case .uncheckedSources:
            // Name what wasn't checked: the same gap can be a sleeping gateway or one chat that
            // won't open, and only the name tells them apart (docs/neo-requests.md, Needs You).
            let reason = LedgerCoverage.summary(feed.coverageGaps) { NeoRequestSources.label(for: $0, app: app) }
            let status = SetupStatus.unknown(id: "needs-you.coverage", title: String(localized: "Request sources"),
                                             reason: String(localized: "Couldn't check everything. \(reason)"))
            SetupNote(status: status, actionTitle: feed.isChecking ? String(localized: "Checking…") : String(localized: "Check again")) {
                Task { await app.refreshLedger() }
            }
            .disabled(feed.isChecking)
            .accessibilityIdentifier("needsYou.uncheckedSources")
        case .unlinked(let workspace):
            let status = GatewaySetup.needsBotMode(id: "needs-you.\(workspace.id)", title: String(localized: "Needs You"),
                                                   workspace.setup.facts)
            SetupNote(status: status, actionTitle: status.fix?.title) {
                router?.sheet = .editGateway(workspace.bot)
            }
            .accessibilityIdentifier("needsYou.unlinked")
        case .waiting:
            Text("Waiting chats")
                .font(.subheadline.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
        case .history:
            Text("Earlier")
                .font(.title3.weight(.semibold))
                .padding(.top, 10)
                .accessibilityAddTraits(.isHeader)
            if feed.hubHistory.isEmpty {
                Text("No earlier requests yet.")
                    .font(.subheadline)
                    .foregroundStyle(Theme.secondaryText)
            }
        case .day(let day):
            Text(dayTitle(day))
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.secondaryText)
                .accessibilityAddTraits(.isHeader)
        case .card(let row, let date, let pending):
            NeedsYouCard(app: app, row: row, windowID: router?.windowID, pending: pending, hubDate: date)
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier(pending ? "needsYou.pending" : "needsYou.settled")
                .task(id: pending ? feed.lookupRetries[row.id, default: 0] : -1) {
                    if pending || row.state != "open" && feed.displayNames(for: row) == nil {
                        await feed.loadRequestNames(row)
                    }
                }
        case .chat(let workspace, let session):
            waitingChat(session.displayTitle, symbol: "bubble.left", workspace: workspace) {
                app.select(workspace.id, in: router?.windowID)
                workspace.sidebarMode = .chats
                workspace.open(session)
            }
        case .group(let workspace, let room):
            waitingChat(room.name, symbol: "person.3", workspace: workspace) {
                app.select(workspace.id, in: router?.windowID)
                workspace.sidebarMode = .bots
                workspace.pick(.group(room.id))
            }
            .accessibilityIdentifier("needsYou.group")
        }
    }

    private func waitingChat(_ title: String, symbol: String, workspace: BotWorkspace, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 4) {
                Label(VisibleText.of(title), systemImage: symbol)
                    .font(.subheadline.weight(.medium))
                Text(VisibleText.of(workspace.bot.name))
                    .font(.caption)
                    .foregroundStyle(Theme.secondaryText)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(12)
            .surface(radius: Theme.Radius.card)
        }
        .buttonStyle(PressableStyle())
    }

    private func dayTitle(_ day: RequestHistory.Day) -> LocalizedStringKey {
        switch day {
        case .today: "Today"
        case .yesterday: "Yesterday"
        case .earlier: "Earlier"
        }
    }
}
