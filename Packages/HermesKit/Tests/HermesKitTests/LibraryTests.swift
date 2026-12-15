import Foundation
import Testing
@testable import HermesKit

@Suite("Library preview sources")
struct LibraryPreviewTests {
    @Test func choosesAReaderOnlyForSupportedItems() {
        func source(_ kind: LibraryEntry.Kind, _ format: String, _ ref: String) -> LibraryPreviewSource? {
            LibraryPreviewSource(item: LibraryEntry(kind: kind, title: "Preview", format: format,
                                                    ref: ref, sessionID: "chat", profile: "default"))
        }
        #expect(source(.artifact, "html", "artifact") == .web(svg: false))
        #expect(source(.artifact, "python", "artifact") == .text(separator: nil))
        #expect(source(.file, "html", "/files/report.html")?.maxBytes == 2 * 1024 * 1024)
        #expect(source(.file, "svg", "/files/diagram.svg") == .web(svg: true))
        #expect(source(.file, "pdf", "/files/report.pdf")?.maxBytes == 2 * 1024 * 1024)
        #expect(source(.file, "csv", "~/report.csv") == .text(separator: ","))
        #expect(source(.file, "yaml", "/files/recipe.yaml")?.maxBytes == 512 * 1024)
        #expect(source(.file, "zip", "~/report.zip") == nil)
        #expect(source(.file, "txt", "attached:report.txt") == nil)
        #expect(source(.file, "json", "/files/.private/session.json") == nil)
        #expect(source(.link, "example.com", "https://example.com") == .link(URL(string: "https://example.com")!))
        #expect(source(.link, "local", "file:///etc/passwd") == nil)
        #expect(source(.link, "app", "hermesapp://library") == nil)
    }

    @Test func excerptPreservesIndentedLinesButBoundsAndRejectsNonText() {
        let rows = ["first", "  second", ""] + Array(repeating: String(repeating: "x", count: 120), count: 15)
        let lines = LibraryPreviewSource.excerpt(rows.joined(separator: "\r\n"))
        #expect(lines.count == 12)
        #expect(Array(lines.prefix(3)) == Array(rows.prefix(3)))
        #expect(lines[3].count == 96)
        #expect(LibraryPreviewSource.excerpt(" \n").isEmpty)
        #expect(LibraryPreviewSource.excerpt("file\0bytes").isEmpty)
        #expect(LibraryPreviewSource.excerpt("\r\n\tsecond\t\r\n") == ["\tsecond\t"])
    }

    @Test func tableRowsRespectQuotedCSVAndPreserveEmptyTSVCells() {
        let csv = "\"a, b\",c,\"say \"\"hi\"\"\"\r\n\"two\nlines\",,\r\n"
        #expect(LibraryPreviewSource.tableRows(csv, separator: ",") == [["a, b", "c", "say \"hi\""], ["two\nlines", "", ""]])
        #expect(LibraryPreviewSource.tableRows(csv, separator: ",", maxRows: 1, maxColumns: 2) == [["a, b", "c"]])
        #expect(LibraryPreviewSource.tableRows("\r\n\tsecond\t\r\nfirst\t\tlast\r\n", separator: "\t")
                == [["", "second", ""], ["first", "", "last"]])
        #expect(LibraryPreviewSource.tableRows("\r\n", separator: ",").isEmpty)
        #expect(LibraryPreviewSource.tableRows("\"unterminated", separator: ",").isEmpty)
    }

    @Test func downloadsSmallFilesAndSkipsOversizedOrEmptyFiles() async throws {
        let body = Data("content".utf8)
        let server = try await LoopbackServer.start { line, _ in
            if line.contains("missing") { return .page(404, "application/json", Data()) }
            if line.contains("grew"), line.hasPrefix("GET") { return .page(200, "text/plain", Data(repeating: 65, count: 32)) }
            return .page(200, "text/plain", line.contains("empty") ? Data() : body)
        }
        defer { server.stop() }
        let client = BackendClient(baseURL: server.baseURL, credential: .sessionToken("test"))
        #expect(try await client.libraryPreviewData("/small.txt", profile: "writer", maxBytes: 16) == body)
        #expect(try await client.libraryPreviewData("/large.txt", profile: "writer", maxBytes: 4) == nil)
        #expect(try await client.libraryPreviewData("/empty.txt", profile: "writer", maxBytes: 16) == nil)
        #expect(try await client.libraryPreviewData("/grew.txt", profile: "writer", maxBytes: 16) == nil)
        await #expect(throws: BackendClient.Failure.self) {
            try await client.libraryPreviewData("/missing.txt", profile: "writer", maxBytes: 16)
        }
        #expect(server.requests.map { $0.split(separator: " ").first } == ["HEAD", "GET", "HEAD", "HEAD", "HEAD", "GET", "HEAD"])
        #expect(server.heads.dropFirst().first?.lowercased().contains("x-hermes-session-token: test") == true)
    }

    @Test func fallsBackToBoundedGetWhenHeadIsNotAllowed() async throws {
        let body = Data("<html><body>Hi</body></html>".utf8)
        let server = try await LoopbackServer.start { line, _ in
            if line.hasPrefix("HEAD") { return .page(405, "application/json", Data()) }
            if line.contains("oversized") { return .page(200, "text/html", Data(repeating: 65, count: 64)) }
            return .page(200, "text/html", body)
        }
        defer { server.stop() }
        let client = BackendClient(baseURL: server.baseURL, credential: .sessionToken("test"))
        #expect(try await client.libraryPreviewData("/page.html", profile: "writer", maxBytes: 128) == body)
        #expect(try await client.libraryPreviewData("/oversized.html", profile: "writer", maxBytes: 16) == nil)
        #expect(server.requests.map { $0.split(separator: " ").first } == ["HEAD", "GET", "HEAD", "GET"])
    }
}

