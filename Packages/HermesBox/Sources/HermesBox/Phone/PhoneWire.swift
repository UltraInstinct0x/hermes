import Foundation

// Hermes Neo: "Phone for your Bots", the wire to the box plugin `hermes-bot-phone`
// (hermes-bot-app `box/hermes-bot-phone/`, `dashboard/plugin_api.py` and `store.py`).
// The shape of a change and its kinds follow Hermes Conduit's phone sharing (`PhoneSyncModels.swift`),
// adapted. Portions Copyright (c) 2026 kaishi00, MIT License.

/// What this phone shares with the box. The box keeps only these datasets and wipes the rest.
public struct PhoneSharing: Codable, Equatable, Sendable {
    public var calendar: Bool
    public var reminders: Bool
    public var alarms: Bool
    public var shortcuts: Bool
    /// Adds (events, reminders, alarms, timers) apply without asking; Neo tells the person.
    public var autoAdd: Bool

    public init(calendar: Bool = false, reminders: Bool = false, alarms: Bool = false, shortcuts: Bool = false, autoAdd: Bool = false) {
        self.calendar = calendar
        self.reminders = reminders
        self.alarms = alarms
        self.shortcuts = shortcuts
        self.autoAdd = autoAdd
    }

    public var sharesAnything: Bool { calendar || reminders || alarms || shortcuts }

    enum CodingKeys: String, CodingKey {
        case calendar, reminders, alarms, shortcuts
        case autoAdd = "auto_add"
    }
}

/// One change a Bot asked for, as `GET /changes` and `POST /sync` hand it over.
public struct PhoneChange: Codable, Equatable, Sendable, Identifiable {
    public enum Kind: String, Codable, Sendable, CaseIterable {
        case addEvent = "add_event", updateEvent = "update_event", deleteEvent = "delete_event"
        case addReminder = "add_reminder", updateReminder = "update_reminder"
        case completeReminder = "complete_reminder", deleteReminder = "delete_reminder"
        case setAlarm = "set_alarm", setTimer = "set_timer", cancelAlarm = "cancel_alarm"
        case runShortcut = "run_shortcut"

        /// The sharing switch this kind needs on this phone.
        public var area: PhoneArea {
            switch self {
            case .addEvent, .updateEvent, .deleteEvent: .calendar
            case .addReminder, .updateReminder, .completeReminder, .deleteReminder: .reminders
            case .setAlarm, .setTimer, .cancelAlarm: .alarms
            case .runShortcut: .shortcuts
            }
        }

        /// Adds the person may let Bots make without asking. Everything else always asks.
        public var mayApplyWithoutAsking: Bool {
            self == .addEvent || self == .addReminder || self == .setAlarm || self == .setTimer
        }
    }

    public struct Fields: Codable, Equatable, Sendable {
        public var title: String?
        public var start: String?
        public var end: String?
        public var allDay: Bool?
        public var location: String?
        public var notes: String?
        public var url: String?
        public var alarmsMinutes: [Int]?
        public var calendarID: String?
        public var due: String?
        public var dueAllDay: Bool?
        public var priority: Int?
        public var listID: String?
        public var completed: Bool?
        public var label: String?
        public var at: String?
        public var time: String?
        public var repeats: [String]?
        public var seconds: Int?
        public var shortcut: String?
        public var input: String?

        public init() {}

        enum CodingKeys: String, CodingKey {
            case title, start, end, location, notes, url, due, priority, completed, label, at, time, repeats, seconds, shortcut, input
            case allDay = "all_day", alarmsMinutes = "alarms_min", calendarID = "calendar_id", dueAllDay = "due_all_day"
            case listID = "list_id"
        }
    }

    public struct Target: Codable, Equatable, Sendable {
        public var eventID: String?
        public var span: String?
        public var reminderID: String?
        public var alarmID: String?

        public init(eventID: String? = nil, span: String? = nil, reminderID: String? = nil, alarmID: String? = nil) {
            self.eventID = eventID
            self.span = span
            self.reminderID = reminderID
            self.alarmID = alarmID
        }

        enum CodingKeys: String, CodingKey {
            case span
            case eventID = "event_id", reminderID = "reminder_id", alarmID = "alarm_id"
        }
    }

