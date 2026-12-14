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
    /// A script-only run's id in the runs list (`cron_output:<job>:<stem>`), which names its output doc.
    public var outputID: String?
    /// The routine this run belongs to, when the gateway still lists it.
    public var routineID: String?
    /// When that routine runs again ("Then", run detail).
    public var nextRunAt: Date?
    public var card: CardRef?
    /// The Board column when this entry is a card (`running`, `review`, `blocked`, `done`, ...).
    public var cardColumn: String?
    /// A stopped or Triage card, which waits for a person to act on it (`BoardFollowUp`).
    public var followUp: BoardFollowUp.Kind?
    /// Helper runs (`source == "subagent"`) folded under this run.
    public var helpers: [Helper] = []
    /// Artifacts, files, links, spawned cards, helper sessions, outputs and skills produced by this run.
    public var children: [Child] = []
    /// A live chat's activity key (`UnreadStore` keys), so detail reads its loaded chat.
    public var liveKey: String?

    /// Going on now: shown under Now, whatever day it started.
    public var isLive: Bool {
        switch outcome {
        case .working, .activity: true
        default: false
        }
    }

    /// Waits on the person: an asked line, or a stopped or Triage card.
    public var waitsOnPerson: Bool { asked != nil || followUp != nil }

    /// Semantic status for the row's leading indicator and status label (`docs/neo-tasks.md` §1).
    public var status: TaskFeedStatus {
        if asked != nil { return .needsYou }
        if isLive { return .running }
        switch outcome {
        case .working, .activity:
            return .running
        case .failed, .notSent:
            return .failed
        case .sent, .replied, .cardDone:
            return .readyForReview
        case .stayedQuiet, .none:
            return .idle
        case .note:
            if cardColumn == "blocked" { return .blocked }
            if cardColumn == "review" { return .readyForReview }
            return .idle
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

    /// One nested item produced or spawned by a task (`docs/neo-tasks.md` §1a).
    public struct Child: Identifiable, Hashable, Sendable {
        public enum MediaKind: Hashable, Sendable {
            case picture, video
        }

        public enum Kind: Hashable, Sendable {
            case artifact(format: String, ref: String, versions: Int)
            case file(format: String, path: String, media: MediaKind?)
            case link(host: String, url: String)
            case output(outputID: String?)
            case helper(sessionID: String, isLive: Bool)
            case card(CardRef, column: String)
            case skill(name: String)
        }

        public var id: String
        public var title: String
        public var kind: Kind

        public init(id: String, title: String, kind: Kind) {
            self.id = id
            self.title = title
            self.kind = kind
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

/// High-level state of a Tasks row, driving its leading status indicator and status label.
public enum TaskFeedStatus: Hashable, Sendable {
    case running
    case needsYou
    case readyForReview
    case blocked
    case failed
    case idle
}

/// What woke a Bot (`docs/neo-tasks.md` §1): the row's header after the Bot's name. Only a Bot's own
/// work has a row (`TaskFeedSource`): a chat on Discord, Telegram or in this app never wakes one.
public enum WakeReason: Hashable, Sendable {
    /// One of its routines. `oneTime` is a routine set to run once (`BotRoutine.isOneTime`); `selfSet` a
    /// one-time routine a Bot set for itself (`CronDeliveries.Job.setByBot`, `isSelfSetFollowUp`).
    case routine(oneTime: Bool, selfSet: Bool = false)
    case card
    /// A helper (`source == "subagent"`) whose run has no row of its own, such as one a chat started.
    case helper
}
