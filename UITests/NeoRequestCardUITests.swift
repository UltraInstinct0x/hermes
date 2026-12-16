import XCTest

/// Needs You and request cards against the mock with Hermes's session authority, which native
/// prompts and the request ledger need:
/// `python3 -I Tools/mock-hermes/backend.py --port 19119 --gateway-port 18642 --hermes-version 0.23.4 --session-authority`.
/// Fixtures that say "older" still ask with server requests there.
final class NeoRequestCardUITests: XCTestCase {
    override func setUp() {
        continueAfterFailure = false
    }

    @MainActor
    func testOpeningARequestLinkDismissesSettingsAndShowsNeedsYou() async throws {
        let app = try await launch(["-HERMES_OPEN", "settings"])
        let settings = app.navigationBars["Settings"]
        XCTAssertTrue(settings.waitForExistence(timeout: 10))

        app.open(try XCTUnwrap(URL(string: "hermesneo://requests")))

        XCTAssertTrue(settings.waitForNonExistence(timeout: 10))
        XCTAssertTrue(app.descendants(matching: .any)["needsYou.header"].waitForExistence(timeout: 10))
    }

    /// A chat that won't resume keeps its source unchecked; the note names the source and the count,
    /// and clears on Check Again once the chat opens (docs/neo-requests.md, Needs You).
    @MainActor
    func testCoverageNoteNamesTheSourceWhoseChatsCouldNotBeChecked() async throws {
        let unreadable = try await mock("ledger-source", ["profile_id": "default", "unreadable_chats": 1])
        XCTAssertEqual(unreadable, 200)
        for appearance in ["light", "dark"] {
            let app = try await launch(["-appearance", appearance])
            app.open(try XCTUnwrap(URL(string: "hermesneo://requests")))
            XCTAssertTrue(app.descendants(matching: .any)["needsYou.header"].waitForExistence(timeout: 20))
            let note = app.descendants(matching: .any)["needsYou.uncheckedSources"].firstMatch
            XCTAssertTrue(note.waitForExistence(timeout: 60))
            XCTAssertTrue(note.label.contains("mock-gateway · default: 1 chat couldn't be checked"), note.label)
            XCTAssertFalse(note.label.contains("Couldn't check some request sources"))
            XCTAssertFalse(app.descendants(matching: .any)["needsYou.caughtUp"].exists)
            attachScreenshot("needs-you-unchecked-chat-\(appearance)")
            app.terminate()
        }
        let app = try await launch([])
        app.open(try XCTUnwrap(URL(string: "hermesneo://requests")))
        let note = app.descendants(matching: .any)["needsYou.uncheckedSources"].firstMatch
        XCTAssertTrue(note.waitForExistence(timeout: 60))
        let readable = try await mock("ledger-source", ["profile_id": "default", "unreadable_chats": 0])
        XCTAssertEqual(readable, 200)
        note.tap()
        XCTAssertTrue(note.waitForNonExistence(timeout: 60), "Check Again should clear the note once every chat opens")
    }

    @MainActor
    func testHubMovesAnAnsweredQuestionIntoEarlierAndKeepsTheOtherRequestPending() async throws {
        _ = try await seedNeedsYouRequests([
            ("writer", "Release question", "clarify dose"), ("ops", "Build approval", "approve"),
        ])
        let app = try await launch(["-HERMES_OPEN", "bots"])
        let hub = needsYouHub(in: app)
        if !hub.isHittable {
            let back = app.navigationBars.buttons.element(boundBy: 0)
            XCTAssertTrue(back.waitForExistence(timeout: 10))
            back.tap()
        }
        XCTAssertTrue(hub.waitForExistence(timeout: 25))
        hub.tap()
        XCTAssertTrue(app.descendants(matching: .any)["needsYou.header"].waitForExistence(timeout: 10))
        let approval = app.buttons.matching(NSPredicate(format: "identifier == 'needsYou.expand' AND label CONTAINS[c] 'Approval'")).firstMatch
        let question = app.buttons.matching(NSPredicate(format: "identifier == 'needsYou.expand' AND label CONTAINS[c] 'Question'")).firstMatch
        // The newest request opens on its own; the other one stays collapsed behind needsYou.expand.
        let pendingQuestion = app.descendants(matching: .any).matching(NSPredicate(
            format: "identifier == 'needsYou.request' AND label == 'Release question'")).firstMatch
        XCTAssertTrue(approval.waitForExistence(timeout: 25))
        XCTAssertTrue(pendingQuestion.waitForExistence(timeout: 25))
        // Open the question unless it already opened on its own (a second tap would close it).
        if question.exists, question.value as? String != "Expanded" { question.tap() }
        let choice = app.buttons.matching(NSPredicate(format: "identifier == 'needsYou.choice' AND label BEGINSWITH '1 with breakfast'")).firstMatch
        XCTAssertTrue(choice.waitForExistence(timeout: 25))
        if !choice.isHittable { app.swipeUp() }
        choice.tap()
        XCTAssertTrue(pendingQuestion.waitForNonExistence(timeout: 25))
        XCTAssertFalse(choice.exists)
        XCTAssertTrue(approval.exists)
        let settled = app.descendants(matching: .any)["needsYou.settled"].firstMatch
        for _ in 0..<4 where !settled.isHittable { app.swipeUp() }
        XCTAssertTrue(app.staticTexts["Earlier"].firstMatch.exists)
        XCTAssertTrue(app.staticTexts["Today"].waitForExistence(timeout: 10))
        XCTAssertTrue(settled.waitForExistence(timeout: 10))
        XCTAssertTrue(settled.buttons.matching(NSPredicate(format: "label CONTAINS 'Release question'")).firstMatch.exists)
        XCTAssertFalse(settled.buttons["needsYou.expand"].exists)
    }