@Suite("Library link metadata")
struct LibraryLinkMetadataTests {
    private let page = URL(string: "https://example.com/articles/guide.html")!

    @Test func prefersOpenGraphAndAppleTouchIcon() {
        let metadata = LibraryLinkMetadata(html: """
            <head>
            <meta name="twitter:title" content="Twitter title">
            <meta content='A &amp; B &#x26C4;' PROPERTY='og:title'>
            <title>Page title</title>
            <meta name=twitter:image content=/twitter.png>
            <META PROPERTY=og:image content="../images/cover.png?q=1&amp;size=large">
            <link rel="shortcut icon" href="/favicon.ico">
            <link href='icons/touch.png' rel='apple-touch-icon'>
            </head>
            """, pageURL: page)
        #expect(metadata.title == "A & B ⛄")
        #expect(metadata.imageURL?.absoluteString == "https://example.com/images/cover.png?q=1&size=large")
        #expect(metadata.iconURL?.absoluteString == "https://example.com/articles/icons/touch.png")
    }

    @Test func usesEquivalentMetadataWhenHigherPriorityURLsAreUnsafe() {
        let metadata = LibraryLinkMetadata(html: """
            <head>
            <!-- <meta property="og:title" content="Not a title"> -->
            <script>let markup = '<meta property="og:title" content="Not a title">';</script>
            <meta property="og:image" content="file:///image.png">
            <meta name="twitter:image" content="//static.example.com/card.png">
            <link rel="apple-touch-icon" href="data:image/png,a">
            <link rel="SHORTCUT ICON" href="favicon.ico">
            <title>Fallback &lt;title&gt;</title>
            </head>
            <meta property="og:title" content="Ignored after the head">
            """, pageURL: page)
        #expect(metadata.title == "Fallback <title>")
        #expect(metadata.imageURL?.absoluteString == "https://static.example.com/card.png")
        #expect(metadata.iconURL?.absoluteString == "https://example.com/articles/favicon.ico")
    }

