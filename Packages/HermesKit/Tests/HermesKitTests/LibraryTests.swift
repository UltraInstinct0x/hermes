import Foundation
import Testing
@testable import HermesKit

@Suite("Library scanner")
struct LibraryScannerTests {
    private let html = "<!doctype html><html><head><title>Pricing card</title></head><body>"
        + String(repeating: "<div class=\"card\">Free and Pro</div>", count: 8) + "</body></html>"

    private func reply(_ text: String, id: Int, at seconds: Double) -> SessionMessage {
        SessionMessage(id: id, role: "assistant", content: .text(text), timestamp: Date(timeIntervalSince1970: seconds))
    }

    private func widgetRow(_ payload: String, id: Int, at seconds: Double) -> SessionMessage {
        let row = "{\"id\": \"w\", \"rev\": 1, \"payload\": \(payload)}"
        return SessionMessage(id: id, role: "tool", content: .text(row), toolName: "widget",
                              timestamp: Date(timeIntervalSince1970: seconds))
    }

    private func mediaPayload(src: String, alt: String, kind: String = "image", sensitivity: String = "normal") -> String {
        """
        {"type": "media", "v": 1, "id": "w_siteshots1", "title": "Site shots", "as_of": "2026-12-09T10:00:00Z", "sensitivity": "\(sensitivity)",
         "items": [{"media": {"src": "\(src)", "alt": "\(alt)", "kind": "\(kind)"}}],
         "fallback_text": "Two shots of the site."}
        """
    }

    @Test func anArtifactWithItsVersions() {
        let messages = [
            SessionMessage(role: "user", content: .text("Design a pricing card")),
            reply("Version 1:\n\n```html\n\(html)\n```", id: 2, at: 100),
            reply("Version 2:\n\n```html\n\(html.replacingOccurrences(of: "Pro", with: "Plus"))\n```", id: 4, at: 200),
        ]
        let items = LibraryScanner.items(in: messages, sessionID: "s1", profile: "default", chatTitle: "Pricing")
        #expect(items.count == 1)
        let item = try! #require(items.first)
        #expect(item.kind == .artifact)
        #expect(item.title == "Pricing card")
        #expect(item.format == "html")
        #expect(item.versions == 2)
        #expect(item.at == Date(timeIntervalSince1970: 200))
        #expect(item.chatTitle == "Pricing")
        #expect(item.section == .artifacts)
    }

    @Test func filesAndMediaAReplyNames() {
        let text = """
        The plan is in [the plan](/Users/demo/site/plan.pdf) and the shot is `/Users/demo/site/photos/hero.png`.
        The clip: `~/site/media/walkthrough.mp4:3`. Not files: `npm run dev`, `/health`, [web](https://example.com/a.pdf).
        ```sh
        open /Users/demo/site/secret-example.txt `/Users/demo/site/in-code.md`
        ```
        """
        let items = LibraryScanner.items(in: [reply(text, id: 1, at: 50)], sessionID: "s", profile: "ada", chatTitle: nil)
        let byRef = Dictionary(uniqueKeysWithValues: items.map { ($0.ref, $0) })
        #expect(byRef.count == 3)
        #expect(byRef["/Users/demo/site/plan.pdf"]?.kind == .file)
        #expect(byRef["/Users/demo/site/plan.pdf"]?.format == "pdf")
        #expect(byRef["/Users/demo/site/photos/hero.png"]?.kind == .picture)
        #expect(byRef["~/site/media/walkthrough.mp4"]?.kind == .video)
        #expect(byRef["/Users/demo/site/in-code.md"] == nil)
        #expect(items.allSatisfy { $0.profile == "ada" && $0.sessionID == "s" })
    }

    @Test func aMediaCardsPicturesAndVideos() {
        // A card's gateway address is relative to its chat's folder (the schema allows no other).
        let row = widgetRow(mediaPayload(src: "hermes-file:photos/pricing.png", alt: "The pricing table"), id: 3, at: 70)
        let web = widgetRow(mediaPayload(src: "https://cdn.example.com/clip.mp4", alt: "A clip", kind: "video"), id: 4, at: 80)
        let items = LibraryScanner.items(in: [row, web], sessionID: "s", profile: "default", chatTitle: nil)
        #expect(items.count == 2)
        let picture = try! #require(items.first { $0.kind == .picture })
        #expect(picture.ref == "photos/pricing.png")
        #expect(picture.title == "The pricing table")
        #expect(!picture.isAbsolutePath)
        let video = try! #require(items.first { $0.kind == .video })
        #expect(video.isWeb)
        #expect(!video.isAbsolutePath)
    }

