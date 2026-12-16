import HermesKit
import HermesPush
#if os(iOS)
import HermesBox
#endif
import SwiftUI

struct NeedsYouHub: View {
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var sizeClass
    #endif
    let workspace: BotWorkspace
    var showsBack = false
    var pendingQuery: String? = nil

    @State private var query = ""
    /// Where the focus line settled last (docs/neo-requests.md, Focus line); nil until the hub
    /// has measured itself.
    @State private var focus: NeedsYouFocus?
    @State private var focusTracker = NeedsYouFocusTracker()
    @State private var position = ScrollPosition(edge: .top)
    /// Prototype: the card the Composer answers, set by its Answer.
    @State private var answering: NeoAsk?
    @Environment(AppModel.self) private var app
    @Environment(WindowRouter.self) private var router: WindowRouter?
    #if os(iOS)
    @Environment(\.neoListScroll) private var listScroll
    #endif

    #if os(iOS)
    /// The Bot that asked for a phone change, by its title.
    private func phoneAsker(_ change: PhoneChange) -> String? {
        change.profile.flatMap { workspace.roster?.bot(named: $0)?.title }
    }
    #endif
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.calendar) private var calendar

    private indirect enum Item: Identifiable {
        enum ID: Hashable {
            case openCards
            case pending, caughtUp, uncheckedSources, unreadBoards, unreadWidgets, waiting, history
            case day(RequestHistory.Day)
            case card(LedgerRow.ID)
            // Scoped to the question, so a card that blocks again starts with an empty answer.
            case boardCard(BoardRequest.QuestionID)
            case boardReceipt(BoardRequest.QuestionID)
            case boardFollowUp(BoardRequest.ID)
            // Scoped to the revision, so an update that asks again starts collapsed.
            case widgetCard(WidgetRequest.ID)
            case widgetReceipt(WidgetRequest.ID)
            case phoneChange(String)
            case chat(UUID, String)
            case group(UUID, String)
            case unlinked(UUID)
        }

        /// The cards waiting now, laid out side by side where the window is wide enough.
        case openCards([Item])
        case pending(Int), caughtUp, uncheckedSources, unreadBoards, unreadWidgets, waiting, history
        case day(RequestHistory.Day)
        case card(LedgerRow, date: Date, pending: Bool)
        case boardCard(BoardRequest)
        case boardReceipt(NeedsYouBoardFeed.Receipt)
        /// A stopped or Triage card (docs/neo-requests.md, Stopped and Triage cards).
        case boardFollowUp(BoardFollowUp)
        /// A widget question waiting for an answer (docs/neo-requests.md, Widget questions).
        case widgetCard(WidgetRequest)
        case widgetReceipt(NeedsYouWidgetFeed.Receipt)
        /// A phone change a Bot asked for, waiting for Approve or Decline (docs/neo-phone.md §5), by its id.
        case phoneChange(String)
        case chat(BotWorkspace, HermesSession)
        case group(BotWorkspace, GroupRoom)
        case unlinked(BotWorkspace)

        var id: ID {
            switch self {
            case .openCards: .openCards
            case .pending: .pending
            case .caughtUp: .caughtUp
            case .uncheckedSources: .uncheckedSources
            case .unreadBoards: .unreadBoards
            case .unreadWidgets: .unreadWidgets
            case .waiting: .waiting
            case .history: .history
            case .day(let day): .day(day)
            case .card(let row, _, _): .card(row.id)
            case .boardCard(let request): .boardCard(request.questionID)
            case .boardReceipt(let receipt): .boardReceipt(receipt.id)
            case .boardFollowUp(let followUp): .boardFollowUp(followUp.id)
            case .widgetCard(let request): .widgetCard(request.id)
            case .widgetReceipt(let receipt): .widgetReceipt(receipt.id)
            case .phoneChange(let id): .phoneChange(id)
            case .chat(let workspace, let session): .chat(workspace.id, session.stableID)
            case .group(let workspace, let room): .group(workspace.id, room.id)
            case .unlinked(let workspace): .unlinked(workspace.id)
            }
        }
    }

    private var feed: NeedsYouFeed { app.needsYou }
    private var boards: NeedsYouBoardFeed { app.needsYouBoard }
    private var widgets: NeedsYouWidgetFeed { app.needsYouWidgets }
    private var workspaces: [BotWorkspace] { app.bots.compactMap { app.workspaces[$0.id] } }

    var body: some View {
        if let pendingQuery {
            homeCards(matching: pendingQuery)
        } else {
            hub
        }
    }

    private var hub: some View {
        ScrollView {
            // Not lazy: a lazy stack guesses the height of what it hasn't built, and as details open
            // and close the guess changes, so the list's height swung and the scroll position jumped.
            VStack(alignment: .leading, spacing: 12) {
                if feed.snapshot != nil || !openCards.isEmpty || !boards.unreadGateways.isEmpty {
                    if NeoSearchOrAsk.message(query) == nil || answering != nil {
                        ForEach(items(open: openCards)) { item in
                            content(for: item)
                        }
                    } else {
                        let results = items(open: openCards, grouped: false).filter { matches($0, query: query) }
                        if results.isEmpty {
                            Text("No requests match your search.").foregroundStyle(Theme.secondaryText)
                        }
                        ForEach(results) { item in content(for: item) }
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
            .animation(reduceMotion ? nil : Theme.cardMotion, value: boards.requests.map(\.id) + boards.followUps.map(\.id))
            .animation(reduceMotion ? nil : Theme.cardMotion, value: widgets.requests.map(\.id))
            .frame(maxWidth: Self.wideWidth, alignment: .leading)
            .padding(20)
            .frame(maxWidth: .infinity)
            #if os(iOS)
            NeoHeaderTapSurface().frame(height: 44)
            #endif
        }
        .scrollPosition($position)
        // Scrolling, a resized window and a Composer or header coming and going all move the line.
        .onScrollGeometryChange(for: ScrollGeometry.self) { $0 } action: { _, geometry in
            focusTracker.observe(geometry)
            if keepPlaceAfterClosingAbove(geometry) { return }
            if focus == nil { applyFocus() } else { settleFocus() }
        }
        .onScrollPhaseChange { _, phase in
            if phase == .idle {
                settleFocus()
                closeAbove()
            } else {
                focusTracker.closeAbove?.cancel()
            }
        }
        .onChange(of: openCards.map(\.id)) { settleFocus(after: .milliseconds(300)) }
        .onDisappear {
            focusTracker.settle?.cancel()
            focusTracker.closeAbove?.cancel()
        }
        #if os(iOS)
        .neoScreenHeader("Needs You", id: "needsYou.header", enabled: sizeClass == .compact, showsBack: showsBack)
        #endif
        .environment(\.needsYouAnswering, $answering)
        .neoComposer(workspace: workspace, place: .needsYou, query: $query)
        // While a card is being answered the Composer stays whole: scrolling doesn't shrink it.
        // (Workaround: the shrunk Composer's field doesn't take focus while an ask is docked;
        // root cause not found yet.)
        #if os(iOS)
        .environment(\.neoListScroll, answering == nil ? listScroll : nil)
        #endif
        .environment(\.neoComposerAsk, answering.map { ask in
            var ask = ask
            ask.close = { answering = nil }
            let answer = ask.answer
            ask.answer = { text in
                let sent = await answer(text)
                if sent { answering = nil }
                return sent
            }
            return ask
        })
        // Answered or gone elsewhere: the Composer stops answering it.
        .onChange(of: boards.requests.map(\.id.card) + (feed.snapshot?.open.map(\.requestID) ?? [])) { _, ids in
            guard let id = answering?.id else { return }
            if !ids.contains(where: { id.hasSuffix("/" + $0) }) { answering = nil }
        }
        .background(Theme.canvas)
        .navigationTitle("Needs You")
        .neoPlaceScroll("needsYou")
        .accessibilityElement(children: .contain)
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

    /// What "Waiting for you" counts, on every gateway: open requests, Board cards and widget
    /// questions waiting for an answer, stopped and Triage cards, and chats and group chats waiting on the person. The nav's
    /// Needs You badge shows it.
    static func waitingCount(app: AppModel) -> Int {
        (app.needsYou.snapshot?.open.count ?? 0) + app.needsYouBoard.requests.count + app.needsYouBoard.followUps.count
            + app.needsYouWidgets.requests.count
            + waitingChats(app: app).count + phoneChangeIDs().count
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

    /// Chats and group chats waiting on the person that no request or widget card already stands for.
    private static func waitingChats(app: AppModel) -> [Item] {
        app.bots.compactMap { app.workspaces[$0.id] }.flatMap { workspace in
            let sessions = workspace.allSessions.compactMap { session -> Item? in
                guard workspace.matches(.needsYou, key: session.stableID),
                      !app.needsYou.represents(session, in: workspace, app: app),
                      !app.needsYouWidgets.represents(session, in: workspace) else { return nil }
                return .chat(workspace, session)
            }
            let groups = (workspace.roster?.groupRooms.rooms ?? []).compactMap { room -> Item? in
                workspace.matches(.needsYou, room: room) ? .group(workspace, room) : nil
            }
            return sessions + groups
        }
    }

    private var openCards: [Item] {
        let pending = (feed.snapshot?.open ?? []).map {
            Item.card($0, date: Date(timeIntervalSince1970: $0.createdAt), pending: true)
        }
        return pending + widgets.requests.map(Item.widgetCard) + boards.requests.map(Item.boardCard)
            + boards.followUps.map(Item.boardFollowUp) + Self.phoneChangeIDs().map(Item.phoneChange)
    }

    @ViewBuilder
    private func homeCards(matching query: String) -> some View {
        let cards = openCards.filter { matches($0, query: query) }
        if !cards.isEmpty {
            Label("Needs You", systemImage: "hand.raised")
                .font(.title3.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
            ForEach(cards) { item in content(for: item) }
        }
    }

    private func matches(_ item: Item, query: String) -> Bool {
        switch item {
        case .card(let row, _, _):
            NeoSearchOrAsk.matches(query, in: row.prompt, row.profile, row.kind, row.outcome)
        case .boardCard(let request):
            NeoSearchOrAsk.matches(query, in: request.card.title, request.question, request.boardName)
        case .boardReceipt(let receipt):
            NeoSearchOrAsk.matches(query, in: receipt.request.card.title, receipt.request.question, receipt.request.boardName)
        case .boardFollowUp(let followUp):
            NeoSearchOrAsk.matches(query, in: followUp.card.title, followUp.detail, followUp.boardName, BoardCopy.badge(for: followUp.kind).title)
        case .widgetCard(let request):
            NeoSearchOrAsk.matches(query, in: request.title, request.question, request.profile)
        case .widgetReceipt(let receipt):
            NeoSearchOrAsk.matches(query, in: receipt.request.title, receipt.request.question, receipt.request.profile)
        case .chat(let workspace, let session):
            NeoSearchOrAsk.matches(query, in: session.displayTitle, session.preview, workspace.bot.name)
        case .group(let workspace, let room):
            NeoSearchOrAsk.matches(query, in: room.name, workspace.bot.name)
        case .phoneChange(let id):
            #if os(iOS)
            if let change = NeoPhone.shared.waiting.first(where: { $0.id == id }) {
                NeoSearchOrAsk.matches(query, in: String(localized: "Phone change"), change.profile)
            } else { false }
            #else
            false
            #endif
        default: false
        }
    }

    /// Text and single cards keep to a reading width; the open cards' grid may use the window up
    /// to this, three columns of `cardWidth` side by side.
    private static let readingWidth: CGFloat = 660
    private static let wideWidth: CGFloat = 1080
    private static let cardWidth: CGFloat = 340

    private func items(open: [Item], grouped: Bool = true) -> [Item] {
        let chats = Self.waitingChats(app: app)
        let unlinked = workspaces.filter { $0.roster == nil }
        let unreadBoards = !boards.unreadGateways.isEmpty
        let unreadWidgets = !widgets.unreadGateways.isEmpty
        var items: [Item] = [.pending(open.count + chats.count)]
        if feed.hasUncheckedSources { items.append(.uncheckedSources) }
        if unreadBoards { items.append(.unreadBoards) }
        if unreadWidgets { items.append(.unreadWidgets) }
        items += unlinked.map(Item.unlinked)
        if grouped {
            if !open.isEmpty { items.append(.openCards(open)) }
        } else {
            items += open
        }
        if feed.snapshot != nil, boards.hasLoaded, widgets.hasLoaded, open.isEmpty, chats.isEmpty,
           unlinked.isEmpty, !feed.hasUncheckedSources, !unreadBoards, !unreadWidgets {
            items.append(.caughtUp)
        }
        if !chats.isEmpty { items += [.waiting] + chats }
        items.append(.history)
        let now = Date.now
        let history = feed.hubHistory.map { (date: $0.date, item: Item.card($0.row, date: $0.date, pending: false)) }
            + boards.receipts.map { (date: $0.date, item: Item.boardReceipt($0)) }
            + widgets.receipts.map { (date: $0.date, item: Item.widgetReceipt($0)) }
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
        case .openCards(let open):
            // One column on a phone, two or three on an iPad or a Mac window; each card shrinks and
            // fades a little as it scrolls off, and opens its details as it reaches the focus line.
            // Not lazy: a card rebuilt as it scrolls back in would lose what the focus opened and
            // come back at another height, moving the list.
            NeedsYouCardGrid(grid: CardGrid(minimumWidth: Self.cardWidth, spacing: 12)) {
                ForEach(open) { card in
                    openContent(for: card)
                        .environment(\.needsYouFocus, focus)
                        .needsYouScrollCompacting(reduceMotion: reduceMotion)
                }
            }
        case .card, .boardCard, .boardFollowUp, .widgetCard, .phoneChange:
            openContent(for: item)
                .frame(maxWidth: Self.readingWidth, alignment: .leading)
        default:
            listContent(for: item)
                .frame(maxWidth: Self.readingWidth, alignment: .leading)
        }
    }

    /// Moves the focus line once scrolling slows or stops, never during a fast scroll, so cards
    /// don't open and close under the person's finger.
    private func settleFocus(after delay: Duration? = nil) {
        let tracker = focusTracker
        let slow = delay == nil && FocusLine.isSlow(speed: tracker.speed)
        // A slow scroll moves the focus every 80 ms as it goes; anything faster waits until it stops.
        if slow, tracker.settle != nil, tracker.settlesWhileScrolling { return }
        tracker.settle?.cancel()
        tracker.settlesWhileScrolling = slow
        let wait = delay ?? (slow ? .milliseconds(80) : .milliseconds(220))
        tracker.settle = Task {
            try? await Task.sleep(for: wait)
            guard !Task.isCancelled else { return }
            tracker.settle = nil
            applyFocus()
        }
    }

    private func applyFocus() {
        guard let geometry = focusTracker.geometry else { return }
        let offset = geometry.contentOffset.y
        let insets = geometry.contentInsets
        let distanceToEnd = geometry.contentSize.height + insets.bottom - geometry.containerSize.height - offset
        let line = FocusLine.line(containerHeight: geometry.containerSize.height, topInset: insets.top,
                                  bottomInset: insets.bottom, distanceToEnd: distanceToEnd)
        let settled = focusTracker.settledOffset
        // A card resolved or a detail opened moves what's below it without a scroll, so a change in
        // the content's height settles the focus too.
        guard settled != offset || focus?.line != line || focusTracker.settledHeight != geometry.contentSize.height
        else { return }
        focusTracker.settledOffset = offset
        focusTracker.settledHeight = geometry.contentSize.height
        let next = NeedsYouFocus(line: line, visibleTop: insets.top, visibleBottom: geometry.containerSize.height,
                                 scrolledUp: FocusLine.scrolledUp(from: settled, to: offset, distanceToEnd: distanceToEnd),
                                 tick: (focus?.tick ?? 0) + 1)
        withAnimation(reduceMotion ? nil : Theme.cardMotion) { focus = next }
    }

    /// Once the scroll has stopped and what the focus opened has finished moving, closes what
    /// scrolled out of sight above the visible area. It closes without animation, and the next
    /// geometry change moves the scroll up by the height that closed (`keepPlaceAfterClosingAbove`).
    private func closeAbove() {
        let tracker = focusTracker
        tracker.closeAbove?.cancel()
        tracker.closeAbove = Task {
            try? await Task.sleep(for: .milliseconds(450))
            guard !Task.isCancelled, let geometry = tracker.geometry, var next = focus else { return }
            tracker.closeAbove = nil
            tracker.closingAbove = (height: geometry.contentSize.height, offset: geometry.contentOffset.y)
            next.visibleTop = geometry.contentInsets.top
            next.scrolledUp = false
            next.closesAbove = true
            next.tick += 1
            var instant = Transaction()
            instant.disablesAnimations = true
            withTransaction(instant) { focus = next }
            // Nothing closed (or it didn't change the height): stop waiting for it.
            try? await Task.sleep(for: .milliseconds(300))
            tracker.closingAbove = nil
        }
    }

    /// Moves the scroll up by what closed above the visible area, so what's visible stays put.
    private func keepPlaceAfterClosingAbove(_ geometry: ScrollGeometry) -> Bool {
        guard let closing = focusTracker.closingAbove, geometry.contentSize.height != closing.height else { return false }
        focusTracker.closingAbove = nil
        let offset = FocusLine.offsetAfterClosingAbove(offset: closing.offset, heightBefore: closing.height,
                                                       heightAfter: geometry.contentSize.height)
        // The focus already stands where it is; the move isn't the person scrolling back up.
        focusTracker.settledOffset = offset
        focusTracker.settledHeight = geometry.contentSize.height
        var instant = Transaction()
        instant.disablesAnimations = true
        withTransaction(instant) { position.scrollTo(y: offset + geometry.contentInsets.top) }
        return true
    }

    /// A card waiting now.
    @ViewBuilder
    private func openContent(for item: Item) -> some View {
        switch item {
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
        case .boardFollowUp(let followUp):
            NeedsYouBoardFollowUpCard(app: app, followUp: followUp, windowID: router?.windowID)
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("needsYou.boardFollowUp")
        case .widgetCard(let request):
            NeedsYouWidgetCard(app: app, request: request, windowID: router?.windowID)
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("needsYou.widgetPending")
        case .phoneChange(let id):
            #if os(iOS)
            if let change = NeoPhone.shared.waiting.first(where: { $0.id == id }) {
                NeoPhoneChangeCard(change: change, asker: phoneAsker(change), inNeedsYou: true)
                    .accessibilityIdentifier("needsYou.phoneChange")
            }
            #else
            EmptyView()
            #endif
        default:
            EmptyView()
        }
    }

    @ViewBuilder
    private func listContent(for item: Item) -> some View {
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
        case .unreadWidgets:
            let outdated = widgets.unreadGateways.filter(\.outdated).map(\.name).map(VisibleText.of).joined(separator: ", ")
            let failed = widgets.unreadGateways.filter { !$0.outdated }.map(\.name).map(VisibleText.of).joined(separator: ", ")
            let reason = [
                outdated.isEmpty ? nil : String(localized: "The widgets plugin on \(outdated) can't list questions waiting for you: it's the published copy, which the app's own install puts back. Copy Neo's Tools/hermes-app-widgets into each profile's plugins there, restart the gateway, then check again."),
                failed.isEmpty ? nil : String(localized: "Couldn't read widget questions on \(failed). Questions waiting there may be missing."),
            ].compactMap(\.self).joined(separator: " ")
            let status = SetupStatus.unknown(id: "needs-you.widgets", title: String(localized: "Widget questions"), reason: reason)
            SetupNote(status: status, actionTitle: widgets.isChecking ? String(localized: "Checking…") : String(localized: "Check again")) {
                Task { await widgets.refresh(workspaces) }
            }
            .disabled(widgets.isChecking)
            .accessibilityIdentifier("needsYou.unreadWidgets")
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
            if feed.hubHistory.isEmpty, boards.receipts.isEmpty, widgets.receipts.isEmpty {
                Text("No earlier requests yet.")
                    .font(.subheadline)
                    .foregroundStyle(Theme.secondaryText)
            }
        case .day(let day):
            Text(dayTitle(day))
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(Theme.secondaryText)
                .accessibilityAddTraits(.isHeader)
        case .boardReceipt(let receipt):
            NeedsYouBoardReceipt(app: app, receipt: receipt, windowID: router?.windowID)
        case .widgetReceipt(let receipt):
            NeedsYouWidgetReceipt(app: app, receipt: receipt, windowID: router?.windowID)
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
        default:
            EmptyView()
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

/// How the hub is scrolling, kept out of SwiftUI's state so scrolling doesn't redraw it.
@MainActor
private final class NeedsYouFocusTracker {
    var geometry: ScrollGeometry?
    /// Points a second, smoothed over the last few frames.
    var speed: CGFloat = 0
    var settledOffset: CGFloat?
    var settledHeight: CGFloat?
    var settle: Task<Void, Never>?
    var closeAbove: Task<Void, Never>?
    /// The content's height and the offset just before what's above the visible area closed.
    var closingAbove: (height: CGFloat, offset: CGFloat)?
    /// The pending settle is a slow scroll's, which later frames leave to run rather than restart.
    var settlesWhileScrolling = false
    private var lastOffset: CGFloat?
    private var lastTime: ContinuousClock.Instant?

    func observe(_ geometry: ScrollGeometry) {
        self.geometry = geometry
        let now = ContinuousClock.now
        let offset = geometry.contentOffset.y
        if let lastOffset, let lastTime {
            let elapsed = (now - lastTime) / .seconds(1)
            if elapsed > 0 {
                let instant = (offset - lastOffset) / elapsed
                speed = elapsed > 0.1 ? instant : (speed + instant) / 2
            }
        }
        lastOffset = offset
        lastTime = now
    }
}

/// Where Needs You's focus line settled, in the scroll view's coordinates: the line, the top and
/// bottom of the visible area, whether the person scrolled back up since the last settle, whether
/// this settle closes what's out of sight above, and a count that changes on every settle.
struct NeedsYouFocus: Equatable {
    var line: CGFloat
    var visibleTop: CGFloat
    var visibleBottom: CGFloat
    var scrolledUp: Bool
    var closesAbove = false
    var tick: Int
}

extension EnvironmentValues {
    /// Needs You's focus line; nil anywhere else, where a card keeps its own open or closed state.
    @Entry var needsYouFocus: NeedsYouFocus? = nil
    /// The person opened this card with a tap, so all its details show, wherever the line is.
    @Entry var needsYouOpenedByHand = false
}

extension View {
    /// Opens a card or detail when its top scrolls up past the focus line, and closes it once it's
    /// out of sight: below the visible area as the person scrolls back up, or above it once the
    /// scroll stops. A tap still opens or closes it in between. A detail passes `closesAbove: false`:
    /// next to a taller card in its row, closing it would move the rest of its card without
    /// changing the list's height, so the scroll couldn't make up for it. `keepOpen` holds it open while the person is using it.
    func needsYouFollowsFocus(_ expanded: Binding<Bool>, keepOpen: Bool = false, closesAbove: Bool = true) -> some View {
        modifier(NeedsYouFollowsFocus(expanded: expanded, keepOpen: keepOpen, closesAbove: closesAbove))
    }
}

/// Where a card or detail last stood with the focus line, kept out of SwiftUI's state.
@MainActor
private final class NeedsYouFocusPlace {
    var top: CGFloat?
    var bottom: CGFloat?
    var reached: Bool?
}

private struct NeedsYouFollowsFocus: ViewModifier {
    @Binding var expanded: Bool
    let keepOpen: Bool
    let closesAbove: Bool

    @Environment(\.needsYouFocus) private var focus
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var place = NeedsYouFocusPlace()

    func body(content: Content) -> some View {
        content
            .onGeometryChange(for: ClosedRange<CGFloat>.self) {
                let frame = $0.frame(in: .scrollView)
                return frame.minY...max(frame.minY, frame.maxY)
            } action: { span in
                let first = place.top == nil
                place.top = span.lowerBound
                place.bottom = span.upperBound
                // A card that appears mid-scroll takes its place right away; after that it waits for the focus to settle.
                if first, let focus { follow(focus, top: span.lowerBound) }
            }
            .onChange(of: focus) { _, focus in
                if let focus, let top = place.top { follow(focus, top: top) }
            }
    }

    private func follow(_ focus: NeedsYouFocus, top: CGFloat) {
        if focus.closesAbove {
            // Out of sight, so it closes at once; the hub moves the scroll by what closed.
            guard closesAbove, expanded, !keepOpen, let bottom = place.bottom,
                  FocusLine.collapsesAbove(bottom: bottom, visibleTop: focus.visibleTop) else { return }
            expanded = false
            return
        }
        let collapse = FocusLine.collapses(top: top, visibleBottom: focus.visibleBottom, scrolledUp: focus.scrolledUp)
        let open = FocusLine.isOpen(expanded, wasReached: place.reached, top: top, line: focus.line,
                                    collapseBelow: collapse)
        place.reached = top <= focus.line
        guard open != expanded, open || !keepOpen else { return }
        withAnimation(reduceMotion ? nil : Theme.cardMotion) { expanded = open }
    }
}

/// One detail inside a Needs You card (its outcome, question or a row of its tree) that opens as it
/// reaches the focus line, on its own, the way the card does. Anywhere else it shows as `outside`.
struct NeedsYouFocusDetail<Content: View>: View {
    var outside = false
    @ViewBuilder let content: (Bool) -> Content

    @Environment(\.needsYouFocus) private var focus
    @Environment(\.needsYouOpenedByHand) private var openedByHand
    @State private var open = true

    var body: some View {
        content(focus == nil ? outside : open || openedByHand)
            .needsYouFollowsFocus($open, closesAbove: false)
    }
}

private extension View {
    /// Shrinks and fades a card a little as it scrolls toward an edge, unless Reduce Motion is on.
    func needsYouScrollCompacting(reduceMotion: Bool) -> some View {
        scrollTransition(.interactive, axis: .vertical) { [reduceMotion] content, phase in
            content
                .scaleEffect(reduceMotion || phase.isIdentity ? 1 : 0.94, anchor: phase.value < 0 ? .bottom : .top)
                .opacity(phase.isIdentity ? 1 : 0.65)
        }
    }
}

/// The open cards' grid (`CardGrid`).
private nonisolated struct NeedsYouCardGrid: Layout {
    let grid: CardGrid

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        layout(proposal.width, subviews).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        // At the proposed width, as `sizeThatFits` measured, not the bounds rounded to pixels.
        for (subview, frame) in zip(subviews, layout(proposal.width ?? bounds.width, subviews).frames) {
            subview.place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY),
                          proposal: ProposedViewSize(width: frame.width, height: nil))
        }
    }

    private func layout(_ width: CGFloat?, _ subviews: Subviews) -> (frames: [CGRect], size: CGSize) {
        grid.frames(width: width ?? grid.minimumWidth, count: subviews.count) { index, column in
            subviews[index].sizeThatFits(ProposedViewSize(width: column, height: nil)).height
        }
    }
}