    @Test func emptyOrUnusableMetadataHasNoPreview() {
        for html in ["", """
            <title>  </title>
            <meta property="og:image" content="javascript:alert(1)">
            <meta name="twitter:image" content="https://user@example.com/card.png">
            <link rel="icon" href="hermesapp://library">
            """] {
            let metadata = LibraryLinkMetadata(html: html, pageURL: page)
            #expect(metadata.title == nil)
            #expect(metadata.imageURL == nil)
            #expect(metadata.iconURL == nil)
        }
    }
}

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
        let byRef = Dictionary(uniqueKeysWithValues: items.filter { $0.kind != .link }.map { ($0.ref, $0) })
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

    @Test func theDesktopsWaysOfHandingOverAFile() {
        let text = """
        Here's the chart.

        MEDIA:/Users/demo/charts/kv-cache.png
        I made a page: ::preview{file="/Users/demo/pages/summary.html"} and one beside the chat ::preview{file=report.html}.
        Saved the notes to /Users/demo/notes/kv.md for later, and ~/notes/plan.txt too.
        Not files: https://example.com/a/b, `npm run dev`, ::preview{file="../../etc/passwd.txt"}.
        """
        let items = LibraryScanner.items(in: [reply(text, id: 1, at: 5)], sessionID: "s", profile: "ada", chatTitle: nil)
        let refs = Set(items.filter { $0.kind != .link }.map(\.ref))
        #expect(refs == ["/Users/demo/charts/kv-cache.png", "/Users/demo/pages/summary.html", "report.html",
                         "/Users/demo/notes/kv.md", "~/notes/plan.txt"])
        #expect(items.first { $0.ref == "/Users/demo/charts/kv-cache.png" }?.kind == .picture)
        #expect(items.first { $0.ref == "report.html" }?.isAbsolutePath == false)
    }

    @Test func linksAReplyGives() {
        let text = """
        The best write-up is [KV caches explained](https://example.com/kv/1), also https://example.org/paper.
        Same again: https://example.com/kv/1. Not links: `https://example.com/in-code`, mailto:a@example.com, file:///etc/hosts.
        """
        let links = LibraryScanner.items(in: [reply(text, id: 1, at: 5)], sessionID: "s", profile: "default", chatTitle: "Reading")
            .filter { $0.kind == .link }
        #expect(links.map(\.ref).sorted() == ["https://example.com/kv/1", "https://example.org/paper"])
        let named = try! #require(links.first { $0.ref == "https://example.com/kv/1" })
        #expect(named.title == "KV caches explained")
        #expect(named.format == "example.com")
        #expect(named.section == .links)
        #expect(links.first { $0.ref == "https://example.org/paper" }?.title == "example.org/paper")
    }

    @Test func whatThePersonAttachedIsFromThem() {
        let pdf = SessionMessage(id: 1, role: "user", content: .text("@file:/Users/demo/inbox/paper.pdf what's in it?"),
                                 timestamp: Date(timeIntervalSince1970: 3))
        let inline = SessionMessage(id: 2, role: "user", content: .text("<file name=\"notes.txt\">hello</file>\nRead this"),
                                    timestamp: Date(timeIntervalSince1970: 4))
        let items = LibraryScanner.items(in: [pdf, inline], sessionID: "s", profile: "default", chatTitle: nil)
        #expect(items.allSatisfy { $0.fromPerson })
        #expect(Set(items.map(\.ref)) == ["/Users/demo/inbox/paper.pdf", "attached:notes.txt"])
        #expect(items.first { $0.ref == "attached:notes.txt" }?.isAbsolutePath == false)
        // A reply naming a file is not from the person.
        let named = LibraryScanner.items(in: [reply("`/Users/demo/a.pdf`", id: 3, at: 1)], sessionID: "s", profile: "default", chatTitle: nil)
        #expect(named.first?.fromPerson == false)
    }

    @Test func aTableOrDocumentArtifactIsNamedForWhatItIs() {
        let csv = (["paper,year"] + (0..<60).map { "Study \($0),2024" }).joined(separator: "\n")
        let items = LibraryScanner.items(in: [reply("```csv\n\(csv)\n```", id: 1, at: 1)], sessionID: "s", profile: "default", chatTitle: nil)
        #expect(items.first?.kind == .artifact)
        #expect(items.first?.format == "table")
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

    @Test func aChatReadAgainKeepsWhatItsOlderPagesFound() {
        var index = LibraryIndex()
        index.apply([item("/a.pdf", at: 1), item("/b.pdf", at: 2)], chat: "default|s", lastActive: Date(timeIntervalSince1970: 10),
                    rows: 60, reachedStart: false)
        index.apply([item("/x.pdf", chat: "t")], chat: "default|t", lastActive: Date(timeIntervalSince1970: 11), rows: 3, reachedStart: true)
        index.apply([item("/c.pdf", at: 20), item("/b.pdf", at: 19)], chat: "default|s", lastActive: Date(timeIntervalSince1970: 20),
                    rows: 60, reachedStart: false)
        #expect(Set(index.items.map(\.ref)) == ["/a.pdf", "/b.pdf", "/c.pdf", "/x.pdf"])
        #expect(index.items.first { $0.ref == "/b.pdf" }?.at == Date(timeIntervalSince1970: 19))
        #expect(index.marks["default|s"] == 20)
        // Where the past starts is set by the first read, not moved by later ones.
        #expect(index.depths["default|s"] == LibraryIndex.Depth(rows: 60, complete: false))
        #expect(index.depths["default|t"] == LibraryIndex.Depth(rows: 3, complete: true))
    }

    @Test func olderPagesFillInThePastUntilTheStart() {
        var index = LibraryIndex()
        let chat = LibraryIndex.Chat(profile: "ada", sessionID: "long", title: "Field notes", lastActive: Date(timeIntervalSince1970: 50))
        let short = LibraryIndex.Chat(profile: "ada", sessionID: "short", lastActive: Date(timeIntervalSince1970: 40))
        index.know([chat, short])
        // Known but never read: nothing to page back through yet.
        #expect(LibraryBackfill.next(index).isEmpty)
        index.apply([], chat: chat.key, lastActive: chat.lastActive, rows: 60, reachedStart: false)
        index.apply([], chat: short.key, lastActive: short.lastActive, rows: 8, reachedStart: true)
        #expect(LibraryBackfill.next(index).map(\.sessionID) == ["long"])
        index.applyOlder([item("/old.csv", chat: "long", profile: "ada", at: 1)], chat: chat.key, rows: 200, reachedStart: false)
        #expect(index.depths[chat.key] == LibraryIndex.Depth(rows: 260, complete: false))
        index.applyOlder([], chat: chat.key, rows: 140, reachedStart: true)
        #expect(LibraryBackfill.next(index).isEmpty)
        #expect(index.items.map(\.ref) == ["/old.csv"])
    }

    @Test func thePastStopsAtItsBound() {
        var index = LibraryIndex()
        index.know([LibraryIndex.Chat(profile: "ada", sessionID: "huge")])
        index.apply([], chat: "ada|huge", lastActive: nil, rows: 60, reachedStart: false)
        var pages = 0
        while !LibraryBackfill.next(index).isEmpty, pages < 100 {
            index.applyOlder([], chat: "ada|huge", rows: LibraryBackfill.pageRows, reachedStart: false)
            pages += 1
        }
        #expect(pages * LibraryBackfill.pageRows + 60 >= LibraryBackfill.maxRowsPerChat)
        #expect(pages < 100)
    }

    @Test func aBotsChatListIsReadBackAPageAtATime() {
        var index = LibraryIndex()
        index.listed(profile: "ada", offset: 0, count: 30, pageSize: 30)
        index.listed(profile: "hal", offset: 0, count: 4, pageSize: 30)
        let next = LibraryBackfill.nextLists(index, profiles: ["ada", "hal", "new"])
        #expect(next.map(\.profile) == ["ada"])
        #expect(next.first?.offset == 30)
        index.listed(profile: "ada", offset: 30, count: 17, pageSize: 30)
        #expect(LibraryBackfill.nextLists(index, profiles: ["ada", "hal"]).isEmpty)
    }

    @Test func aChatThatIsGoneLeavesNothing() {
        var index = LibraryIndex()
        index.know([LibraryIndex.Chat(profile: "default", sessionID: "s")])
        index.apply([item("/a.pdf")], chat: "default|s", lastActive: nil, rows: 1, reachedStart: true)
        index.forget(chat: "default|s")
        #expect(index.items.isEmpty && index.marks.isEmpty && index.depths.isEmpty && index.chats.isEmpty)
    }

    @Test func routinesAndToolSessionsAreNotLibrarysChats() {
        #expect(!LibraryRefresh.lists(source: "cron"))
        #expect(!LibraryRefresh.lists(source: "kanban"))
        #expect(!LibraryRefresh.lists(source: "subagent"))
        #expect(!LibraryRefresh.lists(source: "tool"))
        #expect(LibraryRefresh.lists(source: "tui"))
        #expect(LibraryRefresh.lists(source: "telegram"))
        #expect(LibraryRefresh.lists(source: nil))
    }

    @Test func onlyChatsThatMovedAreReadAgain() {
        var index = LibraryIndex()
        index.apply([], chat: "default|s", lastActive: Date(timeIntervalSince1970: 100), rows: 0, reachedStart: true)
        #expect(!index.needsRead("default|s", lastActive: Date(timeIntervalSince1970: 100)))
        #expect(index.needsRead("default|s", lastActive: Date(timeIntervalSince1970: 160)))
        #expect(index.needsRead("ada|s", lastActive: nil))
        #expect(!index.needsRead("default|s", lastActive: nil))
    }

    @Test func aRefreshReadsTheNewestChangedChatsWithinItsBound() {
        var index = LibraryIndex()
        index.apply([], chat: "default|old", lastActive: Date(timeIntervalSince1970: 5), rows: 0, reachedStart: true)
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
                        lastActive: Date(timeIntervalSince1970: Double(chat)), rows: 1, reachedStart: true)
        }
        #expect(index.items.count == LibraryIndex.maxItems)
        #expect(index.marks.count <= LibraryIndex.maxChats)
        // The newest stay.
        #expect(index.items.first?.ref == "/f\(LibraryIndex.maxItems + 49).pdf")
    }

    @Test func itSurvivesARelaunchAndADamagedFileStartsEmpty() throws {
        var index = LibraryIndex()
        index.apply([item("/a.pdf")], chat: "default|s", lastActive: Date(timeIntervalSince1970: 3), rows: 1, reachedStart: true)
        let data = try #require(index.encoded())
        #expect(LibraryIndex.decode(data) == index)
        #expect(LibraryIndex.decode(Data("nope".utf8)).isEmpty)
        let older = Data(String(decoding: data, as: UTF8.self).replacingOccurrences(of: "\"version\":2", with: "\"version\":1").utf8)
        #expect(LibraryIndex.decode(older).isEmpty)
    }

    @Test func noMessageTextIsKept() throws {
        let secret = "the launch is on the 14th, tell nobody"
        let reply = SessionMessage(role: "assistant", content: .text("\(secret): [notes](/Users/demo/notes.md)"))
        var index = LibraryIndex()
        index.apply(LibraryScanner.items(in: [reply], sessionID: "s", profile: "default", chatTitle: "Launch"),
                    chat: "default|s", lastActive: nil, rows: 1, reachedStart: true)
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

    @Test func theGridShowsTwoFullRowsButMediaAndListKeepThreeItems() {
        #expect(LibraryViewLayout.allCases.map(\.rawValue) == ["grid", "list"])
        #expect(LibraryViewLayout(rawValue: "list") == .list)
        #expect(LibraryViewLayout(rawValue: "unknown") == nil)
        for section in LibrarySection.allCases {
            #expect(LibraryQuery.browseLimit(section) == 3)
            #expect(LibraryQuery.browseLimit(section, layout: .list) == 3)
            let previewSection = [.artifacts, .files, .links].contains(section)
            #expect(LibraryQuery.browseLimit(section, layout: .grid) == (previewSection ? 4 : 3))
        }
    }

    @Test(arguments: [
        (LibraryFileCategory.documents, ["pdf", "doc", "docx", "rtf", "txt", "pages"]),
        (.markdown, ["md", "markdown"]),
        (.code, ["swift", "py", "js", "ts", "tsx", "jsx", "rs", "go", "c", "cpp", "h", "m", "mm",
                 "java", "kt", "rb", "sh", "bash", "zsh", "html", "htm", "css", "sql", "xml"]),
        (.data, ["json", "yaml", "yml", "toml", "csv", "tsv", "xls", "xlsx"]),
        (.archives, ["zip", "tar", "gz", "tgz", "7z", "rar", "dmg"]),
        (.other, ["", "unknown"]),
    ])
    func formatsAreCategorized(category: LibraryFileCategory, formats: [String]) {
        for format in formats {
            #expect(LibraryFileCategory.category(for: format) == category)
            #expect(LibraryFileCategory.category(for: format.uppercased()) == category)
        }
    }

    @Test func fileCategoriesFollowTypeOrderAndFilesAreNewestFirst() {
        let readme = previewItem(.file, format: "md", ref: "README.md", at: 40)
        let report = previewItem(.file, format: "PDF", ref: "report.pdf", at: 50)
        let entries = items + [readme, report]
        #expect(LibraryQuery.fileCategories(in: entries) == [.documents, .markdown])
        let page = previewItem(.file, format: "html", ref: "report.html", at: 30)
        #expect(LibraryQuery.fileCategories(in: entries + [page]) == [.code, .documents, .markdown])
        #expect(LibraryQuery.fileCategories(in: []).isEmpty)
        #expect(LibraryQuery.files(in: nil, from: entries) == [report, readme, items[2]])
        #expect(LibraryQuery.files(in: .documents, from: entries) == [report, items[2]])
        #expect(LibraryQuery.files(in: .archives, from: entries).isEmpty)
        #expect(LibraryQuery.files(in: nil, from: []).isEmpty)
    }

    @Test func linkHostsAreUniqueAndOrderedByTheirLatestLink() {
        let first = previewItem(.link, format: "example.com", ref: "https://example.com/a", at: 60)
        let second = previewItem(.link, format: "example.org", ref: "https://example.org", at: 50)
        let third = previewItem(.link, format: "example.com", ref: "https://example.com/b", at: 40)
        let hostless = previewItem(.link, format: "", ref: "", at: 70)
        let entries = items + [third, hostless, second, first]
        #expect(LibraryQuery.linkHosts(in: entries) == ["example.com", "example.org"])
        #expect(LibraryQuery.linkHosts(in: items + [hostless]).isEmpty)
        #expect(LibraryQuery.linkHosts(in: []).isEmpty)
        #expect(LibraryQuery.links(forHost: nil, from: entries) == [hostless, first, second, third])
        #expect(LibraryQuery.links(forHost: "example.com", from: entries) == [first, third])
        #expect(LibraryQuery.links(forHost: "missing.example", from: entries).isEmpty)
        #expect(LibraryQuery.links(forHost: nil, from: []).isEmpty)
    }

    private func previewItem(_ kind: LibraryEntry.Kind, format: String, ref: String, at: Double) -> LibraryEntry {
        LibraryEntry(kind: kind, title: ref, format: format, ref: ref, sessionID: "preview",
                     profile: "default", at: Date(timeIntervalSince1970: at))
    }

    @Test func scopes() {
        #expect(LibraryScope.all.shows(.media))
        #expect(LibraryScope.bots.shows(.chats))
        #expect(!LibraryScope.bots.shows(.files))
        #expect(LibraryScope.files.section == .files)
        #expect(LibraryScope.links.section == .links)
        // Library's browse and search, as the design has them.
        #expect(LibraryScope.offered(.browse) == [.all, .media, .artifacts, .files, .links])
        #expect(LibraryScope.offered(.search) == [.all, .chats, .artifacts, .files, .media, .links])
        // The chat list's search keeps its own filters first.
        #expect(LibraryScope.offered(.chatList) == [.all, .chats, .routines, .artifacts, .media, .files, .links])
        #expect(LibraryScope.offered(.chatList, hasProjects: true, hasBotMode: true)
            == [.all, .chats, .projects, .bots, .routines, .artifacts, .media, .files, .links])
    }

    @Test func theBotAndChatMenusNarrowWhatShows() {
        let byAda = LibraryFilter(profile: "ada")
        #expect(items.filter(byAda.keeps).map(\.ref) == ["/site/pricing.png"])
        let oneChat = LibraryFilter(chatKey: "default|c")
        #expect(items.filter(oneChat.keeps).map(\.title) == ["trip-plan.pdf"])
        let any = LibraryFilter()
        #expect(any.isAny)
        #expect(items.allSatisfy { any.keeps($0) })
        #expect(LibraryFilter.profiles(in: items) == ["default", "ada"])
        #expect(LibraryFilter.chats(in: items, profile: "default").map(\.key) == ["default|a", "default|c"])
    }

    @Test func aRowsTimeIsTodaysTimeYesterdayAWeekdayOrADate() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "UTC"))
        let locale = Locale(identifier: "en_GB")
        // Thursday 10 December 2026, 15:00.
        let now = Date(timeIntervalSince1970: 1_796_914_800)
        func stamp(_ hoursAgo: Double) -> String {
            LibraryFormat.stamp(now.addingTimeInterval(-hoursAgo * 3600), now: now, calendar: calendar, locale: locale)
        }
        #expect(stamp(4) == "11:00")
        #expect(stamp(20) == "Yesterday")
        #expect(stamp(24 * 3) == "Mon")
        #expect(stamp(24 * 20) == "20 Nov")
        #expect(stamp(24 * 400).hasSuffix("2025"))
    }

    @Test func formatsAreNamedAsTheDesignNamesThem() {
        #expect(LibraryFormat.artifactFormat(language: "csv") == "table")
        #expect(LibraryFormat.artifactFormat(language: "MD") == "markdown")
        #expect(LibraryFormat.artifactFormat(language: "") == "code")
        #expect(LibraryFormat.name("table") == "Table")
        #expect(LibraryFormat.name("markdown") == "Markdown")
        #expect(LibraryFormat.name("html") == "HTML")
        #expect(LibraryFormat.name("py") == "Python")
        #expect(LibraryFormat.name("swift") == "Swift")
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
