import Foundation
import HermesKit

extension ConversationModel {
    /// `/compact` (and `/new`, which compacts a Bot Chat) as the gateway serves it.
    ///
    /// Hermes's session authority has no `session.compress`: the gateway answers -32601, which
    /// read as "needs a newer Hermes Agent" (2026-12-09). There it's a fenced `session.mutate`
    /// (`SessionCompaction`), with the fences from a fresh `session.resume`; a gateway whose resume
    /// carries no revision still gets `session.compress`. A refusal comes back in plain words
    /// (`SessionCompaction.Refused`).
    func compactionResult(runtime: String, roster: BotRoster) async throws -> JSONValue {
        let profile = gatewayProfile
        do {
            var resume: [String: JSONValue] = ["session_id": .string(sessionID ?? runtime), "omit_messages": .bool(true)]
            if let profile { resume["profile"] = .string(profile) }
            let snapshot = try await roster.request("session.resume", resume, timeout: .seconds(45))
            guard var fences = SessionCompaction.Fences(resume: snapshot) else {
                return try await roster.request("session.compress", SessionCompaction.legacyParams(sessionID: runtime, profile: profile),
                                                timeout: .seconds(300))
            }
            let session = snapshot["session_id"]?.stringValue ?? runtime
            let compaction = SessionCompaction()
            for attempt in 0..<2 {
                do {
                    return try await roster.request("session.mutate", compaction.mutateParams(sessionID: session, profile: profile, fences: fences),
                                                    timeout: .seconds(300))
                } catch {
                    // Something landed meanwhile: once more with the fences the refusal carries,
                    // under the same request id.
                    guard attempt == 0, let fresh = SessionCompaction.Fences(retrying: error) else { throw error }
                    fences = fresh
                }
            }
            throw CancellationError()
        } catch {
            guard let line = SessionCompaction.line(for: error) else { throw error }
            throw SessionCompaction.Refused(line)
        }
    }
}