    @Test func aPrivateMediaCardAddsNothing() {
        let row = widgetRow(mediaPayload(src: "hermes-file:id.png", alt: "Passport scan", sensitivity: "private"), id: 1, at: 1)
        #expect(LibraryScanner.items(in: [row], sessionID: "s", profile: "default", chatTitle: nil).isEmpty)
        // Unreadable payloads and other tools' rows add nothing either.
        let broken = SessionMessage(role: "tool", content: .text("{not json"), toolName: "widget")
        let other = SessionMessage(role: "tool", content: .text("[a](/Users/demo/a.pdf)"), toolName: "terminal")
        #expect(LibraryScanner.items(in: [broken, other], sessionID: "s", profile: "default", chatTitle: nil).isEmpty)
    }

    @Test func aWebAddressThatIsNotHTTPSIsLeftOut() {
        #expect(LibraryScanner.mediaCardItems("{\"payload\": \(mediaPayload(src: "http://example.com/a.png", alt: "A"))}").isEmpty)
        #expect(LibraryScanner.mediaCardItems("{\"payload\": \(mediaPayload(src: "file:///etc/passwd.png", alt: "A"))}").isEmpty)
        #expect(LibraryScanner.mediaCardItems("{\"payload\": \(mediaPayload(src: "hermes-file:../up.png", alt: "A"))}").isEmpty)
    }

    @Test func hiddenRowsAndThePersonsMessagesAreNotScanned() {
        var hidden = reply("See `/Users/demo/hidden.pdf`", id: 1, at: 1)
        hidden.displayKind = "hidden"
        let mine = SessionMessage(role: "user", content: .text("Read `/Users/demo/mine.pdf`"))
        #expect(LibraryScanner.items(in: [hidden, mine], sessionID: "s", profile: "default", chatTitle: nil).isEmpty)
    }

    @Test func theSameFileTwiceIsOneItemAtItsLatest() {
        let items = LibraryScanner.items(in: [reply("`/a/b.pdf`", id: 1, at: 1), reply("[again](/a/b.pdf)", id: 2, at: 9)],
                                         sessionID: "s", profile: "default", chatTitle: nil)
        #expect(items.count == 1)
        #expect(items.first?.at == Date(timeIntervalSince1970: 9))
    }
}

@Suite("Library index")
struct LibraryIndexTests {
    private func item(_ ref: String, chat: String = "s", profile: String = "default", kind: LibraryEntry.Kind = .file,
                      at seconds: Double = 0, title: String = "plan.pdf") -> LibraryEntry {
        LibraryEntry(kind: kind, title: title, format: "pdf", ref: ref, sessionID: chat, profile: profile, chatTitle: "Trip",
                    at: Date(timeIntervalSince1970: seconds))
    }

    @Test func aChatReadAgainReplacesItsItems() {
        var index = LibraryIndex()
        index.apply([item("/a.pdf"), item("/b.pdf")], chat: "default|s", lastActive: Date(timeIntervalSince1970: 10))
        index.apply([item("/x.pdf", chat: "t")], chat: "default|t", lastActive: Date(timeIntervalSince1970: 11))
        index.apply([item("/c.pdf")], chat: "default|s", lastActive: Date(timeIntervalSince1970: 20))
        #expect(Set(index.items.map(\.ref)) == ["/c.pdf", "/x.pdf"])
        #expect(index.marks["default|s"] == 20)
    }

    @Test func onlyChatsThatMovedAreReadAgain() {
        var index = LibraryIndex()
        index.apply([], chat: "default|s", lastActive: Date(timeIntervalSince1970: 100))
        #expect(!index.needsRead("default|s", lastActive: Date(timeIntervalSince1970: 100)))
        #expect(index.needsRead("default|s", lastActive: Date(timeIntervalSince1970: 160)))
        #expect(index.needsRead("ada|s", lastActive: nil))
        #expect(!index.needsRead("default|s", lastActive: nil))
    }

    @Test func aRefreshReadsTheNewestChangedChatsWithinItsBound() {
        var index = LibraryIndex()
        index.apply([], chat: "default|old", lastActive: Date(timeIntervalSince1970: 5))
        let candidates = (0..<20).map {
            LibraryRefresh.Candidate(profile: "default", sessionID: "c\($0)", lastActive: Date(timeIntervalSince1970: Double($0)))
        } + [LibraryRefresh.Candidate(profile: "default", sessionID: "old", lastActive: Date(timeIntervalSince1970: 5))]
        let picked = LibraryRefresh.toRead(candidates, index: index, limit: 3)
        #expect(picked.map(\.sessionID) == ["c19", "c18", "c17"])
        #expect(!LibraryRefresh.toRead(candidates, index: index, limit: 100).contains { $0.sessionID == "old" })
    }

    @Test func itStaysSmall() {
        var index = LibraryIndex()
        for chat in 0..<(LibraryIndex.maxItems + 50) {
            index.apply([item("/f\(chat).pdf", chat: "c\(chat)", at: Double(chat))], chat: "default|c\(chat)",
                        lastActive: Date(timeIntervalSince1970: Double(chat)))
        }
        #expect(index.items.count == LibraryIndex.maxItems)
        #expect(index.marks.count <= LibraryIndex.maxChats)
        // The newest stay.
        #expect(index.items.first?.ref == "/f\(LibraryIndex.maxItems + 49).pdf")
    }

