extension SetupSummary {
    /// Keep exceptions ahead of ready features without shuffling peers between checks.
    public static func exceptionsFirst(_ statuses: [SetupStatus]) -> [SetupStatus] {
        statuses.filter { $0.state != .ready } + statuses.filter { $0.state == .ready }
    }
}
