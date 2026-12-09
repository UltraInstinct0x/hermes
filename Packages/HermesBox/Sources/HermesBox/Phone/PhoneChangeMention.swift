import Foundation

/// The phone change a Bot's tool call asked for, read from the call's result, so the change's answer can show in
/// the chat of the Bot that asked (`docs/neo-phone.md` §5).
///
/// The plugin's changes don't record which Bot asked: the chat knows it from its own step. `neo_calendar` and
/// `neo_phone` answer a queued change with `{ok, change_id, status: "queued" | "waiting_for_approval", …}`
/// (hermes-bot-app `box/hermes-bot-phone/tools.py` `_queue`); only a waiting one needs the person.
public enum PhoneChangeMention {
    /// The plugin's tools (`CALENDAR_TOOL`, `PHONE_TOOL`).
    public static let tools: Set<String> = ["neo_calendar", "neo_phone"]

    /// The id of the change `tool` queued for the person's approval, or nil.
    public static func waitingChangeID(tool: String, result: String?) -> String? {
        guard tools.contains(tool), let result, result.contains("waiting_for_approval"),
              let data = result.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              object["status"] as? String == "waiting_for_approval",
              let id = object["change_id"] as? String, id.hasPrefix("ch_") else { return nil }
        return id
    }
}
