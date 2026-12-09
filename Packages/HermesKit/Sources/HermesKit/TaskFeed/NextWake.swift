import Foundation

extension BotRoutine {
    /// A routine set to run once: Hermes lists a one-shot that hasn't run as `repeat: "once"`
    /// (`cron/job_args.py` `_repeat_display`) and removes it after its run. `cron.manage list` says
    /// nothing about who set it, so the feed can't tell a Bot's own follow-up from one the person
    /// asked for (`docs/neo-tasks.md` §3).
    public var isOneTime: Bool { repeatDescription == "once" }
}

/// The feed's next-wake card (`docs/neo-tasks.md` §1): the earliest next run among the shown Bots'
/// running routines, and below it the next one-time routine when that's another one.
public struct NextWake: Hashable, Sendable {
    public struct Wake: Hashable, Sendable {
        public var bot: String
        public var routine: BotRoutine
        public var at: Date

        public init(bot: String, routine: BotRoutine, at: Date) {
            self.bot = bot
            self.routine = routine
            self.at = at
        }
    }

    public var next: Wake
    public var oneTime: Wake?

    /// Paused routines, routines with no next run and next runs already past (a stale schedule) are
    /// skipped. Nil when nothing is scheduled.
    public static func pick(routines: [(bot: String, routine: BotRoutine)], now: Date) -> NextWake? {
        let wakes = routines.compactMap { entry -> Wake? in
            guard !entry.routine.isPaused, let at = entry.routine.nextRunAt, at >= now else { return nil }
            return Wake(bot: entry.bot, routine: entry.routine, at: at)
        }
        .sorted { $0.at < $1.at }
        guard let next = wakes.first else { return nil }
        let oneTime = wakes.first { $0.routine.isOneTime }
        return NextWake(next: next, oneTime: oneTime == next ? nil : oneTime)
    }
}
