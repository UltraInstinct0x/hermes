import Foundation

/// What a blocked card asks of a person, one rule for every place that counts cards: Needs You
/// and the nav badge (`BoardRequest.isWaiting`), and a Bot Chat's card badge (`BotTaskStrip`).
///
/// Hermes's block kinds (`VALID_BLOCK_KINDS` at `eb729a56`): `needs_input` and `capability` wait
/// for a person, as does an untyped block; `transient` marks a maybe-flaky failure, and a card the
/// failure breaker parked after its tries (`consecutive_failures` with `last_failure_error`) gave
/// up. Those two are stopped: nobody is asked anything, so they don't need you; a person retries
/// them (back to Ready) or marks them done. They were counted as needing you in the badge and not
/// in Needs You (2026-12-09).
public enum BoardCardAttention: Hashable, Sendable {
    /// Waiting for a person's answer.
    case needsYou
    /// Stopped after a flaky failure or its tries: retry it or mark it done.
    case stopped

    /// The attention a card needs, or nil when it isn't blocked.
    public init?(_ card: BoardCard) {
        guard card.column == "blocked" else { return nil }
        switch card.state() {
        case .needsYou: self = .needsYou
        default: self = .stopped
        }
    }
}

public extension BoardCard {
    var attention: BoardCardAttention? { BoardCardAttention(self) }
}

public extension BoardWorkflow {
    /// A stopped card can go back to Ready from where it is (`PATCH status: ready` unblocks it).
    func allowsRetry(_ card: BoardCard) -> Bool {
        card.attention == .stopped && allows(from: card.column, to: "ready")
    }
}
