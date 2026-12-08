import Foundation
@testable import HermesPush
import Testing
@testable import HermesKit

@Suite struct NeoPushTests {
    private actor Calls {
        var last: (String, [String: JSONValue])?
        func add(_ method: String, _ params: [String: JSONValue]) { last = (method, params) }
    }

    @Test(arguments: ["development", "production"])
    func registrationSendsTheEntitlementEnvironment(entitlement: String) async throws {
        let calls = Calls()
        let client = AppPushClient { method, params in
            await calls.add(method, params)
            return .object(["type": .string("plugin"), "output": .string(#"{"ok": true, "gateway": {"id": "inst_x", "name": "mac"}, "relay": "ok", "version": "1.0.0"}"#)])
        }
        let device = AppPushClient.Device(id: "dev-1", token: "ab12", topic: "co.caffeinatedcode.hermes.dev",
                                          environment: APNsEnvironment(entitlement: entitlement).rawValue,
                                          publicKey: "B6N8vBQgk8i3VdwbEOhstCY3StFqqFPtC9/AsrhtHHw=", platform: "ios", name: "iPhone", appVersion: "1.0")
        _ = try await client.register(device, preferences: PushPreferences())
        let (_, params) = try #require(await calls.last)
        let arg = try #require(params["arg"]?.stringValue)
        #expect(arg.hasPrefix("register {"))
        let json = try JSONDecoder().decode(JSONValue.self, from: Data(arg.dropFirst("register ".count).utf8))
        #expect(json["environment"]?.stringValue == entitlement)
    }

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
        #expect(NotificationCatalog.actions(for: .question, choices: ["Yes"], answersEnabled: false).isEmpty)
        #expect(NotificationCatalog.categories(answersEnabled: false).first { $0.identifier == "APPROVAL" }?.actions.isEmpty == true)
        #expect(NotificationCatalog.categories(answersEnabled: false).first { $0.identifier == "MEMORY" }?.actions.isEmpty == true)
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
