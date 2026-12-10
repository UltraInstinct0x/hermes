import Foundation
import Testing
@testable import HermesBox

struct PhoneChangeMentionTests {
    @Test func aWaitingChangeFromThePhoneToolsIsNamed() {
        let waiting = #"{"ok": true, "change_id": "ch_0123456789abcdef", "status": "waiting_for_approval", "device": "iPhone", "summary": "Move"}"#
        #expect(PhoneChangeMention.waitingChangeID(tool: "neo_calendar", result: waiting) == "ch_0123456789abcdef")
        #expect(PhoneChangeMention.waitingChangeID(tool: "neo_phone", result: waiting) == "ch_0123456789abcdef")
    }

    @Test func anythingElseIsNot() {
        let queued = #"{"ok": true, "change_id": "ch_0123456789abcdef", "status": "queued"}"#
        #expect(PhoneChangeMention.waitingChangeID(tool: "neo_calendar", result: queued) == nil)
        let waiting = #"{"ok": true, "change_id": "ch_0123456789abcdef", "status": "waiting_for_approval"}"#
        // Another tool's words never open an approval.
        #expect(PhoneChangeMention.waitingChangeID(tool: "terminal", result: waiting) == nil)
        #expect(PhoneChangeMention.waitingChangeID(tool: "neo_calendar", result: #"{"status": "waiting_for_approval", "change_id": "x"}"#) == nil)
        #expect(PhoneChangeMention.waitingChangeID(tool: "neo_calendar", result: "waiting_for_approval") == nil)
        #expect(PhoneChangeMention.waitingChangeID(tool: "neo_calendar", result: nil) == nil)
    }

    @Test func aQueuedChangeIsAMentionThatDoesntAsk() {
        let queued = #"{"ok": true, "change_id": "ch_0123456789abcdef", "status": "queued"}"#
        #expect(PhoneChangeMention.mention(tool: "neo_calendar", result: queued) == .init(id: "ch_0123456789abcdef", asksPerson: false))
        let waiting = #"{"ok": true, "change_id": "ch_0123456789abcdef", "status": "waiting_for_approval"}"#
        #expect(PhoneChangeMention.mention(tool: "neo_phone", result: waiting) == .init(id: "ch_0123456789abcdef", asksPerson: true))
        #expect(PhoneChangeMention.mention(tool: "neo_phone", result: #"{"ok": false, "error": "change_id missing"}"#) == nil)
    }
}
