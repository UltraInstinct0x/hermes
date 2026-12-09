#if os(iOS)
import Foundation
import HermesBox
import SwiftUI
#if canImport(AlarmKit)
import AlarmKit
#endif

// Hermes Neo: alarms and timers the Bots set on this iPhone, through AlarmKit (docs/neo-phone.md §2). They ring like
// the Clock app's. A timer is an alarm at a fixed time (now plus its length). The Bots see only the alarms Neo
// set, with the labels Neo remembers for them: AlarmKit doesn't hand labels back.
// Adapted from Hermes Conduit's `PhoneAlarmSource.swift` (https://github.com/kaishi00/hermes-conduit,
// MIT License, Copyright (c) 2026 kaishi00).

enum NeoPhoneAlarmError: LocalizedError {
    case unsupported, unavailable, denied, past, notFound

    var errorDescription: String? {
        switch self {
        case .unsupported: "Alarms from Bots need iOS 26 or later."
        case .unavailable: "Alarms couldn't be reached just now. Try again."
        case .denied: "Neo isn't allowed to set alarms. Allow it in Settings, Neo."
        case .past: "That alarm time has already passed."
        case .notFound: "That alarm isn't on this iPhone any more."
        }
    }
}

/// What Neo remembers about each alarm it set, by AlarmKit id.
struct NeoPhoneAlarmRecord: Codable, Equatable {
    var kind: String
    var label: String?
    var repeats: [String]?

    static let storageKey = "neo.phone.alarms.v1"
    static let maximum = 50

    static func load(from defaults: UserDefaults) -> [String: NeoPhoneAlarmRecord] {
        defaults.data(forKey: storageKey).flatMap { try? JSONDecoder().decode([String: NeoPhoneAlarmRecord].self, from: $0) } ?? [:]
    }

    static func save(_ records: [String: NeoPhoneAlarmRecord], to defaults: UserDefaults) {
        guard !records.isEmpty, let data = try? JSONEncoder().encode(records) else {
            defaults.removeObject(forKey: storageKey)
            return
        }
        defaults.set(data, forKey: storageKey)
    }
}

@MainActor
protocol NeoPhoneAlarmSource: AnyObject {
    var isSupported: Bool { get }
    var authorized: Bool { get }
    var denied: Bool { get }
    func requestAccess() async -> Bool
    /// The alarms Neo set that are still on; nil when AlarmKit couldn't be read (nothing is forgotten then).
    func alarms(now: Date) -> [PhoneSnapshot.Alarm]?
    /// Applies a `set_alarm`, `set_timer` or `cancel_alarm`; the alarm's id.
    func apply(_ change: PhoneChange, now: Date) async throws -> String
}

enum NeoPhoneAlarmSources {
    /// AlarmKit where this process has it. The iPad app on a Vision Pro reports iOS 26 but has no AlarmKit: its
    /// weak-linked `AlarmManager.shared` is address 0 there (Conduit crashed at launch calling it).
    static func system(defaults: UserDefaults = .standard) -> any NeoPhoneAlarmSource {
        #if canImport(AlarmKit)
        if dlsym(UnsafeMutableRawPointer(bitPattern: -2), "$s8AlarmKit0A7ManagerC6sharedACvgZ") != nil {
            return NeoAlarmKitSource(defaults: defaults)
        }
        #endif
        return NeoUnsupportedAlarms()
    }
}

final class NeoUnsupportedAlarms: NeoPhoneAlarmSource {
    var isSupported: Bool { false }
    var authorized: Bool { false }
    var denied: Bool { false }
    func requestAccess() async -> Bool { false }
    func alarms(now: Date) -> [PhoneSnapshot.Alarm]? { [] }
    func apply(_ change: PhoneChange, now: Date) async throws -> String { throw NeoPhoneAlarmError.unsupported }
}

#if canImport(AlarmKit)
/// AlarmKit needs a metadata type; Neo's alarms carry none.
nonisolated struct NeoAlarmMetadata: AlarmMetadata {}

/// AlarmKit's manager and configuration aren't Sendable, and its async calls run off the main actor. They are made
/// from here, off the main actor too, with only Sendable values passed in, so nothing main-actor-isolated is sent.
nonisolated enum NeoAlarmKitCalls {
    @concurrent static func requestAuthorization() async throws -> AlarmManager.AuthorizationState {
        try await AlarmManager.shared.requestAuthorization()
    }

    @concurrent static func schedule(id: UUID, schedule: Alarm.Schedule, attributes: AlarmAttributes<NeoAlarmMetadata>) async throws {
        let configuration = AlarmManager.AlarmConfiguration<NeoAlarmMetadata>(schedule: schedule, attributes: attributes)
        _ = try await AlarmManager.shared.schedule(id: id, configuration: configuration)
    }
}

final class NeoAlarmKitSource: NeoPhoneAlarmSource {
    /// Read when used, not when made.
    private var manager: AlarmManager { AlarmManager.shared }
    private let defaults: UserDefaults

    init(defaults: UserDefaults) {
        self.defaults = defaults
    }

    var isSupported: Bool { true }
    var authorized: Bool { manager.authorizationState == .authorized }
    var denied: Bool { manager.authorizationState == .denied }

    func requestAccess() async -> Bool {
        switch manager.authorizationState {
        case .authorized: return true
        case .denied: return false
        default: return (try? await NeoAlarmKitCalls.requestAuthorization()) == .authorized
        }
    }

