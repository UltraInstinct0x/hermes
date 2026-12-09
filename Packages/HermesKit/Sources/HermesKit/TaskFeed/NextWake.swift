import Foundation

extension BotRoutine {
    /// A routine set to run once: Hermes lists a one-shot that hasn't run as `repeat: "once"`
    /// (`cron/job_args.py` `_repeat_display`), its schedule as `once at …` or `once in …`
    /// (`cron/jobs.py` `parse_schedule`), and removes it after its run. `cron.manage list` says
    /// nothing about who set it; the box's harness route does (`CronDeliveries.Job.setByBot`,
    /// `docs/neo-tasks.md` §3).
    public var isOneTime: Bool { repeatDescription == "once" || schedule.lowercased().hasPrefix("once ") }

    /// A follow-up a Bot set for itself: a one-time routine with an `origin` (`set_by_bot`). A
    /// repeating routine a Bot made from a chat has an `origin` too, but it is no follow-up: it
    /// is a routine that hasn't run yet.
    public func isSelfSetFollowUp(setByBot: Bool) -> Bool { setByBot && isOneTime }
}

/// The feed's next-wake card (`docs/neo-tasks.md` §1): the earliest next run among the shown Bots'
/// running routines, and below it the next follow-up (a routine set to run once, by a Bot for itself
/// or by someone else) when that's another one.
public struct NextWake: Hashable, Sendable {
    public struct Wake: Hashable, Sendable {
        public var bot: String
        public var routine: BotRoutine
        public var at: Date
        /// A Bot set this routine for itself (it has an `origin`), whether or not it runs once.
        public var setByBot: Bool

        public init(bot: String, routine: BotRoutine, at: Date, setByBot: Bool = false) {
            self.bot = bot
            self.routine = routine
            self.at = at
            self.setByBot = setByBot
        }

        /// A follow-up: a routine set to run once. A repeating one is never a follow-up, whoever set it.
        public var isFollowUp: Bool { routine.isOneTime }
        /// "Follow-up it set itself": one set to run once, by a Bot for itself.
        public var isSelfSetFollowUp: Bool { routine.isSelfSetFollowUp(setByBot: setByBot) }
    }

    public var next: Wake
    /// The next follow-up, when it isn't `next`.
    public var followUp: Wake?

    /// Paused routines, routines with no next run and next runs already past (a stale schedule) are
    /// skipped. Nil when nothing is scheduled. `setByBot` names the routines (by id) a Bot set for itself.
    public static func pick(routines: [(bot: String, routine: BotRoutine)], setByBot: Set<String> = [],
                            now: Date) -> NextWake? {
        let wakes = routines.compactMap { entry -> Wake? in
            guard !entry.routine.isPaused, let at = entry.routine.nextRunAt, at >= now else { return nil }
            return Wake(bot: entry.bot, routine: entry.routine, at: at, setByBot: setByBot.contains(entry.routine.id))
        }
        .sorted { $0.at < $1.at }
        guard let next = wakes.first else { return nil }
        let followUp = wakes.first { $0.isFollowUp }
        return NextWake(next: next, followUp: followUp == next ? nil : followUp)
    }
}
