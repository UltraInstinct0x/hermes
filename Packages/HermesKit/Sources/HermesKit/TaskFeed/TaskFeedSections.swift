import Foundation

/// The feed's sections (`docs/neo-tasks.md` §1): Now, Today and Yesterday by the person's calendar.
/// A live row is under Now whatever day it started; anything older than yesterday is left out,
/// except a row that waits on the person (`TaskFeedEntry.waitsOnPerson`), which goes under Now
/// rather than disappear while it still waits.
public enum TaskFeedSections {
    public enum Section: Hashable, Sendable, CaseIterable {
        case now, today, yesterday
    }

    /// Where the feed's window starts: yesterday at midnight.
    public static func windowStart(now: Date, calendar: Calendar) -> Date {
        let today = calendar.startOfDay(for: now)
        return calendar.date(byAdding: .day, value: -1, to: today) ?? today.addingTimeInterval(-86_400)
    }

    public static func section(for entry: TaskFeedEntry, now: Date, calendar: Calendar) -> Section? {
        if entry.isLive { return .now }
        let waiting: Section? = entry.waitsOnPerson ? .now : nil
        guard let started = entry.startedAt else { return waiting }
        if calendar.isDate(started, inSameDayAs: now) || started > now { return .today }
        guard let yesterday = calendar.date(byAdding: .day, value: -1, to: now),
              calendar.isDate(started, inSameDayAs: yesterday) else { return waiting }
        return .yesterday
    }

    /// The non-empty sections in order, each newest first.
    public static func sections(_ entries: [TaskFeedEntry], now: Date, calendar: Calendar) -> [(Section, [TaskFeedEntry])] {
        let grouped = Dictionary(grouping: entries) { section(for: $0, now: now, calendar: calendar) }
        return Section.allCases.compactMap { section in
            guard let rows = grouped[section], !rows.isEmpty else { return nil }
            return (section, rows.sorted { ($0.startedAt ?? .distantPast) > ($1.startedAt ?? .distantPast) })
        }
    }
}
