import Foundation

/// A widget that asks the person something (an approval, a question or a form), as Needs You shows
/// it (`docs/neo-requests.md`, Widget questions). The gateway's widget store is the durable
/// request: `/app-widgets open` lists the ones nobody answered yet, across every Bot and chat, and
/// the ones settled in the last day (`docs/widgets.md` §11). An answer goes the widget's own way:
/// the answer message in its chat, which the Bot claims before it acts.
public struct WidgetRequest: Identifiable, Hashable, Sendable {
    /// One revision of one widget on one gateway: an update asks again, with its own card.
    public struct ID: Hashable, Codable, Sendable {
        /// The app's gateway (workspace) the widget was read from.
        public let gateway: UUID
        public let widget: String
        public let rev: Int

        public init(gateway: UUID, widget: String, rev: Int) {
            self.gateway = gateway
            self.widget = widget
            self.rev = rev
        }
    }

    public enum State: String, Sendable {
        case open, answered, resolved, expired
    }

    /// How Needs You lets the person answer.
    public enum Answering: Hashable, Sendable {
        /// The option rows and Type an answer, on the card.
        case inline
        /// The chat, where Face ID, the signature and the claim happen on the widget's own card.
        case inChat
    }

    /// The most option rows a card shows; a longer list is answered in the chat.
    public static let maxInlineOptions = 8
    /// Platforms whose chats the app sends to (Bot Mode's own, the API server, Desktop, the TUI).
    /// A question asked on Telegram or by a routine is answered where it was asked: an answer sent
    /// from the app would start a turn whose reply never reaches that chat.
    public static let appPlatforms: Set<String> = ["", "local", "gui", "api_server", "desktop", "tui", "cli"]

    public let id: ID
    public let type: String
    /// A question's style (`list`, `buttons`, `chips`, `rating`, `times`); nil for other types.
    public let style: String?
    /// A question that takes several answers (`select: many`).
    public let multiSelect: Bool
    /// A question with an Other field.
    public let hasOther: Bool
    /// The card's title and question; nil for a private widget, which says only that it waits.
    public let title: String?
    public let question: String?
    /// A question's option labels, in order; empty for a private widget and other types.
    public let options: [String]
    /// Each option's detail line, as the chat shows it under the label (two options can share a label).
    public let details: [String?]
    /// Whether the listing carried details at all: a plugin from before them lists labels only, and
    /// the check before sending then compares labels alone.
    public let listsDetails: Bool
    /// The Bot that made it, as the plugin stamps it (`hermes` for the gateway's own).
    public let bot: String?
    public let botName: String?
    public let sessionID: String?
    public let platform: String?
    public let createdAt: Date
    public let isPrivate: Bool
    public let requiresSignature: Bool
    public let state: State
    public let settledAt: Date?
    /// How a resolved request ended (`done`, `rejected`…).
    public let resolution: String?

    public init(id: ID, type: String, style: String? = nil, multiSelect: Bool = false, hasOther: Bool = false,
                title: String?, question: String?, options: [String] = [], details: [String?]? = nil, bot: String?, botName: String? = nil,
                sessionID: String?, platform: String? = nil, createdAt: Date, isPrivate: Bool = false,
                requiresSignature: Bool = false, state: State = .open, settledAt: Date? = nil, resolution: String? = nil) {
        self.id = id
        self.type = type
        self.style = style
        self.multiSelect = multiSelect
        self.hasOther = hasOther
        self.title = title
        self.question = question
        self.options = options
        self.details = options.indices.map { details?.indices.contains($0) == true ? details?[$0] : nil }
        self.listsDetails = details != nil
        self.bot = bot
        self.botName = botName
        self.sessionID = sessionID
        self.platform = platform
        self.createdAt = createdAt
        self.isPrivate = isPrivate
        self.requiresSignature = requiresSignature
        self.state = state
        self.settledAt = settledAt
        self.resolution = resolution
    }

