import Foundation
import Testing
@testable import HermesKit

struct RoutineBoardTests {
    private static let base = Date(timeIntervalSince1970: 1_800_000_000)

    private func routine(_ id: String, next: TimeInterval?, paused: Bool = false) -> BotRoutine {
        var json: [String: JSONValue] = ["job_id": .string(id), "name": .string(id), "schedule": .string("0 8 * * *"),
                                         "enabled": .bool(!paused), "state": .string(paused ? "paused" : "scheduled")]
        if let next {
            json["next_run_at"] = .string(ISO8601DateFormatter().string(from: Self.base.addingTimeInterval(next)))
        }
        return BotRoutine(json: .object(json))!
    }

    private func job(_ id: String, _ name: String, next: TimeInterval?, paused: Bool = false) -> CronJob {
        var job = CronJob(making: NewCronJob(name: name, schedule: "every day at 08:00", prompt: "…"), id: id)
        job.nextRunAt = next.map { Self.base.addingTimeInterval($0) }
        return paused ? job.paused(true) : job
    }

    private func names(_ rows: [RoutineBoard.Row]) -> [String] {
        rows.map { row in
            let owner = switch row.owner {
            case .bot(let name): name
            case .automations: "automations"
            }
            return switch row.job {
            case .gateway(let job): "\(owner)/\(job.id)"
            case .bot(_, let routine): "\(owner)/\(routine.id)"
            }
        }
    }

    // Without Bot Mode Routines is a plain list of the gateway's jobs: no pills, nothing left out.
    @Test func withoutBotModeEveryGatewayJobIsListedWithoutPills() {
        let jobs = [job("brief", "Morning briefing", next: 200), job("backup", "[bot:ops] Check backups", next: 100)]
        #expect(RoutineBoard.pills(bots: nil).isEmpty)
        let rows = RoutineBoard.rows(gatewayJobs: jobs, botLists: [:], bots: nil)
        #expect(names(rows) == ["automations/backup", "automations/brief"])
        #expect(RoutineBoard.shown(rows, pill: .all) == rows)
    }

    @Test func withBotModeThePillsAreAutomationsAllThenEachBot() {
        #expect(RoutineBoard.pills(bots: ["researcher", "ops"]) == [.automations, .all, .bot("researcher"), .bot("ops")])
        #expect(RoutineBoard.pills(bots: []) == [.automations, .all])
    }

    // A job no Bot owns is an Automation, never dropped: untagged, or tagged for a Bot the
    // gateway doesn't show (removed, hidden, not served).
    @Test func withBotModeEveryJobHasOnePillAndNoneIsDropped() {
        let jobs = [job("brief", "Morning briefing", next: 400), job("old", "[bot:scout] Old routine", next: 500),
                    job("tagged", "[bot:ops] Check backups", next: 50)]
        let lists = ["researcher": [routine("digest", next: 300), routine("reading", next: 100, paused: true)],
                     "ops": [routine("disks", next: 200)]]
        let rows = RoutineBoard.rows(gatewayJobs: jobs, botLists: lists, bots: ["researcher", "ops"])
        #expect(names(rows) == ["ops/tagged", "ops/disks", "researcher/digest", "automations/brief", "automations/old",
                                "researcher/reading"])
        #expect(names(RoutineBoard.shown(rows, pill: .bot("ops"))) == ["ops/tagged", "ops/disks"])
        #expect(names(RoutineBoard.shown(rows, pill: .bot("researcher"))) == ["researcher/digest", "researcher/reading"])
        #expect(names(RoutineBoard.shown(rows, pill: .automations)) == ["automations/brief", "automations/old"])
        let pills: [RoutineBoard.Pill] = [.bot("researcher"), .bot("ops"), .automations]
        #expect(pills.map { RoutineBoard.shown(rows, pill: $0).count }.reduce(0, +) == rows.count)
    }

    // The gateway's own profile's Bot lists the same jobs.json as /api/jobs (cron.manage with
    // `profile` reads that profile's store): each job is kept once, as the gateway's.
    @Test func aJobBothListsHoldIsKeptOnceAsTheGateways() {
        let jobs = [job("brief", "Morning briefing", next: 100), job("mine", "[bot:default] Stretch", next: 200)]
        let lists = ["default": [routine("brief", next: 100), routine("mine", next: 200)]]
        let rows = RoutineBoard.rows(gatewayJobs: jobs, botLists: lists, bots: ["default"])
        #expect(names(rows) == ["automations/brief", "default/mine"])
        #expect(rows.allSatisfy { if case .gateway = $0.job { true } else { false } })
    }

    @Test func twoProfilesCanShareAJobID() {
        let rows = RoutineBoard.rows(gatewayJobs: [], botLists: ["a": [routine("same", next: 1)], "b": [routine("same", next: 1)]],
                                     bots: ["a", "b"])
        #expect(Set(rows.map(\.id)).count == 2)
        #expect(names(rows) == ["a/same", "b/same"])
    }

    // A Bot's routine run keeps its chat in the Bot's profile: opening it in the gateway's own
    // profile finds nothing ("couldn't load the session").
    @Test func aRunsChatIsReadInTheProfileThatKeepsIt() {
        let named = CronRun(json: .object(["id": .string("cron_job_digest_1"), "profile": .string("researcher")]))
        let unnamed = CronRun(json: .object(["id": .string("cron_job_digest_2")]))
        #expect(RoutineBoard.chatProfile(of: named, bot: "ops") == "researcher")
        #expect(RoutineBoard.chatProfile(of: unnamed, bot: "researcher") == "researcher")
    }
}
