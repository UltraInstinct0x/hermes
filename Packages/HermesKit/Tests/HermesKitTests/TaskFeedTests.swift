import Foundation
import Testing
@testable import HermesKit

// Tasks (Neo), `docs/neo-tasks.md`.

private let utc: Calendar = {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "UTC")!
    return calendar
}()

/// 2026-12-09 15:00 UTC.
private let now = Date(timeIntervalSince1970: 1_796_828_400)

private func session(_ id: String, source: String, title: String? = nil, startedMinutesAgo: Double, ended: Bool = true,
                     parent: String? = nil, messages: Int = 2) -> HermesSession {
    let started = now.addingTimeInterval(-startedMinutesAgo * 60)
    var session = HermesSession(id: id, source: source, title: title, startedAt: started,
                                lastActive: ended ? started.addingTimeInterval(60) : now.addingTimeInterval(-30),
                                messageCount: messages)
    session.endedAt = ended ? started.addingTimeInterval(60) : nil
    session.parentSessionID = parent
    return session
}

private func routine(_ id: String, title: String, repeat: String = "forever", enabled: Bool = true,
                     next: String? = nil) throws -> BotRoutine {
    var json: [String: Any] = ["job_id": id, "name": title, "repeat": `repeat`, "enabled": enabled]
    if let next { json["next_run_at"] = next }
    let data = try JSONSerialization.data(withJSONObject: json)
    let value = try #require(JSONValue.parse(data))
    return try #require(BotRoutine(json: value))
}

private func run(_ session: String?, minutesAgo: Double, ended: Bool = true, failed: Bool = false,
                 error: String? = nil, messages: Int = 2) -> CronRun {
    let started = now.addingTimeInterval(-minutesAgo * 60)
    return CronRun(sessionID: session, startedAt: started, endedAt: ended ? started.addingTimeInterval(30) : nil,
                   summary: messages > 0 ? "the prompt" : nil, failed: failed, error: error, messageCount: messages)
}

private func ledgerRow(session: String, profile: String, prompt: String, state: String = "open") throws -> LedgerRow {
    let json = """
    {"request_id":"r1","profile":"\(profile)","session_id":"\(session)","kind":"clarify","state":"\(state)",
     "prompt":"\(prompt)","created_at":\(now.timeIntervalSince1970)}
    """
    return try JSONDecoder().decode(LedgerRow.self, from: Data(json.utf8))
}

private func build(
    bots: [String] = ["researcher"], routines: [String: [BotRoutine]] = [:], runs: [String: [CronRun]] = [:],
    sessions: [String: [HermesSession]] = [:], cards: [TaskFeedBuilder.Card] = [], ledger: [LedgerRow] = [],
    boardRequests: [BoardRequest] = [], live: [TaskFeedBuilder.LiveChat] = [], replies: [String: String] = [:],
    deliveries: [String: CronDeliveries] = [:]
) -> [TaskFeedEntry] {
    TaskFeedBuilder.entries(bots: bots, routines: routines, runs: runs, sessions: sessions, cards: cards, ledger: ledger,
                            boardRequests: boardRequests, live: live, replies: replies, deliveries: deliveries,
                            now: now, calendar: utc)
}

@Suite struct TaskFeedBuilderTests {
    @Test func aRunAndItsSessionMakeOneRow() throws {
        let digest = try routine("job_digest", title: "[bot:researcher] Daily digest")
        let entries = build(routines: ["researcher": [digest]],
                            runs: ["job_digest": [run("cron_1", minutesAgo: 30)]],
                            sessions: ["researcher": [session("cron_1", source: "cron", title: "Daily digest", startedMinutesAgo: 30)]],
                            replies: ["cron_1": "Three new papers.\n\nMore below."])
        #expect(entries.count == 1)
        #expect(entries[0].title == "Daily digest")
        #expect(entries[0].wake == .routine(oneTime: false))
        #expect(entries[0].outcome == .replied("Three new papers."))
        #expect(entries[0].routineID == "job_digest")
    }

    @Test func runOutcomesFollowSilenceFailureAndEmptiness() throws {
        let digest = try routine("job_digest", title: "Digest")
        let entries = build(routines: ["researcher": [digest]],
                            runs: ["job_digest": [
                                run("quiet", minutesAgo: 10), run("failed", minutesAgo: 20, failed: true, error: "Folder moved."),
                                run("empty", minutesAgo: 40, messages: 0), run("live", minutesAgo: 1, ended: false, messages: 0),
                                run("old", minutesAgo: 3 * 24 * 60),
                            ]],
                            replies: ["quiet": "[SILENT]"])
        let byID = Dictionary(uniqueKeysWithValues: entries.map { ($0.sessionID ?? "", $0) })
        #expect(byID["quiet"]?.outcome == .stayedQuiet)
        #expect(byID["failed"]?.outcome == .failed("Folder moved."))
        #expect(byID["live"]?.outcome == .working("Running", detail: nil))
        #expect(byID["empty"] == nil, "a run with nothing in it stays hidden")
        #expect(byID["old"] == nil, "older than yesterday")
    }

    @Test func aCronSessionNoRunClaimsIsARemovedRoutinesRun() throws {
        let digest = try routine("job_digest", title: "Digest")
        let entries = build(routines: ["researcher": [digest]], runs: ["job_digest": [run("cron_1", minutesAgo: 30)]],
                            sessions: ["researcher": [
                                session("cron_1", source: "cron", startedMinutesAgo: 30),
                                session("cron_orphan", source: "cron", title: "Check the flight", startedMinutesAgo: 90),
                                session("cron_empty", source: "cron", startedMinutesAgo: 95, messages: 0),
                                // The digest's own earlier run, whose runs weren't read: not a removed routine's.
                                session("cron_job_digest_20261209_130000", source: "cron", title: "Digest", startedMinutesAgo: 120),
                                session("cron_untitled", source: "cron", startedMinutesAgo: 100),
                            ]],
                            replies: ["cron_orphan": "Your flight is on time.", "cron_untitled": "[SILENT]"])
        #expect(entries.map(\.sessionID) == ["cron_1", "cron_orphan", "cron_untitled"])
        #expect(entries.last?.title == "A removed routine")
        #expect(entries.last?.outcome == .stayedQuiet)
        let orphan = try #require(entries.first { $0.sessionID == "cron_orphan" })
        #expect(orphan.wake == .routine(oneTime: false))
        #expect(orphan.title == "Check the flight")
        #expect(orphan.routineID == nil)
        #expect(orphan.outcome == .replied("Your flight is on time."))
    }

