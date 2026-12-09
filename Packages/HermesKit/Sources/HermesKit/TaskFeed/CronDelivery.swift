import Foundation

/// What each of a Bot's recent routine runs did with its result, and who set each routine, as the box's
/// `hermes-bot-harness` plugin reports it (`GET /api/plugins/hermes-bot-harness/runs`, hermes-bot-app
/// `box/hermes-bot-harness/README.md`; `docs/neo-tasks.md` §3). Hermes keeps the outcome in its cron execution
/// ledger (`delivery_outcome`), but its own runs route doesn't return it. A gateway without the plugin has none
/// of this, and the feed reads as it did before.
public struct CronDeliveries: Hashable, Sendable {
    public struct Run: Hashable, Sendable {
        public var executionID: String
        public var jobID: String
        /// The run's first session; nil for a run with none, or from before Hermes's unified runtime.
        public var sessionID: String?
        /// The ledger status: `running`, `completed`, `failed`… (open set).
        public var status: String
        public var outcome: Outcome?
        public var startedAt: Date?

        public init(executionID: String, jobID: String, sessionID: String?, status: String, outcome: Outcome?,
                    startedAt: Date?) {
            self.executionID = executionID
            self.jobID = jobID
            self.sessionID = sessionID
            self.status = status
            self.outcome = outcome
            self.startedAt = startedAt
        }
    }

    /// The ledger's `delivery_outcome` (`cron/scheduler_bookkeeping.py` `_classify_delivery_outcome`).
    public enum Outcome: String, Hashable, Sendable {
        case queued, delivered, failed, suppressed
        case suppressedAcked = "suppressed_acked"
        case notConfigured = "not_configured"
    }

    public struct Job: Hashable, Sendable {
        /// The job carries an `origin`: a Bot made it with its cron tool from a chat.
        public var setByBot: Bool
        /// Its results stay on the box (`deliver: local`); Hermes books those runs `suppressed` whatever they said.
        public var localOnly: Bool

        public init(setByBot: Bool, localOnly: Bool) {
            self.setByBot = setByBot
            self.localOnly = localOnly
        }
    }

    public var runs: [Run]
    public var jobs: [String: Job]

    public init(runs: [Run] = [], jobs: [String: Job] = [:]) {
        self.runs = runs
        self.jobs = jobs
    }

    /// A ledger run and a run session start within this of each other when only their times can pair them.
    static let pairing: TimeInterval = 120

    init(json: JSONValue) {
        var runs: [Run] = []
        for row in json["runs"]?.arrayValue ?? [] {
            guard let execution = row["execution_id"]?.stringValue, let job = row["job_id"]?.stringValue else { continue }
            runs.append(Run(executionID: execution, jobID: job,
                            sessionID: row["session_id"]?.stringValue.flatMap { $0.isEmpty ? nil : $0 },
                            status: row["status"]?.stringValue ?? "",
                            outcome: row["delivery_outcome"]?.stringValue.flatMap(Outcome.init(rawValue:)),
                            startedAt: HermesDate.fromEpoch(row["started_at"]?.doubleValue)))
        }
        var jobs: [String: Job] = [:]
        for row in json["jobs"]?.arrayValue ?? [] {
            guard let id = row["job_id"]?.stringValue else { continue }
            jobs[id] = Job(setByBot: row["set_by_bot"]?.boolValue ?? false, localOnly: row["local_only"]?.boolValue ?? false)
        }
        self.init(runs: runs, jobs: jobs)
    }

    public func setByBot(_ jobID: String) -> Bool { jobs[jobID]?.setByBot ?? false }

    /// The ledger run behind a run row: by its session (any of `sessionIDs`, a lineage's parts), else, for a
    /// run the ledger can't name a session for, the same routine's run that started nearest to it, within 2 min.
    public func run(sessionIDs: [String], jobID: String?, startedAt: Date?) -> Run? {
        let ids = Set(sessionIDs)
        if let match = runs.first(where: { $0.sessionID.map(ids.contains) == true }) { return match }
        guard let jobID, let startedAt else { return nil }
        return runs
            .filter { $0.jobID == jobID && $0.sessionID == nil && $0.startedAt != nil }
            .map { ($0, abs($0.startedAt!.timeIntervalSince(startedAt))) }
            .filter { $0.1 <= Self.pairing }
            .min { $0.1 < $1.1 }?.0
    }
}

extension BackendClient {
    static let harnessRuns = "api/plugins/hermes-bot-harness/runs"

    /// The answers a missing route can give: no plugin (FastAPI's 404, or Hermes's "Plugin not found" when it
    /// isn't enabled), or a route this Hermes doesn't have yet.
    public enum CronDeliveriesRead: Sendable {
        case read(CronDeliveries)
        /// The box doesn't have the route: the feed reads as before, with no note (`docs/setup.md` §4.25).
        case notInstalled
        /// It couldn't be read this time; keep what was read last.
        case failed
    }

    /// A Bot's routine runs since `since`, newest first, at most `limit`. The Bot is named by `bot`: the
    /// gateway claims `?profile=` on plugin routes and hands it to that profile's own plugin host.
    public func cronDeliveries(bot: String, since: Date, limit: Int) async -> CronDeliveriesRead {
        let query = [
            URLQueryItem(name: "bot", value: bot),
            URLQueryItem(name: "since", value: String(Int(since.timeIntervalSince1970))),
            URLQueryItem(name: "limit", value: String(limit)),
        ]
        do {
            let json = try await rest(Self.harnessRuns, query: query)
            guard json["runs"]?.arrayValue != nil else { return .failed }
            return .read(CronDeliveries(json: json))
        } catch Failure.http(404, _) {
            return .notInstalled
        } catch {
            return .failed
        }
    }
}