    @MainActor
    func testBoardDetailFailureKeepsOtherQuestionsAndCheckAgainRecovers() async throws {
        addTeardownBlock { @MainActor [self] in
            _ = try await mock("fail", [:])
            _ = try await mock("kanban/reset", [:])
        }
        let reset = try await mock("kanban/reset", [:])
        XCTAssertEqual(reset, 200)
        let blocked = try await mock("kanban/act", ["card": "t_2b6d8c3e", "action": "needs_input",
                                                    "reason": "Which device should we show?"])
        XCTAssertEqual(blocked, 200)
        let failure = try await mock("fail", ["status": 500, "path": "/api/plugins/kanban/tasks/t_2b6d8c3e"])
        XCTAssertEqual(failure, 200)

        let app = try await launch([])
        app.open(try XCTUnwrap(URL(string: "hermesneo://requests")))
        let note = app.descendants(matching: .any)["needsYou.unreadBoards"].firstMatch
        XCTAssertTrue(note.waitForExistence(timeout: 60))
        let video = app.buttons.matching(NSPredicate(format: "identifier == 'needsYou.boardExpand' AND label CONTAINS 'Record the 1.3 preview video'")).firstMatch
        let listing = app.buttons.matching(NSPredicate(format: "identifier == 'needsYou.boardExpand' AND label CONTAINS 'Write the App Store listing'")).firstMatch
        XCTAssertTrue(listing.waitForExistence(timeout: 10))
        XCTAssertFalse(video.exists)
        XCTAssertFalse(app.buttons.matching(NSPredicate(format: "identifier == 'needsYou.boardExpand' AND label CONTAINS 'Migrate settings to SwiftData'")).firstMatch.exists)

        let restored = try await mock("fail", [:])
        XCTAssertEqual(restored, 200)
        note.tap()
        XCTAssertTrue(note.waitForNonExistence(timeout: 30))
        XCTAssertTrue(video.waitForExistence(timeout: 10))
        XCTAssertTrue(listing.exists)
    }

