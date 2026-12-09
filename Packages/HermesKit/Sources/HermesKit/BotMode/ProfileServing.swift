import Foundation

/// Whether a gateway serves a Bot's profile, read from how it refuses a call that names it.
///
/// `profiles.list` names every profile under the Hermes root, served or not (`gateway/
/// session_group_controls.py` `_profiles`: the rest are "metadata only"). A call whose `profile`
/// names one this gateway doesn't serve is refused with `profile_mismatch` before any handler runs
/// (`gateway/session_controls.py` `_sibling_for`, code 4001, `data.reason`). Such a Bot has no
/// session authority here: no turn runs in it, so it has no requests to answer and its routines
/// don't fire. Reads for it are left out of coverage lines rather than reported as failures.
public enum ProfileServing {
    /// The refusal for a profile this gateway doesn't serve. `runtime_draining` (still starting)
    /// and every other refusal are real failures and stay reported.
    public static func isUnserved(_ error: any Error) -> Bool {
        guard let error = error as? GatewayRPCError else { return false }
        return (error.data?["reason"]?.stringValue ?? error.message) == "profile_mismatch"
    }

    /// The profiles among `profiles` the gateway behind `request` refuses as unserved, one cheap
    /// read each (`session.list`, one row). A profile whose read fails any other way isn't in the
    /// answer: only the gateway's own refusal says a profile isn't served.
    public static func unserved(
        _ profiles: [String], request: RequestLedgerClient.Transport
    ) async throws -> Set<String> {
        var unserved: Set<String> = []
        for profile in profiles {
            try Task.checkCancellation()
            do {
                _ = try await request("session.list", ["profile": .string(profile), "limit": .number(1)])
            } catch is CancellationError {
                throw CancellationError()
            } catch {
                if isUnserved(error) { unserved.insert(profile) }
            }
        }
        return unserved
    }
}

extension LedgerSnapshot {
    /// The snapshot without these sources and their rows: Bots the gateway doesn't serve.
    public func removingSources(_ ids: Set<LedgerSource.ID>) -> Self {
        guard !ids.isEmpty else { return self }
        func kept(_ row: LedgerRow) -> Bool {
            guard let gateway = row.gatewayID else { return true }
            return !ids.contains(.init(gatewayID: gateway, profileID: row.profileID ?? row.profile))
        }
        let open = open.filter(kept)
        return Self(open: open, recent: recent.filter(kept), openCount: open.count,
                    sources: sources?.filter { !ids.contains($0.id) })
    }
}
