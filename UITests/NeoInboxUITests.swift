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
    /// iPhone slot 1's pin is the list's side (docs/neo-interface.md, Bottom navigation). The Bots side
    /// is Home, which has no list filter, so the Chats filter must survive a trip there.
    @MainActor
    func testChatsFilterSurvivesATripToHome() async throws {
        let app = launch(["-HERMES_INBOX_SHOW", "all", "-HERMES_NAV_PINS", "chats", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let filter = app.descendants(matching: .any)["sidebar.header"]
        XCTAssertTrue(filter.waitForExistence(timeout: 30), "the Chats title menu did not show")
        XCTAssertEqual(filter.value as? String, "All")
        filter.tap()
        app.buttons["Running"].tap()
        XCTAssertEqual(filter.value as? String, "Running")

        pin("bots", in: app)
        XCTAssertTrue(reveal(row("Research Buddy", in: app), in: app))
        XCTAssertFalse(filter.exists, "Home has no list filter")

        pin("chats", in: app)
        XCTAssertEqual(filter.value as? String, "Running", "Chats kept their filter")
    }

    @MainActor
    func testHomeGatewayAndSettingsShareTheTopHeader() {
        let app = launch(["-HERMES_NAV_PINS", "bots", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let header = app.descendants(matching: .any)["neoHome.header"]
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
        let header = app.descendants(matching: .any)["sidebar.header"]
        let connection = app.descendants(matching: .any)["sidebar.connection"].firstMatch
        let chat = row("Swift 6 migration plan", in: app)
        XCTAssertTrue(chat.waitForExistence(timeout: 30))
        XCTAssertTrue(header.exists)
        XCTAssertTrue(connection.exists)
        let expandedY = connection.frame.minY

        let origin = app.coordinate(withNormalizedOffset: .zero)
        func blankConnectionArea() -> XCUICoordinate {
            origin.withOffset(CGVector(dx: 8, dy: connection.frame.midY - app.frame.minY))
        }

        blankConnectionArea().tap()
        XCTAssertTrue(header.waitForNonExistence(timeout: 5))
        XCTAssertGreaterThanOrEqual(expandedY - connection.frame.minY, 42,
                                    "Hiding the header should give its space back to the list")
        blankConnectionArea().tap()
        XCTAssertTrue(header.waitForExistence(timeout: 5))
        XCTAssertEqual(connection.frame.minY, expandedY, accuracy: 2)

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
        let filter = app.descendants(matching: .any)["sidebar.header"]
        let briefing = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Morning briefing' AND label CONTAINS 'You have 3 events today'")).firstMatch
        XCTAssertTrue(briefing.waitForExistence(timeout: 30))
        XCTAssertEqual(filter.label, "Filter chats")
        XCTAssertFalse(app.buttons["inbox.filter.unread"].exists)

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
        XCTAssertTrue(reveal(bot, in: app))

        let disclosure = app.buttons["neoHome.bot.sessions.researcher"]
        // The Bot's chats as Hermes lists them (webhook and subagent sessions are not chats), and New Chat.
        let recent = app.buttons["Release notes from the merged PRs"]
        let newChat = app.buttons["neoHome.newChat.researcher"]
        let chat = app.buttons["botChatTitle"]
        XCTAssertEqual(disclosure.label, "Show sessions for Research Buddy")
        XCTAssertFalse(recent.exists)
        disclosure.tap()
        XCTAssertTrue(reveal(recent, in: app, timeout: 15))
        XCTAssertTrue(newChat.exists)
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
            XCTAssertTrue(reveal(row("Research Buddy", in: app), in: app))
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
            let dictate = app.buttons["neoNav.searchOrAsk.dictate"]
            XCTAssertTrue(dictate.waitForExistence(timeout: 5))
            XCTAssertFalse(app.buttons["neoNav.searchOrAsk.hideKeyboard"].exists)
            field.typeText("Research")
            XCTAssertTrue(row("Research Buddy", in: app).exists)
            XCTAssertTrue(row("Ada", in: app).waitForNonExistence(timeout: 5))
            dismissComposerKeyboard(in: app)
            XCTAssertEqual(field.value as? String, "Research")
            if appearance == "light" {
                app.buttons["Send"].tap()
                let title = app.buttons["botChatTitle"]
                XCTAssertTrue(title.waitForExistence(timeout: 15))
                XCTAssertTrue(title.label.hasPrefix("Hermes"), "Send should open the default Bot, not the filtered Bot")
                XCTAssertTrue(app.descendants(matching: .any)["You: Research"].firstMatch.waitForExistence(timeout: 15))
                XCTAssertTrue(app.buttons["Dictate"].firstMatch.exists)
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
        XCTAssertTrue(row("Hermes", in: app).waitForExistence(timeout: 30))
        field.tap()
        field.typeText("marathon")
        dismissComposerKeyboard(in: app)
        send.tap()
        let stop = app.buttons["Stop"].firstMatch
        XCTAssertTrue(stop.waitForExistence(timeout: 15))

        app.navigationBars.buttons.element(boundBy: 0).tap()
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        field.tap()
        field.typeText("Queue this next")
        dismissComposerKeyboard(in: app)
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
        let filter = app.descendants(matching: .any)["sidebar.header"]
        XCTAssertTrue(field.waitForExistence(timeout: 30))
        XCTAssertTrue(filter.exists)
        field.tap()
        field.typeText(draft)
        dismissComposerKeyboard(in: app)
        XCTAssertTrue(hit.waitForExistence(timeout: 10))
        // The filter is the screen's title since #118, so it stays while search shows chat hits.
        pin("bots", in: app)
        XCTAssertEqual(field.placeholderValue, "Search or ask Hermes")
        XCTAssertEqual(field.value as? String, "Search or ask Hermes", "The Chats draft must not filter Bots")
        field.tap()
        field.typeText(draft)
        dismissComposerKeyboard(in: app)
        XCTAssertFalse(hit.exists)
        pin("chats", in: app, expectsFilters: false)
        XCTAssertEqual(field.value as? String, draft)
        XCTAssertTrue(hit.waitForExistence(timeout: 10), "Restoring an identical query must start chat search again")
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

        XCTAssertTrue(app.descendants(matching: .any)["neoHome.header"].waitForExistence(timeout: 30))
        expectComposer(on: "Home", slot: 1)
        for (slot, destination, header) in [(2, "Tasks", "tasks.header"), (3, "Library", "library.header"),
                                            (4, "Needs You", "needsYou.header")] {
            app.buttons["neoNav.slot\(slot)"].tap()
            XCTAssertTrue(app.descendants(matching: .any)[header].waitForExistence(timeout: 15))
            XCTAssertFalse(app.navigationBars[destination].exists)
            expectComposer(on: destination, slot: slot)
            if destination == "Tasks" {
                app.buttons["tasks.routines"].tap()
                let routines = app.descendants(matching: .any)["routines.header"]
                XCTAssertTrue(routines.waitForExistence(timeout: 15))
                expectComposer(on: "Tasks", slot: 2)
                app.buttons["routines.header.back"].tap()
                XCTAssertTrue(app.descendants(matching: .any)["tasks.header"].waitForExistence(timeout: 15))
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
            XCTAssertTrue(app.descendants(matching: .any)["\(option).header"].waitForExistence(timeout: 15))
            expectComposer(on: destination, slot: slot)
        }
    }

    @MainActor
    func testNewChatDoesNotReuseAnUnsentProjectDraft() {
        let app = launch(["-HERMES_NAV_PINS", "chats,projects", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let projects = app.buttons["neoNav.slot3"]
        XCTAssertTrue(projects.waitForExistence(timeout: 30))
        projects.tap()
        let project = row("Hermes App", in: app)
        XCTAssertTrue(project.waitForExistence(timeout: 15))
        project.tap()

        let field = app.textFields["neoNav.searchOrAsk"]
        XCTAssertTrue(field.waitForExistence(timeout: 15))
        field.tap()
        field.typeText("Unsent project draft")
        let add = app.buttons["neoNav.composer.new"]
        add.tap()
        let gatewayFile = app.buttons["File on Gateway…"]
        XCTAssertTrue(gatewayFile.waitForExistence(timeout: 5))
        gatewayFile.tap()
        let message = app.textViews["Message"]
        XCTAssertTrue(message.waitForExistence(timeout: 10))
        XCTAssertEqual(message.value as? String, "Unsent project draft @")
        app.navigationBars.buttons["Hermes App"].tap()

        let chats = app.buttons["neoNav.slot1"]
        XCTAssertTrue(chats.waitForExistence(timeout: 10))
        chats.tap()
        XCTAssertTrue(add.waitForExistence(timeout: 10))
        add.tap()
        XCTAssertTrue(gatewayFile.waitForExistence(timeout: 5))
        gatewayFile.tap()
        XCTAssertTrue(message.waitForExistence(timeout: 10))
        XCTAssertEqual(message.value as? String, "@")
    }

    @MainActor
    func testProjectComposerRunsReasoningAsACommand() {
        let app = launch(["-HERMES_NAV_PINS", "bots,projects", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let projects = app.buttons["neoNav.slot3"]
        XCTAssertTrue(projects.waitForExistence(timeout: 30))
        projects.tap()
        let project = row("Hermes App", in: app)
        XCTAssertTrue(project.waitForExistence(timeout: 15))
        project.tap()

        let field = app.textFields["neoNav.searchOrAsk"]
        XCTAssertTrue(field.waitForExistence(timeout: 15))
        field.tap()
        field.typeText("/reasoning high")
        app.buttons["neoNav.searchOrAsk.submit"].tap()
        XCTAssertTrue(app.staticTexts["Reasoning set to High"].waitForExistence(timeout: 10))
        XCTAssertFalse(app.descendants(matching: .any)["You: /reasoning high"].firstMatch.exists)
    }

    @MainActor
    func testProjectComposerClearsTextAfterHandingItToTheChat() {
        let app = launch(["-HERMES_NAV_PINS", "bots,projects", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let projects = app.buttons["neoNav.slot3"]
        XCTAssertTrue(projects.waitForExistence(timeout: 30))
        projects.tap()
        let project = row("Hermes App", in: app)
        XCTAssertTrue(project.waitForExistence(timeout: 15))
        project.tap()

        let field = app.textFields["neoNav.searchOrAsk"]
        XCTAssertTrue(field.waitForExistence(timeout: 15))
        let prompt = "Project attachment handoff"
        field.tap()
        field.typeText(prompt)
        app.buttons["neoNav.composer.new"].tap()
        let gatewayFile = app.buttons["File on Gateway…"]
        XCTAssertTrue(gatewayFile.waitForExistence(timeout: 5))
        gatewayFile.tap()

        let message = app.textViews["Message"]
        XCTAssertTrue(message.waitForExistence(timeout: 10))
        XCTAssertEqual(message.value as? String, prompt + " @")
        message.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 2))
        app.buttons["Send"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["You: \(prompt)"].firstMatch.waitForExistence(timeout: 10))
        app.navigationBars.buttons["Hermes App"].tap()
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        XCTAssertEqual(field.value as? String, field.placeholderValue)
    }

    @MainActor
    func testNamedNewChatStaysUnderTheOpenProject() {
        let app = launch(["-HERMES_NAV_PINS", "bots,projects", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let projects = app.buttons["neoNav.slot3"]
        XCTAssertTrue(projects.waitForExistence(timeout: 30))
        projects.tap()
        let project = row("Hermes App", in: app)
        XCTAssertTrue(project.waitForExistence(timeout: 15))
        project.tap()

        let field = app.textFields["neoNav.searchOrAsk"]
        XCTAssertTrue(field.waitForExistence(timeout: 15))
        field.tap()
        field.typeText("/new Project notes")
        app.buttons["neoNav.searchOrAsk.submit"].tap()

        let message = app.textViews["Message"]
        XCTAssertTrue(message.waitForExistence(timeout: 10))
        let back = app.navigationBars.buttons["Hermes App"]
        XCTAssertTrue(back.waitForExistence(timeout: 5))
        message.tap()
        message.typeText("Draft the project notes")
        app.buttons["Send"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["You: Draft the project notes"].firstMatch.waitForExistence(timeout: 10))
        back.tap()
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        XCTAssertTrue(row("Board", in: app).exists)
    }

    @MainActor
    func testGlobalComposerStartsAChatInsideTheOpenProject() {
        let app = launch(["-HERMES_NAV_PINS", "bots,projects", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES"])
        let projects = app.buttons["neoNav.slot3"]
        XCTAssertTrue(projects.waitForExistence(timeout: 30))
        projects.tap()
        let project = row("Hermes App", in: app)
        XCTAssertTrue(project.waitForExistence(timeout: 15))
        project.tap()

        let field = app.textFields["neoNav.searchOrAsk"]
        XCTAssertTrue(field.waitForExistence(timeout: 15))
        // The model and the project's reasoning effort sit in + (#116).
        app.buttons["neoNav.composer.new"].tap()
        // Menu items drop their identifiers, so these go by label.
        let model = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Model: '")).firstMatch
        XCTAssertTrue(model.waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Think: '")).firstMatch.exists)
        model.tap()
        let gatewayDefault = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Gateway default'")).firstMatch
        XCTAssertTrue(gatewayDefault.waitForExistence(timeout: 10))
        gatewayDefault.tap()

        let message = "Project Composer routing check"
        field.tap()
        field.typeText(message)
        app.buttons["neoNav.searchOrAsk.submit"].tap()
        let sent = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", "You: \(message)")).firstMatch
        XCTAssertTrue(sent.waitForExistence(timeout: 20))
        let back = app.navigationBars.buttons["Hermes App"]
        XCTAssertTrue(back.waitForExistence(timeout: 5))
        back.tap()
        XCTAssertTrue(field.waitForExistence(timeout: 10))
        XCTAssertTrue(row("Board", in: app).exists)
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
        XCTAssertTrue(app.descendants(matching: .any)["skills.header"].waitForExistence(timeout: 15))
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        XCTAssertEqual(app.textFields.matching(identifier: "neoNav.searchOrAsk").count, 1)
        let arxiv = app.switches["skills.switch.arxiv"]
        field.tap()
        field.typeText("arxiv")
        XCTAssertTrue(arxiv.waitForExistence(timeout: 10))
        app.buttons["neoNav.searchOrAsk.clear"].tap()
        field.typeText("not a matching skill")
        XCTAssertTrue(arxiv.waitForNonExistence(timeout: 5))
        dismissComposerKeyboard(in: app)

        app.buttons["skills.header.back"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["projects.header"].waitForExistence(timeout: 15))
        app.buttons["neoNav.slot1"].tap()
        XCTAssertTrue(gateway.waitForExistence(timeout: 10))
        gateway.tap()
        app.buttons["Skills"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["skills.header"].waitForExistence(timeout: 15))
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        XCTAssertEqual(field.value as? String, "not a matching skill")

        app.buttons["neoNav.slot3"].tap()
        XCTAssertTrue(app.descendants(matching: .any)["projects.header"].waitForExistence(timeout: 15))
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
        XCTAssertTrue(app.descendants(matching: .any)["tasks.header"].waitForExistence(timeout: 15))
        let field = app.textFields["neoNav.searchOrAsk"]
        XCTAssertTrue(field.waitForExistence(timeout: 5))
        XCTAssertEqual(app.textFields.matching(identifier: "neoNav.searchOrAsk").count, 1)
        XCTAssertTrue(app.buttons["neoNav.slot2"].label.hasPrefix("Routines"))
        field.tap()
        field.typeText("unmatched task query")
        XCTAssertTrue(app.staticTexts["No tasks match your search."].waitForExistence(timeout: 15))
        XCTAssertTrue(app.buttons["neoNav.searchOrAsk.submit"].firstMatch.isEnabled)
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
        XCTAssertTrue(reveal(bot, in: app))
        // Home lists a Bot's chats under its disclosure (tapping the row opens Bot Chat), which makes the list long.
        let sessions = app.buttons["neoHome.bot.sessions.default"]
        XCTAssertTrue(reveal(sessions, in: app))
        sessions.tap()
        XCTAssertTrue(app.buttons["Launch crew"].waitForExistence(timeout: 15))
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
        XCTAssertEqual(expand.frame.midY, add.frame.midY, accuracy: 1)
        XCTAssertEqual(expand.frame.height, add.frame.height + 6, accuracy: 1)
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
        XCTAssertTrue(reveal(bot, in: app))
        // Home lists a Bot's chats under its disclosure (tapping the row opens Bot Chat), which makes the list long.
        let sessions = app.buttons["neoHome.bot.sessions.default"]
        XCTAssertTrue(reveal(sessions, in: app))
        sessions.tap()
        XCTAssertTrue(app.buttons["Launch crew"].waitForExistence(timeout: 15))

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
            let dictate = app.buttons["neoNav.searchOrAsk.dictate"]
            field.tap()
            XCTAssertTrue(dictate.waitForExistence(timeout: 5))
            dismissComposerKeyboard(in: app)
            app.swipeUp(velocity: .fast)
            XCTAssertTrue(expand.waitForExistence(timeout: 5))
            XCTAssertTrue(expand.label.contains("Chats"))
            XCTAssertFalse(slot.exists)
            XCTAssertFalse(dictate.exists)
            XCTAssertTrue(field.exists)
            XCTAssertTrue(field.isHittable)
            XCTAssertLessThanOrEqual(expand.frame.maxX, app.buttons["neoNav.composer.new"].frame.minX)
            attachComposerScreenshot("composer-collapsed-\(appearance)")

            expand.tap()
            XCTAssertTrue(slot.waitForExistence(timeout: 5))
            XCTAssertFalse(expand.exists)
            XCTAssertFalse(dictate.exists)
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
    func testGlobalComposerSendsTypedAndDictatedWordsTogether() async throws {
        let clips = try XCTUnwrap(Bundle(for: Self.self).object(forInfoDictionaryKey: "HermesVoiceClips") as? String)
        let app = launch(["-HERMES_INBOX_SHOW", "all", "-HERMES_NAV_PINS", "chats", "-HERMES_NAV_HINT", "NO",
                          "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES",
                          "-HERMES_VOICE_INPUT", "\(clips)/weekly.m4a@0.4"])
        let field = app.textFields["neoNav.searchOrAsk"]
        XCTAssertTrue(field.waitForExistence(timeout: 30))
        field.tap()
        field.typeText("Dictation test:")
        app.buttons["neoNav.searchOrAsk.dictate"].tap()
        let done = app.buttons["Done"]
        try await eventually(timeout: 10) { done.exists && done.isEnabled }
        // The scripted clip takes less than three seconds, starting 0.4 s after listening.
        try await Task.sleep(for: .seconds(4))
        XCTAssertTrue(done.exists)

        app.buttons["neoNav.searchOrAsk.submit"].tap()
        let sent = app.descendants(matching: .any).matching(NSPredicate(
            format: "label == %@", "You: Dictation test: Delete them, but keep the weekly ones."
        )).firstMatch
        XCTAssertTrue(sent.waitForExistence(timeout: 15))
    }

    @MainActor
    private func dismissComposerKeyboard(in app: XCUIApplication) {
        let keyboard = app.keyboards.firstMatch
        XCTAssertTrue(keyboard.waitForExistence(timeout: 5))
        let aboveKeyboard = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.34))
        let belowKeyboard = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.90))
        aboveKeyboard.press(forDuration: 0, thenDragTo: belowKeyboard, withVelocity: .default, thenHoldForDuration: 0)
        XCTAssertTrue(keyboard.waitForNonExistence(timeout: 5))
    }

    @MainActor
    private func attachComposerScreenshot(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    /// Pins a side to slot 1 from its long-press row, which also brings the list to that side.
    @MainActor
    private func pin(_ side: String, in app: XCUIApplication, expectsFilters: Bool = true) {
        let slot = app.buttons["neoNav.slot1"].firstMatch
        // A scrolled list collapses the bar to one button; it opens the slots again.
        let expand = app.buttons["neoNav.expand"].firstMatch
        if !slot.waitForExistence(timeout: 3), expand.exists { expand.tap() }
        XCTAssertTrue(slot.waitForExistence(timeout: 10))
        slot.press(forDuration: 1.2)
        let option = app.buttons["neoNav.option.\(side)"].firstMatch
        XCTAssertTrue(option.waitForExistence(timeout: 5), "slot 1's row did not open")
        option.tap()
        if side == "bots" {
            // On iPhone the Bots side is Home (#86); the Bots list and its filter menu are the iPad sidebar's.
            XCTAssertTrue(app.descendants(matching: .any)["neoHome.header"].waitForExistence(timeout: 15),
                          "slot 1 did not turn to Home")
        } else if expectsFilters {
            XCTAssertTrue(app.descendants(matching: .any)["sidebar.header"].waitForExistence(timeout: 15),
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

    /// Home lists its rows lazily: on a fresh install its attention cards push the Bots below the
    /// fold, so a row exists only once it is scrolled into view.
    @MainActor
    @discardableResult
    private func reveal(_ element: XCUIElement, in app: XCUIApplication, timeout: TimeInterval = 30) -> Bool {
        if element.waitForExistence(timeout: min(timeout, 8)) { return true }
        for _ in 0..<8 where !element.exists {
            app.swipeUp(velocity: .slow)
            if element.waitForExistence(timeout: 2) { return true }
        }
        return element.waitForExistence(timeout: 2)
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
