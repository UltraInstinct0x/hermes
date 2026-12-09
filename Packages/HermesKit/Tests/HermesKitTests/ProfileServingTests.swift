import Foundation
import Testing
@testable import HermesKit

struct ProfileServingTests {
    /// The gateway's refusal for a profile nobody there serves (`gateway/session_controls.py`
    /// `_sibling_for`): code 4001, the reason as the message and in `data`.
    private let mismatch = GatewayRPCError(code: 4001, message: "profile_mismatch",
                                           data: .object(["reason": .string("profile_mismatch")]))

    @Test func onlyTheGatewaysProfileRefusalMeansUnserved() {
        #expect(ProfileServing.isUnserved(mismatch))
        #expect(ProfileServing.isUnserved(GatewayRPCError(code: 4001, message: "profile_mismatch")))
        #expect(!ProfileServing.isUnserved(GatewayRPCError(code: 4001, message: "runtime_draining",
                                                           data: .object(["reason": .string("runtime_draining")]))))
        #expect(!ProfileServing.isUnserved(GatewayRPCError(code: 4001, message: "permission_denied",
                                                           data: .object(["reason": .string("permission_denied")]))))
        #expect(!ProfileServing.isUnserved(GatewayRPCError(code: 5023, message: "Failed to read cron database")))
        #expect(!ProfileServing.isUnserved(URLError(.timedOut)))
    }

    @Test func unservedNamesOnlyProfilesTheGatewayRefused() async throws {
        let mismatch = mismatch
        let unserved = try await ProfileServing.unserved(["default", "scout", "flaky"]) { method, params in
            #expect(method == "session.list")
            switch params["profile"]?.stringValue {
            case "scout": throw mismatch
            case "flaky": throw URLError(.timedOut)
            default: return .object(["sessions": .array([])])
            }
        }
        #expect(unserved == ["scout"])
    }

    @Test func removingSourcesDropsTheirRowsToo() throws {
        let snapshot = try JSONDecoder().decode(LedgerSnapshot.self, from: Data("""
        {"open": [
          {"request_id": "r1", "gateway_id": "oracle", "profile_id": "scout", "profile": "scout", "kind": "approval",
           "state": "open", "created_at": 1},
          {"request_id": "r2", "gateway_id": "oracle", "profile_id": "default", "profile": "default", "kind": "approval",
           "state": "open", "created_at": 2}],
         "recent": [], "open_count": 2,
         "sources": [{"gateway_id": "oracle", "profile_id": "scout", "status": "not_authorized"},
                     {"gateway_id": "oracle", "profile_id": "default", "status": "live"}]}
        """.utf8))
        let kept = snapshot.removingSources([.init(gatewayID: "oracle", profileID: "scout")])
        #expect(kept.open.map(\.requestID) == ["r2"])
        #expect(kept.openCount == 1)
        #expect(kept.sources?.map(\.profileID) == ["default"])
    }
}
