import Foundation

/// What Neo does with a change the box handed over. The phone is where the person's choices are enforced:
/// the box's `auto` flag is a hint, never a permission.
public enum PhoneDecision: Equatable, Sendable {
    /// Apply now and tell the person (an add they let Bots make without asking).
    case apply
    /// Show it and wait for Approve or Decline.
    case ask
    /// Answer `failed` with this note, without asking: the person never allowed it on this phone.
    case refuse(String)
    /// Already answered on this phone (a push and a foreground check both delivered it), or past its time.
    case skip
}

public enum PhoneGate {
    public static func decide(_ change: PhoneChange, sharing: PhoneSharing, listedShortcuts: [String], handled: Bool,
                              now: Date = .now) -> PhoneDecision {
        if handled || change.expiresAt <= now { return .skip }
        guard sharing.allows(change.kind.area) else {
            return .refuse("The person turned off \(change.kind.area.noun) for Bots on this phone.")
        }
        if change.kind == .runShortcut {
            let name = change.fields.shortcut ?? ""
            guard listedShortcuts.contains(where: { $0.compare(name, options: .caseInsensitive) == .orderedSame }) else {
                return .refuse("That shortcut isn't one the person lists in Neo.")
            }
        }
        return change.auto && sharing.autoAdd && change.kind.mayApplyWithoutAsking ? .apply : .ask
    }
}

extension PhoneSharing {
    public func allows(_ area: PhoneArea) -> Bool {
        switch area {
        case .calendar: calendar
        case .reminders: reminders
        case .alarms: alarms
        case .shortcuts: shortcuts
        }
    }
}

extension PhoneArea {
    /// "the calendar", for sentences.
    public var noun: String {
        switch self {
        case .calendar: "the calendar"
        case .reminders: "reminders"
        case .alarms: "alarms and timers"
        case .shortcuts: "Shortcuts"
        }
    }
}

/// The ids of the changes this phone already answered, so each applies at most once. Newest last, capped.
public struct PhoneHandledChanges: Codable, Equatable, Sendable {
    public static let limit = 300
    public private(set) var ids: [String] = []

    public init(ids: [String] = []) { self.ids = ids }

    public func contains(_ id: String) -> Bool { ids.contains(id) }

    /// True when `id` is new (and is now remembered); false when it was answered before.
    @discardableResult
    public mutating func claim(_ id: String) -> Bool {
        guard !ids.contains(id) else { return false }
        ids.append(id)
        if ids.count > Self.limit { ids.removeFirst(ids.count - Self.limit) }
        return true
    }
}

/// Dates on the wire: ISO 8601 with an offset, or a `YYYY-MM-DD` day in this phone's time zone.
public enum PhoneDates {
    public static func parse(_ text: String?, timeZone: TimeZone = .current) -> (date: Date, isDay: Bool)? {
        guard let text, !text.isEmpty else { return nil }
        if text.count == 10, let day = day(text, timeZone: timeZone) { return (day, true) }
        let withSeconds = ISO8601DateFormatter()
        withSeconds.formatOptions = [.withInternetDateTime]
        if let date = withSeconds.date(from: text) { return (date, false) }
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: text) { return (date, false) }
        // Python's isoformat() leaves the seconds out when asked for minutes only.
        if text.count >= 16, let date = withSeconds.date(from: insertingSeconds(text)) { return (date, false) }
        return nil
    }

    static func day(_ text: String, timeZone: TimeZone) -> Date? {
        let parts = text.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3 else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        return calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2]))
    }

    private static func insertingSeconds(_ text: String) -> String {
        let index = text.index(text.startIndex, offsetBy: 16)
        return String(text[..<index]) + ":00" + String(text[index...])
    }

    public static func format(_ date: Date, timeZone: TimeZone = .current) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        formatter.timeZone = timeZone
        return formatter.string(from: date)
    }

    public static func formatDay(_ date: Date, timeZone: TimeZone = .current) -> String {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        let parts = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }
}

/// A clock time for an alarm, `HH:MM`.
public struct PhoneClockTime: Equatable, Sendable {
    public var hour: Int
    public var minute: Int

    public init(hour: Int, minute: Int) {
        self.hour = hour
        self.minute = minute
    }

    public init?(_ text: String?) {
        let parts = (text ?? "").split(separator: ":").compactMap { Int($0) }
        guard parts.count == 2, (0..<24).contains(parts[0]), (0..<60).contains(parts[1]) else { return nil }
        self.init(hour: parts[0], minute: parts[1])
    }

    public static let weekdays = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

    /// The next time a clock-time alarm rings after `now`, on one of `repeats` when it has any. Adapted from
    /// Hermes Conduit's `PhoneAlarmSources.nextRing` (MIT, Copyright (c) 2026 kaishi00).
    public func nextRing(repeats: [String]?, after now: Date, calendar: Calendar) -> Date? {
        let days = repeats ?? []
        guard !days.isEmpty else {
            return calendar.nextDate(after: now, matching: DateComponents(hour: hour, minute: minute, second: 0), matchingPolicy: .nextTime)
        }
        return days.compactMap { day -> Date? in
            guard let index = Self.weekdays.firstIndex(of: day) else { return nil }
            // Calendar weekdays run Sunday = 1 … Saturday = 7.
            let weekday = (index + 1) % 7 + 1
            return calendar.nextDate(after: now, matching: DateComponents(hour: hour, minute: minute, second: 0, weekday: weekday),
                                     matchingPolicy: .nextTime)
        }.min()
    }
}