    func alarms(now: Date) -> [PhoneSnapshot.Alarm]? {
        guard authorized else { return [] }
        // A failed read isn't an empty list: the labels would be lost for good.
        guard let scheduled = try? manager.alarms else { return nil }
        var records = NeoPhoneAlarmRecord.load(from: defaults)
        // Forget the ones that rang and went, or were deleted in Clock.
        let live = Set(scheduled.map { $0.id.uuidString.lowercased() })
        let kept = records.filter { live.contains($0.key) }
        if kept.count != records.count {
            records = kept
            NeoPhoneAlarmRecord.save(records, to: defaults)
        }
        return scheduled.prefix(NeoPhoneAlarmRecord.maximum).map { alarm in
            let id = alarm.id.uuidString.lowercased()
            let record = records[id]
            return PhoneSnapshot.Alarm(id: id, kind: record?.kind ?? "alarm", label: record?.label,
                                       firesAt: Self.nextRing(alarm.schedule, now: now).map { PhoneDates.format($0) },
                                       repeats: record?.repeats, state: Self.state(alarm.state))
        }
    }

    private static func state(_ state: Alarm.State) -> String? {
        switch state {
        case .scheduled: "scheduled"
        case .countdown: "countdown"
        case .paused: "paused"
        case .alerting: "alerting"
        @unknown default: nil
        }
    }

    private static func nextRing(_ schedule: Alarm.Schedule?, now: Date) -> Date? {
        switch schedule {
        case .fixed(let date):
            return date
        case .relative(let relative):
            var days: [String]?
            if case .weekly(let weekdays) = relative.repeats { days = weekdays.map(name) }
            return PhoneClockTime(hour: relative.time.hour, minute: relative.time.minute)
                .nextRing(repeats: days, after: now, calendar: .current)
        default:
            return nil
        }
    }

    func apply(_ change: PhoneChange, now: Date) async throws -> String {
        guard authorized else { throw NeoPhoneAlarmError.denied }
        let fields = change.fields
        switch change.kind {
        case .cancelAlarm:
            let id = change.target?.alarmID?.lowercased() ?? ""
            try cancel(id: id)
            return id
        case .setTimer:
            guard let seconds = fields.seconds, (5...86_400).contains(seconds) else { throw NeoPhoneAlarmError.notFound }
            return try await schedule(.fixed(now.addingTimeInterval(TimeInterval(seconds))), label: fields.label ?? "Timer",
                                      record: NeoPhoneAlarmRecord(kind: "timer", label: fields.label))
        case .setAlarm:
            let label = fields.label ?? "Alarm"
            if let at = PhoneDates.parse(fields.at)?.date {
                guard at > now else { throw NeoPhoneAlarmError.past }
                return try await schedule(.fixed(at), label: label, record: NeoPhoneAlarmRecord(kind: "alarm", label: fields.label))
            }
            guard let time = PhoneClockTime(fields.time) else { throw NeoPhoneAlarmError.notFound }
            let days = fields.repeats ?? []
            let repeats: Alarm.Schedule.Relative.Recurrence = days.isEmpty ? .never : .weekly(days.compactMap(Self.weekday))
            let relative = Alarm.Schedule.Relative(time: .init(hour: time.hour, minute: time.minute), repeats: repeats)
            return try await schedule(.relative(relative), label: label,
                                      record: NeoPhoneAlarmRecord(kind: "alarm", label: fields.label, repeats: fields.repeats))
        default:
            throw NeoPhoneAlarmError.notFound
        }
    }

    private func schedule(_ schedule: Alarm.Schedule, label: String, record: NeoPhoneAlarmRecord) async throws -> String {
        let stop = AlarmButton(text: LocalizedStringResource("Stop"), textColor: .white, systemImageName: "stop.circle")
        // The label is the person's (or a Bot's) own words: it goes in as an argument to a key in a table that doesn't
        // exist, so it shows as typed even when it matches a key such as "Timer" or holds a "%".
        let title = LocalizedStringResource("\(label)", table: "Verbatim")
        let alert = AlarmPresentation.Alert(title: title, stopButton: stop)
        let attributes = AlarmAttributes<NeoAlarmMetadata>(presentation: AlarmPresentation(alert: alert),
                                                           metadata: NeoAlarmMetadata(), tintColor: .orange)
        let id = UUID()
        try await NeoAlarmKitCalls.schedule(id: id, schedule: schedule, attributes: attributes)
        let key = id.uuidString.lowercased()
        var records = NeoPhoneAlarmRecord.load(from: defaults)
        records[key] = record
        NeoPhoneAlarmRecord.save(records, to: defaults)
        return key
    }

    private func cancel(id: String) throws {
        guard let uuid = UUID(uuidString: id) else { throw NeoPhoneAlarmError.notFound }
        // A failed read isn't "gone": the alarm may still ring.
        guard let scheduled = try? manager.alarms else { throw NeoPhoneAlarmError.unavailable }
        guard scheduled.contains(where: { $0.id == uuid }) else { throw NeoPhoneAlarmError.notFound }
        try manager.cancel(id: uuid)
        var records = NeoPhoneAlarmRecord.load(from: defaults)
        records[id.lowercased()] = nil
        NeoPhoneAlarmRecord.save(records, to: defaults)
    }

    private static func weekday(_ name: String) -> Locale.Weekday? {
        switch name {
        case "mon": .monday
        case "tue": .tuesday
        case "wed": .wednesday
        case "thu": .thursday
        case "fri": .friday
        case "sat": .saturday
        case "sun": .sunday
        default: nil
        }
    }

    private static func name(_ weekday: Locale.Weekday) -> String {
        switch weekday {
        case .monday: "mon"
        case .tuesday: "tue"
        case .wednesday: "wed"
        case .thursday: "thu"
        case .friday: "fri"
        case .saturday: "sat"
        default: "sun"
        }
    }
}
#endif
#endif
