import Testing
@testable import HermesKit

struct NeoSetupTests {
    @Test func overviewKeepsExceptionsBeforeReadyFeaturesWithoutLosingTheirOrder() {
        let ready = SetupStatus(id: "a", state: .ready, title: "A")
        let offline = SetupStatus(id: "b", state: .unknown, title: "B")
        let missing = SetupStatus(id: "c", state: .notSetUp, title: "C")
        let checking = SetupStatus.checking(id: "d", title: "D")
        let anotherReady = SetupStatus(id: "e", state: .ready, title: "E")
        let statuses = [ready, offline, missing, anotherReady, checking]
        #expect(SetupSummary.exceptionsFirst(statuses) == [offline, missing, checking, ready, anotherReady])
        #expect(SetupSummary.exceptionsFirst([]).isEmpty)
        #expect(SetupSummary.text(statuses, hasChecked: true)
            == SetupSummary.text(SetupSummary.exceptionsFirst(statuses), hasChecked: true))
    }
}
