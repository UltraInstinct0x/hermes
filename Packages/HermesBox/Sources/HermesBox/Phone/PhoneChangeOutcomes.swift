import Foundation

/// What became of each phone change this iPhone answered, kept by the change's id (`docs/neo-phone.md` §2), so the
/// asking Bot's chat shows the answer on its `neo_calendar` / `neo_phone` step after a reload, as an ordinary
/// approval leaves its receipt. Only the box's summary of the change and the answer are kept, never the tool's text.
/// Its own key beside `neo.phone.handled.v1`, which stays ids only.
public struct PhoneChangeOutcomes: Codable, Equatable, Sendable {
    public static let limit = 300

    public struct Entry: Codable, Equatable, Sendable {
        public enum Answer: String, Codable, Sendable {
            /// Made on this phone: with the person's Approve, or by itself (an add they let Bots make).
            case applied
            /// The person said no.
            case declined
            /// Approved but it couldn't be made, or the phone turned it down (the area is off, an unlisted shortcut).
            case failed
        }

        public var id: String
        public var answer: Answer
        /// The person tapped Approve (or Run): "Approved", not just "Applied".
        public var approvedByPerson: Bool
        public var at: Date
        /// The box's summary of the change ("Move “Dentist” to Friday 10:00").
        public var summary: String
        public var kind: PhoneChange.Kind
        /// Why it failed, in plain words.
        public var note: String?

        public init(id: String, answer: Answer, approvedByPerson: Bool, at: Date, summary: String, kind: PhoneChange.Kind,
                    note: String? = nil) {
            self.id = id
            self.answer = answer
            self.approvedByPerson = approvedByPerson
            self.at = at
            self.summary = summary
            self.kind = kind
            self.note = note
        }

        /// What the step and the chat's receipt say: "Approved", "Applied" (by itself), "Declined", "Couldn't make it".
        public var line: String {
            switch answer {
            case .applied: approvedByPerson ? "Approved" : "Applied"
            case .declined: "Declined"
            case .failed: "Couldn't make it"
            }
        }

        /// The SF Symbol for the answer, as a request's receipt shows its outcome.
        public var symbol: String {
            switch answer {
            case .applied: "checkmark.circle.fill"
            case .declined: "xmark.circle.fill"
            case .failed: "exclamationmark.triangle.fill"
            }
        }
    }

    /// Oldest first, capped.
    public private(set) var entries: [Entry] = []

    public init(entries: [Entry] = []) { self.entries = entries }

    public subscript(id: String) -> Entry? { entries.last { $0.id == id } }

    /// Records an answer; a second answer for the same change (an outcome sent again) replaces the first.
    public mutating func record(_ entry: Entry) {
        entries.removeAll { $0.id == entry.id }
        entries.append(entry)
        if entries.count > Self.limit { entries.removeFirst(entries.count - Self.limit) }
    }

    /// The stored list, or an empty one when it is missing or unreadable (a damaged list only loses the receipts).
    public static func decode(_ data: Data?) -> PhoneChangeOutcomes {
        guard let data else { return PhoneChangeOutcomes() }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .secondsSince1970
        return (try? decoder.decode(PhoneChangeOutcomes.self, from: data)) ?? PhoneChangeOutcomes()
    }

    public func encoded() -> Data? {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .secondsSince1970
        return try? encoder.encode(self)
    }
}

/// How a phone change shows on the step of the Bot's call that asked for it (`docs/neo-phone.md` §2).
public enum PhoneChangeStepState: Equatable, Sendable {
    /// Waiting for the person on this phone: the box's change, with Approve and Decline.
    case waiting(PhoneChange)
    /// Answered on this phone: what the answer was, and when.
    case answered(PhoneChangeOutcomes.Entry)
    /// The call queued it for this phone without asking (an add the person lets Bots make), not made yet.
    case queued
    /// Nothing on this phone says what became of it (another phone, past its time, or not heard of yet).
    case unknown

    /// The step's state for the change `mention` names: an answer recorded here wins over a stale waiting copy.
    public static func of(_ mention: PhoneChangeMention.Mention, waiting: [PhoneChange],
                          outcomes: PhoneChangeOutcomes) -> PhoneChangeStepState {
        if let entry = outcomes[mention.id] { return .answered(entry) }
        if let change = waiting.first(where: { $0.id == mention.id }) { return .waiting(change) }
        return mention.asksPerson ? .unknown : .queued
    }
}