    @Test func helpersFoldUnderTheirRunButCompressionContinuesTheRun() {
        let entries = build(sessions: ["researcher": [
            session("cron_1", source: "cron", title: "Fares", startedMinutesAgo: 120),
            session("cron_2", source: "cron", title: "Fares", startedMinutesAgo: 60, parent: "cron_1"),
            session("sub_1", source: "subagent", title: "Compare fares", startedMinutesAgo: 59, parent: "cron_2"),
        ]], replies: ["cron_2": "Cheapest on Friday."])
        #expect(entries.count == 1)
        let row = entries[0]
        #expect(row.wake == .routine(oneTime: false))
        #expect(row.startedAt == now.addingTimeInterval(-120 * 60), "a row proves the lineage's first wake")
        #expect(row.sessionID == "cron_2", "the run opens at its newest part")
        #expect(row.helpers.map(\.sessionID) == ["sub_1"])
    }

    /// Tasks is a Bot's own work: a conversation on any platform, in a terminal or in this app is a
    /// chat, and a source this build doesn't know isn't trusted to be anything else.
    @Test func chatsFromEveryPlatformAndThisAppStayOut() {
        let chats = ["discord", "telegram", "slack", "whatsapp", "signal", "email", "sms", "matrix", "webhook",
                     "api_server", "desktop", "cli", "tui", "local", "acp", "bot_room", "irc", ""]
        var sessions = chats.enumerated().map { index, source in
            session("chat_\(index)", source: source, title: "Chat on \(source)", startedMinutesAgo: Double(10 + index))
        }
        sessions.append(session("kb_1", source: "kanban", title: "Worker", startedMinutesAgo: 10))
        var untagged = session("none", source: "x", title: "No source", startedMinutesAgo: 5)
        untagged.source = nil
        sessions.append(untagged)
        let entries = build(sessions: ["researcher": sessions])
        #expect(entries.isEmpty)
        #expect(chats.allSatisfy { TaskFeedSource(source: $0) == nil })
        #expect(TaskFeedSource(source: " Cron ") == .routine)
        #expect(TaskFeedSource(source: "kanban") == .card)
        #expect(TaskFeedSource(source: "subagent") == .helper)
    }

    /// The default profile's Discord conversation that showed in Tasks on a phone: listed today, live,
    /// asked something, with a live line. None of it makes a row; the routine run beside it stays.
    @Test func aLiveDiscordChatWithAQuestionMakesNoRow() throws {
        let brief = try routine("job_brief", title: "Morning brief")
        let entries = build(bots: ["default"], routines: ["default": [brief]],
                            runs: ["job_brief": [run("cron_brief", minutesAgo: 30)]],
                            sessions: ["default": [
                                session("cron_brief", source: "cron", title: "Morning brief", startedMinutesAgo: 30),
                                session("dc_1", source: "discord", title: "#general", startedMinutesAgo: 4, ended: false),
                            ]],
                            ledger: [try ledgerRow(session: "dc_1", profile: "default", prompt: "Which channel?")],
                            live: [.init(bot: "default", key: "dc_1", sessionID: "dc_1", line: .writing("Typing")),
                                   .init(bot: "default", key: "bot:default", sessionID: "bc", line: .thinking)],
                            replies: ["cron_brief": "Two meetings today."])
        #expect(entries.map(\.sessionID) == ["cron_brief"])
        #expect(entries[0].asked == nil)
    }

    @Test func aHelperWhoseParentHasNoRowIsARowOfItsOwn() {
        let entries = build(sessions: ["researcher": [
            session("tg_1", source: "telegram", title: "Flights", startedMinutesAgo: 120),
            session("sub_1", source: "subagent", title: "Compare fares", startedMinutesAgo: 119, parent: "tg_1"),
            session("sub_2", source: "subagent", title: "Read the fare rules", startedMinutesAgo: 118, parent: "sub_1"),
            session("sub_live", source: "subagent", startedMinutesAgo: 2, ended: false, parent: "gone"),
            session("sub_old", source: "subagent", title: "Last week", startedMinutesAgo: 6 * 24 * 60, parent: "tg_1"),
        ]])
        #expect(entries.map(\.id) == ["helper:sub_live", "helper:sub_1"])
        let fares = entries[1]
        #expect(fares.wake == .helper)
        #expect(fares.sessionID == "sub_1")
        #expect(fares.helpers.map(\.sessionID) == ["sub_2"], "a helper's own helper folds under it")
        #expect(entries[0].title == "Helper")
        #expect(entries[0].outcome == .working("Working", detail: nil))
    }

    @Test func aCardStandsForItsWorkerSessionButNotForTheChatThatMadeIt() {
        let card = BoardCard(id: "t_1", title: "Bump swift-collections", column: "running", assignee: "researcher",
                             startedAt: now.addingTimeInterval(-600), progress: (2, 5), sessionID: "tg_1")
        let entries = build(sessions: ["researcher": [
            session("tg_1", source: "telegram", title: "Please bump it", startedMinutesAgo: 30),
            session("kb_1", source: "kanban", title: "Bump swift-collections", startedMinutesAgo: 10, ended: false),
        ]], cards: [.init(board: "app", projectID: "p1", card: card)])
        #expect(entries.map(\.id) == ["card:app:t_1"], "the chat that made the card is a chat")
        let row = entries.first { $0.card != nil }
        #expect(row?.outcome == .working("Working", detail: "2 of 5 cards"))
        #expect(row?.wake == .card)
    }