    @MainActor
    func testBotChatStillShowsCardsWhenWorkflowReadFails() async throws {
        addTeardownBlock { @MainActor [self] in _ = try await mock("fail", [:]) }
        let failed = try await mock("fail", ["status": 500, "path": "/api/plugins/kanban/workflow"])
        XCTAssertEqual(failed, 200)
        let app = try await launch(["-HERMES_OPEN", "bot:writer"])
        let cards = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Cards,'")).firstMatch
        XCTAssertTrue(cards.waitForExistence(timeout: 30))
        XCTAssertFalse(app.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", "Couldn't load cards")).firstMatch.exists)
    }

    /// A Board card blocked on a question is a Needs You request: Reply and Continue adds the
    /// answer as a comment and moves the card to Ready (docs/neo-requests.md, Board questions).
    @MainActor
    func testAnsweringABoardCardCommentsAndMovesItToReady() async throws {
        for (appearance, answer) in [("light", "Developer Tools"), ("dark", "Productivity")] {
            let blocked = try await mock("kanban/act", ["card": "t_8f31c4e8", "action": "needs_input",
                                                        "reason": "Which App Store category: Developer Tools or Productivity?"])
            XCTAssertEqual(blocked, 200)
            let app = try await launch(["-appearance", appearance])
            app.open(try XCTUnwrap(URL(string: "hermesneo://requests")))
            XCTAssertTrue(app.descendants(matching: .any)["needsYou.header"].waitForExistence(timeout: 20))
            let expand = app.buttons.matching(NSPredicate(format: "identifier == 'needsYou.boardExpand' AND label CONTAINS 'Write the App Store listing'")).firstMatch
            XCTAssertTrue(expand.waitForExistence(timeout: 60))
            XCTAssertTrue(expand.label.contains("Which App Store category"), expand.label)
            XCTAssertFalse(app.descendants(matching: .any)["needsYou.caughtUp"].exists)
            // Answer points the Composer at the card; the typed words are the answer.
            let answerButton = app.buttons["needsYou.answer"].firstMatch
            if !answerButton.waitForExistence(timeout: 5) { expand.tap() }
            XCTAssertTrue(answerButton.waitForExistence(timeout: 10))
            if !answerButton.isHittable { app.swipeUp() }
            answerButton.tap()
            XCTAssertTrue(app.descendants(matching: .any)["askStrip"].firstMatch.waitForExistence(timeout: 5))
            let field = app.textFields["neoNav.searchOrAsk"].firstMatch
            XCTAssertTrue(field.waitForExistence(timeout: 10))
            field.tap()
            field.typeText(answer)
            attachScreenshot("needs-you-board-card-\(appearance)")
            let reply = app.buttons["neoNav.searchOrAsk.submit"].firstMatch
            XCTAssertTrue(reply.waitForExistence(timeout: 5))
            reply.tap()
            XCTAssertTrue(expand.waitForNonExistence(timeout: 30))
            let receipt = app.descendants(matching: .any)["needsYou.boardReceipt"].firstMatch
            for _ in 0..<4 where !receipt.isHittable { app.swipeUp() }
            XCTAssertTrue(receipt.waitForExistence(timeout: 10))
            XCTAssertTrue(app.staticTexts["Today"].exists)
            XCTAssertTrue(receipt.staticTexts["You answered: \(answer)"].exists)
            XCTAssertTrue(receipt.staticTexts["Answer sent. The card is back in Ready."].exists)
            attachScreenshot("needs-you-board-receipt-\(appearance)")

            let card = try await kanbanCard("t_8f31c4e8", board: "hermes-app")
            let task = try XCTUnwrap(card["task"] as? [String: Any])
            XCTAssertNotEqual(task["status"] as? String, "blocked", "the answer should unblock the card")
            let comments = try XCTUnwrap(card["comments"] as? [[String: Any]])
            XCTAssertEqual(comments.filter { $0["body"] as? String == answer && $0["author"] as? String == "dashboard" }.count, 1,
                           "the answer is one comment by the dashboard")
            app.terminate()
        }
    }

    /// `GET /api/plugins/kanban/tasks/<id>` on the mock backend: the card, its comments and events.
    private func kanbanCard(_ id: String, board: String) async throws -> [String: Any] {
        let (backend, token) = try await mockBackend()
        var components = try XCTUnwrap(URLComponents(url: backend.appending(path: "api/plugins/kanban/tasks/\(id)"),
                                                     resolvingAgainstBaseURL: false))
        components.queryItems = [URLQueryItem(name: "board", value: board)]
        var request = URLRequest(url: try XCTUnwrap(components.url))
        request.setValue(token, forHTTPHeaderField: "X-Hermes-Session-Token")
        let (data, _) = try await URLSession.shared.data(for: request)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    @MainActor
    func testAnsweringInBotChatKeepsAReceiptWithoutOpeningTheHubFirst() async throws {
        // "older": a server-request clarify, which the ledger lists under the Bot's profile.
        let app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE",
                                    "clarify dose older", "-HERMES_SEND_HERE_AFTER", "4"])
        let request = app.descendants(matching: .any)["requestCard"].firstMatch
        XCTAssertTrue(request.waitForExistence(timeout: 60))
        let ledger = try await federatedLedger()
        XCTAssertTrue(ledger["open"]?.contains { $0["profile_id"] as? String == "researcher" } == true)
        try type(app, "With lunch")
        app.buttons["Send answer"].tap()
        XCTAssertTrue(request.waitForNonExistence(timeout: 15))

        let hub = needsYouHub(in: app)
        if !hub.isHittable { app.navigationBars.buttons.element(boundBy: 0).tap() }
        XCTAssertTrue(hub.waitForExistence(timeout: 25))
        hub.tap()
        let settled = app.descendants(matching: .any)["needsYou.settled"].firstMatch
        XCTAssertTrue(settled.staticTexts["Answer sent from this device"].waitForExistence(timeout: 25))
        XCTAssertFalse(settled.buttons["needsYou.expand"].exists)
    }

    @MainActor
    func testHubShowsAGroupWithAnApprovalAndOpensIt() async throws {
        let app = try await launch(["-HERMES_OPEN", "bots"])
        let hub = needsYouHub(in: app)
        if !hub.isHittable { app.navigationBars.buttons.element(boundBy: 0).tap() }
        let group = app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Launch crew'")).firstMatch
        XCTAssertTrue(group.waitForExistence(timeout: 25))
        group.tap()
        try type(app, "Please make a backup")
        app.buttons["Send"].tap()
        let approval = app.staticTexts["Backs up the production database"]
        XCTAssertTrue(approval.waitForExistence(timeout: 30))

        if !hub.isHittable { app.navigationBars.buttons.element(boundBy: 0).tap() }
        XCTAssertTrue(hub.waitForExistence(timeout: 10))
        hub.tap()
        let waitingGroup = app.buttons["needsYou.group"]
        XCTAssertTrue(waitingGroup.waitForExistence(timeout: 15))
        XCTAssertFalse(app.staticTexts["All caught up"].exists)
        waitingGroup.tap()
        XCTAssertTrue(approval.waitForExistence(timeout: 15))
        app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Deny'")).firstMatch.tap()
        XCTAssertTrue(approval.waitForNonExistence(timeout: 15))
    }

    @MainActor
    func testHubDoesNotSayCaughtUpWhenGatewayIsNotLinkedToBotMode() async throws {
        let app = try await launch(["-HERMES_BOOTSTRAP_BACKEND", "none"])
        let hub = needsYouHub(in: app)
        if !hub.isHittable { app.navigationBars.buttons.element(boundBy: 0).tap() }
        XCTAssertTrue(hub.waitForExistence(timeout: 25))
        hub.tap()
        XCTAssertTrue(app.descendants(matching: .any)["needsYou.unlinked"].firstMatch.waitForExistence(timeout: 15))
        XCTAssertFalse(app.staticTexts["All caught up"].exists)
        XCTAssertTrue(app.staticTexts["Earlier"].exists)
    }

