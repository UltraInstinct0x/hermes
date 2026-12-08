import Foundation

/// Which surface started each chat, learned from the dashboard's rows (`docs/inbox.md` §5).
///
/// Hermes Agent relabels the owner's own local chats (`cli`, `tui`, `gui`, `desktop`) to `source: "local"` and keeps
/// the creating surface in `created_source`. The API server's list sends only `source`, so a chat started in this
/// app reads `local` there; the dashboard's list (`hermes serve`, Bot Mode) carries `created_source`, which
/// `HermesSession` folds into its `source`. This keeps what the dashboard said and gives it to the API server's rows.
public struct SessionCreators: Equatable, Sendable {
    private var sources: [String: String] = [:]

    public init() {}

    /// Learns the creating surface of each dashboard row that says one. True when something new was learned.
    @discardableResult
    public mutating func learn(_ rows: [HermesSession]) -> Bool {
        var changed = false
        for row in rows {
            guard let source = row.source, !Self.isLocalLabel(source), sources[row.stableID] != source else { continue }
            sources[row.stableID] = source
            changed = true
        }
        return changed
    }

    /// The sessions with a `local` (or `gui`) row given the surface that started it, when the dashboard said one.
    /// Every other row is left as the gateway sent it.
    public func resolved(_ sessions: [HermesSession]) -> [HermesSession] {
        guard !sources.isEmpty else { return sessions }
        return sessions.map { session in
            guard let source = session.source, Self.isLocalLabel(source), let creator = sources[session.stableID] else {
                return session
            }
            var session = session
            session.source = creator
            return session
        }
    }

    static func isLocalLabel(_ source: String) -> Bool {
        let label = source.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return label == "local" || label == "gui"
    }
}
