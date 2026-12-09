import Foundation
import Testing
@testable import HermesKit

struct TaskFeedCoverageTests {
    private let names = ["default": "Apollo", "researcher": "Research Buddy", "writer": "Ada", "ops": "Ops", "scout": "Scout"]
    private func title(_ bot: String) -> String { names[bot] ?? bot }

    // Goku's line (2026-12-09): one Bot chosen, yet "Couldn't check: routines" from another Bot's read.
    @Test func aChosenBotSeesOnlyItsOwnGapsAndTheGateways() {
        let gaps: Set<TaskFeedCoverage.Gap> = [.init(.routines, bot: "scout"), .init(.board, bot: nil)]
        #expect(TaskFeedCoverage.shown(gaps, bots: ["default"]) == [.init(.board, bot: nil)])
        #expect(TaskFeedCoverage.shown([.init(.routines, bot: "scout")], bots: ["default"]).isEmpty)
    }

    @Test func allBotsNamesWhoseReadsFailed() {
        let gaps: Set<TaskFeedCoverage.Gap> = [
            .init(.sessions, bot: "ops"), .init(.routines, bot: "writer"), .init(.routines, bot: "researcher"),
            .init(.board, bot: nil),
        ]
        let shown = TaskFeedCoverage.shown(gaps, bots: ["default", "researcher", "writer", "ops"])
        #expect(shown.map(\.bot) == ["researcher", "writer", "ops", nil])
        #expect(TaskFeedCoverage.phrases(shown, title: title)
                == ["routines for Research Buddy and Ada", "recent chats for Ops", "the Board"])
    }

    @Test func oneBotOnScreenIsNotNamedAgain() {
        let shown = TaskFeedCoverage.shown([.init(.routines, bot: "writer")], bots: ["writer"])
        #expect(TaskFeedCoverage.phrases(shown, single: true, title: title) == ["routines"])
    }

    @Test func manyBotsAreCounted() {
        let bots = ["a", "b", "c", "d"]
        let shown = TaskFeedCoverage.shown(Set(bots.map { .init(.routines, bot: $0) }), bots: bots)
        #expect(TaskFeedCoverage.phrases(shown, title: title) == ["routines for 4 Bots"])
    }
}
