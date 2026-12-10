import Foundation

/// The phone change a Bot's tool call asked for, read from the call's result, so the change's answer can show in
/// the chat of the Bot that asked, on that step (`docs/neo-phone.md` §2, §5).
///
/// The plugin's changes don't record which Bot asked: the chat knows it from its own step. `neo_calendar` and
/// `neo_phone` answer a queued change with `{ok, change_id, status: "queued" | "waiting_for_approval", …}`
/// (hermes-bot-app `box/hermes-bot-phone/tools.py` `_queue`); only a waiting one needs the person.
public enum PhoneChangeMention {
    /// The plugin's tools (`CALENDAR_TOOL`, `PHONE_TOOL`).
    public static let tools: Set<String> = ["neo_calendar", "neo_phone"]

    /// A change a call queued for this phone.
    public struct Mention: Equatable, Sendable {
        public var id: String
        /// It waits for the person's Approve (`waiting_for_approval`), rather than applying by itself (`queued`).
        public var asksPerson: Bool

        public init(id: String, asksPerson: Bool) {
            self.id = id
            self.asksPerson = asksPerson
        }
    }

    /// The change `tool`'s call queued, waiting for the person or not, or nil.
    public static func mention(tool: String, result: String?) -> Mention? {
        guard tools.contains(tool), let result, result.contains("change_id"),
              let data = result.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let status = object["status"] as? String, ["queued", "waiting_for_approval"].contains(status),
              let id = object["change_id"] as? String, id.hasPrefix("ch_") else { return nil }
        return Mention(id: id, asksPerson: status == "waiting_for_approval")
    }

    /// The id of the change `tool` queued for the person's approval, or nil.
    public static func waitingChangeID(tool: String, result: String?) -> String? {
        mention(tool: tool, result: result).flatMap { $0.asksPerson ? $0.id : nil }
    }
}