    public var id: String
    public var kind: Kind
    public var fields: Fields
    public var target: Target?
    /// The box's one line: "Add "Lunch", Wed 9 Dec, 12:30 to 13:30". Shown as written, never parsed.
    public var summary: String
    public var reason: String?
    /// The box thought this may apply without asking. Neo checks its own switch too.
    public var auto: Bool
    public var createdAt: Date
    public var expiresAt: Date
    /// The profile of the Bot that asked (the plugin's `asker_profile`, `default` for the gateway's own), when the
    /// box knows it: the change shows under that Bot in Bots → Needs You (`docs/neo-phone.md` §2).
    public var profile: String?

    public init(id: String, kind: Kind, fields: Fields = Fields(), target: Target? = nil, summary: String, reason: String? = nil,
                auto: Bool = false, createdAt: Date = .now, expiresAt: Date = .now.addingTimeInterval(3600), profile: String? = nil) {
        self.id = id
        self.kind = kind
        self.fields = fields
        self.target = target
        self.summary = summary
        self.reason = reason
        self.auto = auto
        self.createdAt = createdAt
        self.expiresAt = expiresAt
        self.profile = profile
    }

    enum CodingKeys: String, CodingKey {
        case id, kind, fields, target, summary, reason, auto, profile
        case createdAt = "created_at", expiresAt = "expires_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = try c.decode(Kind.self, forKey: .kind)
        fields = try c.decodeIfPresent(Fields.self, forKey: .fields) ?? Fields()
        target = try c.decodeIfPresent(Target.self, forKey: .target)
        summary = try c.decode(String.self, forKey: .summary)
        reason = try c.decodeIfPresent(String.self, forKey: .reason)
        auto = try c.decodeIfPresent(Bool.self, forKey: .auto) ?? false
        createdAt = Date(timeIntervalSince1970: try c.decode(Double.self, forKey: .createdAt))
        expiresAt = Date(timeIntervalSince1970: try c.decode(Double.self, forKey: .expiresAt))
        profile = (try? c.decodeIfPresent(String.self, forKey: .profile)).flatMap { $0.isEmpty ? nil : $0 }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encode(kind, forKey: .kind)
        try c.encode(fields, forKey: .fields)
        try c.encodeIfPresent(target, forKey: .target)
        try c.encode(summary, forKey: .summary)
        try c.encodeIfPresent(reason, forKey: .reason)
        try c.encode(auto, forKey: .auto)
        try c.encode(createdAt.timeIntervalSince1970, forKey: .createdAt)
        try c.encode(expiresAt.timeIntervalSince1970, forKey: .expiresAt)
        try c.encodeIfPresent(profile, forKey: .profile)
    }

    /// The change list in an answer, keeping the ones this version understands: a newer box may ask for a
    /// kind this Neo can't apply yet, and that must not hide the others.
    static func decodeList(_ data: Data) throws -> [PhoneChange] {
        struct Lenient: Decodable {
            let change: PhoneChange?
            init(from decoder: Decoder) throws { change = try? PhoneChange(from: decoder) }
        }
        struct Body: Decodable { let changes: [Lenient] }
        return try JSONDecoder().decode(Body.self, from: data).changes.compactMap(\.change)
    }
}

/// The four things a person can share, each with its own switch.
public enum PhoneArea: String, Sendable, CaseIterable {
    case calendar, reminders, alarms, shortcuts
}

/// How a change went, for `POST /outcome`.
public struct PhoneOutcome: Encodable, Equatable, Sendable {
    public enum Result: String, Encodable, Sendable { case applied, dismissed, failed }

    public var deviceID: String
    public var changeID: String
    public var outcome: Result
    public var note: String?
    public var result: String?
    public var itemID: String?

    public init(deviceID: String, changeID: String, outcome: Result, note: String? = nil, result: String? = nil, itemID: String? = nil) {
        self.deviceID = deviceID
        self.changeID = changeID
        self.outcome = outcome
        self.note = note
        self.result = result
        self.itemID = itemID
    }

    enum CodingKeys: String, CodingKey {
        case outcome, note, result
        case deviceID = "device_id", changeID = "change_id", itemID = "item_id"
    }
}

/// One sync: this device, what it shares and a snapshot of each shared dataset. A dataset left nil isn't
/// sent this time (the box keeps its last copy); one that isn't shared is wiped on the box.
public struct PhoneSnapshot: Encodable, Sendable {
    public struct Device: Encodable, Sendable {
        public var id: String
        public var name: String
        public var timeZone: String
        public var appVersion: String?

        public init(id: String, name: String, timeZone: String, appVersion: String?) {
            self.id = id
            self.name = name
            self.timeZone = timeZone
            self.appVersion = appVersion
        }

