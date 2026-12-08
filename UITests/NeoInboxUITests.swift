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

    /// Bots use the same menu without Show, keep their own choice and mark only their own chats.
    @MainActor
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
