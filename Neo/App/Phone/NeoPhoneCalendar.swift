#if os(iOS)
import CryptoKit
import EventKit
import Foundation
import HermesBox

// Hermes Neo: the calendar and reminders Neo shares with the Bots, and the changes it makes to them
// (docs/neo-phone.md §2). Adapted from Hermes Conduit's `EventKitPhoneSource.swift`
// (https://github.com/kaishi00/hermes-conduit, MIT License, Copyright (c) 2026 kaishi00): the hashed ids,
// the occurrence lookup, the field filling and the all-day end.

enum NeoPhoneCalendarError: LocalizedError {
    case denied
    case notFound
    case readOnly
    case noSuchCalendar
    case badFields

    var errorDescription: String? {
        switch self {
        case .denied: "Neo isn't allowed to use the calendar or reminders. Allow it in Settings, Neo."
        case .notFound: "That item isn't on this iPhone any more."
        case .readOnly: "That calendar or list can't be changed."
        case .noSuchCalendar: "That calendar or list isn't on this iPhone any more."
        case .badFields: "The change was missing a time Neo could read."
        }
    }
}

@MainActor
final class NeoPhoneCalendar {
    private let store = EKEventStore()
    /// Shared from a week back to two months ahead: enough for "what's on Friday" without the whole history.
    static let pastDays = 7
    static let futureDays = 60
    static let eventLimit = 3000
    static let reminderLimit = 2000

    var eventsAuthorized: Bool { EKEventStore.authorizationStatus(for: .event) == .fullAccess }
    var remindersAuthorized: Bool { EKEventStore.authorizationStatus(for: .reminder) == .fullAccess }
    var eventsDenied: Bool { [.denied, .restricted, .writeOnly].contains(EKEventStore.authorizationStatus(for: .event)) }
    var remindersDenied: Bool { [.denied, .restricted, .writeOnly].contains(EKEventStore.authorizationStatus(for: .reminder)) }

    /// Asks iOS once for each; true when Neo may read and write.
    func requestEvents() async -> Bool {
        if eventsAuthorized { return true }
        return (try? await store.requestFullAccessToEvents()) ?? false
    }

    func requestReminders() async -> Bool {
        if remindersAuthorized { return true }
        return (try? await store.requestFullAccessToReminders()) ?? false
    }

    // MARK: ids

    nonisolated static func hashed(_ prefix: String, _ parts: String...) -> String {
        let digest = SHA256.hash(data: Data(parts.joined(separator: "\u{1f}").utf8))
        let base64 = Data(digest).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
        return prefix + String(base64.prefix(22))
    }

    /// One id per occurrence: a recurring event's instances share an EventKit id.
    static func eventID(_ event: EKEvent) -> String {
        let occurrence = event.occurrenceDate ?? event.startDate ?? Date.distantPast
        return hashed("e_", event.eventIdentifier ?? event.calendarItemIdentifier, String(Int(occurrence.timeIntervalSince1970)))
    }

    nonisolated static func reminderID(_ reminder: EKReminder) -> String { hashed("r_", reminder.calendarItemIdentifier) }
    nonisolated static func calendarID(_ calendar: EKCalendar) -> String { hashed("c_", calendar.calendarIdentifier) }

    // MARK: reading

    func calendars(events: Bool, reminders: Bool) -> [PhoneSnapshot.Calendar] {
        var found: [PhoneSnapshot.Calendar] = []
        if events, eventsAuthorized {
            let defaultID = store.defaultCalendarForNewEvents?.calendarIdentifier
            found += store.calendars(for: .event).prefix(100).map {
                .init(id: Self.calendarID($0), kind: "event", title: String($0.title.prefix(100)), writable: $0.allowsContentModifications,
                      isDefault: $0.calendarIdentifier == defaultID)
            }
        }
        if reminders, remindersAuthorized {
            let defaultID = store.defaultCalendarForNewReminders()?.calendarIdentifier
            found += store.calendars(for: .reminder).prefix(100 - found.count).map {
                .init(id: Self.calendarID($0), kind: "reminder", title: String($0.title.prefix(100)), writable: $0.allowsContentModifications,
                      isDefault: $0.calendarIdentifier == defaultID)
            }
        }
        return found
    }

    func window(now: Date = .now) -> (from: Date, to: Date) {
        let day = Calendar.current.startOfDay(for: now)
        return (Calendar.current.date(byAdding: .day, value: -Self.pastDays, to: day) ?? day,
                Calendar.current.date(byAdding: .day, value: Self.futureDays, to: day) ?? day)
    }

    func events(now: Date = .now) -> PhoneSnapshot.Events? {
        guard eventsAuthorized else { return nil }
        let (from, to) = window(now: now)
        let predicate = store.predicateForEvents(withStart: from, end: to, calendars: nil)
        let items = store.events(matching: predicate)
            .sorted { ($0.startDate ?? .distantPast) < ($1.startDate ?? .distantPast) }
            .lazy.compactMap(Self.snapshot).prefix(Self.eventLimit)
        return .init(from: PhoneDates.format(from), to: PhoneDates.format(to), items: Array(items))
    }

