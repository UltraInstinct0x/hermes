import XCTest

/// Hermes Neo's Tasks against the mock (`docs/neo-tasks.md` §9): the sidebar row opens the run log,
/// and a row opens its run's detail.
final class NeoTaskFeedUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testTheSidebarRowOpensTasksAndARowOpensItsRun() {
        let bundle = Bundle(for: NeoTaskFeedUITests.self)
        func setting(_ key: String, _ fallback: String) -> String {
            (bundle.object(forInfoDictionaryKey: key) as? String).flatMap { $0.isEmpty ? nil : $0 } ?? fallback
        }
        let app = XCUIApplication()
        app.launchArguments = [
            "-HERMES_BOOTSTRAP_URL", setting("HermesMockGateway", "http://127.0.0.1:18642"),
            "-HERMES_BOOTSTRAP_KEY", "dev-key-0123456789abcdef",
            "-HERMES_BOOTSTRAP_BACKEND", setting("HermesMockBackend", "http://127.0.0.1:19119"),
            "-HERMES_TIPS", "hide", "-HERMES_WHATS_NEW", "NO", "-push.primeDeclines", "2",
            "-welcome.checklist.hidden", "YES",
        ]
        app.launch()

        // Tasks: the sidebar's row on iPad and Mac, the nav's slot 2 (its default pin) on iPhone.
        let tasks = app.buttons.matching(NSPredicate(format: "identifier IN %@", ["tasks.feed", "neoNav.slot2"])).firstMatch
        XCTAssertTrue(tasks.waitForExistence(timeout: 30))
        tasks.tap()
        let title = app.descendants(matching: .any)
            .matching(NSPredicate(format: "identifier == 'tasks.header' OR (elementType == %d AND identifier == 'Tasks')",
                                  XCUIElement.ElementType.navigationBar.rawValue)).firstMatch
        XCTAssertTrue(title.waitForExistence(timeout: 10))

        // The removed routine's run: a `cron` session no listed routine claims, with its reply.
        // The rows are lazy: scroll until the ones below the first screen are drawn.
        XCTAssertTrue(app.buttons["tasks.row"].firstMatch.waitForExistence(timeout: 30))
        let quiet = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "Stayed quiet")).firstMatch
        let run = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "Check the flight to Porto")).firstMatch
        var sawQuiet = quiet.exists
        for _ in 0..<8 where !(sawQuiet && run.isHittable) {
            app.swipeUp()
            sawQuiet = sawQuiet || quiet.exists
        }
        XCTAssertTrue(sawQuiet, "a [SILENT] routine run stays quiet")
        XCTAssertTrue(run.isHittable)
        run.tap()

        XCTAssertTrue(app.staticTexts["Woke for"].waitForExistence(timeout: 10))
        XCTAssertTrue(app.buttons["tasks.openChat"].waitForExistence(timeout: 10))
    }
}
