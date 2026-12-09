import Foundation

/// Which stored sessions are a Bot's own work, by the `source` Hermes gives a session when it makes
/// it (`docs/neo-tasks.md` §2). Tasks is the work a Bot did on its own; a conversation someone had
/// with it is a chat, whatever it was had on.
///
/// An allowlist, because the other side is an open set: Hermes accepts any platform a plugin
/// registers (`Platform._missing_`, `gateway/config.py`), so Discord, Telegram, Slack, WhatsApp,
/// Signal, email, a terminal (`cli`, `tui`, `local`), this app (`api_server`, `desktop`), a group
/// chat (`bot_room`), a webhook and any source this build doesn't know are not tasks. At the pinned
/// `eb729a56` only Hermes's own runners write these three:
///
/// - `cron`: a routine's run (`gateway/session_cron.py`), a follow-up a Bot set included (a one-time routine).
/// - `kanban`: a Board card's worker (`gateway/session_kanban.py`); the card stands for it.
/// - `subagent`: a helper a run handed work to (`agent/subagents/child_run.py`).
public enum TaskFeedSource: Hashable, Sendable {
    case routine
    case card
    case helper

    /// Nil for a chat, and for any source that isn't one of Hermes's own runners.
    public init?(source: String?) {
        switch source?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "cron": self = .routine
        case "kanban": self = .card
        case "subagent": self = .helper
        default: return nil
        }
    }

    /// The session is a Bot's own work, so Tasks may show it or a live line for it.
    public static func isBotWork(_ session: HermesSession) -> Bool {
        TaskFeedSource(source: session.source) != nil
    }
}
