import Foundation

/// Builds the feed's rows from what the app has read (`docs/neo-tasks.md` §2). Pure: the model
/// reads, this decides what each read means, so the rules are tested here.
///
/// - Routine runs come from each listed routine's runs; a run with nothing in it stays out, as in
///   Past runs (`ScheduledRuns.shown`).
/// - A `cron` session no listed run claims is a run of a routine the gateway no longer lists (a
///   one-time routine is removed after its run).
/// - Only a Bot's own work has a row (`TaskFeedSource`): chats on Discord, Telegram, a terminal or in
///   this app never do, nor do sources this build doesn't know. The Board's workers have their card.
/// - Helpers fold under the row whose session started them; one whose parent has no row (a chat's)
///   is a row of its own.
/// - Board cards assigned to a shown Bot show while running, or when started or finished in the
///   window.
/// - Live lines only move rows that are already there: a chat turn going on now is not a task.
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

    /// A session with something going on now, as its activity line says (`LiveActivity`). It moves
    /// the row of the same session; it never makes one.
    public struct LiveChat: Hashable, Sendable {
        public var bot: String
        /// Its activity key (the session id).
        public var key: String
        /// Its stored session, which a row must have for the line to show.
        public var sessionID: String?
        public var line: ActivityLine
        /// To-dos done of total, only when the chat is loaded.
        public var todos: ActivityLine.PlanProgress?
        /// Helpers out working, only when the chat is loaded.
        public var helpers: Int?

        public init(bot: String, key: String, sessionID: String?, line: ActivityLine,
                    todos: ActivityLine.PlanProgress? = nil, helpers: Int? = nil) {
            self.bot = bot
            self.key = key
            self.sessionID = sessionID
            self.line = line
            self.todos = todos
            self.helpers = helpers
        }
    }

    /// Hermes counts a session active while it hasn't ended and moved in the last 5 minutes
    /// (`_is_active`, `hermes_cli/web_routers/cron.py` and `sessions.py`).
    static let activeWindow: TimeInterval = 300

    /// - Parameters:
    ///   - bots: the Bots shown (the chips' choice), in order.
    ///   - routines: each Bot's routines, by profile name.
    ///   - runs: each routine's recent runs, by routine id.
    ///   - sessions: each Bot's recent sessions, by profile name.
    ///   - ledger: open requests (`app.needsYou`), matched to runs by session id.
    ///   - boardRequests: this gateway's cards waiting for an answer, matched by card id.
    ///   - replies: what each run said last, by session id; an empty string for a run read with no reply.
    ///   - deliveries: what each Bot's runs did with their results, by profile name, where the box says.
    ///   - artifacts: artifacts, files, media and links scanned from each run's transcript, by session id.
    ///   - skills: skills created during each run, by session id.
    public static func entries(
        bots: [String], routines: [String: [BotRoutine]], runs: [String: [CronRun]],
        sessions: [String: [HermesSession]], cards: [Card], ledger: [LedgerRow], boardRequests: [BoardRequest],
        live: [LiveChat], replies: [String: String], deliveries: [String: CronDeliveries] = [:],
        artifacts: [String: [LibraryEntry]] = [:], skills: [String: [String]] = [:],
        now: Date, calendar: Calendar
    ) -> [TaskFeedEntry] {
        let since = TaskFeedSections.windowStart(now: now, calendar: calendar)
        let shown = Set(bots)
        var entries: [TaskFeedEntry] = []
        var entrySessions: [String: [String]] = [:]
        for bot in bots {
            let built = botEntries(bot, routines: routines[bot] ?? [], runs: runs, sessions: sessions[bot] ?? [],
                                   replies: replies, deliveries: deliveries[bot] ?? .init(), now: now, since: since)
            entries += built.entries
            for (id, ids) in built.sessionIDs { entrySessions[id] = ids }
        }
        entries += cards.compactMap { card in
            guard let assignee = card.card.assignee, shown.contains(assignee) else { return nil }
            let asking = boardRequests.first { $0.id.card == card.card.id && $0.id.board == card.board }
            return cardEntry(card, bot: assignee, askedAt: asking.map { $0.askedAt ?? now }, since: since)
        }
        apply(live.filter { shown.contains($0.bot) && $0.line.isLive }, to: &entries)
        askedLines(ledger: ledger, boardRequests: boardRequests, into: &entries)
        attachChildren(cards: cards, artifacts: artifacts, skills: skills, entrySessions: entrySessions, into: &entries)
        var seen = Set<String>()
        return entries.filter { seen.insert($0.id).inserted }
            .sorted { ($0.startedAt ?? .distantPast) > ($1.startedAt ?? .distantPast) }
    }

    // MARK: One Bot

    private static func botEntries(_ bot: String, routines: [BotRoutine], runs: [String: [CronRun]],
                                   sessions: [HermesSession], replies: [String: String], deliveries: CronDeliveries,
                                   now: Date, since: Date) -> (entries: [TaskFeedEntry], sessionIDs: [String: [String]]) {
        let rows = Dictionary(sessions.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        var entries: [TaskFeedEntry] = []
        var entrySessions: [String: [String]] = [:]
        var claimed = Set<String>()
        var lineageByID: [String: [String]] = [:]
        for lineage in lineages(sessions) {
            let ids = lineage.reversed().map(\.id)
            for member in lineage { lineageByID[member.id] = ids }
        }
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
                    entry.outputID = run.outputID
                }
                let reply = run.isScriptOnly ? run.summary : run.sessionID.flatMap { replies[$0] }
                let delivery = deliveries.run(sessionIDs: run.sessionID.map { [$0] } ?? [], jobID: routine.id,
                                              startedAt: run.startedAt)
                entry.outcome = isLive ? .working(String(localized: "Running"), detail: nil)
                    : run.failed ? .failed(run.error ?? String(localized: "The run stopped with an error."))
                    : outcome(delivery, job: deliveries.jobs[routine.id], reply: reply)
                if let sid = run.sessionID { entrySessions[entry.id] = lineageByID[sid] ?? [sid] }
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
            switch TaskFeedSource(source: root.source) {
            case .helper:
                helpers.append(contentsOf: lineage)
            case .routine:
                guard let started = root.startedAt else { continue }
                let isLive = lineage.contains { isLive($0, now: now) }
                guard isLive || started >= since else { continue }
                // A run of a routine the gateway no longer lists: what it said is its outcome.
                guard !lineage.allSatisfy(\.isEmptyScheduledRun) else { continue }
                // Hermes's list preview is the last message, here the run's reply: not a title.
                let title = tip.hasRealTitle ? tip.displayTitle : String(localized: "A removed routine")
                var entry = TaskFeedEntry(id: "session:\(root.stableID)", bot: bot, wake: .routine(oneTime: false),
                                          title: title, startedAt: started, endedAt: tip.endedAt,
                                          sessionID: tip.id, profile: bot)
                let job = legacyRunJob(root.id)
                let delivery = deliveries.run(sessionIDs: lineage.map(\.id), jobID: job, startedAt: root.startedAt)
                entry.outcome = isLive ? .working(String(localized: "Running"), detail: nil)
                    : outcome(delivery, job: job.flatMap { deliveries.jobs[$0] }, reply: replies[tip.id])
                for member in lineage { members[member.id] = entries.count }
                entrySessions[entry.id] = lineage.reversed().map(\.id)
                entries.append(entry)
            case .card, nil:
                // The card stands for its worker; everything else is a chat, not a task.
                continue
            }
        }
        // Helper runs (`sessions.show_subagents` lists them) fold under the row whose session started
        // them, oldest first so a helper's own helpers find it. One whose parent has no row, such as a
        // chat's, is still work the Bot handed out: a row of its own.
        for helper in helpers.sorted(by: { ($0.startedAt ?? .distantPast) < ($1.startedAt ?? .distantPast) }) {
            let live = isLive(helper, now: now)
            if let parent = helper.parentSessionID, let index = members[parent] {
                entries[index].helpers.append(.init(sessionID: helper.id, title: VisibleTitle.of(helper), isLive: live))
                continue
            }
            guard let started = helper.startedAt, live || started >= since else { continue }
            var entry = TaskFeedEntry(id: "helper:\(helper.stableID)", bot: bot, wake: .helper,
                                      title: VisibleTitle.of(helper), startedAt: started, endedAt: helper.endedAt,
                                      sessionID: helper.id, profile: bot)
            if live { entry.outcome = .working(String(localized: "Working"), detail: nil) }
            members[helper.id] = entries.count
            entrySessions[entry.id] = [helper.id]
            entries.append(entry)
        }
        return (entries, entrySessions)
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
    /// the person's answer (at the time it asked), however long ago it started. A stopped or Triage
    /// card shows until someone acts on it, however old (`BoardFollowUp`).
    /// A Board card as its Tasks row shows it, however old: the status, outcome and Bot a Needs You
    /// card shows for the card it lists (`docs/neo-requests.md`, Needs You).
    public static func entry(for card: BoardCard, board: String, projectID: String?) -> TaskFeedEntry? {
        cardEntry(.init(board: board, projectID: projectID, card: card), bot: card.assignee ?? "",
                  askedAt: nil, since: .distantPast)
    }

    private static func cardEntry(_ item: Card, bot: String, askedAt: Date?, since: Date) -> TaskFeedEntry? {
        let card = item.card
        let running = card.column == "running"
        let followUp = BoardFollowUp.kind(of: card)
        var started = card.currentRunStartedAt ?? card.startedAt
        let finished = card.column == "done" ? card.completedAt : nil
        if let askedAt, (started ?? .distantPast) < since { started = askedAt }
        guard running || followUp != nil || (started ?? .distantPast) >= since || (finished ?? .distantPast) >= since else { return nil }
        var entry = TaskFeedEntry(id: "card:\(item.board):\(card.id)", bot: bot, wake: .card, title: card.title,
                                  startedAt: finished ?? started ?? card.createdAt, endedAt: finished,
                                  card: .init(board: item.board, id: card.id, projectID: item.projectID ?? card.projectID))
        entry.cardColumn = card.column
        entry.followUp = followUp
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
        switch followUp {
        case .stopped(let tries?): entry.outcome = .failed(String(localized: "Stopped after \(tries) tries"))
        case .stopped(nil): entry.outcome = .note(String(localized: "Stopped"))
        case .triage: entry.outcome = .note(String(localized: "Triage"))
        case .review: entry.outcome = .note(String(localized: "Waiting for your approval"))
        case nil: break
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
            // A line with no row of its own is a chat turn (a Bot Chat, a Discord channel): not a task.
            guard let id = chat.sessionID,
                  let index = entries.firstIndex(where: { $0.sessionID == id && $0.bot == chat.bot }) else { continue }
            entries[index].outcome = .activity(chat.line, detail: detail.isEmpty ? nil : detail)
            entries[index].liveKey = chat.key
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

    /// Attaches nested artifacts, files, links, script outputs, spawned Board cards, helper sessions
    /// and created skills under each entry (`docs/neo-tasks.md` §1a).
    private static func attachChildren(
        cards: [Card], artifacts: [String: [LibraryEntry]], skills: [String: [String]],
        entrySessions: [String: [String]], into entries: inout [TaskFeedEntry]
    ) {
        let cardsBySession: [String: [Card]] = Dictionary(grouping: cards.filter { $0.card.sessionID != nil }) {
            $0.card.sessionID ?? ""
        }
        for index in entries.indices {
            let entry = entries[index]
            let sids = entrySessions[entry.id] ?? (entry.sessionID.map { [$0] } ?? [])
            var children: [TaskFeedEntry.Child] = []
            var seen = Set<String>()
            func append(_ child: TaskFeedEntry.Child) {
                if seen.insert(child.id).inserted { children.append(child) }
            }
            for sid in sids {
                for item in artifacts[sid] ?? [] where !item.fromPerson {
                    switch item.kind {
                    case .artifact:
                        append(.init(id: "artifact:\(item.ref)", title: item.title,
                                     kind: .artifact(format: item.format, ref: item.ref, versions: item.versions)))
                    case .file:
                        append(.init(id: "file:\(item.ref)", title: item.title,
                                     kind: .file(format: item.format, path: item.ref, media: nil)))
                    case .picture:
                        append(.init(id: "media:\(item.ref)", title: item.title,
                                     kind: .file(format: item.format, path: item.ref, media: .picture)))
                    case .video:
                        append(.init(id: "media:\(item.ref)", title: item.title,
                                     kind: .file(format: item.format, path: item.ref, media: .video)))
                    case .link:
                        append(.init(id: "link:\(item.ref)", title: item.title,
                                     kind: .link(host: item.format, url: item.ref)))
                    }
                }
            }
            if entry.isScriptOnly, entry.output != nil {
                let docTitle = entry.title.isEmpty ? String(localized: "Run output") : String(localized: "\(entry.title) output")
                append(.init(id: "output:\(entry.outputID ?? entry.id)", title: docTitle,
                             kind: .output(outputID: entry.outputID)))
            }
            for sid in sids {
                for spawned in cardsBySession[sid] ?? [] {
                    if entry.card?.id == spawned.card.id && entry.card?.board == spawned.board { continue }
                    let ref = TaskFeedEntry.CardRef(board: spawned.board, id: spawned.card.id,
                                                    projectID: spawned.projectID ?? spawned.card.projectID)
                    append(.init(id: "card:\(spawned.board):\(spawned.card.id)", title: spawned.card.title,
                                 kind: .card(ref, column: spawned.card.column)))
                }
            }
            for helper in entry.helpers {
                append(.init(id: "helper:\(helper.sessionID)", title: helper.title,
                             kind: .helper(sessionID: helper.sessionID, isLive: helper.isLive)))
            }
            for sid in sids {
                for skill in skills[sid] ?? [] {
                    append(.init(id: "skill:\(skill)", title: skill, kind: .skill(name: skill)))
                }
            }
            entries[index].children = children
        }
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

/// A session's title for a row: its own, else its first message, else what made it.
enum VisibleTitle {
    static func of(_ session: HermesSession) -> String {
        if session.hasRealTitle || session.listPreview != nil { return session.displayTitle }
        switch TaskFeedSource(source: session.source) {
        case .routine: return String(localized: "Routine")
        case .helper: return String(localized: "Helper")
        case .card, nil: return String(localized: "Chat")
        }
    }
}