    static func snapshot(_ event: EKEvent) -> PhoneSnapshot.Event? {
        guard let start = event.startDate, let end = event.endDate, let calendar = event.calendar else { return nil }
        let zone = event.timeZone ?? .current
        let location = event.location.flatMap { $0.isEmpty ? nil : String($0.prefix(300)) }
        return .init(id: eventID(event), calendarID: calendarID(calendar), title: String((event.title ?? "").prefix(200)),
                     start: PhoneDates.format(start, timeZone: zone), end: PhoneDates.format(end, timeZone: zone),
                     allDay: event.isAllDay, recurring: event.hasRecurrenceRules,
                     availability: event.availability == .free ? "free" : "busy", location: location)
    }

    /// Open reminders, and those completed in the last week.
    func reminders(now: Date = .now) async -> [PhoneSnapshot.Reminder]? {
        guard remindersAuthorized else { return nil }
        let open = await fetch(store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: nil))
        let done = await fetch(store.predicateForCompletedReminders(withCompletionDateStarting: now.addingTimeInterval(-7 * 86_400),
                                                                    ending: nil, calendars: nil))
        return Array((open + done).prefix(Self.reminderLimit))
    }

    nonisolated static func snapshot(_ reminder: EKReminder) -> PhoneSnapshot.Reminder? {
        guard let list = reminder.calendar else { return nil }
        var due: String?
        if let parts = reminder.dueDateComponents {
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = parts.timeZone ?? .current
            if parts.hour == nil, let year = parts.year, let month = parts.month, let day = parts.day {
                due = String(format: "%04d-%02d-%02d", year, month, day)
            } else if let date = calendar.date(from: parts) {
                due = PhoneDates.format(date, timeZone: calendar.timeZone)
            }
        }
        return .init(id: reminderID(reminder), listID: calendarID(list), title: String((reminder.title ?? "").prefix(200)),
                     completed: reminder.isCompleted, priority: max(0, min(9, reminder.priority)), due: due)
    }

    /// EventKit answers on its own queue, so the callback is `@Sendable` (not main-actor) and `transform` turns the
    /// reminders into Sendable values there; the reminders themselves never cross to the main actor.
    private func fetch<Value: Sendable>(_ predicate: NSPredicate,
                                        _ transform: @escaping @Sendable ([EKReminder]) -> Value) async -> Value {
        await withCheckedContinuation { continuation in
            // EventKit can call this more than once; only the first counts.
            let once = NeoResumeOnce()
            store.fetchReminders(matching: predicate) { @Sendable found in
                guard once.claim() else { return }
                continuation.resume(returning: transform(found ?? []))
            }
        }
    }

    private func fetch(_ predicate: NSPredicate) async -> [PhoneSnapshot.Reminder] {
        await fetch(predicate) { $0.compactMap(Self.snapshot) }
    }

    // MARK: writing

    private func calendar(id: String?, type: EKEntityType) -> EKCalendar? {
        guard let id else { return nil }
        return store.calendars(for: type).first { Self.calendarID($0) == id }
    }

    private func findEvent(_ id: String) throws -> EKEvent {
        guard eventsAuthorized else { throw NeoPhoneCalendarError.denied }
        // Wider than what's shared: the Bot may have read it a day ago.
        let (from, to) = window()
        let predicate = store.predicateForEvents(withStart: from.addingTimeInterval(-30 * 86_400), end: to.addingTimeInterval(30 * 86_400),
                                                 calendars: nil)
        guard let event = store.events(matching: predicate).first(where: { Self.eventID($0) == id }) else {
            throw NeoPhoneCalendarError.notFound
        }
        return event
    }

    private func findReminder(_ id: String) async throws -> EKReminder {
        guard remindersAuthorized else { throw NeoPhoneCalendarError.denied }
        let identifier = await fetch(store.predicateForReminders(in: nil)) { all in
            all.first { Self.reminderID($0) == id }?.calendarItemIdentifier
        }
        guard let identifier, let reminder = store.calendarItem(withIdentifier: identifier) as? EKReminder else {
            throw NeoPhoneCalendarError.notFound
        }
        return reminder
    }

    /// Applies one calendar or reminder change; the id of the item it made or changed.
    func apply(_ change: PhoneChange) async throws -> String? {
        let fields = change.fields
        let span: EKSpan = change.target?.span == "future" ? .futureEvents : .thisEvent
        switch change.kind {
        case .addEvent:
            guard eventsAuthorized else { throw NeoPhoneCalendarError.denied }
            let event = EKEvent(eventStore: store)
            guard let target = calendar(id: fields.calendarID, type: .event) ?? store.defaultCalendarForNewEvents else {
                throw NeoPhoneCalendarError.noSuchCalendar
            }
            guard target.allowsContentModifications else { throw NeoPhoneCalendarError.readOnly }
            event.calendar = target
            try fill(event, with: fields, isNew: true)
            try store.save(event, span: .thisEvent, commit: true)
            return Self.eventID(event)
        case .updateEvent:
            let event = try findEvent(change.target?.eventID ?? "")
            guard event.calendar?.allowsContentModifications ?? false else { throw NeoPhoneCalendarError.readOnly }
            if let id = fields.calendarID {
                guard let moved = calendar(id: id, type: .event) else { throw NeoPhoneCalendarError.noSuchCalendar }
                guard moved.allowsContentModifications else { throw NeoPhoneCalendarError.readOnly }
                event.calendar = moved
            }
            try fill(event, with: fields, isNew: false)
            try store.save(event, span: span, commit: true)
            return Self.eventID(event)
        case .deleteEvent:
            let event = try findEvent(change.target?.eventID ?? "")
            guard event.calendar?.allowsContentModifications ?? false else { throw NeoPhoneCalendarError.readOnly }
            let id = Self.eventID(event)
            try store.remove(event, span: span, commit: true)
            return id
        case .addReminder:
            guard remindersAuthorized else { throw NeoPhoneCalendarError.denied }
            let reminder = EKReminder(eventStore: store)
            guard let list = calendar(id: fields.listID, type: .reminder) ?? store.defaultCalendarForNewReminders() else {
                throw NeoPhoneCalendarError.noSuchCalendar
            }
            guard list.allowsContentModifications else { throw NeoPhoneCalendarError.readOnly }
            reminder.calendar = list
            fill(reminder, with: fields)
            try store.save(reminder, commit: true)
            return Self.reminderID(reminder)
        case .updateReminder, .completeReminder:
            let reminder = try await findReminder(change.target?.reminderID ?? "")
            guard reminder.calendar?.allowsContentModifications ?? false else { throw NeoPhoneCalendarError.readOnly }
            if change.kind == .completeReminder {
                reminder.isCompleted = fields.completed ?? true
            } else {
                if let id = fields.listID {
                    guard let moved = calendar(id: id, type: .reminder) else { throw NeoPhoneCalendarError.noSuchCalendar }
                    guard moved.allowsContentModifications else { throw NeoPhoneCalendarError.readOnly }
                    reminder.calendar = moved
                }
                fill(reminder, with: fields)
            }
            try store.save(reminder, commit: true)
            return Self.reminderID(reminder)
        case .deleteReminder:
            let reminder = try await findReminder(change.target?.reminderID ?? "")
            guard reminder.calendar?.allowsContentModifications ?? false else { throw NeoPhoneCalendarError.readOnly }
            let id = Self.reminderID(reminder)
            try store.remove(reminder, commit: true)
            return id
        case .setAlarm, .setTimer, .cancelAlarm, .runShortcut:
            throw NeoPhoneCalendarError.badFields
        }
    }

    private func fill(_ event: EKEvent, with fields: PhoneChange.Fields, isNew: Bool) throws {
        if let title = fields.title { event.title = title }
        if let start = fields.start {
            guard let parsed = PhoneDates.parse(start), let end = PhoneDates.parse(fields.end ?? start) else {
                throw NeoPhoneCalendarError.badFields
            }
            let allDay = fields.allDay ?? parsed.isDay
            event.isAllDay = allDay
            event.startDate = parsed.date
            // An all-day event's end is its last day (the box sends it inclusive).
            event.endDate = allDay ? max(end.date, parsed.date) : end.date
        } else if isNew {
            throw NeoPhoneCalendarError.badFields
        }
        if let location = fields.location { event.location = location }
        if let notes = fields.notes { event.notes = notes }
        if let url = fields.url.flatMap(URL.init(string:)), ["http", "https"].contains(url.scheme?.lowercased()) { event.url = url }
        if let minutes = fields.alarmsMinutes {
            event.alarms = minutes.prefix(3).map { EKAlarm(relativeOffset: TimeInterval(-$0 * 60)) }
        }
    }

    private func fill(_ reminder: EKReminder, with fields: PhoneChange.Fields) {
        if let title = fields.title { reminder.title = title }
        if let notes = fields.notes { reminder.notes = notes }
        if let url = fields.url.flatMap(URL.init(string:)), ["http", "https"].contains(url.scheme?.lowercased()) { reminder.url = url }
        if let priority = fields.priority { reminder.priority = max(0, min(9, priority)) }
        if let due = PhoneDates.parse(fields.due) {
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = .current
            if fields.dueAllDay ?? due.isDay {
                reminder.dueDateComponents = calendar.dateComponents([.year, .month, .day], from: due.date)
            } else {
                var parts = calendar.dateComponents([.year, .month, .day, .hour, .minute], from: due.date)
                parts.timeZone = calendar.timeZone
                reminder.dueDateComponents = parts
                // A timed reminder rings from the Reminders app, as one the person made would.
                reminder.alarms = [EKAlarm(absoluteDate: calendar.date(from: parts) ?? due.date)]
            }
        }
    }
}

/// EventKit's reminder fetch may call back more than once; the continuation resumes on the first.
nonisolated final class NeoResumeOnce: @unchecked Sendable {
    private let lock = NSLock()
    private var claimed = false

    func claim() -> Bool {
        lock.withLock {
            defer { claimed = true }
            return !claimed
        }
    }
}
#endif
