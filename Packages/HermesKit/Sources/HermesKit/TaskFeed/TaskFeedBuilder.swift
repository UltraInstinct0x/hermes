import Foundation

/// Builds the feed's rows from what the app has read (`docs/neo-tasks.md` §2). Pure: the model
/// reads, this decides what each read means, so the rules are tested here.
///
/// - Routine runs come from each listed routine's runs; a run with nothing in it stays out, as in
///   Past runs (`ScheduledRuns.shown`).
/// - A `cron` session no listed run claims is a run of a routine the gateway no longer lists (a
///   one-time routine is removed after its run).
/// - Other sessions show by where they started (Telegram, Webhook…), once, at the start of their
///   lineage. Scheduled runs, helpers, the Board's workers and this app's own chats don't: the run,
///   the run that started the helper, the card and the live chat line stand for them.
/// - Board cards assigned to a shown Bot show while running, or when started or finished in the
///   window.
/// - Live chat turns come from the activity lines, under Now only.
/// - A routine run's outcome follows the box's delivery record when it has one (`CronDeliveries`, §3).
public enum TaskFeedBuilder {
    /// A card read from one of the gateway's boards.
    public struct Card: Hashable, Sendable {
        public var board: String
        public var projectID: String?
        public var card: BoardCard

        public init(board: String, projectID: String?, card: BoardCard) {
            self.board = board
            self.projectID = projectID
            self.card = card
        }
    }

    /// A chat with something going on now, as its activity line says (`LiveActivity`).
    public struct LiveChat: Hashable, Sendable {
        public var bot: String
        /// Its activity key: `bot:<name>` for a Bot Chat.
        public var key: String
        public var title: String
        /// Its stored chat, when known, so a session row it matches takes the line instead.
        public var sessionID: String?
        public var line: ActivityLine
        /// To-dos done of total, only when the chat is loaded.
        public var todos: ActivityLine.PlanProgress?
        /// Helpers out working, only when the chat is loaded.
        public var helpers: Int?

        public init(bot: String, key: String, title: String, sessionID: String?, line: ActivityLine,
                    todos: ActivityLine.PlanProgress? = nil, helpers: Int? = nil) {
            self.bot = bot
            self.key = key
            self.title = title
            self.sessionID = sessionID
            self.line = line
            self.todos = todos
            self.helpers = helpers
        }
    }

    /// Hermes counts a session active while it hasn't ended and moved in the last 5 minutes
    /// (`_is_active`, `hermes_cli/web_routers/cron.py` and `sessions.py`).
    static let activeWindow: TimeInterval = 300

    /// Sources that never get a row of their own.
    static let coveredSources: Set<String> = ["subagent", "kanban"]

    /// - Parameters:
    ///   - bots: the Bots shown (the chips' choice), in order.
    ///   - routines: each Bot's routines, by profile name.
    ///   - runs: each routine's recent runs, by routine id.
    ///   - sessions: each Bot's recent sessions, by profile name.
    ///   - ledger: open requests (`app.needsYou`), matched to runs by session id.
    ///   - boardRequests: this gateway's cards waiting for an answer, matched by card id.
    ///   - replies: what each run said last, by session id; an empty string for a run read with no reply.
    ///   - deliveries: what each Bot's runs did with their results, by profile name, where the box says.
    public static func entries(
        bots: [String], routines: [String: [BotRoutine]], runs: [String: [CronRun]],
        sessions: [String: [HermesSession]], cards: [Card], ledger: [LedgerRow], boardRequests: [BoardRequest],
        live: [LiveChat], replies: [String: String], deliveries: [String: CronDeliveries] = [:], now: Date,
        calendar: Calendar
    ) -> [TaskFeedEntry] {
        let since = TaskFeedSections.windowStart(now: now, calendar: calendar)
        let shown = Set(bots)
        var entries: [TaskFeedEntry] = []
        for bot in bots {
            entries += botEntries(bot, routines: routines[bot] ?? [], runs: runs, sessions: sessions[bot] ?? [],
                                  replies: replies, deliveries: deliveries[bot] ?? .init(), now: now, since: since)
        }
        entries += cards.compactMap { card in
            guard let assignee = card.card.assignee, shown.contains(assignee) else { return nil }
            let asking = boardRequests.first { $0.id.card == card.card.id && $0.id.board == card.board }
            return cardEntry(card, bot: assignee, askedAt: asking.map { $0.askedAt ?? now }, since: since)
        }
        apply(live.filter { shown.contains($0.bot) && $0.line.isLive }, to: &entries)
        askedLines(ledger: ledger, boardRequests: boardRequests, into: &entries)
        var seen = Set<String>()
        return entries.filter { seen.insert($0.id).inserted }
            .sorted { ($0.startedAt ?? .distantPast) > ($1.startedAt ?? .distantPast) }
    }

