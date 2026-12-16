import Foundation
import HermesKit
import Observation
import os

/// Tasks for one gateway (`docs/neo-tasks.md`): reads what each Bot already has (its routines and
/// their runs, its recent sessions, the Board's cards) and keeps it while the app runs. Nothing is
/// stored on the device; the rows are built again from these reads and the live activity lines
/// each time the screen draws (`TaskFeedBuilder`). Titles, replies and questions are never logged.
@MainActor
@Observable
final class TaskFeedModel {
    /// What couldn't be read on the last check, by Bot, for the screen's coverage line (§7).
    typealias Gap = TaskFeedCoverage.Gap

    private(set) var hasLoaded = false
    private(set) var routines: [String: [BotRoutine]] = [:]
    private(set) var runs: [String: [CronRun]] = [:]
    private(set) var sessions: [String: [HermesSession]] = [:]
    private(set) var cards: [TaskFeedBuilder.Card] = []
    /// What each run said last, by session id: "" for a run read with nothing to say.
    private(set) var replies: [String: String] = [:]
    /// Artifacts, files, media and links scanned from each run's transcript, by session id.
    private(set) var artifacts: [String: [LibraryEntry]] = [:]
    /// Skills created during each run, by session id.
    private(set) var createdSkills: [String: [String]] = [:]
    /// What each Bot's runs did with their results and who set its routines, by profile name, from the box's
    /// harness route (§3). Empty on a box without it: the rows read as before.
    private(set) var deliveries: [String: CronDeliveries] = [:]
    private(set) var gaps: Set<Gap> = []
    private(set) var isChecking = false
    /// The chips' choice: one Bot, or nil for every Bot.
    var chosenBot: String?
    /// Run details read so far, by session id, and the ones that couldn't be read.
    private(set) var details: [String: TaskFeedDetail] = [:]
    private(set) var unreadableDetails: Set<String> = []
    /// Script-only runs' whole output read so far, by run id (§4a); a run whose doc couldn't be read
    /// (refused, gone, nothing to show) keeps its preview and isn't asked again while the app runs.
    private(set) var outputs: [String: ScriptRunDoc.Shown] = [:]
    private(set) var previewOnlyOutputs: Set<String> = []

    @ObservationIgnored private weak var workspace: BotWorkspace?
    @ObservationIgnored private var loop: Task<Void, Never>?
    /// Screens showing the feed now (`start` / `stop`).
    @ObservationIgnored private var viewers = 0
    @ObservationIgnored private var reading: Task<Void, Never>?
    @ObservationIgnored private var needsRefresh = false
    @ObservationIgnored private var unreadableReplies: Set<String> = []
    /// Sessions whose detail/artifacts were cached while still live, so they rescan once finished.
    @ObservationIgnored private var liveDetailSessions: Set<String> = []
    private nonisolated static let log = Logger(subsystem: "co.caffeinatedcode.hermes", category: "task-feed")

    // Bounds per refresh (§5).
    static let maxBots = 12
    static let sessionsPerBot = 30
    static let maxRunReads = 8
    static let runsPerRoutine = 5
    static let maxBoards = 6
    static let maxReplyReads = 8
    /// Ledger runs per Bot: more than the feed's runs reads (8 routines, 5 runs each) ever pair with.
    static let deliveriesPerBot = 100
    static let refreshInterval: Duration = .seconds(30)

    init(workspace: BotWorkspace) {
        self.workspace = workspace
    }

    // MARK: On screen

