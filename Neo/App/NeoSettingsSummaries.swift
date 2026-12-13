import Foundation

extension AppsAndToolsModel {
    /// The Settings entry leads with the next action, not an inventory of connections.
    var settingsSummary: String {
        guard isOnline else { return String(localized: "Not connected") }
        guard hasLoaded else { return summary }
        if needsYouCount == 1 { return String(localized: "1 needs attention") }
        if needsYouCount > 1 { return String(localized: "\(needsYouCount) need attention") }
        return String(localized: "Manage connections and tools")
    }
}

extension MemoryModel {
    var settingsSummary: String {
        guard isOnline else { return String(localized: "Needs \(gatewayName) online") }
        guard list != nil else { return summary }
        if !pending.isEmpty { return String(localized: "\(pending.count) to review") }
        return String(localized: "What Hermes remembers about you")
    }
}

extension PasswordsModel {
    var settingsSummary: String {
        guard hasLoaded, isOnline, !needsBotMode, !needsNewerHermes, loadFailure == nil else { return summary }
        return String(localized: "Manage logins and password managers")
    }
}
