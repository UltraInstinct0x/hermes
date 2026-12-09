import Foundation

/// The profile whose chat a card's `session_id` is (`docs/board.md` §1, Open Chat).
///
/// Hermes stamps a card's `session_id` only with a chat that exists in the creating profile's own
/// `state.db` (`_persisted_session_id` at `eb729a56`), and records that profile as `created_by`
/// (`_persisted_identity`, the creating profile's name). A card made by a worker inherits its
/// creator card's `session_id` (`inherit_creator_origin`), so `created_by` names the worker's
/// profile while the chat still lives where the first card was made: the `created` event's
/// `creator_task_id` leads back to it while the session stays the same.
///
/// `created_by` can also be `dashboard`, `user` or `worker`, which name no profile: those cards
/// fall back to the gateway's own profile. Opening the chat in the gateway's profile when another
/// profile made it opened an empty chat (2026-12-09, a card `hermesbot` made for `appdev`).
public enum BoardCardChatOwner {
    /// What one card says about its chat's origin.
    public struct Origin: Hashable, Sendable {
        public var createdBy: String?
        public var sessionID: String?
        /// The card whose worker made this one (the `created` event's `creator_task_id`).
        public var creatorTaskID: String?

        public init(createdBy: String?, sessionID: String?, creatorTaskID: String?) {
            self.createdBy = createdBy
            self.sessionID = sessionID
            self.creatorTaskID = creatorTaskID
        }

        public init(_ detail: BoardCardDetail) {
            self.init(createdBy: detail.card.createdBy, sessionID: detail.card.sessionID, creatorTaskID: detail.creatorTaskID)
        }
    }

    /// Identities Hermes writes into `created_by` that are no profile.
    public static let notProfiles: Set<String> = ["dashboard", "user", "worker", ""]
    /// How far back a chain of worker-made cards is followed.
    public static let maxHops = 6

    /// The owning profile, or nil to use the gateway's own. `profiles` are the gateway's profile
    /// names (nil when unknown: any name that isn't one of `notProfiles` is taken); `creator`
    /// reads another card's origin.
    public static func profile(for origin: Origin, profiles: Set<String>?,
                               isolation: isolated (any Actor)? = #isolation,
                               creator: (String) async -> Origin?) async -> String? {
        guard let session = origin.sessionID, !session.isEmpty else { return nil }
        var current = origin
        var seen: Set<String> = []
        for _ in 0..<maxHops {
            guard let parentID = current.creatorTaskID, seen.insert(parentID).inserted,
                  let parent = await creator(parentID), parent.sessionID == session else { break }
            current = parent
        }
        return name(current.createdBy, profiles: profiles)
    }

    static func name(_ createdBy: String?, profiles: Set<String>?) -> String? {
        guard let name = createdBy?.trimmingCharacters(in: .whitespaces), !notProfiles.contains(name) else { return nil }
        if let profiles, !profiles.contains(name) { return nil }
        return name
    }
}

public extension BoardCardDetail {
    /// The card whose worker made this one: the `created` event's `creator_task_id`.
    var creatorTaskID: String? {
        events.first { $0.kind == "created" }?.payload?["creator_task_id"]?.stringValue
    }
}