    @Test func cardsShowWhileRunningOrWhenFinishedInTheWindow() {
        let done = BoardCard(id: "t_done", title: "Notes", column: "done", assignee: "researcher",
                             completedAt: now.addingTimeInterval(-3600), latestSummary: "Drafted from 23 PRs.")
        let stale = BoardCard(id: "t_old", title: "Old", column: "done", assignee: "researcher",
                              completedAt: now.addingTimeInterval(-5 * 86_400))
        let idle = BoardCard(id: "t_idle", title: "Later", column: "ready", assignee: "researcher")
        let entries = build(cards: [done, stale, idle].map { .init(board: "app", projectID: nil, card: $0) })
        #expect(entries.map(\.id) == ["card:app:t_done"])
        #expect(entries[0].outcome == .cardDone("Drafted from 23 PRs."))
    }

    @Test func askedMatchesTheLedgerBySessionAndTheBoardByCard() throws {
        let gateway = UUID()
        let card = BoardCard(id: "t_ask", title: "Listing", column: "blocked", assignee: "researcher",
                             startedAt: now.addingTimeInterval(-1800))
        let request = BoardRequest(id: .init(gateway: gateway, board: "app", card: "t_ask"), boardName: nil, card: card,
                                   question: "Which category?", blockEventID: 1, askedAt: now)
        let entries = build(sessions: ["researcher": [session("cron_1", source: "cron", title: "Trip", startedMinutesAgo: 30)]],
                            cards: [.init(board: "app", projectID: nil, card: card)],
                            ledger: [try ledgerRow(session: "cron_1", profile: "researcher", prompt: "Window or aisle?"),
                                     try ledgerRow(session: "tg_9", profile: "researcher", prompt: "Elsewhere")],
                            boardRequests: [request], replies: ["cron_1": "Booked."])
        #expect(entries.first { $0.sessionID == "cron_1" }?.asked == "Window or aisle?")
        #expect(entries.first { $0.card?.id == "t_ask" }?.asked == "Which category?")

        // A card started days ago still shows while it waits, at the time it asked.
        var old = card
        old.startedAt = now.addingTimeInterval(-5 * 86_400)
        let asked = now.addingTimeInterval(-600)
        let waiting = BoardRequest(id: request.id, boardName: nil, card: old, question: "Which category?",
                                   blockEventID: 1, askedAt: asked)
        let rows = build(cards: [.init(board: "app", projectID: nil, card: old)], boardRequests: [waiting])
        #expect(rows.map(\.startedAt) == [asked])
        #expect(rows.first?.asked == "Which category?")
    }

    @Test func onlyTheChosenBotsShow() throws {
        let card = BoardCard(id: "t_ops", title: "Rotate keys", column: "running", assignee: "ops")
        let entries = build(bots: ["researcher"],
                            sessions: ["ops": [session("cron_ops", source: "cron", title: "Disks", startedMinutesAgo: 5)]],
                            cards: [.init(board: "app", projectID: nil, card: card)],
                            live: [.init(bot: "ops", key: "cron_ops", sessionID: "cron_ops", line: .thinking)],
                            replies: ["cron_ops": "All fine."])
        #expect(entries.isEmpty)
    }

    @Test func aLiveLineMovesItsRunsRowAndMakesNoneOfItsOwn() {
        let entries = build(sessions: ["researcher": [session("cron_1", source: "cron", title: "Trip", startedMinutesAgo: 3, ended: false)]],
                            live: [
                                .init(bot: "researcher", key: "cron_1", sessionID: "cron_1", line: .writing("Looking"),
                                      todos: .init(done: 1, total: 3), helpers: 2),
                                .init(bot: "researcher", key: "bot:researcher", sessionID: "bc", line: .thinking),
                                .init(bot: "researcher", key: "x", sessionID: nil, line: .failed("boom")),
                            ])
        #expect(entries.count == 1)
        #expect(entries[0].outcome == .activity(.writing("Looking"), detail: "1 of 3 to-dos done · 2 helpers"))
        #expect(entries[0].liveKey == "cron_1")
    }
}

@Suite struct TaskFeedSectionsTests {
    private func entry(_ id: String, startedAt: Date?, live: Bool = false) -> TaskFeedEntry {
        TaskFeedEntry(id: id, bot: "b", wake: .card, title: id, startedAt: startedAt,
                      outcome: live ? .working("Running", detail: nil) : .none)
    }

    @Test func splitsAtLocalMidnightNotTwentyFourHours() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "Europe/Istanbul"))
        // 00:15 in Istanbul.
        let now = try #require(calendar.date(from: DateComponents(year: 2026, month: 12, day: 9, hour: 0, minute: 15)))
        let rows = [
            entry("justNow", startedAt: now.addingTimeInterval(-5 * 60)),
            entry("lastNight", startedAt: now.addingTimeInterval(-30 * 60)),
            entry("twoDays", startedAt: now.addingTimeInterval(-25 * 3600)),
        ]
        let sections = TaskFeedSections.sections(rows, now: now, calendar: calendar)
        #expect(sections.map(\.0) == [.today, .yesterday])
        #expect(sections.map { $0.1.map(\.id) } == [["justNow"], ["lastNight"]])
        #expect(TaskFeedSections.windowStart(now: now, calendar: calendar)
            == calendar.date(from: DateComponents(year: 2026, month: 12, day: 8)))
    }

    @Test func theSameInstantFallsOnDifferentDaysInDifferentZones() throws {
        let instant = Date(timeIntervalSince1970: 1_796_774_400) // 2026-12-09 00:00 UTC
        var tokyo = Calendar(identifier: .gregorian)
        tokyo.timeZone = try #require(TimeZone(identifier: "Asia/Tokyo"))
        var newYork = Calendar(identifier: .gregorian)
        newYork.timeZone = try #require(TimeZone(identifier: "America/New_York"))
        let row = entry("run", startedAt: instant.addingTimeInterval(-60))
        let later = instant.addingTimeInterval(3600)
        #expect(TaskFeedSections.section(for: row, now: later, calendar: tokyo) == .today)
        #expect(TaskFeedSections.section(for: row, now: later, calendar: newYork) == .today)
        #expect(TaskFeedSections.section(for: row, now: later, calendar: utc) == .yesterday)
    }

    @Test func liveRowsAreAlwaysUnderNow() {
        let rows = [entry("live", startedAt: now.addingTimeInterval(-3 * 86_400), live: true), entry("chat", startedAt: nil, live: true)]
        let sections = TaskFeedSections.sections(rows, now: now, calendar: utc)
        #expect(sections.map(\.0) == [.now])
        #expect(sections[0].1.count == 2)
    }
}

