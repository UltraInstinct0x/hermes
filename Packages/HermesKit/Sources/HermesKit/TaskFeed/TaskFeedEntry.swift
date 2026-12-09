import Foundation

// Tasks (Neo): a read-only run log per Bot of what woke it, what it worked on, what it said or
// asked, and when it wakes next (`docs/neo-tasks.md`). Nothing here is stored: every row is built
// again from what the gateway already keeps (sessions, routines and their runs, Board cards, the
// request ledger) and what the app already follows live. Titles, replies and questions are the
// person's and the Bots' words: never log them.

/// One row of the feed: one wake of one Bot.
public struct TaskFeedEntry: Identifiable, Hashable, Sendable {
    /// Stable across refreshes: a routine run by its job and chat (or start, while it has no chat),
    /// a session by its lineage, a card by its board and id, a live chat by its key.
    public var id: String
    /// The Bot's profile name.
    public var bot: String
    public var wake: WakeReason
    /// The routine's, card's or chat's title.
    public var title: String
    public var startedAt: Date?
    public var endedAt: Date?
    public var outcome: Outcome
    /// What the Bot asked the person in this run that still waits (`docs/neo-tasks.md` §3).
    public var asked: String?
    /// The run's stored chat, and the profile that keeps it.
    public var sessionID: String?
    public var profile: String?
    /// A script-only run (`ScriptRunOutput`): it has no chat, and this is what its script printed,
    /// as far as Hermes's runs row shows it. Nil when it printed nothing to show.
    public var output: String?
    public var isScriptOnly = false
    /// The routine this run belongs to, when the gateway still lists it.
    public var routineID: String?
    /// When that routine runs again ("Then", run detail).
    public var nextRunAt: Date?
    public var card: CardRef?
    /// Helper runs (`source == "subagent"`) folded under this run.
    public var helpers: [Helper] = []
    /// A live chat's activity key (`UnreadStore` keys), so detail reads its loaded chat.
    public var liveKey: String?

    /// Going on now: shown under Now, whatever day it started.
    public var isLive: Bool {
        switch outcome {
        case .working, .activity: true
        default: false
        }
    }

    public init(id: String, bot: String, wake: WakeReason, title: String, startedAt: Date?, endedAt: Date? = nil,
                outcome: Outcome = .none, asked: String? = nil, sessionID: String? = nil, profile: String? = nil,
                routineID: String? = nil, nextRunAt: Date? = nil, card: CardRef? = nil, liveKey: String? = nil) {
        self.id = id
        self.bot = bot
        self.wake = wake
        self.title = title
        self.startedAt = startedAt
        self.endedAt = endedAt
        self.outcome = outcome
        self.asked = asked
        self.sessionID = sessionID
        self.profile = profile
        self.routineID = routineID
        self.nextRunAt = nextRunAt
        self.card = card
        self.liveKey = liveKey
    }

    /// The Board card a row is about.
    public struct CardRef: Hashable, Sendable {
        public var board: String
        public var id: String
        public var projectID: String?

        public init(board: String, id: String, projectID: String?) {
            self.board = board
            self.id = id
            self.projectID = projectID
        }
    }

    /// A helper's stored run, folded under the run that started it.
    public struct Helper: Identifiable, Hashable, Sendable {
        public var sessionID: String
        public var title: String
        public var isLive: Bool
        public var id: String { sessionID }

        public init(sessionID: String, title: String, isLive: Bool) {
            self.sessionID = sessionID
            self.title = title
            self.isLive = isLive
        }
    }

    /// The row's outcome line (`docs/neo-tasks.md` §3).
    public enum Outcome: Hashable, Sendable {
        /// Running now, in words that shimmer ("Running", "Working"), with a count when known
        /// ("2 of 5 cards").
        case working(String, detail: String?)
        /// A live chat turn: its activity line, with to-dos and helpers when its chat is loaded.
        case activity(ActivityLine, detail: String?)
        case failed(String)
        /// The first line of what the run said.
        case replied(String)
        /// A routine run whose result reached the person (the ledger's `delivered`), with the first line of
        /// what it said once its chat is read.
        case sent(String?)
        /// A routine run whose result didn't reach the person (the ledger's `failed`).
        case notSent
        /// A routine run that chose to say nothing: the ledger's `suppressed`, else `CronSilence`.
        case stayedQuiet
        /// A card finished, with its latest handoff summary.
        case cardDone(String?)
        /// Where a card stands that is neither running nor done ("In review").
        case note(String)
        case none
    }
}

/// What woke a Bot (`docs/neo-tasks.md` §1): the row's header after the Bot's name.
public enum WakeReason: Hashable, Sendable {
    /// One of its routines. `oneTime` is a routine set to run once (`BotRoutine.isOneTime`); `selfSet` a
    /// one-time routine a Bot set for itself (`CronDeliveries.Job.setByBot`, `isSelfSetFollowUp`).
    case routine(oneTime: Bool, selfSet: Bool = false)
    case card
    /// A message on another surface, by the session's `source` (`telegram`, `webhook`…).
    case platform(String)
    /// A chat in this app, or its Bot Chat.
    case chat

    /// From a session's `source`, and for a routine run its routine's `repeat`.
    public init(source: String?, repeatDescription: String? = nil) {
        let source = source?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() ?? ""
        switch SessionOrigin(source: source) {
        case .scheduled: self = .routine(oneTime: repeatDescription == "once")
        case .thisApp: self = .chat
        case .otherPlatform: self = source == "kanban" ? .card : .platform(source)
        }
    }
}
