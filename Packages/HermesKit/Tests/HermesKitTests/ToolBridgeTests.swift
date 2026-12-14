import Foundation
@testable import HermesKit
import Testing

/// Hermes's deferred-tool bridge (`ToolBridge`) and our plugins' notes in a chat (`PluginNote`).
struct ToolBridgeTests {
    /// The stored rows of a Bot Chat turn whose `neo_calendar` call went through `tool_call`, as Hermes stores it.
    static func bridgedRows(calls: String) throws -> [SessionMessage] {
        let json = """
        {"session_id": "s1", "data": [
          {"id": 1, "role": "user", "content": "Remind me to call the dentist"},
          {"id": 2, "role": "assistant", "content": "", "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "tool_search", "arguments": "{\\"query\\": \\"calendar\\"}"}}]},
          {"id": 3, "role": "tool", "content": "{\\"tools\\": [\\"neo_calendar\\"]}", "tool_call_id": "call_1", "tool_name": "tool_search"},
          {"id": 4, "role": "assistant", "content": "", "tool_calls": [
            {"id": "call_2", "type": "function", "function": {"name": "tool_call", "arguments": \(calls)}}]},
          {"id": 5, "role": "tool", "content": "{\\"ok\\": true, \\"change_id\\": \\"ch_BtIt284bS5sDq9f9\\", \\"status\\": \\"waiting_for_approval\\"}",
           "tool_call_id": "call_2", "tool_name": "neo_calendar"},
          {"id": 6, "role": "assistant", "content": "It changes once you approve it on your phone."}
        ]}
        """
        return try JSONDecoder().decode(MessagesEnvelope.self, from: Data(json.utf8)).data
    }

    static func tools(_ items: [TranscriptItem]) -> [ToolActivity] {
        items.flatMap { item -> [ToolActivity] in
            guard case .assistant(let turn) = item else { return [] }
            return turn.steps.compactMap { if case .tool(let tool) = $0 { tool } else { nil } }
        }
    }

    @Test(arguments: [
        // The advertised batch of one, as JSON text inside the call's arguments.
        #""{\"calls\": [{\"name\": \"neo_calendar\", \"arguments\": {\"action\": \"add_reminder\", \"title\": \"Call the dentist\"}}]}""#,
        // `calls` itself as JSON text, and the inner arguments as JSON text.
        #""{\"calls\": \"[{\\\"name\\\": \\\"neo_calendar\\\", \\\"arguments\\\": \\\"{\\\\\\\"action\\\\\\\": \\\\\\\"add_reminder\\\\\\\"}\\\"}]\"}""#,
        // The older single shape.
        #""{\"name\": \"neo_calendar\", \"arguments\": {\"action\": \"add_reminder\"}}""#,
        // Arguments as an object, as some providers store them.
        #"{"calls": [{"name": "neo_calendar", "arguments": {"action": "add_reminder"}}]}"#,
    ])
    func aBridgedCallIsTheToolItRuns(calls: String) throws {
        let rows = try Self.bridgedRows(calls: calls)
        let tools = Self.tools(TranscriptBuilder.build(rows, hidesSilence: true))
        // The lookup isn't a step; the bridged call is `neo_calendar`, with its own arguments and result.
        #expect(tools.map(\.name) == ["neo_calendar"])
        #expect(tools.first?.arguments?["action"]?.stringValue == "add_reminder")
        #expect(tools.first?.result?.contains("ch_BtIt284bS5sDq9f9") == true)
    }

    @Test func aBatchOrAnUnreadableCallKeepsItsName() {
        let batch: JSONValue = .object(["calls": .array([
            .object(["name": "connector__a", "arguments": .object([:])]),
            .object(["name": "connector__b", "arguments": .object([:])]),
        ])])
        #expect(ToolBridge.unwrap(name: "tool_call", arguments: batch) == nil)
        #expect(ToolBridge.unwrap(name: "tool_call", arguments: .string("nope")) == nil)
        #expect(ToolBridge.unwrap(name: "terminal", arguments: .object(["command": "ls"])) == nil)
        #expect(ToolBridge.unwrap(name: "tool_call", argumentsText: #"{"calls": [{"name": "tool_search"}]}"#) == nil)
    }

