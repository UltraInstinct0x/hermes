import XCTest

/// P2 hierarchy against the localhost mock: concise entry points, complete detail pages.
final class SettingsPolishUITests: XCTestCase {
    override func tearDown() async throws {
        try await setSource("live")
    }

    @MainActor
    func testRecoveredSourceKeepsItsDetailPageOpen() async throws {
        try await setSource("error")
        let app = launch(setup: true)
        let source = app.buttons["setup.source.mock-gateway.ops"]
        for _ in 0..<10 {
            if source.isHittable { break }
            app.swipeUp()
        }
        XCTAssertTrue(source.isHittable)
        source.tap()
        XCTAssertTrue(app.staticTexts["Couldn't check requests."].waitForExistence(timeout: 5))
        try await setSource("live")
        app.buttons["Check Again"].tap()
        XCTAssertTrue(app.staticTexts["Connected"].waitForExistence(timeout: 30))
        XCTAssertTrue(detailField("Gateway", value: "mock-gateway", in: app).exists)
        XCTAssertTrue(detailField("Profile", value: "ops", in: app).exists)
    }

    @MainActor
    func testSettingsLeadsWithActionsAndKeepsInventoryOnTheDestination() {
        let app = launch()
        let apps = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Apps and Tools'")).firstMatch
        XCTAssertTrue(apps.waitForExistence(timeout: 30))
        let attention = NSPredicate(format: "label CONTAINS 'need attention'")
        expectation(for: attention, evaluatedWith: apps)
        waitForExpectations(timeout: 30)
        XCTAssertFalse(apps.label.contains("MCP servers"))
        XCTAssertFalse(apps.label.contains("suggested"))

        let memory = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Memory'")).firstMatch
        expectation(for: NSPredicate(format: "label CONTAINS 'to review'"), evaluatedWith: memory)
        waitForExpectations(timeout: 15)
        XCTAssertFalse(memory.label.contains("notes"))
        apps.tap()
        XCTAssertTrue(app.navigationBars["Apps and Tools"].waitForExistence(timeout: 5))
    }

    @MainActor
    func testSetupGroupsHealthySourcesAndKeepsOfflineDetailsReachable() {
        let app = launch(setup: true)
        let connected = app.buttons["4 connected"]
        for _ in 0..<10 {
            if connected.isHittable { break }
            app.swipeUp()
        }
        XCTAssertTrue(connected.isHittable)
        let live = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "mock-gateway · default")).firstMatch
        XCTAssertFalse(live.exists)
        connected.tap()
        XCTAssertTrue(live.waitForExistence(timeout: 5))
        connected.tap()
        XCTAssertTrue(live.waitForNonExistence(timeout: 5))
        let offline = app.buttons["setup.source.mock-offline."]
        XCTAssertTrue(offline.exists)
        offline.tap()
        XCTAssertTrue(detailField("Gateway", value: "mock-offline", in: app).waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["Offline. Requests may be missing."].exists)
        XCTAssertTrue(app.buttons["Check Again"].exists)
    }

    @MainActor
    private func detailField(_ name: String, value: String, in app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(
            format: "(label CONTAINS %@ AND label CONTAINS %@) OR (label == %@ AND value == %@)",
            name, value, name, value
        )).firstMatch
    }

    @MainActor
    private func launch(setup: Bool = false) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = [
            "-HERMES_BOOTSTRAP_URL", "http://127.0.0.1:18642",
            "-HERMES_BOOTSTRAP_KEY", "dev-key-0123456789abcdef",
            "-HERMES_BOOTSTRAP_BACKEND", "http://127.0.0.1:19119",
            "-HERMES_OPEN", "settings", "-HERMES_PLUGINS_ASKED", "YES",
            "-HERMES_TIPS", "hide", "-HERMES_WHATS_NEW", "NO", "-push.primeDeclines", "2",
        ]
        if setup { app.launchArguments += ["-HERMES_SETTINGS_SETUP", "YES"] }
        app.launch()
        return app
    }

    private func setSource(_ state: String) async throws {
        let backend = URL(string: "http://127.0.0.1:19119")!
        let (data, _) = try await URLSession.shared.data(from: backend)
        let page = String(decoding: data, as: UTF8.self)
        guard let start = page.range(of: "__HERMES_SESSION_TOKEN__=\"")?.upperBound,
              let end = page[start...].firstIndex(of: "\"") else {
            throw URLError(.userAuthenticationRequired)
        }
        var request = URLRequest(url: URL(string: "http://127.0.0.1:19119/api/mock/ledger-source")!)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(String(page[start..<end]), forHTTPHeaderField: "X-Hermes-Session-Token")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["profile_id": "ops", "state": state])
        let (_, response) = try await URLSession.shared.data(for: request)
        XCTAssertEqual((response as? HTTPURLResponse)?.statusCode, 200)
    }
}
