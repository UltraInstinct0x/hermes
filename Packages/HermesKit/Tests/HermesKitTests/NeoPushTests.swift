import Foundation
@testable import HermesPush
import Testing
@testable import HermesKit

@Suite struct NeoPushTests {
    @Test func ledgerNoticeMetadataSurvivesDecodingAndEncoding() throws {
        let data = Data("""
            {"kind":"question","ledger_id":"opaque","gateway_id":"home","profile_id":"research",
             "request_id":"legacy","deadline":120,"expires_at":200}
            """.utf8)
        let notice = try JSONDecoder().decode(PushNotice.self, from: data)
        #expect(notice.ledgerID == "opaque")
        #expect(notice.gatewayID == "home")
        #expect(notice.profileID == "research")
        #expect(notice.requestID == "legacy")
        #expect(notice.deadline == Date(timeIntervalSince1970: 120))
        #expect(notice.isExpired(now: Date(timeIntervalSince1970: 121)))
        #expect(try JSONDecoder().decode(PushNotice.self, from: JSONEncoder().encode(notice)) == notice)
    }

    @Test func neoLockScreenAnswersAreOffByDefaultAndSharedWithoutEnablingPluginActions() {
        let suite = "neo-lock-screen-answers-\(UUID().uuidString)"
        let app = PushShared(suiteName: suite)
        let extensionProcess = PushShared(suiteName: suite)
        defer { app.defaults.removePersistentDomain(forName: suite) }

        #expect(!extensionProcess.neoLockScreenAnswersEnabled)
        #expect(!extensionProcess.neoCanAnswerFromLockScreen)
        app.neoLockScreenAnswersEnabled = true
        #expect(!extensionProcess.neoCanAnswerFromLockScreen)
        app.neoRequestsEnabled = true
        #expect(extensionProcess.neoCanAnswerFromLockScreen)
        #expect(NotificationCatalog.actions(for: .question, choices: ["Yes"]).isEmpty)
        app.neoRequestsEnabled = false
        #expect(!extensionProcess.neoCanAnswerFromLockScreen)
        #expect(extensionProcess.neoLockScreenAnswersEnabled)
        app.neoRequestsEnabled = true
        #expect(extensionProcess.neoCanAnswerFromLockScreen)
        app.neoLockScreenAnswersEnabled = false
        #expect(!extensionProcess.neoCanAnswerFromLockScreen)
    }

    @Test func configuredAPNsEnvironmentSelectsTheSameHostForAlertsAndVoIP() {
        let debug = APNsEnvironment(entitlement: "development")
        #expect(debug.rawValue == "development")
        #expect(debug.boxValue == "sandbox")
        let release = APNsEnvironment(entitlement: "production")
        #expect(release.rawValue == "production")
        #expect(release.boxValue == "production")
        #expect(APNsEnvironment(entitlement: nil) == .production)
        #expect(APNsEnvironment(entitlement: "unknown") == .production)
    }

    @Test func simulatorUsesSandboxEvenWithAProductionEntitlement() {
        let simulator = APNsEnvironment(entitlement: "production", isSimulator: true)
        #expect(simulator.rawValue == "development")
        #expect(simulator.boxValue == "sandbox")
    }
}
