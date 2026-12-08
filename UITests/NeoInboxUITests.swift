import XCTest

extension InboxUITests {
    /// Bots use the same menu without Show, keep their own choice and mark only their own chats.
    @MainActor @objc
    func testBotsFiltersStayIndependentOfChats() async throws {
        let app = launch(["-HERMES_INBOX_SHOW", "all", "-HERMES_OPEN", "bots",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let bots = app.buttons["Bots"].firstMatch
        XCTAssertTrue(bots.waitForExistence(timeout: 30))
        bots.tap()
        let researcher = row("Research Buddy", in: app)
        XCTAssertTrue(researcher.waitForExistence(timeout: 30))

        let filter = app.buttons["inbox.filter"].firstMatch
        filter.tap()
        XCTAssertFalse(app.buttons["All Chats"].exists, "Bots must not inherit the Chats source filter")
        app.buttons["Mark All as Read"].tap()
        try await eventually(timeout: 15) { !researcher.label.contains("unread") }
        researcher.swipeRight()
        app.buttons["Unread"].tap()
        try await eventually(timeout: 15) { researcher.label.contains("marked unread") }
        choose("Unread", in: app)
        XCTAssertTrue(researcher.waitForExistence(timeout: 10))
        XCTAssertFalse(row("Ada", in: app).exists)
        XCTAssertFalse(row("Scout", in: app).exists, "Hidden Bots stay out of filtered results")
        XCTAssertTrue(app.buttons["inbox.filter.clear"].exists)

        app.buttons["Chats"].firstMatch.tap()
        XCTAssertFalse(app.buttons["inbox.filter.clear"].exists, "The Bots filter must not narrow Chats")
        choose("Running", in: app)
        XCTAssertTrue(app.staticTexts["Running"].firstMatch.waitForExistence(timeout: 5))
        bots.tap()
        XCTAssertTrue(app.staticTexts["Unread"].firstMatch.waitForExistence(timeout: 5))
        XCTAssertTrue(researcher.exists)
        app.buttons["inbox.filter.clear"].tap()
        XCTAssertTrue(row("Ada", in: app).waitForExistence(timeout: 10))
        choose("Needs You", in: app)
        XCTAssertTrue(app.staticTexts["Needs You"].firstMatch.waitForExistence(timeout: 5))
        app.buttons["inbox.filter.clear"].tap()
        choose("Running", in: app)
        XCTAssertTrue(app.staticTexts["Running"].firstMatch.waitForExistence(timeout: 5))
        app.buttons["Chats"].firstMatch.tap()
        XCTAssertTrue(app.staticTexts["Running"].firstMatch.waitForExistence(timeout: 5))
    }

    @MainActor
    private func choose(_ title: String, in app: XCUIApplication) {
        app.buttons["inbox.filter"].firstMatch.tap()
        let option = app.buttons.matching(NSPredicate(format: "label == %@ OR label BEGINSWITH %@", title, title + ",")).firstMatch
        XCTAssertTrue(option.waitForExistence(timeout: 5), "No \(title) filter")
        option.tap()
    }
}
