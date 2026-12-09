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
    boardRequests: [BoardRequest] = [], live: [TaskFeedBuilder.LiveChat] = [], replies: [String: String] = [:]
) -> [TaskFeedEntry] {
    TaskFeedBuilder.entries(bots: bots, routines: routines, runs: runs, sessions: sessions, cards: cards, ledger: ledger,
                            boardRequests: boardRequests, live: live, replies: replies, now: now, calendar: utc)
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

    @Test func helpersFoldUnderTheirRunButCompressionContinuesTheChat() {
        let entries = build(sessions: ["researcher": [
            session("tg_1", source: "telegram", title: "Flights", startedMinutesAgo: 120),
            session("tg_2", source: "telegram", title: "Flights", startedMinutesAgo: 60, parent: "tg_1"),
            session("sub_1", source: "subagent", title: "Compare fares", startedMinutesAgo: 59, parent: "tg_2"),
        ]])
        #expect(entries.count == 1)
        let row = entries[0]
        #expect(row.wake == .platform("telegram"))
        #expect(row.startedAt == now.addingTimeInterval(-120 * 60), "a row proves the lineage's first wake")
        #expect(row.sessionID == "tg_2", "the chat opens at its newest part")
        #expect(row.helpers.map(\.sessionID) == ["sub_1"])
    }

    @Test func otherSessionsShowByWhereTheyStartedAndSkipCoveredSources() {
        let entries = build(sessions: ["researcher": [
            session("wh_1", source: "webhook", title: "Deploy finished", startedMinutesAgo: 30),
            session("app_1", source: "api_server", title: "From this app", startedMinutesAgo: 20),
            session("kb_1", source: "kanban", title: "Worker", startedMinutesAgo: 10),
            session("tg_old", source: "telegram", title: "Last week", startedMinutesAgo: 6 * 24 * 60),
        ]])
        #expect(entries.map(\.sessionID) == ["wh_1"])
        #expect(entries[0].outcome == .none)
    }

    @Test func aCardStandsForItsWorkerSessionButNotForTheChatThatMadeIt() {
        let card = BoardCard(id: "t_1", title: "Bump swift-collections", column: "running", assignee: "researcher",
                             startedAt: now.addingTimeInterval(-600), progress: (2, 5), sessionID: "tg_1")
        let entries = build(sessions: ["researcher": [
            session("tg_1", source: "telegram", title: "Please bump it", startedMinutesAgo: 30),
            session("kb_1", source: "kanban", title: "Bump swift-collections", startedMinutesAgo: 10, ended: false),
        ]], cards: [.init(board: "app", projectID: "p1", card: card)])
        #expect(Set(entries.map(\.id)) == ["card:app:t_1", "session:tg_1"])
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
        let entries = build(sessions: ["researcher": [session("tg_1", source: "telegram", title: "Trip", startedMinutesAgo: 30)]],
                            cards: [.init(board: "app", projectID: nil, card: card)],
                            ledger: [try ledgerRow(session: "tg_1", profile: "researcher", prompt: "Window or aisle?"),
                                     try ledgerRow(session: "tg_9", profile: "researcher", prompt: "Elsewhere")],
                            boardRequests: [request])
        #expect(entries.first { $0.sessionID == "tg_1" }?.asked == "Window or aisle?")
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
                            sessions: ["ops": [session("tg_ops", source: "telegram", startedMinutesAgo: 5)]],
                            cards: [.init(board: "app", projectID: nil, card: card)],
                            live: [.init(bot: "ops", key: "bot:ops", title: "Bot Chat", sessionID: nil, line: .thinking)])
        #expect(entries.isEmpty)
    }

    @Test func aLiveChatTakesItsSessionsRowOrStandsAlone() {
        let entries = build(sessions: ["researcher": [session("tg_1", source: "telegram", title: "Trip", startedMinutesAgo: 3, ended: false)]],
                            live: [
                                .init(bot: "researcher", key: "tg_1", title: "Trip", sessionID: "tg_1", line: .writing("Looking"),
                                      todos: .init(done: 1, total: 3), helpers: 2),
                                .init(bot: "researcher", key: "bot:researcher", title: "Bot Chat", sessionID: "bc", line: .thinking),
                                .init(bot: "researcher", key: "x", title: "Stopped", sessionID: nil, line: .failed("boom")),
                            ])
        #expect(entries.count == 2)
        #expect(entries.first { $0.sessionID == "tg_1" }?.outcome == .activity(.writing("Looking"), detail: "1 of 3 to-dos done · 2 helpers"))
        #expect(entries.first { $0.id == "chat:bot:researcher" }?.isLive == true)
    }
}

@Suite struct TaskFeedSectionsTests {
    private func entry(_ id: String, startedAt: Date?, live: Bool = false) -> TaskFeedEntry {
        TaskFeedEntry(id: id, bot: "b", wake: .chat, title: id, startedAt: startedAt,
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
        #expect(wake.oneTime == nil)
    }

    @Test func addsTheNextOneTimeRoutineWhenItIsAnotherOne() throws {
        let soon = try routine("s", title: "Soon", next: "2026-12-09T15:30:00Z")
        let once = try routine("o", title: "Check the flight", repeat: "once", next: "2026-12-09T16:00:00Z")
        let wake = try #require(NextWake.pick(routines: [("a", soon), ("a", once)], now: now))
        #expect(wake.next.routine.id == "s")
        #expect(wake.oneTime?.routine.id == "o")
        #expect(once.isOneTime && !soon.isOneTime)
        let alone = try #require(NextWake.pick(routines: [("a", once)], now: now))
        #expect(alone.next.routine.id == "o" && alone.oneTime == nil)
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
