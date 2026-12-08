import XCTest

final class NeoGatewaySwitcherUITests: XCTestCase {
    private let first = "Hermes"

    @MainActor
    func testGatewayHeadingSharesTheToolbarWithSettings() throws {
        try XCTSkipIf(UIDevice.current.userInterfaceIdiom == .pad, "iPad keeps the gateway in the sidebar header")
        let app = launch()
        let settings = app.buttons["Settings"].firstMatch
        let heading = app.navigationBars.staticTexts[first].firstMatch
        XCTAssertTrue(settings.waitForExistence(timeout: 15), "no Settings button in the root toolbar")
        XCTAssertTrue(heading.waitForExistence(timeout: 5), "no gateway heading")
        // The gateway identifies the workspace, not the page's content. Its heading belongs
        // beside the toolbar controls rather than in a second, large-title row below them.
        XCTAssertLessThanOrEqual(heading.frame.midY, settings.frame.maxY, "the gateway heading crowds the list below the toolbar")
        XCTAssertTrue(app.buttons["sidebar.gatewayMenu"].firstMatch.isHittable, "the compact heading lost its gateway switcher")
        attach("compact-gateway-heading")
    }

    private func setting(_ key: String, _ fallback: String) -> String {
        (Bundle(for: NeoGatewaySwitcherUITests.self).object(forInfoDictionaryKey: key) as? String).flatMap { $0.isEmpty ? nil : $0 } ?? fallback
    }

    @MainActor
    private func attach(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    @MainActor
    private func launch() -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = [
            "-HERMES_BOOTSTRAP_URL", setting("HermesMockGateway", "http://127.0.0.1:18642"),
            "-HERMES_BOOTSTRAP_KEY", "dev-key-0123456789abcdef",
            "-HERMES_TIPS", "hide", "-HERMES_WHATS_NEW", "NO", "-push.primeDeclines", "2",
        ]
        app.launch()
        return app
    }
}
