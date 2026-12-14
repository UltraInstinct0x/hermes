import Foundation

/// A note one of our own box plugins starts a Bot's turn with (`ctx.inject_message`, stored as the person's
/// `internal_notification` row): the person answered something in the app, and the plugin tells the Bot. In
/// the chat it is the answer's receipt line, never a message from the person or from "Automation"
/// (`docs/neo-phone.md` §2, `docs/chat.md` §2a).
///
/// The shapes are the plugins' own (`Tools/hermes-bot-phone` `tell.py` `note`, `board.py` `note`): a bracketed
/// head the model reads, then the sentence that says the plugin wrote it.
public struct PluginNote: Equatable, Sendable {
    /// What the chat shows: "Applied: Move “Dentist” to Friday 10:00".
    public var line: String
    /// The receipt's SF Symbol, as an answered request's.
    public var symbol: String
    /// The phone change it reports (`ch_…`), or nil.
    public var changeID: String?

    static let phoneHead = "[Phone change "
    static let phoneSignature = "this note is from the phone plugin, not from them."
    static let boardHead = "[Board card "
    static let boardSignature = "The person answered this card in Needs You; this note is automatic, not from them."

    /// The note `text` is, or nil for anything else.
    public static func parse(_ text: String) -> PluginNote? {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.hasPrefix(phoneHead), text.contains(phoneSignature) { return phone(text) }
        if text.hasPrefix(boardHead), text.contains(boardSignature) { return board(text) }
        return nil
    }

    /// `[Phone change <id> <was applied|was declined|failed> on <device>: <summary>] The person answered …`
    private static func phone(_ text: String) -> PluginNote? {
        guard let close = text.range(of: "] The person answered") else { return nil }
        let head = text[text.index(text.startIndex, offsetBy: phoneHead.count)..<close.lowerBound]
        let id = head.prefix { !$0.isWhitespace }
        guard id.hasPrefix("ch_") else { return nil }
        let rest = head.dropFirst(id.count).drop(while: \.isWhitespace)
        let outcomes: [(verb: String, line: String, symbol: String)] = [
            // The note doesn't say whether the person approved it or the phone added it by itself.
            ("was applied", String(localized: "Applied"), "checkmark.circle.fill"),
            ("was declined", String(localized: "Declined"), "xmark.circle.fill"),
            ("failed", String(localized: "Couldn't make it"), "exclamationmark.triangle.fill"),
        ]
        guard let outcome = outcomes.first(where: { rest.hasPrefix($0.verb + " on ") }) else { return nil }
        let afterDevice = rest.dropFirst(outcome.verb.count + 4)
        guard let colon = afterDevice.range(of: ": ") else { return nil }
        let summary = afterDevice[colon.upperBound...].trimmingCharacters(in: .whitespacesAndNewlines)
        return PluginNote(line: summary.isEmpty ? outcome.line : "\(outcome.line): \(summary)", symbol: outcome.symbol,
                          changeID: String(id))
    }

    /// `[Board card <id> answered: "<answer>"] The person answered this card in Needs You; …`
    private static func board(_ text: String) -> PluginNote? {
        guard let open = text.range(of: " answered: \""), let close = text.range(of: "\"] " + boardSignature) else { return nil }
        guard open.upperBound <= close.lowerBound else { return nil }
        let answer = text[open.upperBound..<close.lowerBound].trimmingCharacters(in: .whitespacesAndNewlines)
        return PluginNote(line: answer.isEmpty ? String(localized: "Answered") : String(localized: "Answered: \(answer)"),
                          symbol: "checkmark.circle.fill", changeID: nil)
    }

    /// The receipt the chat shows for it (`ConversationModel.addReceipt`'s kind).
    func notice(id: String, timestamp: Date?) -> Notice {
        var notice = Notice(id: id, kind: "receipt:\(symbol)", text: line)
        notice.timestamp = timestamp
        return notice
    }
}
