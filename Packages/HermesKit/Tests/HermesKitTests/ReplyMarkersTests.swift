import Testing
@testable import HermesKit

/// `MEDIA:` and `::preview` lines a Bot writes on the desktop surface (docs/neo-desktop-surface.md §2).
struct ReplyMarkersTests {
    @Test func mediaAndPreviewLinesBecomeMarkersInPlace() {
        let reply = "Here's the pack.\n\nMEDIA:/srv/out/plan.pdf\nMEDIA:/srv/out/shot.png\n\nThe chart:\n\n::preview{file=\"kit/chart.html\"}\n\nDone."
        let segments = ReplyMarkers.split(reply)
        #expect(segments == [
            .markdown("Here's the pack."),
            .marker(.file(ReplyFile(path: "/srv/out/plan.pdf"))),
            .marker(.file(ReplyFile(path: "/srv/out/shot.png"))),
            .markdown("The chart:"),
            .marker(.preview(ReplyFile(path: "kit/chart.html"))),
            .markdown("Done."),
        ])
    }

    @Test func aReplyWithoutMarkersIsOneMarkdownSegment() {
        #expect(ReplyMarkers.split("Just words.") == [.markdown("Just words.")])
    }

    @Test func quotesBackticksAndAFullStopAroundTheTagAreDropped() {
        #expect(ReplyMarkers.marker(in: "`MEDIA:/srv/a report.pdf`") == .file(ReplyFile(path: "/srv/a report.pdf")))
        #expect(ReplyMarkers.marker(in: "MEDIA: \"/srv/notes.md\"") == .file(ReplyFile(path: "/srv/notes.md")))
        #expect(ReplyMarkers.marker(in: "MEDIA:~/out/data.csv.") == .file(ReplyFile(path: "~/out/data.csv")))
        #expect(ReplyMarkers.marker(in: "::preview{file='/srv/w.html' height=\"300\"}") == .preview(ReplyFile(path: "/srv/w.html")))
        #expect(ReplyMarkers.marker(in: "::preview{FILE=\"./w.html\"}") == .preview(ReplyFile(path: "w.html")))
    }

    @Test func onlyGatewayFilesAndSafeRelativePagesCount() {
        #expect(ReplyMarkers.marker(in: "MEDIA:relative/file.png") == nil, "a MEDIA path is a whole gateway path")
        #expect(ReplyMarkers.marker(in: "MEDIA:/srv/folder") == nil, "a folder isn't a file")
        #expect(ReplyMarkers.marker(in: "MEDIA:https://example.com/a.png") == nil)
        #expect(ReplyMarkers.marker(in: "::preview{file=\"../../etc/x.html\"}") == nil, "never climbs out of the chat's folder")
        #expect(ReplyMarkers.marker(in: "Look at MEDIA:/srv/a.png in the text") == nil, "only a whole line")
        #expect(ReplyMarkers.marker(in: "::preview{url=\"/srv/a.html\"}") == nil)
    }

    @Test func linesInCodeBlocksStayText() {
        let reply = "Write it like this:\n```\nMEDIA:/srv/example.png\n::preview{file=\"a.html\"}\n```"
        #expect(ReplyMarkers.split(reply) == [.markdown(reply)])
        #expect(ReplyMarkers.readable(reply) == reply)
    }

    @Test func theSameFileShowsOnce() {
        let reply = "MEDIA:/srv/a.pdf\nAgain:\nMEDIA:/srv/a.pdf"
        #expect(ReplyMarkers.markers(in: reply) == [.file(ReplyFile(path: "/srv/a.pdf"))])
    }

    @Test func aLastLineStillStreamingWaits() {
        #expect(ReplyMarkers.split("Here:\nMEDIA:/srv/pl", streaming: true) == [.markdown("Here:")])
        #expect(ReplyMarkers.split("Here:\n::prev", streaming: true) == [.markdown("Here:")])
        #expect(ReplyMarkers.split("Here:\nMEDIA:/srv/plan.pdf\n", streaming: true).contains(.marker(.file(ReplyFile(path: "/srv/plan.pdf")))))
    }

    @Test func readableTextNamesEachFile() {
        let reply = "Here.\nMEDIA:/srv/out/plan.pdf\n::preview{file=\"chart.html\"}"
        #expect(ReplyMarkers.readable(reply) == "Here.\nAttachment: plan.pdf\nPreview: chart.html")
    }

    @Test func kindsDecideWhereAFileOpens() {
        #expect(ReplyFile(path: "/a/b.png").kind == .picture)
        #expect(ReplyFile(path: "/a/b.mov").kind == .video)
        #expect(ReplyFile(path: "/a/b.HTML").kind == .page)
        #expect(ReplyFile(path: "/a/b.svg").opensInPreview)
        #expect(ReplyFile(path: "/a/b.pdf").opensInPreview)
        #expect(!ReplyFile(path: "/a/b.csv").opensInPreview)
        #expect(ReplyFile(path: "kit/b.html").isAbsolute == false)
    }

    @Test func transcriptsLeaveFilesToUpstreamAndKeepPreviewLines() {
        // Upstream draws a `MEDIA:` file itself (`docs/chat.md` §2); a `::preview` line stays for
        // Neo's card (`docs/neo-desktop-surface.md` §2).
        let text = TranscriptBuilder.cleanAssistantText("Here:\nMEDIA:/tmp/out/chart.png\n::preview{file=\"site/page.html\"}\n")
        #expect(text == "Here:\n\n![chart.png](/tmp/out/chart.png)\n\n::preview{file=\"site/page.html\"}")
        #expect(ReplyMarkers.markers(in: text) == [.preview(ReplyFile(path: "site/page.html"))])
    }
}
