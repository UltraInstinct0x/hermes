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
            case pending, caughtUp, uncheckedSources, unreadBoards, waiting, history
            case day(RequestHistory.Day)
            case card(LedgerRow.ID)
            // Scoped to the question, so a card that blocks again starts with an empty answer.
            case boardCard(BoardRequest.QuestionID)
            case boardReceipt(BoardRequest.QuestionID)
            case phoneChange(String)
            case chat(UUID, String)
            case group(UUID, String)
            case unlinked(UUID)
        }

        case pending(Int), caughtUp, uncheckedSources, unreadBoards, waiting, history
        case day(RequestHistory.Day)
        case card(LedgerRow, date: Date, pending: Bool)
        case boardCard(BoardRequest)
        case boardReceipt(NeedsYouBoardFeed.Receipt)
        /// A phone change a Bot asked for, waiting for Approve or Decline (docs/neo-phone.md §5), by its id.
        case phoneChange(String)
        case chat(BotWorkspace, HermesSession)
        case group(BotWorkspace, GroupRoom)
        case unlinked(BotWorkspace)

        var id: ID {
            switch self {
            case .pending: .pending
            case .caughtUp: .caughtUp
            case .uncheckedSources: .uncheckedSources
            case .unreadBoards: .unreadBoards
            case .waiting: .waiting
            case .history: .history
            case .day(let day): .day(day)
            case .card(let row, _, _): .card(row.id)
            case .boardCard(let request): .boardCard(request.questionID)
            case .boardReceipt(let receipt): .boardReceipt(receipt.id)
            case .phoneChange(let id): .phoneChange(id)
            case .chat(let workspace, let session): .chat(workspace.id, session.stableID)
            case .group(let workspace, let room): .group(workspace.id, room.id)
            case .unlinked(let workspace): .unlinked(workspace.id)
            }
        }
    }

    private var feed: NeedsYouFeed { app.needsYou }
    private var boards: NeedsYouBoardFeed { app.needsYouBoard }
    private var workspaces: [BotWorkspace] { app.bots.compactMap { app.workspaces[$0.id] } }

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                if feed.snapshot != nil || !boards.requests.isEmpty || !boards.unreadGateways.isEmpty {
                    ForEach(items(open: feed.snapshot?.open ?? [])) { item in
                        content(for: item)
                    }
                    if feed.moreHistory, !(feed.snapshot?.sources ?? []).isEmpty {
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
            .animation(reduceMotion ? nil : Theme.cardMotion, value: boards.requests.map(\.id))
            .frame(maxWidth: 660, alignment: .leading)
            .padding(20)
            .frame(maxWidth: .infinity)
        }
        .background(Theme.canvas)
        .navigationTitle("Needs You")
        .neoPlaceScroll("needsYou")
        .accessibilityIdentifier("needsYou.hubContent")
        .refreshable {
            await app.refreshLedger()
            await Self.refreshPhoneChanges()
        }
        .task {
            while !Task.isCancelled {
                await app.refreshLedger()
                await Self.refreshPhoneChanges()
                do { try await Task.sleep(for: .seconds(30)) } catch { return }
            }
        }
    }

    /// What "Waiting for you" counts, on every gateway: open requests, Board cards waiting for an
    /// answer, and chats and group chats waiting on the person. The nav's Needs You badge shows it.
    static func waitingCount(app: AppModel) -> Int {
        (app.needsYou.snapshot?.open.count ?? 0) + app.needsYouBoard.requests.count + waitingChats(app: app).count
            + phoneChangeIDs().count
    }

    /// Phone changes waiting for the person on this iPhone (`NeoPhone.waiting`); none on the Mac.
    static func phoneChangeIDs() -> [String] {
        #if os(iOS)
        NeoPhone.shared.waiting.map(\.id)
        #else
        []
        #endif
    }

    static func refreshPhoneChanges() async {
        #if os(iOS)
        await NeoPhone.shared.refreshWaiting()
        #endif
    }

    /// Chats and group chats waiting on the person that no request card already stands for.
    private static func waitingChats(app: AppModel) -> [Item] {
        app.bots.compactMap { app.workspaces[$0.id] }.flatMap { workspace in
            let sessions = workspace.allSessions.compactMap { session -> Item? in
                guard workspace.matches(.needsYou, key: session.stableID),
                      !app.needsYou.represents(session, in: workspace, app: app) else { return nil }
                return .chat(workspace, session)
            }
            let groups = (workspace.roster?.groupRooms.rooms ?? []).compactMap { room -> Item? in
                workspace.matches(.needsYou, room: room) ? .group(workspace, room) : nil
            }
            return sessions + groups
        }
    }

    private func items(open: [LedgerRow]) -> [Item] {
        let chats = Self.waitingChats(app: app)
        let pending = open.map {
            Item.card($0, date: Date(timeIntervalSince1970: $0.createdAt), pending: true)
        }
        let unlinked = workspaces.filter { $0.roster == nil }
        // Board cards waiting for an answer sit with the other requests (docs/neo-requests.md,
        // Board questions).
        let cards = boards.requests.map(Item.boardCard) + Self.phoneChangeIDs().map(Item.phoneChange)
        let unreadBoards = !boards.unreadGateways.isEmpty
        var items: [Item] = [.pending(pending.count + cards.count + chats.count)]
        if feed.hasUncheckedSources { items.append(.uncheckedSources) }
        if unreadBoards { items.append(.unreadBoards) }
        items += unlinked.map(Item.unlinked)
        items += pending
        items += cards
        if feed.snapshot != nil, boards.hasLoaded, pending.isEmpty, cards.isEmpty, chats.isEmpty,
           unlinked.isEmpty, !feed.hasUncheckedSources, !unreadBoards {
            items.append(.caughtUp)
        }
        if !chats.isEmpty { items += [.waiting] + chats }
        items.append(.history)
        let now = Date.now
        let history = feed.hubHistory.map { (date: $0.date, item: Item.card($0.row, date: $0.date, pending: false)) }
            + boards.receipts.map { (date: $0.date, item: Item.boardReceipt($0)) }
        let byDay = Dictionary(grouping: history) {
            RequestHistory.Day(date: $0.date, now: now, calendar: calendar)
        }
        for day in RequestHistory.Day.allCases {
            guard let entries = byDay[day] else { continue }
            items.append(.day(day))
            items += entries.sorted { $0.date > $1.date }.map(\.item)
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
            let reason = LedgerCoverage.summary(feed.coverageGaps, gateway: { NeoRequestSources.gatewayLabel(for: $0, app: app) },
                                                bot: { NeoRequestSources.botLabel(for: $0, app: app) })
            let status = SetupStatus.unknown(id: "needs-you.coverage", title: String(localized: "Request sources"),
                                             reason: String(localized: "Couldn't check everything. \(reason)"))
            SetupNote(status: status, actionTitle: feed.isChecking ? String(localized: "Checking…") : String(localized: "Check again")) {
                Task { await feed.refresh(workspaces) }
            }
            .disabled(feed.isChecking)
            .accessibilityIdentifier("needsYou.uncheckedSources")
        case .unreadBoards:
            let names = boards.unreadGateways.map(VisibleText.of).joined(separator: ", ")
            let status = SetupStatus.unknown(id: "needs-you.boards", title: String(localized: "Board"),
                                             reason: String(localized: "Couldn't read the Board on \(names). Cards waiting there may be missing."))
            SetupNote(status: status, actionTitle: boards.isChecking ? String(localized: "Checking…") : String(localized: "Check again")) {
                Task { await boards.refresh(workspaces) }
            }
            .disabled(boards.isChecking)
            .accessibilityIdentifier("needsYou.unreadBoards")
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
            if feed.hubHistory.isEmpty, boards.receipts.isEmpty {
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
        case .boardCard(let request):
            NeedsYouBoardCard(app: app, request: request, windowID: router?.windowID)
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("needsYou.boardPending")
        case .boardReceipt(let receipt):
            NeedsYouBoardReceipt(app: app, receipt: receipt)
        case .phoneChange(let id):
            #if os(iOS)
            if let change = NeoPhone.shared.waiting.first(where: { $0.id == id }) {
                NeoPhoneChangeCard(change: change)
                    .padding(.vertical, 4)
                    .accessibilityIdentifier("needsYou.phoneChange")
            }
            #else
            EmptyView()
            #endif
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
        case .earlier: "Older"
        }
    }
}
