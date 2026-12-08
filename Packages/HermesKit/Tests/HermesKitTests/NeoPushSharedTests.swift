import Foundation
import HermesPush
import Testing

@Suite struct NeoPushSharedTests {
    @Test func requestsOnlyAuthorizationDoesNotRegisterTheRelayAfterRelaunch() {
        let suite = "neo-requests-only-\(UUID().uuidString)"
        let home = UUID()
        let shared = PushShared(suiteName: suite)
        defer { shared.defaults.removePersistentDomain(forName: suite) }
        shared.remember(installationID: "inst_home", appID: home, name: "Studio Mac")
        shared.requestsOnlyAuthorization = true
        let relaunched = PushShared(suiteName: suite)
        #expect(relaunched.gatewayCheck(appID: home, hasToken: true, canNotify: true) == .status)

        relaunched.requestsOnlyAuthorization = false
        #expect(relaunched.gatewayCheck(appID: home, hasToken: true, canNotify: true) == .register)
    }
}