@Suite struct NextWakeTests {
    @Test func picksTheEarliestRunningRoutineAndSkipsPausedAndPastOnes() throws {
        let paused = try routine("p", title: "Paused", enabled: false, next: "2026-12-09T15:10:00Z")
        let soon = try routine("s", title: "Soon", next: "2026-12-09T15:30:00Z")
        let later = try routine("l", title: "Later", next: "2026-12-09T18:00:00Z")
        let stale = try routine("x", title: "Stale", next: "2026-10-16T07:00:00Z")
        let wake = try #require(NextWake.pick(routines: [("a", later), ("b", paused), ("c", soon), ("d", stale)], now: now))
        #expect(wake.next.routine.id == "s")
        #expect(wake.next.bot == "c")
        #expect(wake.followUp == nil)
    }

    @Test func addsTheNextOneTimeRoutineWhenItIsAnotherOne() throws {
        let soon = try routine("s", title: "Soon", next: "2026-12-09T15:30:00Z")
        let once = try routine("o", title: "Check the flight", repeat: "once", next: "2026-12-09T16:00:00Z")
        let wake = try #require(NextWake.pick(routines: [("a", soon), ("a", once)], now: now))
        #expect(wake.next.routine.id == "s")
        #expect(wake.followUp?.routine.id == "o")
        #expect(once.isOneTime && !soon.isOneTime)
        let alone = try #require(NextWake.pick(routines: [("a", once)], now: now))
        #expect(alone.next.routine.id == "o" && alone.followUp == nil)
    }

    @Test func nothingScheduledIsNil() throws {
        #expect(NextWake.pick(routines: [], now: now) == nil)
        #expect(NextWake.pick(routines: [("a", try routine("n", title: "No next run"))], now: now) == nil)
    }
}

@Suite struct CronSilenceTests {
    @Test func theBracketedMarkerAloneOrOpeningTheReply() {
        #expect(CronSilence.isSilent("[SILENT]"))
        #expect(CronSilence.isSilent("  [silent]  "))
        #expect(CronSilence.isSilent("[SILENT] No changes detected"))
        #expect(CronSilence.isSilent("[ SILENT ]"))
        #expect(CronSilence.isSilent("`[SILENT]` nothing new"))
        #expect(CronSilence.isSilent("[审核]"))
    }

    @Test func aMarkerOnItsOwnFirstOrLastLine() {
        #expect(CronSilence.isSilent("SILENT\nChecked the inbox, nothing new."))
        #expect(CronSilence.isSilent("Checked the inbox, nothing new.\n\nNO_REPLY"))
        #expect(CronSilence.isSilent("Nothing new.\n`[SILENT]`"))
        // A fenced block's last line is its fence, so Hermes delivers this one.
        #expect(!CronSilence.isSilent("Nothing to report.\n```\n[SILENT]\n```"))
    }

    @Test func bareMarkersAndEdgePunctuation() {
        #expect(CronSilence.isSilent("SILENT"))
        #expect(CronSilence.isSilent("NO_REPLY"))
        #expect(CronSilence.isSilent("no reply"))
        #expect(CronSilence.isSilent("*NO_REPLY*"))
        #expect(CronSilence.isSilent("```\n[SILENT]\n```"))
        #expect(CronSilence.isSilent("[\u{200B}SILENT]"))
    }

    @Test func damagedMarkersAreStillSilence() {
        #expect(CronSilence.isSilent("["))
        #expect(CronSilence.isSilent("[SIL"))
        #expect(CronSilence.isSilent("[SLENT]"))
        #expect(CronSilence.isSilent("[SLIENT]"))
        #expect(!CronSilence.isSilent("[URGENT]"))
        #expect(!CronSilence.isSilent("[SILVER]"))
        #expect(!CronSilence.isSilent("[SLENT] extra words"))
    }

    @Test func aMarkerQuotedMidSentenceIsAReply() {
        #expect(!CronSilence.isSilent("I'd normally say NO_REPLY here, but the build broke."))
        #expect(!CronSilence.isSilent("Silent retry succeeded after 2 tries."))
        #expect(!CronSilence.isSilent(""))
        #expect(!CronSilence.isSilent("   \n "))
        #expect(!CronSilence.isSilent("The backup finished: 212 GB."))
    }
}