    /// The screen appeared: read now, then every 30 s while it's there, and keep the activity lines
    /// polled so live rows move even when the chat list isn't on screen (`LiveActivity`).
    func start() {
        // Each screen showing the feed starts and stops it. When a slot comes to front its stack is
        // built again, so the new screen appears before the old one disappears: counting them keeps
        // that late stop from ending the loop under the screen on show.
        viewers += 1
        guard loop == nil else { return }
        workspace?.activity.listAppeared()
        loop = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                do { try await Task.sleep(for: Self.refreshInterval) } catch { return }
            }
        }
    }

    func stop() {
        viewers = max(0, viewers - 1)
        guard viewers == 0, let loop else { return }
        loop.cancel()
        self.loop = nil
        workspace?.activity.listDisappeared()
    }

    /// The gateway is going away.
    func tearDown() {
        viewers = 1
        stop()
        reading?.cancel()
        reading = nil
    }

    /// Reads everything again. A call during a read waits for one more read, so its caller sees
    /// rows at least as new as its call (as `NeedsYouBoardFeed.refresh` does).
    func refresh() async {
        if let reading {
            needsRefresh = true
            await reading.value
            return
        }
        let task = Task { [weak self] in
            guard let self else { return }
            repeat {
                needsRefresh = false
                await read()
            } while needsRefresh && !Task.isCancelled
        }
        reading = task
        isChecking = true
        await task.value
        if reading == task {
            reading = nil
            isChecking = false
        }
    }

    // MARK: Rows

    /// The Bots the chips offer: the roster's shown Bots, at most 12.
    var bots: [BotProfile] {
        Array((workspace?.roster?.visibleBots ?? []).prefix(Self.maxBots))
    }

    /// The gaps the chips' choice concerns, in order (§7).
    var shownGaps: [Gap] {
        TaskFeedCoverage.shown(gaps, bots: shownBots)
    }

    private var shownBots: [String] {
        let names = bots.map(\.name)
        guard let chosenBot, names.contains(chosenBot) else { return names }
        return [chosenBot]
    }

    /// The rows for the chosen Bots, with the live lines as they are now.
    func entries(app: AppModel, now: Date = .now, calendar: Calendar = .current) -> [TaskFeedEntry] {
        guard let workspace else { return [] }
        let shown = shownBots
        return TaskFeedBuilder.entries(
            bots: shown, routines: routines, runs: runs, sessions: sessions, cards: cards,
            ledger: app.needsYou.snapshot?.open ?? [],
            boardRequests: app.needsYouBoard.requests.filter { $0.id.gateway == workspace.id },
            live: liveChats(for: shown, in: workspace), replies: replies, deliveries: deliveries,
            artifacts: artifacts, skills: createdSkills, now: now, calendar: calendar)
    }

    var nextWake: NextWake? {
        let bots = shownBots
        let selfSet = Set(bots.flatMap { bot in (deliveries[bot]?.jobs ?? [:]).filter(\.value.setByBot).keys })
        return NextWake.pick(routines: bots.flatMap { bot in (routines[bot] ?? []).map { (bot: bot, routine: $0) } },
                             setByBot: selfSet, now: .now)
    }

    /// Each shown Bot's own work with something going on now, as the activity lines follow it: a run
    /// or a helper, never a chat (`TaskFeedSource`), so a Bot Chat or a Discord channel at work adds
    /// no row. To-dos and helpers come only from a session that is loaded (`loadedConversation`'s key).
    private func liveChats(for bots: [String], in workspace: BotWorkspace) -> [TaskFeedBuilder.LiveChat] {
        let lines = workspace.activity.lines
        let attached = Dictionary(workspace.attachedConversations, uniquingKeysWith: { first, _ in first })
        var chats: [TaskFeedBuilder.LiveChat] = []
        for bot in bots {
            for session in sessions[bot] ?? [] where TaskFeedSource.isBotWork(session) {
                guard let line = lines[session.id], line.isLive else { continue }
                let conversation = attached[session.id]
                chats.append(.init(bot: bot, key: session.id, sessionID: session.id, line: line,
                                   todos: conversation.flatMap(Self.todos), helpers: conversation.map(Self.helperCount)))
            }
        }
        return chats
    }

    private static func todos(_ conversation: ConversationModel) -> ActivityLine.PlanProgress? {
        let plan = conversation.livePlan
        guard !plan.isEmpty else { return nil }
        return .init(done: plan.filter { $0.status == .completed }.count, total: plan.count)
    }

    private static func helperCount(_ conversation: ConversationModel) -> Int {
        conversation.helpers.tracker.orderedTeams.reduce(0) { $0 + $1.runningCount }
    }

    /// The loaded chat behind a live row, for its detail's to-dos and helpers.
    func loadedConversation(for entry: TaskFeedEntry) -> ConversationModel? {
        guard let key = entry.liveKey else { return nil }
        return workspace?.attachedConversations.first { $0.0 == key }?.1
    }

    // MARK: Reading

    private func read() async {
        guard let workspace, let roster = workspace.roster else {
            hasLoaded = true
            return
        }
        // Still connecting: the screen keeps its skeleton and this read waits for Bot Mode to answer.
        // (Returning here left the skeleton until the next 30 s tick when the screen wasn't on
        // show at the moment the roster connected.)
        if !roster.isConnected {
            guard await roster.untilConnected() else { return }
        }
        // Needs You's requests, for the rows' "Asked you" lines.
        async let ledger: Void = Self.refreshLedger(workspace.app)
        let client = roster.backendClient
        let now = Date.now
        let since = TaskFeedSections.windowStart(now: now, calendar: .current)
        var gaps: Set<Gap> = []
        // Bots the gateway refused as not served (`ProfileServing`): their routines don't fire and
        // their reads are no gap (§7).
        var unserved: Set<String> = []
        var routines: [String: [BotRoutine]] = [:]
        var sessions: [String: [HermesSession]] = [:]
        var deliveries: [String: CronDeliveries] = [:]
        for bot in bots.map(\.name) {
            async let listed = Self.recentSessions(client, profile: bot)
            // One call per Bot; a box without the route answers 404 and the rows read as before (§3).
            async let delivered = client.cronDeliveries(bot: bot, since: since, limit: Self.deliveriesPerBot)
            do {
                routines[bot] = try await roster.routines(for: bot)
            } catch is CancellationError {
                return
            } catch let error where ProfileServing.isUnserved(error) {
                unserved.insert(bot)
            } catch {
                Self.log.notice("routines: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
                routines[bot] = self.routines[bot]
                gaps.insert(Gap(.routines, bot: bot))
            }
            if let rows = await listed {
                sessions[bot] = rows
            } else if !unserved.contains(bot) {
                sessions[bot] = self.sessions[bot]
                gaps.insert(Gap(.sessions, bot: bot))
            }
            switch await delivered {
            case .read(let read): deliveries[bot] = read
            case .notInstalled: break
            case .failed: deliveries[bot] = self.deliveries[bot]
            }
            guard !Task.isCancelled else { return }
        }
        var runs = self.runs
        for (bot, routine) in Self.routinesToRead(routines, now: now, since: since) {
            do {
                runs[routine.id] = try await roster.cronRuns(jobID: routine.id, profile: bot, limit: Self.runsPerRoutine)
            } catch is CancellationError {
                return
            } catch {
                Self.log.notice("runs: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
                gaps.insert(Gap(.routines, bot: bot))
            }
        }
        let cards = await Self.cards(on: roster.boardClient)
        guard !Task.isCancelled else { return }
        if cards == nil { gaps.insert(Gap(.board, bot: nil)) }
        self.routines = routines
        self.sessions = sessions
        self.deliveries = deliveries
        self.runs = runs
        self.cards = cards ?? self.cards
        self.gaps = gaps
        await readReplies(roster: roster)
        await ledger
        hasLoaded = true
    }

    /// Routines whose runs are worth reading: one that ran since yesterday, or is due (it may be
    /// running now), newest first, at most 8 (§5).
    static func routinesToRead(_ routines: [String: [BotRoutine]], now: Date, since: Date) -> [(String, BotRoutine)] {
        routines.flatMap { bot, list in list.map { (bot, $0) } }
            .filter { _, routine in
                (routine.lastRunAt ?? .distantPast) >= since || (!routine.isPaused && (routine.nextRunAt ?? .distantFuture) <= now)
            }
            .sorted { ($0.1.lastRunAt ?? now) > ($1.1.lastRunAt ?? now) }
            .prefix(maxRunReads)
            .map { $0 }
    }

    private static func refreshLedger(_ app: AppModel?) async {
        await app?.refreshLedger()
    }

    private nonisolated static func recentSessions(_ client: BackendClient, profile: String) async -> [HermesSession]? {
        do {
            return try await client.recentSessions(limit: sessionsPerBot, profile: profile)
        } catch {
            log.notice("sessions: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
            return nil
        }
    }

    /// Every board's cards, at most 6 boards and no card details. No kanban plugin reads as no
    /// cards (Setup shows the Board's state); nil when a board couldn't be read.
    private nonisolated static func cards(on client: BackendClient) async -> [TaskFeedBuilder.Card]? {
        do {
            var cards: [TaskFeedBuilder.Card] = []
            for board in try await client.boards().prefix(maxBoards) {
                let snapshot = try await client.board(board.slug)
                cards += snapshot.lanes.flatMap(\.cards).map { .init(board: board.slug, projectID: board.projectID, card: $0) }
            }
            return cards
        } catch BackendClient.Failure.http(404, _) {
            return []
        } catch {
            log.notice("board: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
            return nil
        }
    }

    /// What finished runs said and produced, read from their chats as Past runs does: at most 8 new
    /// runs a refresh, each read once (§3).
    private func readReplies(roster: BotRoster) async {
        let wanted = TaskFeedBuilder.entries(
            bots: bots.map(\.name), routines: routines, runs: runs, sessions: sessions, cards: [], ledger: [],
            boardRequests: [], live: [], replies: replies, deliveries: deliveries,
            artifacts: artifacts, skills: createdSkills, now: .now, calendar: .current)
            .filter { entry in
                guard !entry.isLive, let id = entry.sessionID else { return false }
                let needsReply: Bool = if case .routine = entry.wake, entry.outcome == .none || entry.outcome == .sent(nil) {
                    replies[id] == nil
                } else {
                    false
                }
                let needsScan = artifacts[id] == nil || liveDetailSessions.contains(id)
                return (needsReply || needsScan) && !unreadableReplies.contains(id)
            }
            .prefix(Self.maxReplyReads)
        for entry in wanted {
            guard let id = entry.sessionID else { continue }
            let profile = entry.profile ?? entry.bot
            do {
                let transcript = try await roster.transcript(storedSessionID: id, profile: profile)
                if replies[id] == nil {
                    replies[id] = ScheduledRuns.reply(in: transcript) ?? ""
                }
                let detail = TaskFeedDetail(transcript: transcript, profile: profile, chatTitle: entry.title)
                artifacts[id] = detail.artifacts
                if !detail.createdSkills.isEmpty || createdSkills[id] == nil || liveDetailSessions.contains(id) {
                    createdSkills[id] = detail.createdSkills
                }
                liveDetailSessions.remove(id)
            } catch is CancellationError {
                return
            } catch {
                unreadableReplies.insert(id)
            }
        }
    }

    /// A run's detail from its stored chat (§4), read once after the run finishes (or immediately on explicit refresh).
    func loadDetail(_ entry: TaskFeedEntry, force: Bool = false) async {
        guard let id = entry.sessionID,
              force || details[id] == nil || (!entry.isLive && liveDetailSessions.contains(id)),
              let roster = workspace?.roster else { return }
        let profile = entry.profile ?? entry.bot
        do {
            let transcript = try await roster.transcript(storedSessionID: id, profile: profile)
            let detail = TaskFeedDetail(transcript: transcript, profile: profile, chatTitle: entry.title)
            details[id] = detail
            artifacts[id] = detail.artifacts
            createdSkills[id] = detail.createdSkills
            if entry.isLive {
                liveDetailSessions.insert(id)
            } else {
                liveDetailSessions.remove(id)
            }
            unreadableDetails.remove(id)
        } catch {
            unreadableDetails.insert(id)
        }
    }

    /// Reads a script-only run's whole output doc through Hermes's file preview (`ScriptRunDoc`, §4a).
    /// Any refusal leaves the run on the runs list's preview; only the domain and code are logged.
    func loadOutput(_ entry: TaskFeedEntry) async {
        guard entry.isScriptOnly, let id = entry.outputID, let job = entry.routineID,
              outputs[id] == nil, !previewOnlyOutputs.contains(id), let roster = workspace?.roster else { return }
        do {
            if let shown = try await roster.backendClient.scriptRunDoc(outputID: id, jobID: job, profile: entry.profile ?? entry.bot) {
                outputs[id] = shown
            } else {
                previewOnlyOutputs.insert(id)
            }
        } catch {
            // Left before the read finished: the next visit asks again.
            if Task.isCancelled || error is CancellationError { return }
            Self.log.notice("output doc: \((error as NSError).domain, privacy: .public) \((error as NSError).code, privacy: .public)")
            previewOnlyOutputs.insert(id)
        }
    }

    // MARK: Opening

    /// Opens a run's chat: the Bot's own Bot Chat by the Bot's name, any other in Chats, read in the
    /// profile that keeps it (`NeedsYouFeed.openChat`'s rule).
    /// On iPhone the chat opens in slot 1's stack, over the list; Tasks keeps its pages (the run's
    /// detail, Routines, Past runs) for the next tap on its slot (§4).
    func openChat(_ session: String, profile: String, title: String?) {
        workspace?.openProfileChat(session, profile: profile, title: title)
    }

    /// Opens a file, picture or video produced by a run in that run's chat Inspector.
    func openFile(path: String, sessionID: String, profile: String, title: String?) {
        openChat(sessionID, profile: profile, title: title)
        // A web picture or video isn't a gateway file; its chat shows it.
        guard !path.contains("://") else { return }
        let file = ReplyFile(path: path)
        // A relative path is in the chat's working folder, as Hermes resolves it.
        guard let conversation = selectedConversation, conversation.inspector.gatewayPath(of: file) != nil else { return }
        // Opened from a list, the file is what the person came for, so the iPhone sheet opens at full height.
        if !conversation.inspector.isPresented { conversation.inspector.opensLargeOnce = true }
        conversation.inspector.openReplyFile(file)
    }

    private var selectedConversation: ConversationModel? {
        guard let workspace else { return nil }
        switch workspace.selection {
        case .session(let key): return workspace.conversation(forKey: key)
        case .bot(let name): return workspace.roster?.conversation(for: name)
        default: return nil
        }
    }

    func openCard(_ card: TaskFeedEntry.CardRef) {
        guard let workspace else { return }
        workspace.openCard(card.id, board: card.board, projectID: card.projectID)
    }

    func openNeedsYou() {
        guard let workspace else { return }
        workspace.pick(.needsYou)
    }

    func openRoutine(_ entry: TaskFeedEntry) {
        guard let roster = workspace?.roster else { return }
        roster.routinesFocus = entry.title
        roster.routinesBot = entry.bot
    }

    /// Reads a stored session's transcript so Needs You's Earlier cards can show the same
    /// nested produced items when expanded. Also ensures Board cards are loaded if Tasks hasn't
    /// been opened yet in this session.
    func loadSessionArtifacts(sessionID: String, profile: String?, title: String?) async {
        guard let roster = workspace?.roster else { return }
        if !hasLoaded && cards.isEmpty {
            await refresh()
        }
        let resolvedProfile = profile ?? workspace?.bot.profileName ?? "default"
        do {
            let transcript = try await roster.transcript(storedSessionID: sessionID, profile: resolvedProfile)
            let detail = TaskFeedDetail(transcript: transcript, profile: resolvedProfile, chatTitle: title ?? "")
            artifacts[sessionID] = detail.artifacts
            if !detail.createdSkills.isEmpty || createdSkills[sessionID] == nil {
                createdSkills[sessionID] = detail.createdSkills
            }
            unreadableDetails.remove(sessionID)
        } catch {
            unreadableDetails.insert(sessionID)
        }
    }

    /// Nested artifacts, files, links, spawned Board cards, and learned skills linked to one session.
    func children(forSession sessionID: String) -> [TaskFeedEntry.Child] {
        var result: [TaskFeedEntry.Child] = []
        var seen = Set<String>()
        func add(_ child: TaskFeedEntry.Child) {
            if seen.insert(child.id).inserted { result.append(child) }
        }
        for item in artifacts[sessionID] ?? [] {
            guard !item.fromPerson else { continue }
            switch item.kind {
            case .artifact:
                add(.init(id: "artifact:\(item.ref)", title: item.title,
                          kind: .artifact(format: item.format, ref: item.ref, versions: item.versions)))
            case .file:
                add(.init(id: "file:\(item.ref)", title: item.title,
                          kind: .file(format: item.format, path: item.ref, media: nil)))
            case .picture:
                add(.init(id: "media:\(item.ref)", title: item.title,
                          kind: .file(format: item.format, path: item.ref, media: .picture)))
            case .video:
                add(.init(id: "media:\(item.ref)", title: item.title,
                          kind: .file(format: item.format, path: item.ref, media: .video)))
            case .link:
                add(.init(id: "link:\(item.ref)", title: item.title,
                          kind: .link(host: item.format, url: item.ref)))
            }
        }
        for placed in cards where placed.card.sessionID == sessionID {
            let ref = TaskFeedEntry.CardRef(board: placed.board, id: placed.card.id, projectID: placed.projectID)
            add(.init(id: "card:\(placed.board):\(placed.card.id)", title: placed.card.title,
                      kind: .card(ref, column: placed.card.column)))
        }
        for skill in createdSkills[sessionID] ?? [] {
            add(.init(id: "skill:\(skill)", title: skill, kind: .skill(name: skill)))
        }
        return result
    }

    /// Routes a tap on a nested child card outside Tasks (e.g., from an expanded Needs You Earlier card),
    /// switching the window to this gateway first when it belongs to another gateway.
    func openChild(
        _ child: TaskFeedEntry.Child,
        sessionID: String?,
        profile: String?,
        title: String?,
        app: AppModel,
        windowID: UUID?,
        openURL: (URL) -> Void
    ) {
        let resolvedProfile = profile ?? workspace?.bot.profileName ?? "default"
        func selectGateway() {
            if let workspace { app.select(workspace.id, in: windowID) }
        }
        switch child.kind {
        case .file(_, let path, _):
            if let sessionID {
                selectGateway()
                openFile(path: path, sessionID: sessionID, profile: resolvedProfile, title: title)
            }
        case .artifact, .output, .skill:
            if let sessionID {
                selectGateway()
                openChat(sessionID, profile: resolvedProfile, title: title)
            }
        case .link(_, let raw):
            if let url = URL(string: raw), WebLink.isWeb(url) { openURL(url) }
        case .helper(let helperSession, _):
            selectGateway()
            openChat(helperSession, profile: resolvedProfile, title: child.title)
        case .card(let ref, _):
            selectGateway()
            openCard(ref)
        }
    }
}

extension AppModel {
    /// The gateway's Tasks, kept while the app runs (`docs/neo-tasks.md`).
    func taskFeed(for workspace: BotWorkspace) -> TaskFeedModel {
        if let feed = neo.taskFeeds[workspace.id] { return feed }
        let feed = TaskFeedModel(workspace: workspace)
        neo.taskFeeds[workspace.id] = feed
        return feed
    }
}
