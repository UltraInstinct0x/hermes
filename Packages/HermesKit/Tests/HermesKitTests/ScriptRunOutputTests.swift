import Foundation
import Testing
@testable import HermesKit

// Script-only routine runs (`docs/neo-tasks.md` §4a): rows the pinned Hermes's runs route lists for a
// fire with no session (`hermes_cli/web_routers/cron.py` `_cron_output_run_row`, `_reconcile_cron_runs`).

private let header = "# Cron Job: [bot:ops] NAS heartbeat **Job ID:** 4f9c2a1b7e3d **Run Time:** 2026-12-09 16:30:00 **Mode:** no_agent (script)"

/// A row exactly as `_cron_output_run_row` shapes it, with its id.
private func outputRow(id: String = "cron_output:4f9c2a1b7e3d:2026-12-09_16-30-00", title: String? = nil,
                       preview: String?) throws -> CronRun {
    var row: [String: Any] = [
        "id": id, "title": title ?? preview ?? "Script-only run", "source": "cron_output",
        "started_at": 1_796_833_800.0, "last_active": 1_796_833_800.0, "ended_at": 1_796_833_800.0,
        "input_tokens": 0, "output_tokens": 0, "message_count": 0, "tool_call_count": 0, "model": NSNull(),
        "cwd": NSNull(), "archived": false, "is_active": false,
    ]
    row["preview"] = preview ?? NSNull()
    let data = try JSONSerialization.data(withJSONObject: row)
    let value = try #require(JSONValue.parse(data))
    return CronRun(json: value)
}

@Suite struct ScriptRunOutputTests {
    @Test func aScriptOnlyRunHasNoChatToOpen() throws {
        let run = try outputRow(preview: "\(header) --- tank ONLINE 71% · backup ONLINE 41% scrub repaired 0B")
        #expect(run.sessionID == nil)
        #expect(run.isScriptOnly)
        #expect(run.id == "cron_output:4f9c2a1b7e3d:2026-12-09_16-30-00")
        // Neither in the gateway's profile nor in the Bot's: it opens nowhere.
        #expect(!run.opensAsChat(gatewayProfile: nil))
        #expect(!run.opensAsChat(gatewayProfile: "ops"))
        #expect(run.summary == "tank ONLINE 71% · backup ONLINE 41% scrub repaired 0B")
        #expect(!run.failed)
        #expect(!run.isEmpty)
    }

    @Test func anAgentRunKeepsItsSession() throws {
        let json = #"{"id":"cron_job_disks_20261209_163000","source":"cron","title":"Disk report","preview":"Report pool usage","message_count":2,"started_at":1796833800,"profile":"ops"}"#
        let run = CronRun(json: try #require(JSONValue.parse(Data(json.utf8))))
        #expect(run.sessionID == "cron_job_disks_20261209_163000")
        #expect(!run.isScriptOnly)
        #expect(run.opensAsChat(gatewayProfile: "ops"))
    }

    @Test func aFailedFireReadsItsStatusFromTheTitle() throws {
        let doc = try outputRow(title: "FAILED · ssh: connect to host nas.local port 22: Connection refused",
                                preview: "\(header) **Status:** script failed ssh: connect to host nas.local port 22: Connection refused")
        #expect(doc.failed)
        #expect(doc.error == "ssh: connect to host nas.local port 22: Connection refused")
        #expect(doc.summary == "**Status:** script failed ssh: connect to host nas.local port 22: Connection refused")

        // A failed fire that left no doc: the ledger's row, its error as the preview.
        let fire = try outputRow(id: "cron_output:4f9c2a1b7e3d:exec:3", title: "FAILED · Script timed out after 120s",
                                 preview: "Script timed out after 120s")
        #expect(fire.failed && fire.sessionID == nil && fire.error == "Script timed out after 120s")

        let stopped = try outputRow(id: "cron_output:4f9c2a1b7e3d:exec:4", title: "CANCELLED · Stopped", preview: "Stopped")
        #expect(!stopped.failed)
    }

    @Test func aSilentFireIsAnEmptyRun() throws {
        for preview in ["\(header) **Status:** silent (empty output)", "\(header) **Status:** silent (wakeAgent=false)",
                        "# Cron Job: Inbox watch **Job ID:** 7a7a7a7a7a7a **Run Time:** 2026-12-09 16:30:00 Script gate returned `wakeAgent=false` — agent skipped."] {
            let run = try outputRow(preview: preview)
            #expect(run.summary == nil, "\(preview)")
            #expect(run.isEmpty)
        }
        // A metadata row with nothing in it ("latest" after the docs were pruned) stays out too.
        let latest = try outputRow(id: "cron_output:4f9c2a1b7e3d:latest", title: "OK", preview: nil)
        #expect(latest.isEmpty)
        #expect(ScheduledRuns.shown([latest]).isEmpty)
    }

    @Test func aPreviewCutInsideTheHeaderShowsNothing() throws {
        let run = try outputRow(preview: "# Cron Job: A routine with a very long name indeed **Job ID:** 4f9c2a1b7e3d **Run Ti…")
        #expect(run.summary == nil)
    }

    @Test func aTitleWithoutAStatusIsNoVerdict() {
        #expect(ScriptRunOutput.verdict(title: "\(header) --- OK · all good") == nil)
        #expect(ScriptRunOutput.verdict(title: "Weekly report") == nil)
        #expect(ScriptRunOutput.verdict(title: "MISSED · missed ×3")?.failed == true)
    }

    @Test func tasksShowsWhatTheScriptPrintedAndNoChat() throws {
        let json = #"{"job_id":"4f9c2a1b7e3d","name":"[bot:ops] NAS heartbeat","repeat":"forever","enabled":true}"#
        let value = try #require(JSONValue.parse(Data(json.utf8)))
        let heartbeat = try #require(BotRoutine(json: value))
        var ok = try outputRow(preview: "\(header) --- tank ONLINE 71% · backup ONLINE 41%")
        var failed = try outputRow(id: "cron_output:4f9c2a1b7e3d:exec:1", title: "FAILED · Script timed out after 120s",
                                   preview: "Script timed out after 120s")
        // Within today, whatever the test's clock.
        ok.startedAt = .now.addingTimeInterval(-60)
        ok.endedAt = ok.startedAt
        failed.startedAt = .now.addingTimeInterval(-120)
        failed.endedAt = failed.startedAt
        let entries = TaskFeedBuilder.entries(bots: ["ops"], routines: ["ops": [heartbeat]], runs: [heartbeat.id: [ok, failed]],
                                              sessions: [:], cards: [], ledger: [], boardRequests: [], live: [], replies: [:],
                                              deliveries: [:], now: .now, calendar: .current)
        #expect(entries.count == 2)
        let first = try #require(entries.first)
        #expect(first.sessionID == nil)
        #expect(first.isScriptOnly)
        #expect(first.output == "tank ONLINE 71% · backup ONLINE 41%")
        #expect(first.outcome == .replied("tank ONLINE 71% · backup ONLINE 41%"))
        #expect(entries[1].outcome == .failed("Script timed out after 120s"))
        #expect(entries[0].id != entries[1].id)
    }
}
