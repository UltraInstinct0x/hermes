import Foundation
@testable import HermesKit
import Testing

/// The list starts with this app's chats; other platforms and scheduled runs are a filter away
/// (`docs/inbox.md` §5). The sources are the ones Hermes Agent writes: the gateway's platforms
/// (`gateway/config.py`), the scheduler's `cron`, the terminal's `cli` and `tui`, and the rest.
@Suite("Session origin")
struct SessionOriginTests {
    @Test(arguments: [nil, "", "api_server", "desktop", "hermes_app", "gui", " GUI ", " API_SERVER "])
    func thisAppsOwnChats(source: String?) {
        #expect(SessionOrigin(source: source) == .thisApp)
    }

    /// A chat this app opens on Hermes Agent 1.0 names `gui` (`SessionWire.chatSource`), so it
    /// stays in the default list and out of Other Platforms.
    @Test func aChatOpenedHereStaysUnderThisApp() {
        let origin = SessionOrigin(source: SessionWire.chatSource(sessionAuthority: true))
        #expect(InboxShow.thisApp.includes(origin))
        #expect(InboxShow.all.includes(origin))
        #expect(!InboxShow.otherPlatforms.includes(origin))
        #expect(!InboxShow.scheduled.includes(origin))
        #expect(InboxShow.thisApp.includes(SessionOrigin(source: "gui")))
        #expect(!InboxShow.otherPlatforms.includes(SessionOrigin(source: "gui")))
    }

    @Test(arguments: ["cron", "Cron"])
    func scheduledRuns(source: String) {
        #expect(SessionOrigin(source: source) == .scheduled)
    }

    @Test(arguments: [
        "cli", "tui", "telegram", "discord", "whatsapp", "slack", "signal", "matrix", "email", "sms",
        "acp", "kanban", "webhook", "local", "subagent", "bot_room", "tool", "oneshot",
        "a_platform_from_next_year",
    ])
    func otherPlatforms(source: String) {
        #expect(SessionOrigin(source: source) == .otherPlatform)
    }

    /// Hermes Agent stores the owner's local surfaces as `local` and keeps the creating one in `created_source`: a
    /// chat this app or Hermes Desktop started is still this app's; one started in the terminal is not.
    @Test(arguments: [
        ("local", "desktop", SessionOrigin.thisApp), ("local", "gui", .thisApp), ("gui", "desktop", .thisApp),
        ("gui", nil, .thisApp), ("local", "tui", .otherPlatform), ("local", "cli", .otherPlatform),
        ("local", nil, .otherPlatform), ("local", "unknown", .otherPlatform), ("telegram", "desktop", .otherPlatform),
    ] as [(String, String?, SessionOrigin)])
    func aLocalChatIsSortedByTheSurfaceThatStartedIt(stored: String, created: String?, origin: SessionOrigin) throws {
        var json: [String: Any] = ["id": "s1", "source": stored]
        if let created { json["created_source"] = created }
        let session = try JSONDecoder().decode(HermesSession.self, from: JSONSerialization.data(withJSONObject: json))
        #expect(session.origin == origin)
    }

    /// A session reads its own origin, so a cron run's id shape doesn't matter, only its source.
    @Test func aSessionKnowsWhereItCameFrom() {
        #expect(HermesSession(id: "a").origin == .thisApp)
        #expect(HermesSession(id: "b", source: nil).origin == .thisApp)
        #expect(HermesSession(id: "cron_9f2c_20261114_080000", source: "cron").origin == .scheduled)
        #expect(HermesSession(id: "c", source: "telegram").origin == .otherPlatform)
    }

    /// Show picks one origin, or every chat with All Chats: a scheduled run isn't a chat.
    @Test func showIncludesItsOwnOrigin() {
        let origins: [SessionOrigin] = [.thisApp, .otherPlatform, .scheduled]
        #expect(origins.filter(InboxShow.thisApp.includes) == [.thisApp])
        #expect(origins.filter(InboxShow.all.includes) == [.thisApp, .otherPlatform])
        #expect(origins.filter(InboxShow.otherPlatforms.includes) == [.otherPlatform])
        #expect(origins.filter(InboxShow.scheduled.includes) == [.scheduled])
    }

    /// A pinned chat stays in the default list wherever it came from, a scheduled run excepted;
    /// the narrowed choices still show only their own origin.
    @Test func pinnedChatsStayInTheDefaultList() {
        #expect(InboxShow.thisApp.shows(.otherPlatform, pinned: true))
        #expect(!InboxShow.thisApp.shows(.scheduled, pinned: true))
        #expect(!InboxShow.thisApp.shows(.otherPlatform, pinned: false))
        #expect(!InboxShow.scheduled.shows(.otherPlatform, pinned: true))
        #expect(!InboxShow.otherPlatforms.shows(.thisApp, pinned: true))
        #expect(!InboxShow.all.shows(.scheduled, pinned: false))
        #expect(InboxShow.scheduled.shows(.scheduled, pinned: true))
    }
}
