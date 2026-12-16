import Foundation
import Testing
@testable import HermesKit

// Stopped and Triage cards in Needs You and Tasks (`docs/neo-requests.md`, `docs/neo-tasks.md` §1).

private let utc: Calendar = {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "UTC")!
    return calendar
}()

/// 2026-12-09 15:00 UTC.
private let now = Date(timeIntervalSince1970: 1_796_828_400)
private let gateway = UUID()

struct BoardFollowUpTests {
    private let workflow = BoardWorkflow(
        columns: ["triage", "todo", "ready", "blocked", "done"].map { BoardColumn(key: $0, label: $0) },
        manual: ["blocked": ["done", "ready", "todo", "triage"], "triage": ["ready", "todo"]]
    )

    private func card(_ id: String, _ column: String, assignee: String = "apollo", kind: String? = nil,
                      failures: Int = 0, error: String? = nil, daysAgo: Double = 3) -> BoardCard {
        var card = BoardCard(id: id, title: "Card \(id)", column: column, assignee: assignee,
                             createdAt: now.addingTimeInterval(-daysAgo * 86_400))
        card.blockKind = kind
        card.consecutiveFailures = failures
        card.lastFailureError = error
        return card
    }

    @Test func stoppedAndTriageCardsWaitForAPerson() {
        #expect(BoardFollowUp.kind(of: card("a", "blocked", kind: "transient")) == .stopped(tries: nil))
        #expect(BoardFollowUp.kind(of: card("b", "blocked", kind: "transient", failures: 3, error: "timeout")) == .stopped(tries: 3))
        #expect(BoardFollowUp.kind(of: card("c", "triage")) == .triage)
        // A question is a `BoardRequest`, not a follow-up; cards moving on their own wait on nobody.
        #expect(BoardFollowUp.kind(of: card("d", "blocked")) == nil)
        for column in ["todo", "ready", "running", "done"] {
            #expect(BoardFollowUp.kind(of: card("e", column)) == nil)
        }
        // Review waits for a person's Approve (2026-12-16: Needs You never showed it).
        #expect(BoardFollowUp.kind(of: card("f", "review")) == .review)
    }

    @Test func everyBoardsStoppedAndTriageCardsAreListedWithTheBoardsActions() {
        let apollo = BoardInfo(slug: "apollo", name: "Apollo")
        let appdev = BoardInfo(slug: "appdev", name: "App Dev", projectID: "p_app")
        let apolloCards = BoardSnapshot(lanes: [
            BoardLane(key: "blocked", cards: [
                card("t_1", "blocked", kind: "transient", failures: 2, error: "The model provider timed out.", daysAgo: 4),
                card("t_2", "blocked", kind: "transient", daysAgo: 2),
                card("t_3", "blocked", kind: "needs_input"),
            ]),
            BoardLane(key: "ready", cards: [card("t_4", "ready")]),
        ])
        let appdevCards = BoardSnapshot(lanes: [
            BoardLane(key: "triage", cards: [card("t_5", "triage", assignee: "appdev"), card("t_6", "triage", assignee: "appdev")]),
        ])
        let stopped = BoardFollowUp.all(gateway: gateway, board: apollo, snapshot: apolloCards, workflow: workflow)
        let triage = BoardFollowUp.all(gateway: gateway, board: appdev, snapshot: appdevCards, workflow: workflow)
        #expect(stopped.map(\.id.card) == ["t_2", "t_1"], "newest first; the question and the Ready card aren't follow-ups")
        #expect(stopped.allSatisfy { $0.canRetry && $0.canMarkDone && $0.boardName == "Apollo" })
        #expect(stopped.last?.detail == "The model provider timed out.")
        #expect(triage.count == 2)
        #expect(triage.allSatisfy { !$0.canRetry && !$0.canMarkDone && $0.projectID == "p_app" && $0.kind == .triage })
        // Without the workflow the cards still show, only without Retry and Mark Done.
        let unread = BoardFollowUp.all(gateway: gateway, board: apollo, snapshot: apolloCards, workflow: nil)
        #expect(unread.count == 2 && unread.allSatisfy { !$0.canRetry && !$0.canMarkDone })
    }

