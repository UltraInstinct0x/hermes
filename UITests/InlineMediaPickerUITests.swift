import XCTest

final class InlineMediaPickerUITests: XCTestCase {
    // Seed the simulator library with an image using `xcrun simctl addmedia` before running.
    @MainActor
    func testPhotosStaySelectedWhenTheTrayExpands() {
        let app = launch()
        open("Photos", in: app)

        let grabber = app.buttons["inlineMediaGrabber"]
        XCTAssertTrue(grabber.waitForExistence(timeout: 5))
        let systemPhotos = app.buttons["Open system Photos"]
        XCTAssertTrue(systemPhotos.exists)
        XCTAssertGreaterThanOrEqual(systemPhotos.frame.width, 44)
        XCTAssertGreaterThanOrEqual(systemPhotos.frame.height, 44)
        let privacyNotice = app.buttons["OK"]
        if privacyNotice.waitForExistence(timeout: 3) { privacyNotice.tap() }
        let thumbnail = app.cells.firstMatch
        if thumbnail.waitForExistence(timeout: 3) {
            thumbnail.tap()
        } else {
            // The inline picker can render in a system process with no cells in this app's tree.
            let firstColumn = app.coordinate(withNormalizedOffset: CGVector(dx: 0.17, dy: 0))
            firstColumn.withOffset(CGVector(dx: 0, dy: grabber.frame.maxY + 44)).tap()
        }

        let add = app.buttons["Add 1 photo"]
        XCTAssertTrue(add.waitForExistence(timeout: 5), "Seed the simulator with a photo before running")
        attach("photos-inline")
        drag(grabber, by: -100)
        expect(grabber, label: "Collapse picker")
        XCTAssertTrue(add.exists)
        attach("photos-expanded")
        add.tap()

        XCTAssertTrue(app.buttons["Remove image 1"].waitForExistence(timeout: 10))
        XCTAssertFalse(grabber.exists)
    }

    @MainActor
    func testCameraPlaceholderExpandsAndCollapses() {
        let app = launch()
        open("Camera", in: app)

        let placeholder = app.staticTexts["inlineCameraUnavailable"]
        XCTAssertTrue(placeholder.waitForExistence(timeout: 5))
        XCTAssertFalse(app.buttons["Open system Camera"].isEnabled)
        XCTAssertFalse(app.buttons["Take picture"].isEnabled)
        let grabber = app.buttons["inlineMediaGrabber"]
        attach("camera-inline")
        drag(grabber, by: -100)
        expect(grabber, label: "Collapse picker")
        XCTAssertTrue(placeholder.exists)
        attach("camera-expanded")

        drag(grabber, by: 100)
        expect(grabber, label: "Expand picker")
        app.buttons["Close the camera"].tap()
        XCTAssertTrue(placeholder.waitForNonExistence(timeout: 5))
        XCTAssertTrue(app.buttons["Attach"].isHittable)
    }

    @MainActor
    private func drag(_ grabber: XCUIElement, by distance: CGFloat) {
        let start = grabber.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5))
        start.press(forDuration: 0.1, thenDragTo: start.withOffset(CGVector(dx: 0, dy: distance)))
    }

    @MainActor
    private func expect(_ element: XCUIElement, label: String) {
        let predicate = NSPredicate(format: "label == %@", label)
        XCTAssertEqual(XCTWaiter.wait(for: [XCTNSPredicateExpectation(predicate: predicate, object: element)], timeout: 5), .completed)
    }

    @MainActor
    private func open(_ name: String, in app: XCUIApplication) {
        let attach = app.buttons["Attach"]
        XCTAssertTrue(attach.waitForExistence(timeout: 30))
        attach.tap()
        let option = app.buttons[name]
        XCTAssertTrue(option.waitForExistence(timeout: 5))
        option.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
    }

    @MainActor
    private func launch() -> XCUIApplication {
        let bundle = Bundle(for: InlineMediaPickerUITests.self)
        func setting(_ key: String, _ fallback: String) -> String {
            (bundle.object(forInfoDictionaryKey: key) as? String).flatMap { $0.isEmpty ? nil : $0 } ?? fallback
        }
        let app = XCUIApplication()
        app.launchArguments = [
            "-HERMES_BOOTSTRAP_URL", setting("HermesMockGateway", "http://127.0.0.1:18642"),
            "-HERMES_BOOTSTRAP_KEY", "dev-key-0123456789abcdef",
            "-HERMES_BOOTSTRAP_BACKEND", setting("HermesMockBackend", "http://127.0.0.1:19119"),
            "-HERMES_TIPS", "hide", "-HERMES_WHATS_NEW", "NO", "-HERMES_PASTEBOARD", "none",
            "-push.primeDeclines", "2", "-welcome.checklist.hidden", "YES",
            "-HERMES_OPEN", "bot:default",
        ]
        app.launch()
        let notNow = app.buttons["Not Now"]
        if notNow.waitForExistence(timeout: 5) { notNow.tap() }
        return app
    }

    @MainActor
    private func attach(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
