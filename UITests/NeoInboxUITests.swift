import XCTest

private struct Mock {
    let gateway: URL
    let backend: URL
    let key: String

    init() {
        let bundle = Bundle(for: NeoInboxUITests.self)
        func setting(_ key: String, _ fallback: String) -> String {
            (bundle.object(forInfoDictionaryKey: key) as? String).flatMap { $0.isEmpty ? nil : $0 } ?? fallback
        }
        gateway = URL(string: setting("HermesMockGateway", "http://127.0.0.1:18642"))!
        backend = URL(string: setting("HermesMockBackend", "http://127.0.0.1:19119"))!
        key = "dev-key-0123456789abcdef"
    }

    /// The dashboard's session token, as its page hands it to the app (ungated mock).
    private func token() async throws -> String {
        let (data, _) = try await URLSession.shared.data(from: backend)
        let page = String(decoding: data, as: UTF8.self)
        guard let start = page.range(of: "__HERMES_SESSION_TOKEN__=\"")?.upperBound,
              let end = page[start...].firstIndex(of: "\"") else { throw URLError(.userAuthenticationRequired) }
        return String(page[start..<end])
    }

    private func dashboard(_ path: String, method: String = "GET") async throws -> Data {
        var request = URLRequest(url: backend.appending(path: path))
        request.httpMethod = method
        request.setValue(try await token(), forHTTPHeaderField: "X-Hermes-Session-Token")
        let (data, response) = try await URLSession.shared.data(for: request)
        // A mock older than this test (restart it after pulling) answers 404.
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
        return data
    }

    /// The seeded read marks again.
    func reset() async throws {
        _ = try await dashboard("api/mock/inbox/reset", method: "POST")
    }
}

final class NeoInboxUITests: XCTestCase {
    private let mock = Mock()

    override func setUp() async throws {
        continueAfterFailure = false
        try await mock.reset()
    }

