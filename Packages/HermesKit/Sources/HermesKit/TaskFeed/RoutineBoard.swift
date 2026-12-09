import Foundation

/// Routines (`docs/neo-tasks.md` §10): every scheduled job the gateway has, with Bot Mode's pills
/// on top (Automations, All, each Bot). A job is the gateway's own (`GET /api/jobs`, what Routines lists without Bot Mode) or
/// one a Bot keeps in its own profile (`cron.manage list` with `profile`). No job is left out
/// because no Bot owns it: those are Automations.
public enum RoutineBoard {
    /// Who a job belongs to.
    public enum Owner: Hashable, Sendable {
        case bot(String)
        /// The gateway's own job, made for no Bot (Tasks, a chat, the CLI).
        case automations
    }

    /// A pill over the list.
    public enum Pill: Hashable, Sendable, Identifiable {
        case all
        case bot(String)
        case automations

        public var id: String {
            switch self {
            case .all: "all"
            case .bot(let name): "bot:\(name)"
            case .automations: "automations"
            }
        }
    }

    public struct Row: Identifiable, Hashable, Sendable {
        public enum Job: Hashable, Sendable {
            /// The gateway's own job: changed through the gateway's API (`/api/jobs`).
            case gateway(CronJob)
            /// A job in a Bot's profile: changed with `cron.manage` in that profile.
            case bot(profile: String, BotRoutine)
        }

        public let owner: Owner
        public let job: Job

        public init(owner: Owner, job: Job) {
            self.owner = owner
            self.job = job
        }

        /// Job ids are per profile, so the id says where the job lives.
        public var id: String {
            switch job {
            case .gateway(let job): "gateway\u{1F}\(job.id)"
            case .bot(let profile, let routine): "bot\u{1F}\(profile)\u{1F}\(routine.id)"
            }
        }

        public var isPaused: Bool {
            switch job {
            case .gateway(let job): job.isPaused
            case .bot(_, let routine): routine.isPaused
            }
        }

        public var nextRunAt: Date? {
            switch job {
            case .gateway(let job): job.nextRunAt
            case .bot(_, let routine): routine.nextRunAt
            }
        }
    }

    /// The pills: none without Bot Mode (a plain list), otherwise Automations, All, then each Bot.
    /// All stays the one chosen until another is.
    public static func pills(bots: [String]?) -> [Pill] {
        guard let bots else { return [] }
        return [.automations, .all] + bots.map(Pill.bot)
    }

    /// The owner of one of the gateway's own jobs: the Bot its name is tagged for
    /// (`[bot:<name>]`, how the app names a Bot's routine), when that is one of `bots`; otherwise
    /// no Bot.
    public static func owner(ofGatewayJob job: CronJob, bots: Set<String>) -> Owner {
        guard let tagged = BotRoutine.parse(name: job.name).0, bots.contains(tagged) else { return .automations }
        return .bot(tagged)
    }

    /// Every job, once. `gatewayJobs` are the gateway's own; `botLists` each Bot's profile's jobs
    /// (`bots` in the pills' order; nil without Bot Mode). A Bot's list in the gateway's own profile
    /// reads the same `jobs.json` as `/api/jobs`, so a job the gateway lists is kept once, as the
    /// gateway's. Running jobs first by next run, paused ones last; ties keep the Bots' order,
    /// Automations last.
    public static func rows(gatewayJobs: [CronJob], botLists: [String: [BotRoutine]], bots: [String]?) -> [Row] {
        let known = Set(bots ?? [])
        let gatewayIDs = Set(gatewayJobs.map(\.id))
        var rows = gatewayJobs.map { Row(owner: owner(ofGatewayJob: $0, bots: known), job: .gateway($0)) }
        for bot in bots ?? [] {
            for routine in botLists[bot] ?? [] where !gatewayIDs.contains(routine.id) {
                rows.append(Row(owner: .bot(bot), job: .bot(profile: bot, routine)))
            }
        }
        let order = Dictionary((bots ?? []).enumerated().map { ($1, $0) }, uniquingKeysWith: { first, _ in first })
        func rank(_ owner: Owner) -> Int {
            switch owner {
            case .bot(let name): order[name] ?? Int.max - 1
            case .automations: .max
            }
        }
        return rows.enumerated().sorted { lhs, rhs in
            let (left, right) = (lhs.element, rhs.element)
            if left.isPaused != right.isPaused { return !left.isPaused }
            let (leftNext, rightNext) = (left.nextRunAt ?? .distantFuture, right.nextRunAt ?? .distantFuture)
            if leftNext != rightNext { return leftNext < rightNext }
            if rank(left.owner) != rank(right.owner) { return rank(left.owner) < rank(right.owner) }
            return lhs.offset < rhs.offset
        }.map(\.element)
    }

    /// A job's name without the `[bot:<name>]` tag its row already says as its owner.
    public static func title(of job: CronJob) -> String {
        BotRoutine.parse(name: job.name).1
    }

    /// The rows a pill shows.
    public static func shown(_ rows: [Row], pill: Pill) -> [Row] {
        switch pill {
        case .all: rows
        case .bot(let name): rows.filter { $0.owner == .bot(name) }
        case .automations: rows.filter { $0.owner == .automations }
        }
    }

    /// The profile that keeps a routine run's chat: the one the gateway names on the run, else
    /// the routine's Bot, whose profile the runs were read in (`GET /api/cron/jobs/{id}/runs?profile=`).
    /// Never the gateway's own profile by default: a Bot's run isn't there.
    public static func chatProfile(of run: CronRun, bot: String) -> String {
        run.profile ?? bot
    }
}
