import Foundation
import Testing
@testable import HermesKit

@Suite("A message to a Bot waiting for its reply (docs/background-processes.md §4)")
struct BotMessageWaitTests {
    private let start = Date(timeIntervalSince1970: 1_800_000_000)

    private func tracker() -> ProcessTracker {
        var tracker = ProcessTracker()
        // `message_agent`'s step names the process it started; no list has said anything yet.
        tracker.link("proc_dm", turnID: "t", toolCallID: "c", name: "Message to Ada", command: nil, started: true, now: start)
        tracker.link("proc_build", turnID: "t", toolCallID: "d", name: nil, command: "make release", started: true, now: start)
        return tracker
    }

    @Test func itReadsAsAMessageWaitingForItsReply() throws {
        let tracker = tracker()
        let message = try #require(tracker["proc_dm"])
        #expect(message.awaitsReply)
        #expect(message.stateLabel(now: start.addingTimeInterval(180)) == "Waiting for a reply · 3 min")
        let build = try #require(tracker["proc_build"])
        #expect(!build.awaitsReply)
        #expect(build.stateLabel(now: start.addingTimeInterval(180)) == "Running · 3 min")
    }

    @Test func theComposerChipCountsJobsNotMessages() {
        let tracker = tracker()
        #expect(ProcessChip(processes: tracker.processes, justFinished: nil) == .one(id: "proc_build", name: tracker["proc_build"]!.name, startedAt: start))
        var onlyMessage = ProcessTracker()
        onlyMessage.link("proc_dm", turnID: "t", toolCallID: "c", name: "Message to Ada", command: nil, started: true, now: start)
        #expect(ProcessChip(processes: onlyMessage.processes, justFinished: nil) == .hidden)
    }

    @Test func aDeliveryThatEndedIsNoJobEither() {
        // `message_agent`'s runner, as `bots/dm_delivery.py` starts it, failed: its step says "Not delivered".
        var tracker = ProcessTracker()
        let delivery = "python3 /opt/hermes/bot_mode_dm.py --run-delivery /tmp/hermes-dm/abc.json"
        _ = tracker.apply(list: [.object([
            "session_id": "proc_dm", "command": .string(delivery), "status": "exited", "exit_code": 1, "uptime_seconds": 4,
        ]), .object([
            "session_id": "proc_done", "command": .string(delivery), "status": "exited", "exit_code": 0, "uptime_seconds": 4,
        ])], now: start)
        #expect(tracker["proc_dm"]?.state == .failed)
        #expect(tracker["proc_dm"]?.isMessageToBot == true)
        #expect(ProcessChip(processes: tracker.processes, justFinished: "proc_done") == .hidden)
        #expect(tracker.jobs.isEmpty, "the Terminal lists jobs only")
        tracker.link("proc_build", turnID: "t", toolCallID: "d", name: nil, command: "make release", started: true, now: start)
        #expect(tracker.jobs.map(\.id) == ["proc_build"])
    }

    @Test func itEndsWhenHermessOwnWaitDoes() {
        var tracker = tracker()
        #expect(tracker.endReplyWaits(now: start.addingTimeInterval(29 * 60)).isEmpty)
        let endings = tracker.endReplyWaits(now: start.addingTimeInterval(BackgroundProcess.replyWait + BackgroundProcess.replyWaitGrace + 1))
        #expect(endings.map(\.id) == ["proc_dm"])
        #expect(tracker["proc_dm"]?.state == .ended)
        #expect(tracker["proc_build"]?.isRunning == true)
        // A list that still has it running brings it back: Hermes knows better.
        _ = tracker.apply(list: [.object(["session_id": .string("proc_dm"), "status": .string("running")])], now: start.addingTimeInterval(33 * 60))
        #expect(tracker["proc_dm"]?.isRunning == true)
    }

    @Test func stopOnAProcessHermesNoLongerHasDismissesIt() {
        var tracker = tracker()
        tracker.stopRequested("proc_dm")
        #expect(tracker.gone("proc_dm", now: start)?.state == .stopped)
        #expect(tracker["proc_dm"]?.isRunning == false)
        #expect(tracker.gone("proc_dm") == nil)
        #expect(tracker.gone("proc_build")?.state == .ended)
    }
}
