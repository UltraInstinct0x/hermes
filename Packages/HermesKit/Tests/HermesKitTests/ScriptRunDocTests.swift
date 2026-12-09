import Foundation
import Testing
@testable import HermesKit

// A script-only run's whole output doc (`docs/neo-tasks.md` §4a), read through the file preview route.

/// A doc as `_run_no_agent_job` writes it at the pinned Hermes (`_job_doc_header`, then one of its shapes).
private func doc(_ body: String) -> String {
    "# Cron Job: [bot:ops] NAS heartbeat\n\n**Job ID:** job_heartbeat\n**Run Time:** 2026-12-09T16:30:00+01:00\n"
        + "**Mode:** no_agent (script)\n" + body
}

@Suite struct ScriptRunDocTests {
    @Test func aDocsPathComesFromItsRunIDAndTheRoutinesHome() {
        #expect(ScriptRunDoc.path(outputID: "cron_output:job_heartbeat:2026-12-09_16-30-00",
                                  hermesHome: "/home/goku/.hermes/profiles/ops")
            == "/home/goku/.hermes/profiles/ops/cron/output/job_heartbeat/2026-12-09_16-30-00.md")
        #expect(ScriptRunDoc.path(outputID: "cron_output:4f9c2a1b7e3d:2026-12-09_16-30-00", hermesHome: "/srv/hermes/")
            == "/srv/hermes/cron/output/4f9c2a1b7e3d/2026-12-09_16-30-00.md")
    }

    @Test func idsThatNameNoDocOrCouldLeaveTheFolderReadNothing() {
        let home = "/home/goku/.hermes"
        for id in [
            "cron_output:job_heartbeat:latest", "cron_output:job_heartbeat:exec:3", "cron_1",
            "cron_output:../secrets:2026-12-09_16-30-00", "cron_output:a/b:2026-12-09_16-30-00",
            "cron_output:..:2026-12-09_16-30-00", "cron_output:.hidden:2026-12-09_16-30-00",
            "cron_output:job:2026-12-09_16-30-00/../../x", "cron_output:job:2026-12-09 16-30-00",
            "cron_output::2026-12-09_16-30-00", "xcron_output:job:2026-12-09_16-30-00",
        ] {
            #expect(ScriptRunDoc.path(outputID: id, hermesHome: home) == nil, "\(id)")
        }
        for home in ["", "relative/home", "/home/../etc", "/home/./x", "/home/a\0b"] {
            #expect(ScriptRunDoc.path(outputID: "cron_output:job:2026-12-09_16-30-00", hermesHome: home) == nil, "\(home)")
        }
    }

    @Test func theOutputLosesItsHeaderAndKeepsItsLines() {
        #expect(ScriptRunDoc.output(of: doc("\n---\n\ntank ONLINE 71%\nbackup ONLINE 41%\n\nscrub repaired 0B\n"))
            == "tank ONLINE 71%\nbackup ONLINE 41%\n\nscrub repaired 0B")
        #expect(ScriptRunDoc.output(of: doc("**Status:** script failed\n\nssh: connect to host nas.local port 22\n"))
            == "**Status:** script failed\n\nssh: connect to host nas.local port 22")
        #expect(ScriptRunDoc.output(of: "plain text, no header") == "plain text, no header")
        // Windows line ends read the same.
        #expect(ScriptRunDoc.output(of: doc("\n---\n\nok\n").replacingOccurrences(of: "\n", with: "\r\n")) == "ok")
    }

    @Test func silentFiresAndGatedScriptsShowNothing() {
        #expect(ScriptRunDoc.output(of: doc("**Status:** silent (empty output)\n")) == nil)
        #expect(ScriptRunDoc.output(of: doc("**Status:** silent (wakeAgent=false)\n")) == nil)
        #expect(ScriptRunDoc.output(of: doc("**Status:** no_change (agent run suppressed)\n")) == nil)
        #expect(ScriptRunDoc.output(of: doc("\n---\n\n   \n")) == nil)
        #expect(ScriptRunDoc.output(of: "") == nil)
    }

    @Test func theCardShowsABoundedStartAndSaysWhenItIsCut() throws {
        let short = try #require(ScriptRunDoc.shown(WorkspaceText(path: "/x.md", text: doc("\n---\n\nok\n"))))
        #expect(short == .init(text: "ok", isCut: false))
        let hermesCut = try #require(ScriptRunDoc.shown(WorkspaceText(path: "/x.md", text: doc("\n---\n\nok\n"), truncated: true)))
        #expect(hermesCut.isCut, "Hermes returned only the first 512 KB")

        let line = String(repeating: "x", count: 99)
        let long = doc("\n---\n\n" + Array(repeating: line, count: 400).joined(separator: "\n"))
        let shown = try #require(ScriptRunDoc.shown(WorkspaceText(path: "/x.md", text: long)))
        #expect(shown.isCut)
        #expect(shown.text.count <= ScriptRunDoc.shownCharacters)
        #expect(shown.text.hasSuffix(line), "cut at a whole line")

        #expect(ScriptRunDoc.shown(WorkspaceText(path: "/x.md", text: "\u{0}\u{1}", binary: true)) == nil)
        #expect(ScriptRunDoc.shown(WorkspaceText(path: "/x.md", text: doc("**Status:** silent (empty output)\n"))) == nil)
    }
}