    @MainActor
    func testSettledRequestLinkStillOpensOwningChatAfterRelaunch() async throws {
        _ = try await seedNeedsYouRequests([("writer", "Release draft", "approve")])
        let app = try await showNeedsYou()
        let card = requestCard("Release draft", in: app)
        expandRequest(card)
        let deny = card.buttons["needsYou.deny"]
        XCTAssertTrue(deny.waitForExistence(timeout: 25))
        deny.tap()
        XCTAssertTrue(card.waitForNonExistence(timeout: 20))
        let ledger = try await federatedLedger()
        let settled = try XCTUnwrap(ledger["recent"]?.first { ($0["profile_id"] as? String ?? $0["profile"] as? String) == "writer" })
        XCTAssertEqual(settled["state"] as? String, "settled")
        var link = URLComponents()
        link.scheme = "hermesneo"
        link.host = "request-lookup"
        link.queryItems = [
            URLQueryItem(name: "key", value: try XCTUnwrap(settled["gateway_id"] as? String) + "::writer"),
            URLQueryItem(name: "request", value: try XCTUnwrap(settled["request_id"] as? String)),
        ]
        app.terminate()
        let relaunched = try await launch(["-HERMES_OPEN", "settings"])
        XCTAssertTrue(relaunched.navigationBars["Settings"].waitForExistence(timeout: 10))
        relaunched.open(try XCTUnwrap(link.url))
        XCTAssertTrue(relaunched.navigationBars["Release draft"].waitForExistence(timeout: 30), "A settled notification opens its chat, not Needs You")
        XCTAssertFalse(relaunched.buttons["needsYou.allow"].exists)
        XCTAssertFalse(relaunched.descendants(matching: .any)["requestCard"].exists)
        relaunched.terminate()
    }

    @MainActor
    func testNeedsYouEmptyStateKeepsHistoryBelowAtAccessibilitySizes() async throws {
        let stopped = try await mock("stop-turns", [:])
        XCTAssertEqual(stopped, 200)
        let cleared = try await mock("ledger-source", ["clear_settled": true])
        XCTAssertEqual(cleared, 200)
        let ledger = try await federatedLedger()
        XCTAssertEqual(ledger["open"]?.count, 0)
        XCTAssertEqual(ledger["recent"]?.count, 0)
        // Board cards wait in Needs You too: finish the mock Board's waiting ones, and reseed after.
        for card in ["t_8f31c4e8", "t_0c2be6f1", "t_074be986"] {
            let done = try await mock("kanban/act", ["card": card, "action": "complete"])
            XCTAssertEqual(done, 200)
        }

        for size in ["AccessibilityMedium", "AccessibilityLarge", "AccessibilityExtraLarge",
                     "AccessibilityExtraExtraLarge", "AccessibilityExtraExtraExtraLarge"] {
            for appearance in ["light", "dark"] {
                let app = try await showNeedsYou([
                    "-UIPreferredContentSizeCategoryName", "UICTContentSizeCategory\(size)",
                    "-appearance", appearance,
                ])
                let empty = app.descendants(matching: .any)["needsYou.caughtUp"].firstMatch
                XCTAssertTrue(empty.waitForExistence(timeout: 20))
                XCTAssertTrue(empty.label.contains("All caught up"))
                let history = app.buttons["Load earlier"]
                for _ in 0..<8 where !history.isHittable { app.swipeUp() }
                XCTAssertTrue(history.isHittable, "History must remain reachable at \(size)")
                XCTAssertLessThanOrEqual(empty.frame.maxY, history.frame.minY,
                                         "Empty message must not overlap history at \(size)")
                let earlier = app.staticTexts["Earlier"]
                XCTAssertTrue(earlier.exists)
                XCTAssertLessThanOrEqual(empty.frame.maxY, earlier.frame.minY)
                attachScreenshot("needs-you-empty-\(size)-\(appearance)")
                history.tap()
                XCTAssertTrue(history.waitForNonExistence(timeout: 10), "Empty history should finish paging")
                XCTAssertTrue(empty.exists)
                app.terminate()
            }
        }
        let reseeded = try await mock("kanban/reset", [:])
        XCTAssertEqual(reseeded, 200)
    }

