import Testing
@testable import HermesKit

@Suite struct HomeRecentSessionsTests {
    @Test func filtersAutomatedWorkBySource() {
        let sessions = [
            HermesSession(id: "scheduled", source: "cron", title: "Daily digest"),
            HermesSession(id: "wake", source: " Cron ", title: "S35 proactive wake"),
            HermesSession(id: "worker", source: "kanban"),
            HermesSession(id: "automation", source: "automation"),
            HermesSession(id: "helper", source: "subagent"),
            HermesSession(id: "chat", source: "discord", title: "S35 proactive wake"),
        ]
        #expect(sessions.filter(HomeRecentSessions.includes).map(\.id) == ["helper", "chat"])
    }

    @Test func fallsBackForRowsWithoutAUsableSource() {
        let sessions = [
            HermesSession(id: "wake", source: nil, title: "S35 Proactive Wake #2"),
            HermesSession(id: "wake2", source: "unknown", title: "Proactive wake"),
            HermesSession(id: "cron_9f2c_20261114_080000", source: nil, title: "Daily digest"),
            HermesSession(id: "cron-chat", source: nil, title: "How do I set up cron?"),
            HermesSession(id: "wake-chat", source: nil, title: "Discuss the proactive wake flow"),
            HermesSession(id: "chat", source: nil),
        ]
        #expect(sessions.filter(HomeRecentSessions.includes).map(\.id) == ["cron-chat", "wake-chat", "chat"])
    }
}