    // MARK: One Bot

    private static func botEntries(_ bot: String, routines: [BotRoutine], runs: [String: [CronRun]],
                                   sessions: [HermesSession], replies: [String: String], deliveries: CronDeliveries,
                                   now: Date, since: Date) -> [TaskFeedEntry] {
        let rows = Dictionary(sessions.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        var entries: [TaskFeedEntry] = []
        var claimed = Set<String>()
        for routine in routines {
            for run in runs[routine.id] ?? [] {
                if let id = run.sessionID { claimed.insert(id) }
                let isLive = isLive(run, row: run.sessionID.flatMap { rows[$0] }, now: now)
                guard isLive || (!run.isEmpty && (run.startedAt ?? .distantPast) >= since) else { continue }
                let key = run.sessionID ?? run.outputID ?? "\(Int(run.startedAt?.timeIntervalSince1970 ?? 0))"
                var entry = TaskFeedEntry(
                    id: "run:\(routine.id):\(key)", bot: bot,
                    wake: .routine(oneTime: routine.isOneTime,
                                   selfSet: routine.isSelfSetFollowUp(setByBot: deliveries.setByBot(routine.id))),
                    title: routine.title, startedAt: run.startedAt, endedAt: run.endedAt,
                    sessionID: run.sessionID, profile: run.profile ?? bot, routineID: routine.id,
                    nextRunAt: routine.isPaused ? nil : routine.nextRunAt)
                // A script-only run has no chat to read: what it printed stands for the reply (§4a).
                if run.isScriptOnly {
                    entry.isScriptOnly = true
                    entry.output = run.summary
                }
                let reply = run.isScriptOnly ? run.summary : run.sessionID.flatMap { replies[$0] }
                let delivery = deliveries.run(sessionIDs: run.sessionID.map { [$0] } ?? [], jobID: routine.id,
                                              startedAt: run.startedAt)
                entry.outcome = isLive ? .working(String(localized: "Running"), detail: nil)
                    : run.failed ? .failed(run.error ?? String(localized: "The run stopped with an error."))
                    : outcome(delivery, job: deliveries.jobs[routine.id], reply: reply)
                entries.append(entry)
            }
        }
        var members: [String: Int] = [:]
        for (index, entry) in entries.enumerated() {
            if let id = entry.sessionID { members[id] = index }
        }
        var helpers: [HermesSession] = []
        // Hermes names a routine's run `cron_<job id>_<time>` (`cron/scheduler.py`): a run of a listed
        // routine whose runs weren't read (older, or past the read bound) isn't a removed routine's.
        let listed = routines.map { "cron_\($0.id)_" }
        let unclaimed = sessions.filter { session in
            !claimed.contains(session.id) && !listed.contains { session.id.hasPrefix($0) }
        }
        for lineage in lineages(unclaimed) {
            let root = lineage[0], tip = lineage[lineage.count - 1]
            let source = root.source?.lowercased() ?? ""
            if source == "subagent" {
                helpers.append(contentsOf: lineage)
                continue
            }
            guard !coveredSources.contains(source), root.origin != .thisApp,
                  let started = root.startedAt else { continue }
            let isLive = lineage.contains { isLive($0, now: now) }
            guard isLive || started >= since else { continue }
            var entry = TaskFeedEntry(id: "session:\(root.stableID)", bot: bot, wake: WakeReason(source: source),
                                      title: VisibleTitle.of(tip), startedAt: started, endedAt: tip.endedAt,
                                      sessionID: tip.id, profile: bot)
            if root.origin == .scheduled {
                // A run of a routine the gateway no longer lists: what it said is its outcome.
                guard !lineage.allSatisfy(\.isEmptyScheduledRun) else { continue }
                // Hermes's list preview is the last message, here the run's reply: not a title.
                entry.title = tip.hasRealTitle ? tip.displayTitle : String(localized: "A removed routine")
                let job = legacyRunJob(root.id)
                let delivery = deliveries.run(sessionIDs: lineage.map(\.id), jobID: job, startedAt: root.startedAt)
                entry.outcome = isLive ? .working(String(localized: "Running"), detail: nil)
                    : outcome(delivery, job: job.flatMap { deliveries.jobs[$0] }, reply: replies[tip.id])
            } else if isLive {
                entry.outcome = .working(String(localized: "Working"), detail: nil)
            }
            for member in lineage { members[member.id] = entries.count }
            entries.append(entry)
        }
        // Helper runs fold under the run that started them (`sessions.show_subagents` lists them).
        for helper in helpers {
            guard let parent = helper.parentSessionID, let index = members[parent] else { continue }
            entries[index].helpers.append(.init(sessionID: helper.id, title: VisibleTitle.of(helper),
                                                isLive: isLive(helper, now: now)))
        }
        return entries
    }

    /// Sessions grouped by compression lineage, root first: a session whose parent is in the list
    /// and started where it did (not a helper, which keeps `subagent`) continues that chat.
    static func lineages(_ sessions: [HermesSession]) -> [[HermesSession]] {
        let byID = Dictionary(sessions.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        func root(of session: HermesSession) -> String {
            var current = session
            var hops = 0
            while let parent = current.parentSessionID, let next = byID[parent], next.source == current.source,
                  current.source != "subagent", hops < 50 {
                current = next
                hops += 1
            }
            return current.lineageRootID ?? current.id
        }
        var order: [String] = []
        var groups: [String: [HermesSession]] = [:]
        for session in sessions {
            let key = root(of: session)
            if groups[key] == nil { order.append(key) }
            groups[key, default: []].append(session)
        }
        return order.compactMap { key in
            groups[key]?.sorted { ($0.startedAt ?? .distantPast) < ($1.startedAt ?? .distantPast) }
        }
    }

    // MARK: Cards

    /// A card shows while it runs, when it started or finished since yesterday, and while it waits for
    /// the person's answer (at the time it asked), however long ago it started.
    private static func cardEntry(_ item: Card, bot: String, askedAt: Date?, since: Date) -> TaskFeedEntry? {
        let card = item.card
        let running = card.column == "running"
        var started = card.currentRunStartedAt ?? card.startedAt
        let finished = card.column == "done" ? card.completedAt : nil
        if let askedAt, (started ?? .distantPast) < since { started = askedAt }
        guard running || (started ?? .distantPast) >= since || (finished ?? .distantPast) >= since else { return nil }
        var entry = TaskFeedEntry(id: "card:\(item.board):\(card.id)", bot: bot, wake: .card, title: card.title,
                                  startedAt: finished ?? started ?? card.createdAt, endedAt: finished,
                                  card: .init(board: item.board, id: card.id, projectID: item.projectID ?? card.projectID))
        switch card.column {
        case "running":
            // Progress counts the cards it was split into, not its to-dos.
            let detail = card.progress.map { String(localized: "\($0.done) of \($0.total) cards") }
            entry.outcome = .working(String(localized: "Working"), detail: detail)
        case "done": entry.outcome = .cardDone(card.latestSummary)
        case "review": entry.outcome = .note(String(localized: "In review"))
        case "blocked": entry.outcome = .note(String(localized: "Blocked"))
        default: break
        }
        return entry
    }

    // MARK: Live and asked

    private static func apply(_ live: [LiveChat], to entries: inout [TaskFeedEntry]) {
        for chat in live {
            let detail = [
                chat.todos.map { String(localized: "\($0.done) of \($0.total) to-dos done") },
                chat.helpers.flatMap { $0 > 0 ? ($0 == 1 ? String(localized: "1 helper") : String(localized: "\($0) helpers")) : nil },
            ].compactMap { $0 }.joined(separator: " · ")
            let outcome = TaskFeedEntry.Outcome.activity(chat.line, detail: detail.isEmpty ? nil : detail)
            if let id = chat.sessionID, let index = entries.firstIndex(where: { $0.sessionID == id && $0.bot == chat.bot }) {
                entries[index].outcome = outcome
                entries[index].liveKey = chat.key
                continue
            }
            var entry = TaskFeedEntry(id: "chat:\(chat.key)", bot: chat.bot, wake: .chat, title: chat.title,
                                      startedAt: nil, outcome: outcome, sessionID: chat.sessionID, profile: chat.bot)
            entry.liveKey = chat.key
            entries.append(entry)
        }
    }

    private static func askedLines(ledger: [LedgerRow], boardRequests: [BoardRequest], into entries: inout [TaskFeedEntry]) {
        for index in entries.indices {
            if let session = entries[index].sessionID,
               let row = ledger.first(where: { $0.state == "open" && $0.sessionID == session }) {
                entries[index].asked = row.prompt.flatMap { $0.isEmpty ? nil : $0 } ?? askedFallback(row.kind)
            }
            // The orange line says what it sent and still waits on; "Sent you" would say it twice.
            if entries[index].asked != nil, case .sent(let line) = entries[index].outcome {
                entries[index].outcome = line.map(TaskFeedEntry.Outcome.replied) ?? .none
            }
            if let card = entries[index].card,
               let request = boardRequests.first(where: { $0.id.card == card.id && $0.id.board == card.board }) {
                entries[index].asked = request.question
            }
        }
    }

    private static func askedFallback(_ kind: String) -> String {
        kind == "approval" ? String(localized: "An approval") : String(localized: "A question")
    }

    // MARK: Pieces

    /// A finished routine run's outcome (§3): what the box's ledger says it did with the result, else what the
    /// reply says. `suppressed` means it stayed quiet only for a routine whose results go somewhere: Hermes
    /// books every run of a `deliver: local` routine `suppressed`, and a removed routine's lane is unknown, so
    /// those fall back to the reply and `CronSilence`. `queued` and `not_configured` read as before.
    static func outcome(_ delivery: CronDeliveries.Run?, job: CronDeliveries.Job?, reply: String?) -> TaskFeedEntry.Outcome {
        switch delivery?.outcome {
        case .delivered:
            return .sent(reply.flatMap { CronSilence.isSilent($0) ? nil : firstLine(of: $0) })
        case .failed:
            return .notSent
        case .suppressed, .suppressedAcked:
            if let job, !job.localOnly { return .stayedQuiet }
            return replyOutcome(reply)
        case .queued, .notConfigured, nil:
            return replyOutcome(reply)
        }
    }

    /// The job a run session from before Hermes's unified runtime names: `cron_<job id>_<YYYYmmdd_HHMMSS>`
    /// (`legacy_cron_run_job`, `persistence/sqlite/_state/keys.py`).
    static func legacyRunJob(_ sessionID: String) -> String? {
        guard let match = sessionID.wholeMatch(of: /cron_(.+)_\d{8}_\d{6}/) else { return nil }
        return String(match.1)
    }

    static func replyOutcome(_ reply: String?) -> TaskFeedEntry.Outcome {
        guard let reply, !reply.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return .none }
        if CronSilence.isSilent(reply) { return .stayedQuiet }
        return firstLine(of: reply).map(TaskFeedEntry.Outcome.replied) ?? .none
    }

    /// The first line with words, without Markdown's heading, list and emphasis marks.
    static func firstLine(of text: String) -> String? {
        let line = text.components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .first { !$0.isEmpty && !$0.hasPrefix("```") }
        guard var line else { return nil }
        while let first = line.first, "#->*".contains(first) { line = String(line.dropFirst()).trimmingCharacters(in: .whitespaces) }
        line = line.replacingOccurrences(of: "**", with: "").replacingOccurrences(of: "__", with: "")
            .replacingOccurrences(of: "`", with: "")
        return line.isEmpty ? nil : line
    }

    static func isLive(_ session: HermesSession, now: Date) -> Bool {
        guard session.endedAt == nil, let active = session.lastActive ?? session.startedAt else { return false }
        return now.timeIntervalSince(active) < activeWindow
    }

    /// A run with no end that has moved in the last 5 minutes, by its chat's row when the list has
    /// it. A run with no end alone can be one that never closed (`CronRun.withLiveRun`).
    static func isLive(_ run: CronRun, row: HermesSession?, now: Date) -> Bool {
        guard run.endedAt == nil, !run.failed else { return false }
        if let row { return isLive(row, now: now) }
        guard let started = run.startedAt else { return false }
        return now.timeIntervalSince(started) < activeWindow
    }
}

/// A session's title for a row: its own, else its first message, else where it came from.
enum VisibleTitle {
    static func of(_ session: HermesSession) -> String {
        if session.hasRealTitle || session.listPreview != nil { return session.displayTitle }
        return session.isScheduledRun ? String(localized: "Routine") : String(localized: "Chat")
    }
}