    @MainActor
    func testNeedsYouAcrossChatsBeforeAnswering() async throws {
        _ = try await seedNeedsYouApprovals()
        for appearance in ["light", "dark"] {
            let app = try await showNeedsYou(["-appearance", appearance])
            for (bot, chat) in [("Ops", "Build log"), ("Ada", "Release draft")] {
                let card = requestCard(chat, in: app)
                let expand = card.buttons["needsYou.expand"]
                XCTAssertTrue(expand.waitForExistence(timeout: 25))
                if expand.value as? String == "Expanded" { expand.tap() }
                XCTAssertFalse(card.buttons["needsYou.allow"].exists, "Collapsed cards must not offer an answer")
                expandRequest(card)
                XCTAssertTrue(card.buttons["needsYou.deny"].waitForExistence(timeout: 25))
                XCTAssertTrue(card.buttons["needsYou.allow"].exists)
                XCTAssertTrue(card.buttons["needsYou.source"].label.contains(bot))
            }
            let approvals = app.staticTexts.matching(identifier: "needsYou.request")
                .matching(NSPredicate(format: "label ENDSWITH 'needs your approval'"))
            XCTAssertEqual(approvals.count, 2, "The two open approvals should only appear under Needs You")
            XCTAssertFalse(app.staticTexts["Waiting for your approval"].exists)
            attachScreenshot("needs-you-before-answering-\(appearance)")
            for expand in app.buttons.matching(identifier: "needsYou.expand").allElementsBoundByIndex {
                expand.tap()
            }
            let loadEarlier = app.buttons["Load earlier"]
            for _ in 0..<8 where !loadEarlier.isHittable { app.swipeUp() }
            XCTAssertTrue(loadEarlier.waitForExistence(timeout: 10))
            loadEarlier.tap()
            let ready = NSPredicate(format: "exists == false OR enabled == true")
            await fulfillment(of: [XCTNSPredicateExpectation(predicate: ready, object: loadEarlier)], timeout: 10)
            app.swipeDown()
            XCTAssertEqual(approvals.count, 2, "History paging must not add open approvals to Earlier")
        }
    }

    @MainActor
    func testNeedsYouDeniesOnlyTheSelectedUnattachedRequest() async throws {
        try await answerOnlySelectedApproval(action: "deny", screenshot: "needs-you-answer-receipt")
    }

    @MainActor
    func testNeedsYouAllowsOnlyTheSelectedUnattachedRequest() async throws {
        try await answerOnlySelectedApproval(action: "allow", screenshot: "needs-you-approve-receipt")
    }

    @MainActor
    func testNeedsYouFlaggedApprovalKeepsItsWarningAndExplicitOverride() async throws {
        _ = try await seedNeedsYouApprovals(flagged: true)
        let app = try await showNeedsYou()
        let safe = requestCard("Release draft", in: app)
        let flagged = requestCard("Release review", in: app)
        expandRequest(safe)
        XCTAssertTrue(safe.buttons["needsYou.allow"].waitForExistence(timeout: 25))
        expandRequest(flagged)
        XCTAssertTrue(flagged.buttons["needsYou.source"].waitForExistence(timeout: 25))
        XCTAssertTrue(flagged.buttons["needsYou.source"].label.contains("Ada"))
        XCTAssertTrue(flagged.buttons["needsYou.allow"].exists)
        XCTAssertTrue(flagged.buttons["needsYou.allow"].label.contains("Run Once Anyway"))
        XCTAssertTrue(flagged.buttons["needsYou.deny"].exists)
        XCTAssertTrue(flagged.staticTexts["Hermes's safety check flagged this command"].exists)
        flagged.buttons["needsYou.deny"].tap()
        XCTAssertTrue(flagged.waitForNonExistence(timeout: 15))
    }

    @MainActor
    private func answerOnlySelectedApproval(action: String, screenshot: String) async throws {
        let sessions = try await seedNeedsYouApprovals()
        let app = try await showNeedsYou()
        let selectedCard = requestCard("Release draft", in: app)
        let otherCard = requestCard("Build log", in: app)
        expandRequest(selectedCard)
        expandRequest(otherCard)
        let selected = selectedCard.buttons["needsYou.\(action)"]
        let other = otherCard.buttons["needsYou.\(action)"]
        XCTAssertTrue(selected.waitForExistence(timeout: 25))
        XCTAssertTrue(other.waitForExistence(timeout: 25))

        let before = try await federatedLedger()
        func ledgerID(_ profile: String) throws -> String {
            try XCTUnwrap(before["open"]?.first { ($0["session_id"] as? String) == sessions[profile] }?["ledger_id"] as? String)
        }
        let selectedID = try ledgerID("writer")
        let otherID = try ledgerID("ops")
        XCTAssertNotEqual(selectedID, otherID)

        selected.tap()
        XCTAssertTrue(selected.waitForNonExistence(timeout: 20))
        XCTAssertTrue(other.exists)
        XCTAssertTrue(selectedCard.waitForNonExistence(timeout: 10), "Answered requests leave the active feed immediately")
        let after = try await federatedLedger()
        XCTAssertTrue(after["open"]?.contains { ($0["ledger_id"] as? String) == otherID } == true)
        XCTAssertFalse(after["open"]?.contains { ($0["ledger_id"] as? String) == selectedID } == true)
        let settled = try XCTUnwrap(after["recent"]?.first { ($0["ledger_id"] as? String) == selectedID })
        XCTAssertEqual(settled["state"] as? String, "settled")
        XCTAssertNil(settled["answered_by"])
        attachScreenshot(screenshot)
    }

    @MainActor
    private func seedNeedsYouApprovals(flagged: Bool = false) async throws -> [String: String] {
        try await seedNeedsYouRequests(flagged
            ? [("writer", "Release draft", "approve"), ("writer", "Release review", "approve flagged")]
            : [("ops", "Build log", "approve"), ("writer", "Release draft", "approve")])
    }

