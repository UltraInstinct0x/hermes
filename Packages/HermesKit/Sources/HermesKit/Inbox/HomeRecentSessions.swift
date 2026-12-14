import Foundation

/// Home shows conversations and a separate group of helpers, not automated work from Tasks.
public enum HomeRecentSessions {
    public static let excludedSources = ["cron", "kanban", "automation"]

    public static func includes(_ session: HermesSession) -> Bool {
        let source = session.source?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() ?? ""
        guard source.isEmpty || source == "unknown" else { return !excludedSources.contains(source) }
        let title = session.title?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() ?? ""
        return !session.stableID.hasPrefix("cron_")
            && title.range(of: #"^(s[0-9]+ )?proactive wake( #[0-9]+)?$"#, options: .regularExpression) == nil
    }
}
