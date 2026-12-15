import Foundation

/// A Board card waiting for a person's answer, as Needs You shows it (`docs/neo-requests.md`,
/// Board questions). The card itself is the durable request: it stays `blocked` until someone
/// answers, across restarts and with no timeout. The answer goes back as a comment, then the card
/// moves to Ready, which unblocks it for the dispatcher (`docs/board.md` §1, Answer a blocked card).
public struct BoardRequest: Identifiable, Hashable, Sendable {
    public struct ID: Hashable, Codable, Sendable {
        /// The app's gateway (workspace) the card was read from.
        public let gateway: UUID
        public let board: String
        public let card: String

        public init(gateway: UUID, board: String, card: String) {
            self.gateway = gateway
            self.board = board
            self.card = card
        }
    }

    public let id: ID
    public let boardName: String?
    public let card: BoardCard
    /// What the card asks: the latest block's reason, else its latest summary.
    public let question: String
    /// The `blocked` event the question came from. An answer is sent only while it is still the
    /// card's latest block, so an answer never lands on a newer question it wasn't written for.
    public let blockEventID: Int?
    public let askedAt: Date?
    /// Prototype: the picks the block offers (proposed contract, `options(in:)`).
    public var options: [String] = []
    /// Prototype: the cards that wait for this one (its children), so Home can say what the answer unblocks.
    public var blocks: [BoardLinkedCard] = []

    /// One question on one card: a card that blocks again asks a new question, with its own
    /// draft in the hub and its own receipt under Earlier.
    public struct QuestionID: Hashable, Sendable {
        public let card: ID
        public let block: Int?
    }

    public var questionID: QuestionID { QuestionID(card: id, block: blockEventID) }

    public init(id: ID, boardName: String?, card: BoardCard, question: String, blockEventID: Int?, askedAt: Date?) {
        self.id = id
        self.boardName = boardName
        self.card = card
        self.question = question
        self.blockEventID = blockEventID
        self.askedAt = askedAt
    }

    /// A card waiting on a person (`BoardCardAttention.needsYou`, the rule the card badge uses
    /// too): not a flaky block (`transient`) or a run that gave up, which are stopped. A card
    /// blocked twice for the same reason moves to Triage (`block_loop_detected`) and is left to the Board.
    public static func isWaiting(_ card: BoardCard) -> Bool {
        card.attention == .needsYou
    }

    /// The request a card's detail describes, or nil when it no longer waits on a person.
    public init?(gateway: UUID, board: BoardInfo, detail: BoardCardDetail) {
        guard Self.isWaiting(detail.card) else { return nil }
        let block = Self.latestBlock(in: detail)
        let question = detail.question?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        self.init(id: ID(gateway: gateway, board: board.slug, card: detail.card.id), boardName: board.name,
                  card: detail.card,
                  question: question.isEmpty ? String(localized: "This card needs an answer to go on.") : question,
                  blockEventID: block?.id, askedAt: block?.createdAt ?? detail.card.createdAt)
        options = Self.options(in: detail)
        blocks = detail.linkedCards.filter { detail.children.contains($0.id) }
    }

    /// Whether `detail` still asks this question: the card is still waiting, on the same block.
    public func isStillAsked(by detail: BoardCardDetail) -> Bool {
        Self.isWaiting(detail.card) && Self.latestBlock(in: detail)?.id == blockEventID
    }

    /// Whether this answer is already on the card since the question was asked: a retry after
    /// the comment went through but the move didn't must not post it twice.
    public func hasComment(_ answer: String, in detail: BoardCardDetail) -> Bool {
        let since = Self.latestBlock(in: detail)?.createdAt ?? .distantPast
        return detail.comments.contains { comment in
            comment.author == BoardRequest.author && comment.body == answer && (comment.createdAt ?? .distantFuture) >= since
        }
    }

    /// Who the app's comments are from (`POST /tasks/{id}/comments`, `author`).
    public static let author = "dashboard"

    /// The event that put the card in Blocked. Hermes records a worker's block and a move to
    /// Blocked on the Board alike as `blocked` (`kanban_db.block_task`); a plain `status` event
    /// into Blocked counts too, so a card moved there by hand is never mistaken for one already
    /// answered.
    /// Proposed contract (prototype): the picks a block offers, from its `options` list. The S35
    /// card contract carries none yet, so only the mock sends them.
    public static func options(in detail: BoardCardDetail) -> [String] {
        guard case .array(let items)? = latestBlock(in: detail)?.payload?["options"] else { return [] }
        return items.compactMap(\.stringValue)
    }

    private static func latestBlock(in detail: BoardCardDetail) -> BoardEvent? {
        detail.events.last { event in
            switch event.kind {
            case "blocked", "block_loop_detected": true
            case "status": event.payload?["status"]?.stringValue == "blocked"
            default: false
            }
        }
    }
}
