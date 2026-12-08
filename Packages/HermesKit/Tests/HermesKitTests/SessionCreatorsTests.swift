import Foundation
@testable import HermesKit
import Testing

/// The API server's list says `local` for the owner's own chats; the dashboard's says which surface started them
/// (`docs/inbox.md` §5). Rows are decoded from the shapes each list sends.
@Suite("Session creators")
struct SessionCreatorsTests {
    private func rows(_ json: [[String: Any]]) throws -> [HermesSession] {
        try json.map { try JSONDecoder().decode(HermesSession.self, from: JSONSerialization.data(withJSONObject: $0)) }
    }

    /// The API server's rows: `source` only, as `gateway/platforms/api_server.py` `_session_response` sends them.
    private func gatewayRows() throws -> [HermesSession] {
        try rows([
            ["id": "neo", "source": "local"], ["id": "terminal", "source": "local"], ["id": "ring", "source": "gui"],
            ["id": "telegram", "source": "telegram"], ["id": "unknown", "source": "local"],
        ])
    }

    /// The dashboard's rows: the stored cells, `created_source` among them.
    private func dashboardRows() throws -> [HermesSession] {
        try rows([
            ["id": "neo", "source": "local", "created_source": "desktop"],
            ["id": "terminal", "source": "local", "created_source": "tui"],
            ["id": "ring", "source": "gui", "created_source": "desktop"],
            ["id": "telegram", "source": "telegram", "created_source": "desktop"],
        ])
    }

    @Test func aChatStartedHereIsThisAppsOnceTheDashboardSaysSo() throws {
        var creators = SessionCreators()
        let before = try gatewayRows()
        #expect(before.first { $0.id == "neo" }?.origin == .otherPlatform)
        #expect(creators.learn(try dashboardRows()))
        let after = Dictionary(uniqueKeysWithValues: creators.resolved(before).map { ($0.id, $0.origin) })
        #expect(after == ["neo": .thisApp, "ring": .thisApp, "terminal": .otherPlatform,
                          "telegram": .otherPlatform, "unknown": .otherPlatform])
    }

    @Test func learningTheSameRowsAgainChangesNothing() throws {
        var creators = SessionCreators()
        creators.learn(try dashboardRows())
        #expect(!creators.learn(try dashboardRows()))
    }

    /// A row the gateway sends under another label keeps it: only `local` and `gui` take the dashboard's word.
    @Test func onlyLocalRowsTakeTheCreator() throws {
        var creators = SessionCreators()
        creators.learn(try rows([["id": "a", "source": "local", "created_source": "desktop"]]))
        let resolved = creators.resolved(try rows([["id": "a", "source": "telegram"]]))
        #expect(resolved.first?.source == "telegram")
    }

    /// Nothing learned (no Bot Mode, or an older dashboard): the gateway's rows are untouched.
    @Test func withoutTheDashboardRowsStayAsSent() throws {
        let gateway = try gatewayRows()
        #expect(SessionCreators().resolved(gateway) == gateway)
    }
}