@Suite struct TaskFeedDetailTests {
    @Test func foldsToDosAndCreatedSkillsFromTheTranscript() throws {
        let todo = #"{"todos":[{"id":"1","content":"Read the papers","status":"completed"},{"id":"2","content":"Write the digest","status":"in_progress"}]}"#
        let skill = #"{"action":"create","name":"arxiv-digest"}"#
        let messages = [
            SessionMessage(id: 1, role: "user", content: .text("Summarise arXiv")),
            SessionMessage(id: 2, role: "assistant", content: .text(""), toolCalls: [
                ToolCall(id: "c1", name: "todo_list", arguments: todo),
                ToolCall(id: "c2", name: "skill_manage", arguments: skill),
            ]),
            SessionMessage(id: 3, role: "tool", content: .text(todo), toolCallID: "c1", toolName: "todo_list"),
            SessionMessage(id: 4, role: "tool", content: .text(#"{"success":true}"#), toolCallID: "c2", toolName: "skill_manage"),
            SessionMessage(id: 5, role: "assistant", content: .text("Here's the digest.")),
        ]
        let detail = TaskFeedDetail(transcript: SessionTranscript(sessionID: "s", messages: messages))
        #expect(detail.todos.map(\.content) == ["Read the papers", "Write the digest"])
        #expect(detail.todosDone == 1)
        #expect(detail.createdSkills == ["arxiv-digest"])
        #expect(detail.reply == "Here's the digest.")
    }

    @Test func aRunWithNoToolsHasNoCards() {
        let detail = TaskFeedDetail(transcript: SessionTranscript(sessionID: "s", messages: [
            SessionMessage(id: 1, role: "user", content: .text("Ping")),
            SessionMessage(id: 2, role: "assistant", content: .text("[SILENT]")),
        ]))
        #expect(detail.todos.isEmpty && detail.createdSkills.isEmpty)
    }
}

@Suite struct TaskFeedNavigationTests {
    @Test func theFeedIsItsOwnPlaceApartFromRoutines() {
        #expect(SidebarItem.feed.storedValue == "feed")
        #expect(SidebarItem(storedValue: "feed") == .feed)
        #expect(SidebarItem(storedValue: "tasks") == .tasks)
        #expect(DetailRoute(selection: .feed, mode: .bots, hasBotMode: true) == .feed)
        #expect(DetailRoute(selection: .feed, mode: .chats, hasBotMode: false) == .feed)
    }
}

// Tasks feed v2: the box's delivery record (`CronDeliveries`, `docs/neo-tasks.md` §3).

private func delivered(_ execution: String, job: String, session: String?, minutesAgo: Double,
                       _ outcome: String?, status: String = "completed") -> [String: Any] {
    var row: [String: Any] = ["execution_id": execution, "job_id": job, "status": status,
                              "started_at": now.timeIntervalSince1970 - minutesAgo * 60, "finished_at": NSNull()]
    row["session_id"] = session ?? NSNull()
    row["delivery_outcome"] = outcome ?? NSNull()
    return row
}

private func deliveries(_ runs: [[String: Any]], jobs: [[String: Any]] = []) throws -> CronDeliveries {
    let body: [String: Any] = ["ok": true, "bot": "researcher", "since": 0, "limit": 100, "runs": runs, "jobs": jobs]
    return CronDeliveries(json: try #require(JSONValue.parse(try JSONSerialization.data(withJSONObject: body))))
}

private func job(_ id: String, setByBot: Bool = false, localOnly: Bool = false) -> [String: Any] {
    ["job_id": id, "set_by_bot": setByBot, "local_only": localOnly]
}

@Suite struct TaskFeedDeliveryTests {
    @Test func theRouteAnswerDecodes() throws {
        let read = try deliveries([
            delivered("e1", job: "job_digest", session: "local-1", minutesAgo: 10, "delivered"),
            delivered("e2", job: "job_digest", session: nil, minutesAgo: 20, "suppressed_acked", status: "failed"),
            delivered("e3", job: "job_digest", session: "", minutesAgo: 30, "something_new"),
            ["job_id": "no execution id"],
        ], jobs: [job("job_digest", localOnly: true), job("job_flight", setByBot: true), ["set_by_bot": true]])
        #expect(read.runs.map(\.executionID) == ["e1", "e2", "e3"])
        #expect(read.runs[0].sessionID == "local-1" && read.runs[0].outcome == .delivered)
        #expect(read.runs[1].outcome == .suppressedAcked && read.runs[1].status == "failed" && read.runs[1].sessionID == nil)
        #expect(read.runs[2].outcome == nil && read.runs[2].sessionID == nil, "an outcome Hermes adds later reads as none")
        #expect(read.runs[0].startedAt == now.addingTimeInterval(-600))
        #expect(read.jobs.count == 2)
        #expect(read.setByBot("job_flight") && !read.setByBot("job_digest") && !read.setByBot("gone"))
        #expect(read.jobs["job_digest"]?.localOnly == true)
    }

    @Test func aRunPairsByItsSessionElseByTimeWithinTwoMinutes() throws {
        let read = try deliveries([
            delivered("by-session", job: "job_digest", session: "local-1", minutesAgo: 10, "delivered"),
            delivered("near", job: "job_digest", session: nil, minutesAgo: 31, "failed"),
            delivered("nearer", job: "job_digest", session: nil, minutesAgo: 30.5, "suppressed"),
            delivered("other-job", job: "job_watch", session: nil, minutesAgo: 30, "delivered"),
            delivered("has-session", job: "job_digest", session: "local-2", minutesAgo: 60, "delivered"),
        ])
        let started = now.addingTimeInterval(-30 * 60)
        #expect(read.run(sessionIDs: ["local-1"], jobID: "job_digest", startedAt: started)?.executionID == "by-session")
        #expect(read.run(sessionIDs: ["cron_job_digest_20261209_143000"], jobID: "job_digest", startedAt: started)?.executionID == "nearer")
        #expect(read.run(sessionIDs: [], jobID: "job_digest", startedAt: now.addingTimeInterval(-34 * 60)) == nil, "over 2 min apart")
        #expect(read.run(sessionIDs: [], jobID: "job_digest", startedAt: now.addingTimeInterval(-60 * 60)) == nil,
                "a ledger run with its own session never pairs by time")
        #expect(read.run(sessionIDs: [], jobID: nil, startedAt: started) == nil)
    }

    @Test func eachOutcomeHasItsLine() throws {
        let digest = try routine("job_digest", title: "Digest")
        let read = try deliveries([
            delivered("e1", job: "job_digest", session: "sent", minutesAgo: 10, "delivered"),
            delivered("e2", job: "job_digest", session: "quiet", minutesAgo: 20, "suppressed"),
            delivered("e3", job: "job_digest", session: "bounced", minutesAgo: 30, "failed"),
            delivered("e4", job: "job_digest", session: "queued", minutesAgo: 40, "queued"),
            delivered("e5", job: "job_digest", session: "nowhere", minutesAgo: 50, "not_configured"),
            delivered("e6", job: "job_digest", session: "unread", minutesAgo: 60, "delivered"),
            delivered("e7", job: "job_digest", session: "acked", minutesAgo: 70, "suppressed_acked"),
        ], jobs: [job("job_digest")])
        let ids = ["sent", "quiet", "bounced", "queued", "nowhere", "unread", "acked"]
        let entries = build(routines: ["researcher": [digest]],
                            runs: ["job_digest": ids.enumerated().map { run($1, minutesAgo: Double($0 + 1) * 10) }],
                            replies: ["sent": "**Three new papers.**\nMore.", "quiet": "Not silent, but held back.",
                                      "bounced": "Two papers.", "queued": "On its way.", "nowhere": "[SILENT]",
                                      "acked": "Done."],
                            deliveries: ["researcher": read])
        let outcomes = Dictionary(uniqueKeysWithValues: entries.map { ($0.sessionID ?? "", $0.outcome) })
        #expect(outcomes["sent"] == .sent("Three new papers."))
        #expect(outcomes["quiet"] == .stayedQuiet, "the ledger wins over the CronSilence guess")
        #expect(outcomes["bounced"] == .notSent)
        #expect(outcomes["queued"] == .replied("On its way."))
        #expect(outcomes["nowhere"] == .stayedQuiet, "not_configured reads as before: CronSilence")
        #expect(outcomes["unread"] == .sent(nil), "its reply isn't read yet")
        #expect(outcomes["acked"] == .stayedQuiet)
    }

    @Test func withoutTheRouteTheFeedReadsAsBefore() throws {
        let digest = try routine("job_digest", title: "Digest")
        let runs = ["job_digest": [run("quiet", minutesAgo: 10), run("said", minutesAgo: 20),
                                   run("failed", minutesAgo: 30, failed: true, error: "Folder moved.")]]
        let replies = ["quiet": "[SILENT]", "said": "Three new papers."]
        let before = build(routines: ["researcher": [digest]], runs: runs, replies: replies)
        #expect(build(routines: ["researcher": [digest]], runs: runs, replies: replies,
                      deliveries: ["researcher": CronDeliveries()]) == before)
        #expect(build(routines: ["researcher": [digest]], runs: runs, replies: replies,
                      deliveries: ["ops": try deliveries([delivered("e", job: "job_digest", session: "said", minutesAgo: 20, "failed")])])
                == before, "another Bot's record never applies")
        #expect(before.map(\.outcome) == [.stayedQuiet, .replied("Three new papers."), .failed("Folder moved.")])
    }

    @Test func aLocalRoutinesSuppressedRunsFallBackToTheReply() throws {
        let notes = try routine("job_notes", title: "Notes")
        let read = try deliveries([
            delivered("e1", job: "job_notes", session: "kept", minutesAgo: 10, "suppressed"),
            delivered("e2", job: "job_notes", session: "silent", minutesAgo: 20, "suppressed"),
        ], jobs: [job("job_notes", localOnly: true)])
        let entries = build(routines: ["researcher": [notes]],
                            runs: ["job_notes": [run("kept", minutesAgo: 10), run("silent", minutesAgo: 20)]],
                            replies: ["kept": "Saved the notes.", "silent": "[SILENT]"], deliveries: ["researcher": read])
        #expect(entries.map(\.outcome) == [.replied("Saved the notes."), .stayedQuiet])
    }

    @Test func aFailedOrLiveRunKeepsItsLine() throws {
        let digest = try routine("job_digest", title: "Digest")
        let read = try deliveries([
            delivered("e1", job: "job_digest", session: "failed", minutesAgo: 10, "delivered", status: "failed"),
            delivered("e2", job: "job_digest", session: "live", minutesAgo: 1, nil, status: "running"),
        ], jobs: [job("job_digest")])
        let entries = build(routines: ["researcher": [digest]],
                            runs: ["job_digest": [run("failed", minutesAgo: 10, failed: true, error: "No disk."),
                                                  run("live", minutesAgo: 1, ended: false, messages: 0)]],
                            deliveries: ["researcher": read])
        #expect(entries.map(\.outcome) == [.working("Running", detail: nil), .failed("No disk.")])
    }

    @Test func theAskedLineStillWinsOverSentYou() throws {
        let digest = try routine("job_digest", title: "Digest")
        let read = try deliveries([delivered("e1", job: "job_digest", session: "asked", minutesAgo: 10, "delivered")],
                                  jobs: [job("job_digest")])
        let entries = build(routines: ["researcher": [digest]], runs: ["job_digest": [run("asked", minutesAgo: 10)]],
                            ledger: [try ledgerRow(session: "asked", profile: "researcher", prompt: "Which paper first?")],
                            replies: ["asked": "Which paper first?"], deliveries: ["researcher": read])
        #expect(entries[0].asked == "Which paper first?")
        #expect(entries[0].outcome == .replied("Which paper first?"))
    }

    @Test func aRemovedRoutinesRunPairsByItsSessionOrItsName() throws {
        let read = try deliveries([
            delivered("e1", job: "job_porto", session: "cron_job_porto_20261209_123000", minutesAgo: 150, "delivered"),
            delivered("e2", job: "job_lisbon", session: nil, minutesAgo: 90.5, "failed"),
        ])
        let entries = build(sessions: ["researcher": [
            session("cron_job_porto_20261209_123000", source: "cron", title: "Check the flight to Porto", startedMinutesAgo: 150),
            session("cron_job_lisbon_20261209_133000", source: "cron", title: "Check the flight to Lisbon", startedMinutesAgo: 90),
        ]], replies: ["cron_job_porto_20261209_123000": "TP1950 left on time."], deliveries: ["researcher": read])
        let outcomes = Dictionary(uniqueKeysWithValues: entries.map { ($0.title, $0.outcome) })
        #expect(outcomes["Check the flight to Porto"] == .sent("TP1950 left on time."))
        #expect(outcomes["Check the flight to Lisbon"] == .notSent)
        #expect(TaskFeedBuilder.legacyRunJob("cron_job_porto_20261209_123000") == "job_porto")
        #expect(TaskFeedBuilder.legacyRunJob("cron_a_b_20261209_123000") == "a_b")
        #expect(TaskFeedBuilder.legacyRunJob("local-abc") == nil && TaskFeedBuilder.legacyRunJob("cron_x_1796828400") == nil)
    }

    @Test func aFollowUpABotSetForItselfSaysSo() throws {
        let flight = try routine("job_flight", title: "Flight", repeat: "once", next: "2026-12-09T15:30:00Z")
        let watch = try routine("job_watch", title: "Watch", next: "2026-12-09T16:00:00Z")
        let digest = try routine("job_digest", title: "Digest", next: "2026-12-09T15:10:00Z")
        let read = try deliveries([delivered("e1", job: "job_flight", session: "f", minutesAgo: 10, "delivered")],
                                  jobs: [job("job_flight", setByBot: true), job("job_digest")])
        let entries = build(routines: ["researcher": [flight]], runs: ["job_flight": [run("f", minutesAgo: 10)]],
                            deliveries: ["researcher": read])
        #expect(entries[0].wake == .routine(oneTime: true, selfSet: true))
        // The one-time routine the Bot set is the follow-up, after the next wake.
        let wake = try #require(NextWake.pick(routines: [("researcher", digest), ("researcher", flight), ("researcher", watch)],
                                              setByBot: ["job_flight"], now: now))
        #expect(wake.next.routine.id == "job_digest" && !wake.next.isSelfSetFollowUp)
        #expect(wake.followUp?.routine.id == "job_flight" && wake.followUp?.isSelfSetFollowUp == true)
        let alone = try #require(NextWake.pick(routines: [("researcher", flight)], setByBot: ["job_flight"], now: now))
        #expect(alone.next.isSelfSetFollowUp && alone.followUp == nil)
    }

    // A daily job a Bot made from a chat carries an `origin` (`set_by_bot`), but it repeats: it is no
    // follow-up, it just hasn't run yet ("Follow-up it set itself: Tomorrow 4:00 · n8n-backup-daily").
    @Test func aRepeatingRoutineWithAnOriginIsNoFollowUp() throws {
        let backup = try routine("job_backup", title: "n8n-backup-daily", next: "2026-12-10T04:00:00Z")
        let digest = try routine("job_digest", title: "Digest", next: "2026-12-09T15:10:00Z")
        let wake = try #require(NextWake.pick(routines: [("researcher", digest), ("researcher", backup)],
                                              setByBot: ["job_backup"], now: now))
        #expect(wake.next.routine.id == "job_digest")
        #expect(wake.followUp == nil)
        let alone = try #require(NextWake.pick(routines: [("researcher", backup)], setByBot: ["job_backup"], now: now))
        #expect(alone.next.setByBot && !alone.next.isFollowUp && !alone.next.isSelfSetFollowUp)

        let read = try deliveries([delivered("e1", job: "job_backup", session: "b", minutesAgo: 10, "delivered")],
                                  jobs: [job("job_backup", setByBot: true)])
        let entries = build(routines: ["researcher": [backup]], runs: ["job_backup": [run("b", minutesAgo: 10)]],
                            deliveries: ["researcher": read])
        #expect(entries[0].wake == .routine(oneTime: false, selfSet: false))
    }

    // A one-shot schedule is one-time even where `repeat` doesn't say "once".
    @Test func aOneShotScheduleIsOneTime() throws {
        let data = try JSONSerialization.data(withJSONObject: ["job_id": "j", "name": "Check", "schedule": "once at 2026-12-10 04:00",
                                                               "repeat": "1 times", "enabled": true])
        let value = try #require(JSONValue.parse(data))
        let check = try #require(BotRoutine(json: value))
        #expect(check.isOneTime)
        #expect(check.isSelfSetFollowUp(setByBot: true) && !check.isSelfSetFollowUp(setByBot: false))
        #expect(try !routine("d", title: "Daily").isOneTime)
    }

}