    @Test func liveEventsNameTheToolAndHideLookups() {
        let args: JSONValue = .object(["calls": .array([.object(["name": "message_agent", "arguments": .object(["to": "scout"])])])])
        #expect(ToolBridge.liveName("tool_call", arguments: args) == "message_agent")
        #expect(ToolBridge.liveName("tool_describe", arguments: nil).hasPrefix("_"))
        #expect(ToolBridge.liveName("neo_phone", arguments: nil) == "neo_phone")
    }

    // MARK: Plugin notes

    static let phoneNote = "[Phone change ch_BtIt284bS5sDq9f9 was applied on Goku’s iPhone: Remind you: “Call the dentist”] "
        + "The person answered on their phone; this note is from the phone plugin, not from them. Details are in "
        + "neo_calendar pending. Tell them only what's new for them, or reply with exactly [SILENT] if nothing needs saying."
    static let boardNote = "[Board card t_8f31c4e8 answered: \"Productivity\"] The person answered this card in Needs You; "
        + "this note is automatic, not from them. The card is back on the Board and scout's worker carries on with the "
        + "answer, so don't redo that work and don't comment on, unblock or complete the card for it. kanban_show "
        + "t_8f31c4e8 has the card. Tell them only what's new for them, or reply with exactly [SILENT] if nothing needs saying."

    @Test func ourPluginsNotesReadAsReceipts() {
        let phone = PluginNote.parse(Self.phoneNote)
        #expect(phone?.line == "Approved: Remind you: “Call the dentist”")
        #expect(phone?.changeID == "ch_BtIt284bS5sDq9f9")
        #expect(PluginNote.parse(Self.phoneNote.replacingOccurrences(of: "was applied", with: "was declined"))?.line
                == "Declined: Remind you: “Call the dentist”")
        #expect(PluginNote.parse(Self.boardNote)?.line == "Answered: Productivity")
        // Someone typing the same head isn't the plugin.
        #expect(PluginNote.parse("[Phone change ch_x was applied on iPhone: hi] thanks") == nil)
    }

    @Test(arguments: [true, false])
    func aPluginNoteIsOneReceiptLineEvenWhenTheBotKeepsQuiet(silent: Bool) {
        let rows = [
            SessionMessage(id: 1, role: "user", content: .text("Remind me to call the dentist")),
            SessionMessage(id: 2, role: "assistant", content: .text("Done, approve it on your phone.")),
            SessionMessage(id: 3, role: "user", content: .text(Self.phoneNote), displayKind: "internal_notification"),
            SessionMessage(id: 4, role: "assistant", content: .text(silent ? "[SILENT]" : "Added it.")),
        ]
        let items = TranscriptBuilder.build(rows, hidesSilence: true)
        let receipts = items.compactMap { item -> Notice? in if case .notice(let n) = item { n } else { nil } }
        #expect(receipts.map(\.text) == ["Approved: Remind you: “Call the dentist”"])
        #expect(receipts.first?.kind == "receipt:checkmark.circle.fill")
        // Never the person's bubble or an Automation delivery.
        let users = items.compactMap { item -> UserEntry? in if case .user(let u) = item { u } else { nil } }
        #expect(users.map(\.text) == ["Remind me to call the dentist"])
        let answers = items.compactMap { item -> String? in if case .assistant(let t) = item { t.answer } else { nil } }
        #expect(answers == (silent ? ["Done, approve it on your phone."] : ["Done, approve it on your phone.", "Added it."]))
    }

    @Test func aBotRowPreviewNamesTheReceipt() {
        #expect(BotProfile.controlFrame(Self.phoneNote) == .named("Approved: Remind you: “Call the dentist”"))
    }
}