    /// One entry of `/app-widgets open`, or nil when it isn't one.
    public init?(json: JSONValue, gateway: UUID) {
        guard let widget = json["id"]?.stringValue, !widget.isEmpty, let rev = json["rev"]?.truncatedIntValue,
              let type = json["type"]?.stringValue, ["approval", "choice", "form"].contains(type),
              let state = json["state"]?.stringValue.flatMap(State.init(rawValue:)) else { return nil }
        let isPrivate = json["private"]?.boolValue ?? true
        let text = { (key: String) -> String? in
            guard !isPrivate, let value = json[key]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !value.isEmpty else { return nil }
            return value
        }
        let options: [String] = if !isPrivate, case .array(let labels)? = json["options"] { labels.compactMap(\.stringValue) } else { [] }
        let details: [String?]? = if !isPrivate, case .array(let lines)? = json["details"] {
            lines.map { $0.stringValue.flatMap { $0.isEmpty ? nil : $0 } }
        } else { nil }
        self.init(id: ID(gateway: gateway, widget: widget, rev: rev), type: type, style: json["style"]?.stringValue,
                  multiSelect: json["select"]?.stringValue == "many", hasOther: json["other"]?.boolValue ?? false,
                  title: text("title"), question: text("question"), options: options, details: details,
                  bot: json["bot"]?.stringValue, botName: json["bot_name"]?.stringValue,
                  sessionID: json["session_id"]?.stringValue.flatMap { $0.isEmpty ? nil : $0 },
                  platform: json["platform"]?.stringValue, createdAt: Date(timeIntervalSince1970: json["created_at"]?.doubleValue ?? 0),
                  isPrivate: isPrivate, requiresSignature: json["requires_signature"]?.boolValue ?? true, state: state,
                  settledAt: json["settled_at"]?.doubleValue.map(Date.init(timeIntervalSince1970:)),
                  resolution: json["resolution"]?.stringValue)
    }

    /// `/app-widgets open`'s answer: what waits, newest first, and what settled lately, newest first.
    public static func list(_ answer: JSONValue, gateway: UUID) -> (open: [WidgetRequest], recent: [WidgetRequest]) {
        func entries(_ key: String) -> [WidgetRequest] {
            guard case .array(let rows)? = answer[key] else { return [] }
            return rows.compactMap { WidgetRequest(json: $0, gateway: gateway) }
        }
        return (entries("open").filter { $0.state == .open }, entries("recent").filter { $0.state != .open })
    }

    /// A single-select question whose options all show in full and tell apart, asked in a chat the app
    /// sends to, is answered on the card; an approval, a form, a private widget, a multi-select, a
    /// question with an answer behind Face ID, a long list or a question from another platform opens
    /// the chat.
    public var answering: Answering {
        let rows = zip(options, details).map { "\($0)\u{0}\($1 ?? "")" }
        guard type == "choice", !isPrivate, !multiSelect, !requiresSignature, sessionID != nil,
              Self.appPlatforms.contains(platform ?? ""), (1...Self.maxInlineOptions).contains(options.count),
              options.allSatisfy({ !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }),
              Set(rows).count == rows.count else { return .inChat }
        return .inline
    }

    /// What Needs You and the Watch show for it: a private widget only says it waits.
    public var shownTitle: String {
        title ?? question ?? (isPrivate ? String(localized: "Private request") : String(localized: "Question"))
    }

    /// The Watch can answer it as the card does: one of its options, each told apart by its label
    /// alone (the Watch shows labels, not details), sent through the same check (`docs/watch.md` §3).
    public var answersOnWatch: Bool {
        answering == .inline && Set(options).count == options.count
    }

    /// The profile that made it: the plugin stamps the gateway's own as `hermes` (nil here).
    public var profile: String? {
        guard let bot, !bot.isEmpty, bot != "hermes" else { return nil }
        return bot
    }

    /// Whether `fresh` (the widget read again) is still this question, unanswered: an answer is
    /// sent only then, so it never lands on a newer revision or a settled request.
    public func isStillAsked(by fresh: WidgetRequest?) -> Bool {
        guard let fresh else { return false }
        return fresh.id == id && fresh.state == .open && !fresh.requiresSignature
            && fresh.options == options && fresh.details == details
    }

    /// The built-in answer for the option at `index` of `payload`, the widget read again in full:
    /// nil when its revision or that option isn't what the card showed, or when the answer needs Face ID
    /// and the device's signature, which only the chat's card gives (`WidgetSignature`).
    public func answer(option index: Int, in payload: WidgetPayload) -> WidgetAnswer? {
        guard payload.id == id.widget, payload.rev == id.rev, case .choice(let choice) = payload.content,
              choice.select == .one, options.indices.contains(index), choice.options.count == options.count,
              choice.options[index].label == options[index],
              !listsDetails || (choice.options[index].detail.flatMap { $0.isEmpty ? nil : $0 }) == details[index] else { return nil }
        let answer = WidgetAnswer.choice(payload, choice, selected: [choice.options[index].id])
        return WidgetSignature.isRequired(payload.json, action: answer.action) ? nil : answer
    }
}
