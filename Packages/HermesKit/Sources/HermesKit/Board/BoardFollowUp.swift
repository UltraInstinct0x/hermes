import Foundation

/// A Board card nobody is working on that waits for a person to look at it, in Needs You and
/// Tasks (`docs/neo-requests.md`, Stopped and Triage cards): a stopped card (a flaky block, or a
/// run that gave up after its tries) needs a Retry or Mark Done, and a card in Triage waits for
/// someone to write it up or move it on. Nobody asked a question, so there is nothing to answer;
/// the card only stays visible until someone acts on it, here or on the Board. A Bot Chat's card
/// list showed them while Needs You didn't (2026-12-15).
public struct BoardFollowUp: Identifiable, Hashable, Sendable {
    public enum Kind: Hashable, Sendable {
        /// Stopped: `tries` when its run gave up after them, nil for a flaky block.
        case stopped(tries: Int?)
        case triage
        /// In Review: the work is done and waits for a person's Approve (the PR merge is the
        /// approval). Without this Needs You never showed it and Approve was easy to miss (2026-12-16).
        case review
    }

    public let id: BoardRequest.ID
    public let boardName: String?
    public let projectID: String?
    public let card: BoardCard
    public let kind: Kind
    /// The workflow lets a person send it back to Ready (`BoardWorkflow.allowsRetry`).
    public let canRetry: Bool
    /// The workflow lets a person move it to Done from where it is.
    public let canMarkDone: Bool

    /// What a card waits for from a person, or nil when it waits on nobody (or on an answer, which
    /// is a `BoardRequest`).
    public static func kind(of card: BoardCard) -> Kind? {
        if card.attention == .stopped {
            if case .gaveUp(let tries) = card.state() { return .stopped(tries: tries) }
            return .stopped(tries: nil)
        }
        switch card.column {
        case "triage": return .triage
        case "review": return .review
        default: return nil
        }
    }

    /// The card as a follow-up, or nil when it doesn't wait for a person to look at it. Without
    /// the workflow nothing is offered but opening the card.
    public init?(gateway: UUID, board: BoardInfo, card: BoardCard, workflow: BoardWorkflow?) {
        guard let kind = Self.kind(of: card) else { return nil }
        self.id = BoardRequest.ID(gateway: gateway, board: board.slug, card: card.id)
        self.boardName = board.name
        self.projectID = board.projectID ?? card.projectID
        self.card = card
        self.kind = kind
        self.canRetry = workflow?.allowsRetry(card) ?? false
        self.canMarkDone = workflow?.allows(from: card.column, to: "done") ?? false
    }

    /// When it started waiting, as near as the board says: the last word from its run, else
    /// when it was made.
    public var since: Date? {
        switch kind {
        case .stopped: card.lastHeartbeatAt ?? card.currentRunStartedAt ?? card.startedAt ?? card.createdAt
        case .triage: card.createdAt
        case .review: card.lastHeartbeatAt ?? card.startedAt ?? card.createdAt
        }
    }

    /// What it says about itself: the failure that stopped it, else its latest summary.
    public var detail: String? {
        let text: String?
        switch kind {
        case .stopped: text = card.lastFailureError ?? card.latestSummary
        case .triage: text = card.latestSummary ?? card.body
        case .review: text = card.latestSummary
        }
        let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? nil : trimmed
    }

    /// Every follow-up on one board, newest first.
    public static func all(gateway: UUID, board: BoardInfo, snapshot: BoardSnapshot, workflow: BoardWorkflow?) -> [BoardFollowUp] {
        snapshot.lanes.flatMap(\.cards)
            .compactMap { BoardFollowUp(gateway: gateway, board: board, card: $0, workflow: workflow) }
            .sorted { ($0.since ?? .distantPast) > ($1.since ?? .distantPast) }
    }
}