    @MainActor
    /// On iPhone Needs You is the hub; the Bots list (and its Needs You filter) is the iPad sidebar's (#86).
    func testNeedsYouClarifyChoiceAnswersOnlySelectedProfileInHub() async throws {
        do {
            let sessions = try await seedNeedsYouRequests([
                ("ops", "Build question", "clarify dose"), ("writer", "Release question", "clarify dose"),
            ])
            let app = try await showNeedsYou()
            let selected = requestCard("Release question", in: app)
            let other = requestCard("Build question", in: app)
            XCTAssertTrue(selected.buttons["needsYou.expand"].waitForExistence(timeout: 25))
            if selected.buttons["needsYou.expand"].value as? String == "Expanded" { selected.buttons["needsYou.expand"].tap() }
            XCTAssertFalse(selected.buttons["needsYou.choice"].exists)
            expandRequest(selected)
            let pick = selected.buttons.matching(NSPredicate(format: "label BEGINSWITH '1 with breakfast'")).firstMatch
            XCTAssertTrue(pick.waitForExistence(timeout: 25))
            XCTAssertTrue(selected.buttons["needsYou.typeAnswer"].exists || selected.buttons["needsYou.answer"].exists)
            selected.buttons["needsYou.expand"].tap()
            XCTAssertFalse(pick.exists, "Tapping again must collapse without answering")
            let before = try await federatedLedger()
            XCTAssertEqual(before["open"]?.count, 2)
            selected.buttons["needsYou.expand"].tap()
            pick.tap()
            XCTAssertTrue(selected.buttons["needsYou.expand"].waitForNonExistence(timeout: 20))
            XCTAssertTrue(other.exists)
            let after = try await federatedLedger()
            XCTAssertTrue(after["open"]?.contains { ($0["session_id"] as? String) == sessions["ops"] } == true)
            XCTAssertFalse(after["open"]?.contains { ($0["session_id"] as? String) == sessions["writer"] } == true)
            app.terminate()
        }
    }

    /// On iPhone a typed answer goes through the Composer (Answer docks the question above it), for
    /// the server-request and the native clarify alike, and the answered card leaves Needs You.
    @MainActor
    func testNeedsYouClarifyCustomAnswerGoesThroughTheComposer() async throws {
        for native in [false, true] {
            let message = native ? "native clarify" : "clarify dose"
            let sessions = try await seedNeedsYouRequests([("writer", "Release question", message)], native: native)
            let app = try await showNeedsYou()
            let card = requestCard("Release question", in: app)
            expandRequest(card)
            let answer = app.buttons["needsYou.answer"].firstMatch
            XCTAssertTrue(answer.waitForExistence(timeout: 25))
            if !answer.isHittable { app.swipeUp() }
            answer.tap()
            XCTAssertTrue(app.descendants(matching: .any)["askStrip"].firstMatch.waitForExistence(timeout: 5))
            let field = app.textFields["neoNav.searchOrAsk"].firstMatch
            XCTAssertTrue(field.waitForExistence(timeout: 10))
            field.tap()
            field.typeText("With lunch")
            app.buttons["neoNav.searchOrAsk.submit"].firstMatch.tap()
            XCTAssertTrue(card.waitForNonExistence(timeout: 30), "the answered card must leave Needs You")
            var stillOpen = true
            for _ in 0..<20 where stillOpen {
                let ledger = try await federatedLedger()
                stillOpen = ledger["open"]?.contains { ($0["session_id"] as? String) == sessions["writer"] } == true
                if stillOpen { try await Task.sleep(for: .seconds(1)) }
            }
            XCTAssertFalse(stillOpen, "the ledger must settle the answered request")
            app.terminate()
        }
    }

    @MainActor
    func testNeedsYouDiscoversAndReviewsCanonicalLongCommandsInBothAppearances() async throws {
        for appearance in ["light", "dark"] {
            _ = try await seedNeedsYouRequests([("writer", "Long script review", "native approve script")], native: true)
            let app = try await showNeedsYou(["-appearance", appearance])
            let card = requestCard("Long script review", in: app)
            XCTAssertTrue(card.buttons["needsYou.expand"].waitForExistence(timeout: 30), "Native request must appear without opening chat")
            expandRequest(card)
            let command = card.staticTexts.matching(NSPredicate(format: "label ENDSWITH %@", "hermes -p fitness config set command_allowlist '[]'")).firstMatch
            XCTAssertTrue(command.waitForExistence(timeout: 25))
            XCTAssertTrue(command.label.hasSuffix("hermes -p fitness config set command_allowlist '[]'"), "The heredoc's end must not be clipped")
            XCTAssertGreaterThan(command.label.count, 240)
            attachScreenshot("needs-you-long-script-\(appearance)")
            let allow = card.buttons["needsYou.allow"]
            for _ in 0..<16 where !allow.isHittable { app.swipeUp() }
            XCTAssertTrue(allow.isHittable, "Full command review must lead to the inline actions")
            XCTAssertTrue(card.buttons["needsYou.deny"].exists)
            XCTAssertFalse(app.buttons["Check Again"].exists, "No per-profile diagnostic wall belongs under the cards")
            attachScreenshot("needs-you-long-script-actions-\(appearance)")
            card.buttons["needsYou.deny"].tap()
            XCTAssertTrue(card.waitForNonExistence(timeout: 20))
            app.terminate()
        }
    }