        enum CodingKeys: String, CodingKey {
            case id, name
            case timeZone = "time_zone", appVersion = "app_version"
        }
    }

    public struct Calendar: Encodable, Equatable, Sendable {
        public var id: String
        public var kind: String
        public var title: String
        public var writable: Bool
        public var isDefault: Bool

        public init(id: String, kind: String, title: String, writable: Bool, isDefault: Bool) {
            self.id = id
            self.kind = kind
            self.title = title
            self.writable = writable
            self.isDefault = isDefault
        }

        enum CodingKeys: String, CodingKey {
            case id, kind, title, writable
            case isDefault = "default"
        }
    }

    public struct Event: Encodable, Equatable, Sendable {
        public var id: String
        public var calendarID: String
        public var title: String
        public var start: String
        public var end: String
        public var allDay: Bool
        public var recurring: Bool
        public var availability: String
        public var location: String?

        public init(id: String, calendarID: String, title: String, start: String, end: String, allDay: Bool, recurring: Bool,
                    availability: String, location: String?) {
            self.id = id
            self.calendarID = calendarID
            self.title = title
            self.start = start
            self.end = end
            self.allDay = allDay
            self.recurring = recurring
            self.availability = availability
            self.location = location
        }

        enum CodingKeys: String, CodingKey {
            case id, title, start, end, recurring, availability, location
            case calendarID = "calendar_id", allDay = "all_day"
        }
    }

    public struct Events: Encodable, Sendable {
        public var from: String
        public var to: String
        public var items: [Event]

        public init(from: String, to: String, items: [Event]) {
            self.from = from
            self.to = to
            self.items = items
        }
    }

    public struct Reminder: Encodable, Equatable, Sendable {
        public var id: String
        public var listID: String
        public var title: String
        public var completed: Bool
        public var priority: Int
        public var due: String?

        public init(id: String, listID: String, title: String, completed: Bool, priority: Int, due: String?) {
            self.id = id
            self.listID = listID
            self.title = title
            self.completed = completed
            self.priority = priority
            self.due = due
        }

        enum CodingKeys: String, CodingKey {
            case id, title, completed, priority, due
            case listID = "list_id"
        }
    }

    public struct Alarm: Encodable, Equatable, Sendable {
        public var id: String
        public var kind: String
        public var label: String?
        public var firesAt: String?
        public var repeats: [String]?
        public var state: String?

        public init(id: String, kind: String, label: String?, firesAt: String?, repeats: [String]?, state: String?) {
            self.id = id
            self.kind = kind
            self.label = label
            self.firesAt = firesAt
            self.repeats = repeats
            self.state = state
        }

        enum CodingKeys: String, CodingKey {
            case id, kind, label, repeats, state
            case firesAt = "fires_at"
        }
    }

    public struct Shortcut: Codable, Equatable, Sendable, Identifiable {
        public var name: String
        public var note: String?
        public var id: String { name }

        public init(name: String, note: String? = nil) {
            self.name = name
            self.note = note
        }
    }

    public struct Datasets: Encodable, Sendable {
        public var calendars: [Calendar]?
        public var events: Events?
        public var reminders: [Reminder]?
        public var alarms: [Alarm]?
        public var shortcuts: [Shortcut]?

        public init(calendars: [Calendar]? = nil, events: Events? = nil, reminders: [Reminder]? = nil, alarms: [Alarm]? = nil,
                    shortcuts: [Shortcut]? = nil) {
            self.calendars = calendars
            self.events = events
            self.reminders = reminders
            self.alarms = alarms
            self.shortcuts = shortcuts
        }
    }

    public var device: Device
    public var sharing: PhoneSharing
    public var datasets: Datasets

    public init(device: Device, sharing: PhoneSharing, datasets: Datasets) {
        self.device = device
        self.sharing = sharing
        self.datasets = datasets
    }
}

/// `GET /info`: whether the box can wake this phone.
public struct PhoneBoxInfo: Decodable, Equatable, Sendable {
    public enum Wake: String, Decodable, Sendable { case ready, noPushPlugin = "no_push_plugin", noSecret = "no_secret" }

    public var version: String
    public var wake: Wake?

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        version = try c.decode(String.self, forKey: .version)
        wake = try? c.decodeIfPresent(Wake.self, forKey: .wake)
    }

    enum CodingKeys: String, CodingKey { case version, wake }
}