@Suite struct TaskFeedStatusAndTreeTests {
    @Test func statusMapsEveryOutcomeAndAskedTakesPrecedence() {
        var entry = TaskFeedEntry(id: "e", bot: "researcher", wake: .routine(oneTime: false), title: "T", startedAt: now)
        #expect(entry.status == .idle)

        entry.outcome = .stayedQuiet
        #expect(entry.status == .idle)

        entry.outcome = .replied("Summary")
        #expect(entry.status == .readyForReview)

        entry.outcome = .sent("Summary")
        #expect(entry.status == .readyForReview)

        entry.outcome = .cardDone("Merged")
        #expect(entry.status == .readyForReview)

        entry.outcome = .note("In review")
        entry.cardColumn = "review"
        #expect(entry.status == .readyForReview)

        entry.outcome = .note("Blocked")
        entry.cardColumn = "blocked"
        #expect(entry.status == .blocked)

        entry.outcome = .failed("Timed out")
        #expect(entry.status == .failed)

        entry.outcome = .notSent
        #expect(entry.status == .failed)

        entry.outcome = .working("Running", detail: nil)
        #expect(entry.status == .running)

        entry.asked = "Approve?"
        #expect(entry.status == .needsYou, "waiting on the user wins over running/sent")
    }

    @Test func treeAttachesArtifactsFilesLinksCardsHelpersOutputAndSkills() throws {
        let digest = try routine("job_digest", title: "Daily digest")
        let spawned = BoardCard(id: "t_spawn", title: "Follow up on KV cache", column: "review",
                                assignee: "researcher", createdAt: now.addingTimeInterval(-600),
                                startedAt: now.addingTimeInterval(-600), sessionID: "cron_1")
        let scanned: [LibraryEntry] = [
            LibraryEntry(kind: .artifact, title: "Benchmark Chart", format: "html", ref: "benchmark-chart",
                         versions: 2, sessionID: "cron_1", profile: "researcher", chatTitle: "Daily digest", at: now),
            LibraryEntry(kind: .file, title: "daily-digest.md", format: "md", ref: "/workspace/reports/daily-digest.md",
                         sessionID: "cron_1", profile: "researcher", chatTitle: "Daily digest", at: now),
            LibraryEntry(kind: .file, title: "prompt.txt", format: "txt", ref: "/tmp/prompt.txt",
                         sessionID: "cron_1", profile: "researcher", chatTitle: "Daily digest", at: now, fromPerson: true),
            LibraryEntry(kind: .link, title: "KV Cache Paper", format: "arxiv.org", ref: "https://arxiv.org/abs/2612.01420",
                         sessionID: "cron_1", profile: "researcher", chatTitle: "Daily digest", at: now),
        ]
        let entries = TaskFeedBuilder.entries(
            bots: ["researcher"],
            routines: ["researcher": [digest]],
            runs: ["job_digest": [run("cron_1", minutesAgo: 30)]],
            sessions: ["researcher": [
                session("cron_1", source: "cron", title: "Daily digest", startedMinutesAgo: 30),
                session("sub_1", source: "subagent", title: "Compare KV papers", startedMinutesAgo: 29, ended: false, parent: "cron_1"),
            ]],
            cards: [.init(board: "app", projectID: "p1", card: spawned)],
            ledger: [], boardRequests: [], live: [],
            replies: ["cron_1": "Three new papers."],
            deliveries: [:],
            artifacts: ["cron_1": scanned],
            skills: ["cron_1": ["kv-cache-notes"]],
            now: now, calendar: utc
        )
        let digestRow = try #require(entries.first { $0.sessionID == "cron_1" })
        #expect(digestRow.children.map(\.id) == [
            "artifact:benchmark-chart",
            "file:/workspace/reports/daily-digest.md",
            "link:https://arxiv.org/abs/2612.01420",
            "card:app:t_spawn",
            "helper:sub_1",
            "skill:kv-cache-notes",
        ], "person attachments are skipped; produced artifacts, links, spawned cards, helpers and skills attach in order")

        let cardRow = try #require(entries.first { $0.id == "card:app:t_spawn" })
        #expect(cardRow.cardColumn == "review")
        #expect(cardRow.status == .readyForReview)
        #expect(cardRow.children.isEmpty, "a card never nests under itself")
    }

    @Test func scriptOnlyRunAddsOutputDocumentChild() throws {
        let heartbeat = try routine("job_hb", title: "NAS heartbeat")
        var scriptRun = CronRun(sessionID: nil, startedAt: now.addingTimeInterval(-600),
                                endedAt: now.addingTimeInterval(-595), summary: "tank ONLINE 71%",
                                failed: false, error: nil, messageCount: 0)
        scriptRun.outputID = "cron_output:job_hb:2026-12-09_14-50-00"
        let entries = build(bots: ["ops"], routines: ["ops": [heartbeat]], runs: ["job_hb": [scriptRun]])
        let row = try #require(entries.first)
        #expect(row.children.count == 1)
        #expect(row.children[0].kind == .output(outputID: "cron_output:job_hb:2026-12-09_14-50-00"))
        #expect(row.status == .readyForReview)
    }

    @Test func detailScansProducedArtifactsAndSkipsPersonAttachments() {
        let transcript = SessionTranscript(sessionID: "cron_1", messages: [
            SessionMessage(id: 1, role: "user", content: .text("Please check @file:/tmp/input.csv")),
            SessionMessage(id: 2, role: "assistant",
                           content: .text("Done. Saved report to `/workspace/reports/out.md` and see [arXiv](https://arxiv.org/abs/1234).")),
        ])
        let detail = TaskFeedDetail(transcript: transcript, profile: "researcher", chatTitle: "Digest")
        #expect(detail.artifacts.map(\.ref) == ["/workspace/reports/out.md", "https://arxiv.org/abs/1234"])
    }

    @Test func routineRunAttachesCardsSpawnedInCompressedContinuation() throws {
        let digest = try routine("job_digest", title: "Daily digest")
        let spawned = BoardCard(id: "t_comp", title: "Follow up after compression", column: "todo",
                                assignee: "researcher", createdAt: now.addingTimeInterval(-300),
                                startedAt: now.addingTimeInterval(-300), sessionID: "cron_1_part2")
        let entries = TaskFeedBuilder.entries(
            bots: ["researcher"],
            routines: ["researcher": [digest]],
            runs: ["job_digest": [run("cron_1", minutesAgo: 30)]],
            sessions: ["researcher": [
                session("cron_1", source: "cron", title: "Daily digest", startedMinutesAgo: 30),
                session("cron_1_part2", source: "cron", title: "Daily digest", startedMinutesAgo: 25, parent: "cron_1"),
            ]],
            cards: [.init(board: "app", projectID: "p1", card: spawned)],
            ledger: [], boardRequests: [], live: [],
            replies: ["cron_1": "Done."], deliveries: [:],
            now: now, calendar: utc
        )
        let row = try #require(entries.first { $0.sessionID == "cron_1" })
        #expect(row.children.map(\.id) == ["card:app:t_comp"])
    }
}