    @MainActor
    private func seedNeedsYouRequests(_ fixtures: [(String, String, String)], native: Bool = false) async throws -> [String: String] {
        let stopped = try await mock("stop-turns", [:])
        XCTAssertEqual(stopped, 200)
        let cleared = try await mock("ledger-source", ["clear_settled": true])
        XCTAssertEqual(cleared, 200)
        let (backend, token) = try await mockBackend()
        var endpoint = try XCTUnwrap(URLComponents(url: backend.appending(path: "api/ws"), resolvingAgainstBaseURL: false))
        endpoint.scheme = "ws"
        endpoint.queryItems = [URLQueryItem(name: "token", value: token)]
        let socket = URLSession.shared.webSocketTask(with: try XCTUnwrap(endpoint.url))
        socket.resume()
        defer { socket.cancel(with: .normalClosure, reason: nil) }

        func call(_ method: String, _ params: [String: Any]) async throws -> [String: Any] {
            let id = UUID().uuidString
            let frame = try JSONSerialization.data(withJSONObject: ["id": id, "jsonrpc": "2.0", "method": method, "params": params])
            try await socket.send(.string(String(decoding: frame, as: UTF8.self)))
            while case .string(let text) = try await socket.receive() {
                let reply = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any])
                if reply["id"] as? String == id { return try XCTUnwrap(reply["result"] as? [String: Any]) }
            }
            throw URLError(.badServerResponse)
        }

        _ = try await call("client.capabilities", ["server_requests": true])
        var sessions: [String: String] = [:]
        for (profile, title, prompt) in fixtures {
            let chat = try await call("session.create", ["profile": profile, "title": title])
            let runtime = try XCTUnwrap(chat["session_id"] as? String)
            let stored = try XCTUnwrap(chat["stored_session_id"] as? String)
            sessions[profile] = stored
            // Legacy fixtures use server requests even when the mock has session authority.
            _ = try await call("prompt.submit", [
                "session_id": runtime, "profile": profile, "submission_id": UUID().uuidString,
                "text": prompt + (native ? "" : " older"),
            ])
            if native {
                var pending: [String: Any]?
                for _ in 0..<25 where pending == nil {
                    let resume = try await call("session.resume", ["session_id": stored, "profile": profile, "omit_messages": true])
                    if resume["session_id"] as? String == stored {
                        pending = (resume["prompts"] as? [[String: Any]])?.first
                    }
                    if pending == nil { try await Task.sleep(for: .milliseconds(200)) }
                }
                let request = try XCTUnwrap(pending, "Canonical pending prompt must exist before launching the app")
                XCTAssertNotNil(request["prompt_id"] as? String)
                XCTAssertNotNil(request["execution_generation"] as? Int)
                XCTAssertNil(request["smart_denied"])
                XCTAssertNil(request["tool_name"])
            }
        }
        return sessions
    }

    @MainActor
    private func federatedLedger() async throws -> [String: [[String: Any]]] {
        let (backend, token) = try await mockBackend()
        var request = URLRequest(url: backend.appending(path: "bff/ledger"))
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        let (data, response) = try await URLSession.shared.data(for: request)
        XCTAssertEqual((response as? HTTPURLResponse)?.statusCode, 200)
        let snapshot = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        return ["open": try XCTUnwrap(snapshot["open"] as? [[String: Any]]),
                "recent": try XCTUnwrap(snapshot["recent"] as? [[String: Any]])]
    }

    @MainActor
    private func requestCard(_ title: String, in app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any).matching(identifier: "needsYou.pending")
            // A waiting card names its chat in Home's header (`needsYou.request`), an earlier one in its source line.
            .containing(NSPredicate(format: "(identifier == 'needsYou.request' OR identifier == 'needsYou.source') AND label CONTAINS %@", title)).firstMatch
    }

    @MainActor
    private func expandRequest(_ card: XCUIElement) {
        let expand = card.buttons["needsYou.expand"]
        XCTAssertTrue(expand.waitForExistence(timeout: 25))
        if expand.value as? String != "Expanded" { expand.tap() }
    }

    @MainActor
    private func showNeedsYou(_ arguments: [String] = []) async throws -> XCUIApplication {
        let app = try await launch(["-HERMES_NAV_PINS", "chats", "-HERMES_NAV_HINT", "NO"] + arguments)
        app.open(try XCTUnwrap(URL(string: "hermesneo://requests")))
        XCTAssertTrue(app.descendants(matching: .any)["needsYou.header"].waitForExistence(timeout: 20))
        return app
    }

    @MainActor
    private func attachScreenshot(_ name: String) {
        let attachment = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    @MainActor
    func testOpeningASettledClarificationLinkShowsAReceiptNotAnError() async throws {
        // "older": a server-request clarify, which the ledger lists as a row with a request id.
        let app = try await launch(["-HERMES_OPEN", "bot:researcher", "-HERMES_SEND_HERE", "clarify pair older", "-HERMES_SEND_HERE_AFTER", "4"])
        XCTAssertTrue(element(app, "label == 'Hermes has a question' OR label BEGINSWITH 'Question 1 of 2'").waitForExistence(timeout: 60))
        let ledger = try await federatedLedger()
        // The newest open clarify is this chat's: in Neo the Bot link opens Bot Chat, which asks as
        // the gateway's own profile.
        let row = try XCTUnwrap(ledger["open"]?.filter { ($0["kind"] as? String) == "clarify" }
            .max { ($0["created_at"] as? Double ?? 0) < ($1["created_at"] as? Double ?? 0) })
        let ledgerID = try XCTUnwrap(row["ledger_id"] as? String)
        let status = try await mock("answer-elsewhere", ["ledger_id": ledgerID])
        XCTAssertEqual(status, 200)
        XCTAssertTrue(app.descendants(matching: .any)["requestCard"].waitForNonExistence(timeout: 10))

        var link = URLComponents()
        link.scheme = "hermesneo"
        link.host = "request-card"
        link.queryItems = try [("key", "bot_key"), ("request", "request_id"), ("session", "session_id")].map { name, field in
            URLQueryItem(name: name, value: try XCTUnwrap(row[field] as? String))
        }
        app.open(try XCTUnwrap(link.url))

        XCTAssertTrue(app.staticTexts["No longer waiting"].waitForExistence(timeout: 10))
        XCTAssertFalse(element(app, "label CONTAINS \"Hermes sent a response this app doesn't understand\"").exists)
    }

    private func mockBackend() async throws -> (URL, String) {
        let backend = URL(string: (Bundle(for: NeoRequestCardUITests.self).object(forInfoDictionaryKey: "HermesMockBackend") as? String)
            .flatMap { $0.isEmpty ? nil : $0 } ?? "http://127.0.0.1:19119")!
        let (page, _) = try await URLSession.shared.data(from: backend)
        let html = String(decoding: page, as: UTF8.self)
        guard let start = html.range(of: "__HERMES_SESSION_TOKEN__=\"")?.upperBound,
              let end = html[start...].firstIndex(of: "\"") else { throw URLError(.userAuthenticationRequired) }
        return (backend, String(html[start..<end]))
    }

    /// `POST /api/mock/<path>` on the mock backend, with the dashboard's session token; its status.
    private func mock(_ path: String, _ body: [String: Any]) async throws -> Int? {
        let (backend, token) = try await mockBackend()
        var request = URLRequest(url: backend.appending(path: "api/mock/\(path)"))
        request.httpMethod = "POST"
        request.setValue(token, forHTTPHeaderField: "X-Hermes-Session-Token")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (_, response) = try await URLSession.shared.data(for: request)
        return (response as? HTTPURLResponse)?.statusCode
    }

    /// Launched with Research Buddy quiet: a turn an earlier test left running in its chat would make
    /// this one's message a redirect (Hermes's default busy mode), so it's stopped first.
    @MainActor
    private func launch(_ arguments: [String]) async throws -> XCUIApplication {
        let stopped = try await mock("stop-turns", ["profile": "researcher"])
        XCTAssertEqual(stopped, 200, "Research Buddy's turn didn't stop (restart the mock after pulling)")
        let bundle = Bundle(for: NeoRequestCardUITests.self)
        func setting(_ key: String, _ fallback: String) -> String {
            (bundle.object(forInfoDictionaryKey: key) as? String).flatMap { $0.isEmpty ? nil : $0 } ?? fallback
        }
        let app = XCUIApplication()
        app.launchArguments = [
            "-HERMES_BOOTSTRAP_URL", setting("HermesMockGateway", "http://127.0.0.1:18642"),
            "-HERMES_BOOTSTRAP_KEY", "dev-key-0123456789abcdef",
            "-HERMES_BOOTSTRAP_BACKEND", setting("HermesMockBackend", "http://127.0.0.1:19119"),
            "-HERMES_TIPS", "hide", "-HERMES_WHATS_NEW", "NO",
            // One message, and no notifications ask over the chat.
            "-HERMES_SEND_HERE_ROUNDS", "1", "-push.primeDeclines", "2",
        ] + arguments
        app.launch()
        return app
    }

    @MainActor
    private func type(_ app: XCUIApplication, _ text: String) throws {
        let composer = app.textViews.firstMatch.exists ? app.textViews.firstMatch : app.textFields.firstMatch
        XCTAssertTrue(composer.waitForExistence(timeout: 5), "no composer")
        composer.tap()
        composer.typeText(text)
    }

    @MainActor
    private func element(_ app: XCUIApplication, _ format: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: format)).firstMatch
    }

    /// Needs You: the sidebar's row on iPad and Mac, the nav's slot 4 (its default pin) on iPhone.
    @MainActor
    private func needsYouHub(in app: XCUIApplication) -> XCUIElement {
        app.buttons.matching(NSPredicate(format: "identifier IN %@", ["needsYou.hub", "neoNav.slot4"])).firstMatch
    }
}