    @Test func tasksKeepsOldStoppedAndTriageCardsUnderNow() throws {
        let cards: [TaskFeedBuilder.Card] = [
            .init(board: "apollo", projectID: nil, card: card("t_1", "blocked", kind: "transient", failures: 3, error: "timeout", daysAgo: 5)),
            .init(board: "apollo", projectID: nil, card: card("t_2", "blocked", kind: "transient", daysAgo: 5)),
            .init(board: "appdev", projectID: nil, card: card("t_5", "triage", assignee: "appdev", daysAgo: 5)),
            .init(board: "appdev", projectID: nil, card: card("t_7", "ready", assignee: "appdev", daysAgo: 5)),
        ]
        let entries = TaskFeedBuilder.entries(
            bots: ["apollo", "appdev"], routines: [:], runs: [:], sessions: [:], cards: cards,
            ledger: [], boardRequests: [], live: [], replies: [:], deliveries: [:], now: now, calendar: utc
        )
        #expect(Set(entries.map(\.id)) == ["card:apollo:t_1", "card:apollo:t_2", "card:appdev:t_5"],
                "an old Ready card is still left out")
        let gaveUp = try #require(entries.first { $0.id == "card:apollo:t_1" })
        #expect(gaveUp.outcome == .failed("Stopped after 3 tries"))
        #expect(gaveUp.status == .failed)
        let flaky = try #require(entries.first { $0.id == "card:apollo:t_2" })
        #expect(flaky.outcome == .note("Stopped"))
        #expect(flaky.status == .blocked)
        let triage = try #require(entries.first { $0.id == "card:appdev:t_5" })
        #expect(triage.outcome == .note("Triage"))
        #expect(triage.bot == "appdev")
        for entry in entries {
            #expect(entry.waitsOnPerson)
            #expect(TaskFeedSections.section(for: entry, now: now, calendar: utc) == .now)
        }
    }

    @Test func aFollowUpFromTodayStaysUnderToday() throws {
        let fresh = card("t_8", "triage", daysAgo: 0.01)
        let entries = TaskFeedBuilder.entries(
            bots: ["apollo"], routines: [:], runs: [:], sessions: [:],
            cards: [.init(board: "apollo", projectID: nil, card: fresh)],
            ledger: [], boardRequests: [], live: [], replies: [:], deliveries: [:], now: now, calendar: utc
        )
        let entry = try #require(entries.first)
        #expect(TaskFeedSections.section(for: entry, now: now, calendar: utc) == .today)
    }

    @Test func aNeedsYouCardShowsItsTasksRowHoweverOld() throws {
        let gaveUp = try #require(TaskFeedBuilder.entry(
            for: card("t_1", "blocked", kind: "transient", failures: 3, error: "timeout", daysAgo: 30),
            board: "apollo", projectID: "p_1"))
        #expect(gaveUp.status == .failed)
        #expect(gaveUp.outcome == .failed("Stopped after 3 tries"))
        #expect(gaveUp.bot == "apollo")
        #expect(gaveUp.card == .init(board: "apollo", id: "t_1", projectID: "p_1"))

        let stopped = try #require(TaskFeedBuilder.entry(for: card("t_2", "blocked", kind: "transient", daysAgo: 30),
                                                         board: "apollo", projectID: nil))
        #expect(stopped.status == .blocked)
        #expect(stopped.outcome == .note("Stopped"))

        let triage = try #require(TaskFeedBuilder.entry(for: card("t_3", "triage", assignee: "appdev", daysAgo: 30),
                                                        board: "appdev", projectID: nil))
        #expect(triage.status == .idle)
        #expect(triage.outcome == .note("Triage"))
    }
}