    @Test func itSurvivesARelaunchAndADamagedFileStartsEmpty() throws {
        var index = LibraryIndex()
        index.apply([item("/a.pdf")], chat: "default|s", lastActive: Date(timeIntervalSince1970: 3))
        let data = try #require(index.encoded())
        #expect(LibraryIndex.decode(data) == index)
        #expect(LibraryIndex.decode(Data("nope".utf8)).isEmpty)
        let older = Data(String(decoding: data, as: UTF8.self).replacingOccurrences(of: "\"version\":1", with: "\"version\":0").utf8)
        #expect(LibraryIndex.decode(older).isEmpty)
    }

    @Test func noMessageTextIsKept() throws {
        let secret = "the launch is on the 14th, tell nobody"
        let reply = SessionMessage(role: "assistant", content: .text("\(secret): [notes](/Users/demo/notes.md)"))
        var index = LibraryIndex()
        index.apply(LibraryScanner.items(in: [reply], sessionID: "s", profile: "default", chatTitle: "Launch"),
                    chat: "default|s", lastActive: nil)
        let saved = String(decoding: try #require(index.encoded()), as: UTF8.self)
        #expect(!saved.contains("14th"))
        #expect(saved.contains("notes.md"))
    }
}

@Suite("Library query")
struct LibraryQueryTests {
    private let items = [
        LibraryEntry(kind: .artifact, title: "Pricing card", format: "html", ref: "html::pricing-card", sessionID: "a",
                    profile: "default", chatTitle: "Pricing", at: Date(timeIntervalSince1970: 30)),
        LibraryEntry(kind: .picture, title: "The pricing table", format: "png", ref: "/site/pricing.png", sessionID: "b",
                    profile: "ada", chatTitle: "Shots", at: Date(timeIntervalSince1970: 20)),
        LibraryEntry(kind: .file, title: "trip-plan.pdf", format: "pdf", ref: "/Users/demo/Trips/trip-plan.pdf", sessionID: "c",
                    profile: "default", chatTitle: "Weekend plans", at: Date(timeIntervalSince1970: 10)),
    ]

    @Test func everyWordMatchesSomewhere() {
        #expect(LibraryQuery.matches("pricing", in: items).map(\.ref) == ["html::pricing-card", "/site/pricing.png"])
        #expect(LibraryQuery.matches("PRICÍNG table", in: items).map(\.ref) == ["/site/pricing.png"])
        #expect(LibraryQuery.matches("weekend", in: items).map(\.ref) == ["/Users/demo/Trips/trip-plan.pdf"])
        #expect(LibraryQuery.matches("trips", in: items).count == 1)
        #expect(LibraryQuery.matches("  ", in: items).isEmpty)
        #expect(LibraryQuery.matches("nothing", in: items).isEmpty)
    }

    @Test func sectionsAndCounts() {
        #expect(LibraryQuery.section(.media, in: items).count == 1)
        #expect(LibraryQuery.section(.artifacts, in: items + items, limit: 1).count == 1)
        #expect(LibraryQuery.counts(items) == [.artifacts: 1, .media: 1, .files: 1])
    }

    @Test func scopes() {
        #expect(LibraryScope.all.shows(.media))
        #expect(LibraryScope.bots.shows(.chats))
        #expect(!LibraryScope.bots.shows(.files))
        #expect(LibraryScope.files.section == .files)
        #expect(LibraryScope.offered(hasProjects: false, hasBotMode: false) == [.all, .chats, .routines, .artifacts, .media, .files])
        #expect(LibraryScope.offered(hasProjects: true, hasBotMode: true) == LibraryScope.allCases)
    }
}

@Suite("Tasks dot")
struct TasksDotTests {
    private let sources = ["run1": "cron", "card": "kanban", "helper": "subagent", "chat": "telegram", "app": "api_server"]

    @Test func onlyABotsOwnWorkLightsIt() {
        #expect(TaskFeedSource.dotLights(liveKeys: ["run1"], source: { sources[$0] }))
        #expect(TaskFeedSource.dotLights(liveKeys: ["chat", "helper"], source: { sources[$0] }))
        #expect(TaskFeedSource.dotLights(liveKeys: ["card"], source: { sources[$0] }))
    }

    @Test func anOrdinaryChatOrABotChatDoesNot() {
        #expect(!TaskFeedSource.dotLights(liveKeys: ["chat", "app"], source: { sources[$0] }))
        #expect(!TaskFeedSource.dotLights(liveKeys: ["bot:ada"], source: { _ in "cron" }))
        // A session whose source the app doesn't know yet stays dark.
        #expect(!TaskFeedSource.dotLights(liveKeys: ["unknown"], source: { sources[$0] }))
        #expect(!TaskFeedSource.dotLights(liveKeys: [String](), source: { sources[$0] }))
    }
}