    /// Bots have the Only pills without Show, keep their own choice and mark only their own chats. On
    /// iPhone slot 1's pin is the list's side (docs/neo-interface.md, Bottom navigation).
    @MainActor
    func testBotsFiltersStayIndependentOfChats() async throws {
        let app = launch(["-HERMES_INBOX_SHOW", "all", "-HERMES_NAV_PINS", "chats", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let filter = app.buttons["sidebar.header"]
        XCTAssertTrue(filter.waitForExistence(timeout: 30), "the Chats title menu did not show")
        pin("bots", in: app)
        let researcher = row("Research Buddy", in: app)
        XCTAssertTrue(researcher.waitForExistence(timeout: 30))
        XCTAssertFalse(filter.exists, "Bots must not inherit the Chats title menu")

        app.buttons["inbox.pills.markRead"].tap()
        try await eventually(timeout: 15) { !researcher.label.contains("unread") }
        researcher.swipeRight()
        // The row's swipe action, not the pill of the same name.
        app.buttons.matching(NSPredicate(format: "label == 'Unread' AND identifier != 'inbox.pills.unread'")).firstMatch.tap()
        try await eventually(timeout: 15) { researcher.label.contains("marked unread") }
        pill("unread", in: app).tap()
        XCTAssertTrue(pill("unread", in: app).isSelected)
        XCTAssertTrue(researcher.waitForExistence(timeout: 10))
        XCTAssertFalse(row("Ada", in: app).exists)
        XCTAssertFalse(row("Scout", in: app).exists, "Hidden Bots stay out of filtered results")

        pin("chats", in: app)
        XCTAssertEqual(filter.value as? String, "All", "The Bots filter must not narrow Chats")
        filter.tap()
        app.buttons["Running"].tap()
        XCTAssertEqual(filter.value as? String, "Running")
        pin("bots", in: app)
        XCTAssertTrue(researcher.waitForExistence(timeout: 10))
        XCTAssertTrue(pill("unread", in: app).isSelected, "Bots kept their own choice")
        XCTAssertFalse(pill("running", in: app).isSelected)
        // A tap on the pill that's on shows everything again.
        pill("unread", in: app).tap()
        XCTAssertFalse(pill("unread", in: app).isSelected)
        XCTAssertTrue(row("Ada", in: app).waitForExistence(timeout: 10))
        pill("needsYou", in: app).tap()
        XCTAssertTrue(pill("needsYou", in: app).isSelected)
        pill("running", in: app).tap()
        XCTAssertTrue(pill("running", in: app).isSelected, "one pill at a time")
        XCTAssertFalse(pill("needsYou", in: app).isSelected)
        pin("chats", in: app)
        XCTAssertEqual(filter.value as? String, "Running", "Chats kept their filter")
    }

    @MainActor
    func testHomeGatewayAndSettingsShareTheTopHeader() {
        let app = launch(["-HERMES_NAV_PINS", "bots", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let header = app.staticTexts["neoHome.header"]
        let gateway = app.buttons["neoHome.gatewayMenu"]
        let settings = app.buttons["neoHome.settings"]
        XCTAssertTrue(header.waitForExistence(timeout: 30))
        XCTAssertEqual(header.label, "Home")
        XCTAssertTrue(gateway.isHittable)
        XCTAssertTrue(settings.isHittable)
        XCTAssertFalse(app.navigationBars["Home"].exists)
        XCTAssertEqual(gateway.frame.midY, header.frame.midY, accuracy: 2)
        XCTAssertEqual(settings.frame.midY, header.frame.midY, accuracy: 2)
        XCTAssertGreaterThan(gateway.frame.midX, header.frame.midX)
        XCTAssertGreaterThan(settings.frame.midX, gateway.frame.midX)
        XCTAssertTrue(gateway.label.hasPrefix("Gateway,"))
        XCTAssertEqual(settings.label, "Settings")

        let emptyContent = app.coordinate(withNormalizedOffset: .zero)
            .withOffset(CGVector(dx: 8, dy: settings.frame.maxY + 8))
        emptyContent.tap()
        XCTAssertTrue(header.waitForNonExistence(timeout: 5))
        emptyContent.tap()
        XCTAssertTrue(header.waitForExistence(timeout: 5))
        settings.tap()
        XCTAssertTrue(app.navigationBars["Settings"].waitForExistence(timeout: 10))
    }

    @MainActor
    func testChatsHeaderTogglesAboveTheListAndReturnsOnPullDown() {
        let app = launch(["-HERMES_INBOX_SHOW", "all", "-HERMES_NAV_PINS", "chats", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let header = app.buttons["sidebar.header"]
        let connection = app.descendants(matching: .any)["sidebar.connection"].firstMatch
        let chat = row("Swift 6 migration plan", in: app)
        XCTAssertTrue(chat.waitForExistence(timeout: 30))
        XCTAssertTrue(header.exists)
        XCTAssertTrue(connection.exists)

        let origin = app.coordinate(withNormalizedOffset: .zero)
        func blankConnectionArea() -> XCUICoordinate {
            origin.withOffset(CGVector(dx: 8, dy: connection.frame.midY - app.frame.minY))
        }

        blankConnectionArea().tap()
        XCTAssertTrue(header.waitForNonExistence(timeout: 5))
        blankConnectionArea().tap()
        XCTAssertTrue(header.waitForExistence(timeout: 5))

        header.tap()
        app.buttons["Running"].tap()
        XCTAssertEqual(header.value as? String, "Running")
        XCTAssertTrue(header.exists)

        blankConnectionArea().tap()
        XCTAssertTrue(header.waitForNonExistence(timeout: 5))
        let start = connection.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0, thenDragTo: start.withOffset(CGVector(dx: 0, dy: 160)),
                    withVelocity: .slow, thenHoldForDuration: 0)
        XCTAssertTrue(header.waitForExistence(timeout: 5))

        header.tap()
        app.buttons["Running"].tap()
        XCTAssertEqual(header.value as? String, "All")
        XCTAssertTrue(chat.waitForExistence(timeout: 10))
        chat.tap()
        XCTAssertTrue(app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Model:'")).firstMatch
            .waitForExistence(timeout: 15))
    }

    @MainActor
    func testChatsTitleFiltersBySourceAndActivityWithoutPills() {
        let app = launch(["-HERMES_INBOX_SHOW", "all", "-HERMES_NAV_PINS", "chats", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let filter = app.buttons["sidebar.header"]
        let briefing = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Morning briefing' AND label CONTAINS 'You have 3 events today'")).firstMatch
        XCTAssertTrue(briefing.waitForExistence(timeout: 30))
        XCTAssertEqual(filter.label, "Filter chats")
        XCTAssertFalse(app.buttons["inbox.pills.unread"].exists)

        filter.tap()
        XCTAssertFalse(app.buttons["Needs You"].exists)
        app.buttons["This App"].tap()
        XCTAssertEqual(filter.value as? String, "This App")
        XCTAssertTrue(briefing.waitForNonExistence(timeout: 10))

        filter.tap()
        app.buttons["Unread"].tap()
        XCTAssertEqual(filter.value as? String, "This App, Unread")
        filter.tap()
        app.buttons["Running"].tap()
        XCTAssertEqual(filter.value as? String, "This App, Running")
        filter.tap()
        app.buttons["Running"].tap()
        XCTAssertEqual(filter.value as? String, "This App")

        filter.tap()
        app.buttons["All"].tap()
        XCTAssertEqual(filter.value as? String, "All")
        XCTAssertTrue(briefing.waitForExistence(timeout: 10))
    }

    @MainActor
    func testHomeBotChatAndSessionDisclosureAreSeparateActions() {
        let app = launch(["-HERMES_NAV_PINS", "bots", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let bot = app.buttons["neoHome.bot.researcher"]
        if !bot.waitForExistence(timeout: 30) || !bot.isHittable { app.swipeUp() }
        XCTAssertTrue(bot.waitForExistence(timeout: 10))

        let disclosure = app.buttons["neoHome.bot.sessions.researcher"]
        let recent = app.buttons["New preprint on speculative decoding"]
        let helper = app.buttons["Compare the benchmarks"]
        let chat = app.buttons["botChatTitle"]
        XCTAssertEqual(disclosure.label, "Show sessions for Research Buddy")
        XCTAssertFalse(recent.exists)
        disclosure.tap()
        XCTAssertTrue(recent.waitForExistence(timeout: 15))
        XCTAssertTrue(helper.exists)
        XCTAssertEqual(disclosure.label, "Hide sessions for Research Buddy")
        XCTAssertFalse(chat.exists)
        disclosure.tap()
        XCTAssertTrue(recent.waitForNonExistence(timeout: 5))

        bot.tap()
        XCTAssertTrue(chat.waitForExistence(timeout: 15))
        XCTAssertTrue(chat.label.hasPrefix("Research Buddy"))
    }

    @MainActor
    func testComposerFiltersBotsAndSendsToDefaultBot() {
        for appearance in ["light", "dark"] {
            let app = launch(["-HERMES_NAV_PINS", "chats", "-HERMES_NAV_HINT", "NO",
                              "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES",
                              "-appearance", appearance])
            let field = app.textFields["neoNav.searchOrAsk"]
            XCTAssertTrue(field.waitForExistence(timeout: 30))
            XCTAssertEqual(field.placeholderValue, "Search or ask Hermes")
            XCTAssertTrue(app.buttons["Talk"].exists)
            XCTAssertTrue(app.buttons["neoNav.slot4"].exists)
            XCTAssertFalse(app.buttons["neoNav.expand"].exists)
            attachComposerScreenshot("composer-chats-\(appearance)")

            pin("bots", in: app)
            XCTAssertEqual(field.placeholderValue, "Search or ask Hermes")
            XCTAssertTrue(app.buttons["Talk"].exists)
            XCTAssertFalse(app.buttons["sidebar.compose"].exists)
            XCTAssertTrue(row("Research Buddy", in: app).waitForExistence(timeout: 30))
            attachComposerScreenshot("composer-bots-\(appearance)")
            app.buttons["neoNav.composer.new"].tap()
            XCTAssertTrue(app.buttons["New Bot"].waitForExistence(timeout: 5))
            XCTAssertTrue(app.buttons["New Group Chat"].isEnabled)
            XCTAssertTrue(app.buttons["Photos"].exists)
            XCTAssertTrue(app.buttons["Camera"].exists)
            XCTAssertTrue(app.buttons["Files"].exists)
            XCTAssertFalse(app.buttons["File on Gateway…"].exists)
            XCTAssertTrue(app.buttons["Skills…"].waitForExistence(timeout: 5))
            XCTAssertTrue(app.buttons["Commands…"].exists)
            attachComposerScreenshot("composer-bots-menu-\(appearance)")
            app.coordinate(withNormalizedOffset: CGVector(dx: 0.05, dy: 0.15)).tap()

            field.tap()
            let hideKeyboard = app.buttons["neoNav.searchOrAsk.hideKeyboard"]
            XCTAssertTrue(hideKeyboard.waitForExistence(timeout: 5))
            field.typeText("Research")
            XCTAssertTrue(row("Research Buddy", in: app).exists)
            XCTAssertTrue(row("Ada", in: app).waitForNonExistence(timeout: 5))
            hideKeyboard.tap()
            XCTAssertEqual(field.value as? String, "Research")
            if appearance == "light" {
                app.buttons["Send"].tap()
                let title = app.buttons["botChatTitle"]
                XCTAssertTrue(title.waitForExistence(timeout: 15))
                XCTAssertTrue(title.label.hasPrefix("Hermes"), "Send should open the default Bot, not the filtered Bot")
                XCTAssertTrue(app.descendants(matching: .any)["You: Research"].firstMatch.waitForExistence(timeout: 15))
            }
            app.terminate()
        }
    }

    @MainActor
    func testBotsComposerQueuesWhenSendNextIsSelected() {
        let app = launch(["-HERMES_NAV_PINS", "bots", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES",
                          "-followUpDefault", "sendNext"])
        let field = app.textFields["neoNav.searchOrAsk"]
        let send = app.buttons["Send"]
        let hideKeyboard = app.buttons["neoNav.searchOrAsk.hideKeyboard"]
        XCTAssertTrue(row("Hermes", in: app).waitForExistence(timeout: 30))
        field.tap()
        field.typeText("marathon")
        hideKeyboard.tap()
        send.tap()
        let stop = app.buttons["Stop"].firstMatch
        XCTAssertTrue(stop.waitForExistence(timeout: 15))

        app.navigationBars.buttons.element(boundBy: 0).tap()
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        field.tap()
        field.typeText("Queue this next")
        hideKeyboard.tap()
        send.tap()
        XCTAssertTrue(stop.waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["1. Queue this next"].waitForExistence(timeout: 5),
                      "Send Next should add a separate turn to Up Next")
        XCTAssertTrue(app.descendants(matching: .any)["You: Queue this next"].firstMatch.waitForExistence(timeout: 60))
    }

    @MainActor
    func testComposerKeepsChatsDraftAcrossListSides() {
        let app = launch(["-HERMES_NAV_PINS", "chats", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let field = app.textFields["neoNav.searchOrAsk"]
        let draft = "Swift 6 migration plan"
        let hit = app.buttons["library.chatHit"].firstMatch
        let filter = app.buttons["sidebar.header"]
        XCTAssertTrue(field.waitForExistence(timeout: 30))
        XCTAssertTrue(filter.exists)
        field.tap()
        field.typeText(draft)
        app.buttons["neoNav.searchOrAsk.hideKeyboard"].tap()
        XCTAssertTrue(hit.waitForExistence(timeout: 10))
        XCTAssertFalse(filter.exists, "The inbox filter must not act on search results")
        pin("bots", in: app)
        XCTAssertEqual(field.placeholderValue, "Search or ask Hermes")
        XCTAssertEqual(field.value as? String, "Search or ask Hermes", "The Chats draft must not filter Bots")
        field.tap()
        field.typeText(draft)
        app.buttons["neoNav.searchOrAsk.hideKeyboard"].tap()
        XCTAssertFalse(hit.exists)
        pin("chats", in: app, expectsFilters: false)
        XCTAssertEqual(field.value as? String, draft)
        XCTAssertTrue(hit.waitForExistence(timeout: 10), "Restoring an identical query must start chat search again")
        XCTAssertFalse(filter.exists)
        field.tap()
        app.buttons["neoNav.searchOrAsk.clear"].tap()
        XCTAssertTrue(filter.waitForExistence(timeout: 10))
    }

    @MainActor
    func testGlobalComposerOnEveryPinnedDestination() {
        let app = launch(["-HERMES_NAV_PINS", "bots,tasks,library", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let field = app.textFields["neoNav.searchOrAsk"]
        func expectComposer(on destination: String, slot: Int) {
            let button = app.buttons.matching(NSPredicate(
                format: "identifier == %@ AND label BEGINSWITH %@", "neoNav.slot\(slot)", destination
            )).firstMatch
            XCTAssertTrue(button.waitForExistence(timeout: 15))
            XCTAssertTrue(button.isSelected)
            XCTAssertTrue(field.waitForExistence(timeout: 10))
            XCTAssertTrue((field.placeholderValue ?? "").hasPrefix("Search or ask "))
            XCTAssertEqual(app.textFields.matching(identifier: "neoNav.searchOrAsk").count, 1)
            XCTAssertTrue(app.buttons["neoNav.composer.new"].exists)
            XCTAssertTrue(app.buttons["Talk"].exists)
            XCTAssertFalse(app.buttons["neoNav.expand"].exists)
        }

        XCTAssertTrue(app.staticTexts["neoHome.header"].waitForExistence(timeout: 30))
        expectComposer(on: "Home", slot: 1)
        for (slot, destination, header) in [(2, "Tasks", "tasks.header"), (3, "Library", "library.header"),
                                            (4, "Needs You", "needsYou.header")] {
            app.buttons["neoNav.slot\(slot)"].tap()
            XCTAssertTrue(app.staticTexts[header].waitForExistence(timeout: 15))
            XCTAssertFalse(app.navigationBars[destination].exists)
            expectComposer(on: destination, slot: slot)
            if destination == "Tasks" {
                app.buttons["tasks.routines"].tap()
                let routines = app.staticTexts["routines.header"]
                XCTAssertTrue(routines.waitForExistence(timeout: 15))
                expectComposer(on: "Tasks", slot: 2)
                app.buttons["routines.header.back"].tap()
                XCTAssertTrue(app.staticTexts["tasks.header"].waitForExistence(timeout: 15))
            }
        }

        for (slot, option, destination) in [
            (2, "routines", "Routines"), (3, "board", "Board"),
            (3, "projects", "Projects"), (3, "skills", "Skills"),
        ] {
            app.buttons["neoNav.slot\(slot)"].press(forDuration: 1.2)
            let choice = app.buttons["neoNav.option.\(option)"]
            XCTAssertTrue(choice.waitForExistence(timeout: 5))
            choice.tap()
            XCTAssertTrue(app.staticTexts["\(option).header"].waitForExistence(timeout: 15))
            expectComposer(on: destination, slot: slot)
        }
    }

    @MainActor
    func testComposerOnUnpinnedSkillsAndAProjectsBoard() {
        let app = launch(["-HERMES_NAV_PINS", "bots,projects", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let field = app.textFields["neoNav.searchOrAsk"]
        let gateway = app.buttons["neoHome.gatewayMenu"]
        XCTAssertTrue(gateway.waitForExistence(timeout: 30))
        gateway.tap()
        app.buttons["Skills"].tap()
        XCTAssertTrue(app.staticTexts["skills.header"].waitForExistence(timeout: 15))
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        XCTAssertEqual(app.textFields.matching(identifier: "neoNav.searchOrAsk").count, 1)
        let arxiv = app.switches["skills.switch.arxiv"]
        field.tap()
        field.typeText("arxiv")
        XCTAssertTrue(arxiv.waitForExistence(timeout: 10))
        app.buttons["neoNav.searchOrAsk.clear"].tap()
        field.typeText("not a matching skill")
        XCTAssertTrue(arxiv.waitForNonExistence(timeout: 5))
        app.buttons["neoNav.searchOrAsk.hideKeyboard"].tap()

        app.buttons["skills.header.back"].tap()
        XCTAssertTrue(app.staticTexts["projects.header"].waitForExistence(timeout: 15))
        app.buttons["neoNav.slot1"].tap()
        XCTAssertTrue(gateway.waitForExistence(timeout: 10))
        gateway.tap()
        app.buttons["Skills"].tap()
        XCTAssertTrue(app.staticTexts["skills.header"].waitForExistence(timeout: 15))
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        XCTAssertEqual(field.value as? String, "not a matching skill")

        app.buttons["neoNav.slot3"].tap()
        XCTAssertTrue(app.staticTexts["projects.header"].waitForExistence(timeout: 15))
        XCTAssertTrue(app.buttons["projects.new"].isHittable)
        let project = row("Hermes App", in: app)
        XCTAssertTrue(project.waitForExistence(timeout: 15))
        project.tap()
        let board = row("Board", in: app)
        XCTAssertTrue(board.waitForExistence(timeout: 15))
        board.tap()
        XCTAssertTrue(app.buttons["board.switcher"].waitForExistence(timeout: 15))
        XCTAssertTrue(app.buttons["board.filter"].exists)
        XCTAssertTrue(app.buttons["board.new"].exists)
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        XCTAssertEqual(app.textFields.matching(identifier: "neoNav.searchOrAsk").count, 1)
        app.buttons["neoNav.composer.new"].tap()
        XCTAssertTrue(app.buttons["Files"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["New Bot"].exists)
    }

    @MainActor
    func testTasksOpenedFromQuickOpenKeepsItsComposerWithRoutinesPinned() {
        let app = launch(["-HERMES_NAV_PINS", "bots,routines", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES",
                          "-HERMES_OPEN_QUICK", "Tasks"])
        let tasks = app.buttons["Tasks"]
        XCTAssertTrue(tasks.waitForExistence(timeout: 30))
        tasks.tap()
        XCTAssertTrue(app.staticTexts["tasks.header"].waitForExistence(timeout: 15))
        let field = app.textFields["neoNav.searchOrAsk"]
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        XCTAssertEqual(app.textFields.matching(identifier: "neoNav.searchOrAsk").count, 1)
        XCTAssertTrue(app.buttons["neoNav.slot2"].label.hasPrefix("Routines"))
        field.tap()
        field.typeText("unmatched task query")
        XCTAssertTrue(app.staticTexts["No tasks match your search."].waitForExistence(timeout: 15))
        XCTAssertTrue(app.buttons["Send"].isEnabled)
    }

    @MainActor
    func testHomeScrollMovesOnlyTheHomeIconBesideTheComposer() {
        let app = launch(["-HERMES_NAV_PINS", "bots", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let field = app.textFields["neoNav.searchOrAsk"]
        let add = app.buttons["neoNav.composer.new"]
        let expand = app.buttons["neoNav.expand"]
        let slots = (1...4).map { app.buttons["neoNav.slot\($0)"] }
        let bot = row("Hermes", in: app)
        XCTAssertTrue(bot.waitForExistence(timeout: 30))
        bot.tap()
        XCTAssertTrue(app.buttons["Bot Chat"].firstMatch.waitForExistence(timeout: 10))
        XCTAssertTrue(field.exists)
        for slot in slots {
            XCTAssertTrue(slot.exists)
            XCTAssertGreaterThanOrEqual(slot.frame.minY, field.frame.maxY)
        }
        XCTAssertFalse(expand.exists)
        let expandedFieldWidth = field.frame.width

        app.swipeUp(velocity: .fast)
        XCTAssertTrue(expand.waitForExistence(timeout: 5))
        XCTAssertTrue(expand.label.hasPrefix("Home"))
        XCTAssertLessThanOrEqual(expand.frame.maxX, add.frame.minX)
        XCTAssertTrue(expand.frame.minY < add.frame.maxY && expand.frame.maxY > add.frame.minY)
        XCTAssertLessThan(expand.frame.maxX, field.frame.minX)
        XCTAssertGreaterThan(field.frame.width, expandedFieldWidth)
        XCTAssertTrue(field.isHittable)
        for slot in slots { XCTAssertFalse(slot.exists) }
        XCTAssertFalse(app.buttons["Show Composer"].exists)
        attachComposerScreenshot("composer-home-collapsed")

        app.swipeDown(velocity: .fast)
        XCTAssertTrue(slots[0].waitForExistence(timeout: 5))
        for slot in slots {
            XCTAssertTrue(slot.exists)
            XCTAssertGreaterThanOrEqual(slot.frame.minY, field.frame.maxY)
        }
        XCTAssertFalse(expand.exists)
        XCTAssertTrue(field.isHittable)
        XCTAssertEqual(field.frame.width, expandedFieldWidth, accuracy: 1)
    }

    @MainActor
    func testHomeLastRowScrollsAboveTheFloatingComposer() {
        let app = launch(["-HERMES_NAV_PINS", "bots", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let bot = row("Hermes", in: app)
        let lastRow = app.buttons["Launch crew"]
        let field = app.textFields["neoNav.searchOrAsk"]
        XCTAssertTrue(bot.waitForExistence(timeout: 30))
        bot.tap()
        XCTAssertTrue(app.buttons["Bot Chat"].firstMatch.waitForExistence(timeout: 10))

        for _ in 0..<4 {
            if lastRow.isHittable, lastRow.frame.maxY < field.frame.minY { break }
            app.swipeUp(velocity: .fast)
        }

        XCTAssertTrue(lastRow.isHittable)
        XCTAssertTrue(field.isHittable)
        XCTAssertLessThan(lastRow.frame.maxY, field.frame.minY)
    }

    @MainActor
    func testNavigationCollapsesAndExpandsWhenScrollingTheChatList() {
        for appearance in ["light", "dark"] {
            let app = launch(["-HERMES_INBOX_SHOW", "all", "-HERMES_NAV_PINS", "chats", "-HERMES_NAV_HINT", "NO",
                              "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES",
                              "-appearance", appearance])
            let field = app.textFields["neoNav.searchOrAsk"]
            XCTAssertTrue(field.waitForExistence(timeout: 30))
            XCTAssertTrue(row("Swift 6 migration plan", in: app).waitForExistence(timeout: 30))
            let slot = app.buttons["neoNav.slot1"]
            let expand = app.buttons["neoNav.expand"]
            let hideKeyboard = app.buttons["neoNav.searchOrAsk.hideKeyboard"]
            field.tap()
            XCTAssertTrue(hideKeyboard.waitForExistence(timeout: 5))
            let upper = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.25))
            let lower = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.52))
            lower.press(forDuration: 0, thenDragTo: upper, withVelocity: .fast, thenHoldForDuration: 0)
            XCTAssertTrue(expand.waitForExistence(timeout: 5))
            XCTAssertTrue(expand.label.contains("Chats"))
            XCTAssertFalse(slot.exists)
            XCTAssertFalse(hideKeyboard.exists)
            XCTAssertTrue(field.exists)
            XCTAssertTrue(field.isHittable)
            XCTAssertLessThanOrEqual(expand.frame.maxX, app.buttons["neoNav.composer.new"].frame.minX)
            attachComposerScreenshot("composer-collapsed-\(appearance)")

            expand.tap()
            XCTAssertTrue(slot.waitForExistence(timeout: 5))
            XCTAssertFalse(expand.exists)
            XCTAssertFalse(hideKeyboard.exists)
            app.swipeDown(velocity: .fast)
            app.swipeUp(velocity: .fast)
            XCTAssertTrue(expand.waitForExistence(timeout: 5))
            app.swipeDown(velocity: .fast)
            XCTAssertTrue(slot.waitForExistence(timeout: 5))
            XCTAssertFalse(expand.exists)
            app.terminate()
        }
    }

    @MainActor
    private func attachComposerScreenshot(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    @MainActor
    private func pill(_ filter: String, in app: XCUIApplication) -> XCUIElement {
        app.buttons["inbox.pills.\(filter)"].firstMatch
    }

    /// Pins a side to slot 1 from its long-press row, which also brings the list to that side.
    @MainActor
    private func pin(_ side: String, in app: XCUIApplication, expectsFilters: Bool = true) {
        let slot = app.buttons["neoNav.slot1"].firstMatch
        XCTAssertTrue(slot.waitForExistence(timeout: 10))
        slot.press(forDuration: 1.2)
        let option = app.buttons["neoNav.option.\(side)"].firstMatch
        XCTAssertTrue(option.waitForExistence(timeout: 5), "slot 1's row did not open")
        option.tap()
        if expectsFilters {
            XCTAssertTrue(app.buttons[side == "bots" ? "inbox.pills.markRead" : "sidebar.header"].waitForExistence(timeout: 15),
                          "the list did not turn to \(side)")
        }
    }

    @MainActor
    private func launch(_ arguments: [String]) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = [
            "-HERMES_BOOTSTRAP_URL", mock.gateway.absoluteString, "-HERMES_BOOTSTRAP_KEY", mock.key,
            "-HERMES_BOOTSTRAP_BACKEND", mock.backend.absoluteString,
            "-HERMES_RESET_INBOX", "YES", "-HERMES_TIPS", "hide", "-HERMES_WHATS_NEW", "NO",
        ] + arguments
        app.launch()
        return app
    }
    @MainActor
    private func row(_ title: String, in app: XCUIApplication) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", title)).firstMatch
    }
    @MainActor
    private func eventually(timeout: TimeInterval, _ check: @escaping @MainActor () async throws -> Bool) async throws {
        let deadline = Date.now.addingTimeInterval(timeout)
        while Date.now < deadline {
            if try await check() { return }
            try await Task.sleep(for: .milliseconds(500))
        }
        XCTFail("still not true after \(Int(timeout)) s")
    }
}
