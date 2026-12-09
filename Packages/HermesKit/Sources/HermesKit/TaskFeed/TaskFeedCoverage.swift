import Foundation

/// What Tasks and Routines couldn't read on their last check, by Bot (`docs/neo-tasks.md` §7).
///
/// A read that failed is kept with the Bot it was for, so the line under the chips speaks only of
/// the Bots they show: one Bot's failed routine list never reads as another's. A Bot the gateway
/// doesn't serve (`ProfileServing`) has no routines that fire and no gap.
public enum TaskFeedCoverage {
    public enum Source: Int, Hashable, Sendable, Comparable {
        case routines, sessions, board

        public static func < (lhs: Self, rhs: Self) -> Bool { lhs.rawValue < rhs.rawValue }
    }

    public struct Gap: Hashable, Sendable {
        public let source: Source
        /// The Bot (profile name) the read was for; nil for a read of the whole gateway (the Board).
        public let bot: String?

        public init(_ source: Source, bot: String?) {
            self.source = source
            self.bot = bot
        }
    }

    /// The gaps that concern `bots` (the chips' choice, in the chips' order): each Bot's own and
    /// the gateway's. In source order, then the Bots' order.
    public static func shown(_ gaps: Set<Gap>, bots: [String]) -> [Gap] {
        let order = Dictionary(bots.enumerated().map { ($1, $0) }, uniquingKeysWith: { first, _ in first })
        return gaps
            .filter { gap in gap.bot.map { order[$0] != nil } ?? true }
            .sorted { lhs, rhs in
                if lhs.source != rhs.source { return lhs.source < rhs.source }
                return (lhs.bot.flatMap { order[$0] } ?? -1) < (rhs.bot.flatMap { order[$0] } ?? -1)
            }
    }

    /// Bots a phrase names before it counts them instead.
    public static let namedBots = 3

    /// One phrase per source: "routines for Scout and Ada", "recent chats for 5 Bots", "the
    /// Board". `title` gives a Bot's name; `single` is true when the screen shows one Bot, whose
    /// name the chips already say.
    public static func phrases(_ gaps: [Gap], single: Bool = false, title: (String) -> String) -> [String] {
        var phrases: [String] = []
        for source in [Source.routines, .sessions, .board] {
            let bots = gaps.filter { $0.source == source }.compactMap(\.bot)
            let whole = gaps.contains { $0.source == source && $0.bot == nil }
            guard whole || !bots.isEmpty else { continue }
            let what: String = switch source {
            case .routines: String(localized: "routines")
            case .sessions: String(localized: "recent chats")
            case .board: String(localized: "the Board")
            }
            if whole || single || bots.isEmpty {
                phrases.append(what)
            } else if bots.count > namedBots {
                phrases.append(String(localized: "\(what) for \(bots.count) Bots"))
            } else {
                phrases.append(String(localized: "\(what) for \(bots.map(title).formatted(.list(type: .and)))"))
            }
        }
        return phrases
    }
}
