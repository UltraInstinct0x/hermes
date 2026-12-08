import Foundation
import Testing
@testable import HermesKit

struct BoardRequestTests {
    private let gateway = UUID(uuid: (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 7))
    private let board = BoardInfo(slug: "hermes-app", name: "Hermes app")

    private func detail(status: String = "blocked", kind: String? = "needs_input", events: [BoardEvent], comments: [BoardComment] = [],
                        summary: String? = nil, failures: Int = 0) -> BoardCardDetail {
        BoardCardDetail(card: BoardCard(id: "t_8f31c4e8", title: "Write the App Store listing", column: status, assignee: "writer",
                                        latestSummary: summary, blockKind: kind, consecutiveFailures: failures,
                                        lastFailureError: failures > 0 ? "crashed" : nil),
                        comments: comments, events: events)
    }

    private func blocked(_ id: Int, _ reason: String?, at seconds: TimeInterval = 100) -> BoardEvent {
        BoardEvent(id: id, kind: "blocked", payload: reason.map { .object(["reason": .string($0), "kind": .string("needs_input")]) },
                   createdAt: Date(timeIntervalSince1970: seconds))
    }

    @Test func aBlockedCardAsksTheLatestBlocksQuestion() throws {
        let request = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [
            blocked(3, "Old question?", at: 50), BoardEvent(id: 4, kind: "unblocked"), blocked(9, "Which category: Developer Tools or Productivity?"),
        ])))
        #expect(request.id == BoardRequest.ID(gateway: gateway, board: "hermes-app", card: "t_8f31c4e8"))
        #expect(request.question == "Which category: Developer Tools or Productivity?")
        #expect(request.blockEventID == 9)
        #expect(request.askedAt == Date(timeIntervalSince1970: 100))
        #expect(request.boardName == "Hermes app")
    }

    @Test func withoutAReasonTheSummaryOrAPlainLineAsks() throws {
        let summary = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [blocked(2, nil)], summary: "Need the API key name")))
        #expect(summary.question == "Need the API key name")
        let plain = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [])))
        #expect(plain.question == "This card needs an answer to go on.")
        #expect(plain.blockEventID == nil)
    }

    @Test func onlyCardsWaitingOnAPersonAreRequests() {
        #expect(BoardRequest(gateway: gateway, board: board, detail: detail(kind: "transient", events: [blocked(1, "Rate limited")])) == nil)
        #expect(BoardRequest(gateway: gateway, board: board, detail: detail(events: [], failures: 3)) == nil)
        #expect(BoardRequest(gateway: gateway, board: board, detail: detail(status: "triage", events: [blocked(1, "Again?")])) == nil)
        #expect(BoardRequest(gateway: gateway, board: board, detail: detail(status: "ready", events: [blocked(1, "Done?")])) == nil)
        #expect(BoardRequest(gateway: gateway, board: board, detail: detail(kind: nil, events: [blocked(1, "Untyped")])) != nil)
        #expect(BoardRequest(gateway: gateway, board: board, detail: detail(kind: "capability", events: [blocked(1, "Needs gh")])) != nil)
    }

    @Test func anAnswerGoesOnlyToTheQuestionItWasWrittenFor() throws {
        let request = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [blocked(9, "Which category?")])))
        #expect(request.isStillAsked(by: detail(events: [blocked(9, "Which category?")])))
        #expect(!request.isStillAsked(by: detail(events: [blocked(9, "Which category?"), BoardEvent(id: 10, kind: "unblocked"),
                                                          blocked(12, "Which price?")])))
        #expect(!request.isStillAsked(by: detail(status: "ready", events: [blocked(9, "Which category?")])))
    }

    @Test func eachBlockIsItsOwnQuestion() throws {
        let first = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [blocked(9, "Which category?")])))
        let reread = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [blocked(9, "Which category?")])))
        #expect(first.questionID == reread.questionID, "A refresh of the same block keeps the draft and the receipt")
        let next = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [
            blocked(9, "Which category?"), BoardEvent(id: 10, kind: "unblocked"), blocked(12, "Which price?"),
        ])))
        #expect(next.id == first.id)
        #expect(next.questionID != first.questionID, "A new block starts a new answer and keeps the earlier receipt")
    }

    @Test func aCardMovedToBlockedByHandIsANewQuestion() throws {
        let answered = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [blocked(9, "Which category?")])))
        let moved = detail(kind: nil, events: [
            blocked(9, "Which category?"), BoardEvent(id: 10, kind: "unblocked"),
            BoardEvent(id: 14, kind: "status", payload: .object(["status": .string("blocked")]), createdAt: Date(timeIntervalSince1970: 300)),
        ])
        let reblocked = try #require(BoardRequest(gateway: gateway, board: board, detail: moved))
        #expect(reblocked.blockEventID == 14)
        #expect(reblocked.questionID != answered.questionID, "An earlier answer mustn't hide a card blocked again by hand")
        #expect(!answered.isStillAsked(by: moved))
        let other = detail(events: [blocked(9, "Which category?"),
                                    BoardEvent(id: 11, kind: "status", payload: .object(["status": .string("ready")]))])
        #expect(answered.isStillAsked(by: other), "Other status events aren't blocks")
    }

    @Test func aRetryDoesNotPostTheSameAnswerTwice() throws {
        let request = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [blocked(9, "Which category?")])))
        let answered = detail(events: [blocked(9, "Which category?")], comments: [
            BoardComment(id: 1, author: "dashboard", body: "Productivity", createdAt: Date(timeIntervalSince1970: 120)),
        ])
        #expect(request.hasComment("Productivity", in: answered))
        #expect(!request.hasComment("Developer Tools", in: answered))
        let earlier = detail(events: [blocked(9, "Which category?")], comments: [
            BoardComment(id: 1, author: "dashboard", body: "Productivity", createdAt: Date(timeIntervalSince1970: 20)),
        ])
        #expect(!request.hasComment("Productivity", in: earlier), "An answer to an earlier block isn't this one")
        let bot = detail(events: [blocked(9, "Which category?")], comments: [
            BoardComment(id: 1, author: "writer", body: "Productivity", createdAt: Date(timeIntervalSince1970: 120)),
        ])
        #expect(!request.hasComment("Productivity", in: bot))
    }

    @Test func theWatchAnswersACardWithATypedAnswerOnItsBlock() throws {
        let request = try #require(BoardRequest(gateway: gateway, board: board, detail: detail(events: [blocked(9, "Which category?")])))
        let card = WatchCompanion.RequestCard(board: request, source: "Writer · Write the App Store listing")
        #expect(card.id.card == request.id)
        #expect(card.id.row == nil)
        #expect(card.id.requestID == "card-t_8f31c4e8-9")
        guard case .clarify(let questions) = card.content else { Issue.record("not a question"); return }
        #expect(questions.map(\.prompt) == ["Which category?"])
        #expect(questions.first?.choices == [])
        let typed = WatchCompanion.RequestAnswer.clarify(["answer": .text("  Productivity ")])
        #expect(card.result(for: typed) != nil)
        #expect(card.boardAnswer(for: typed) == "Productivity")
        #expect(card.boardAnswer(for: .clarify(["answer": .text("  ")])) == nil)
        #expect(card.boardAnswer(for: .approval(.once)) == nil)
        let wire = try JSONDecoder().decode(WatchCompanion.RequestCard.self, from: JSONEncoder().encode(card))
        #expect(wire == card)
        #expect(wire.id.card == request.id)
    }

    @Test func boardCardsJoinTheWatchList() {
        let card = WatchCompanion.RequestCard(requestID: "card-1", source: "Writer", content: .clarify([]))
        #expect(WatchCompanion.Response.merging(.openRequests([], incomplete: false), boardCards: [card], boardsIncomplete: false)
                == .openRequests([card], incomplete: false))
        #expect(WatchCompanion.Response.merging(.openRequests([], incomplete: false), boardCards: [], boardsIncomplete: true)
                == .openRequests([], incomplete: true))
        #expect(WatchCompanion.Response.merging(.unavailable, boardCards: [card], boardsIncomplete: false)
                == .openRequests([card], incomplete: true))
        #expect(WatchCompanion.Response.merging(.unavailable, boardCards: [], boardsIncomplete: false) == .unavailable)
    }
}
