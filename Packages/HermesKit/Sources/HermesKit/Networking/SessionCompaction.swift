import Foundation

/// `/compact` in a chat on a gateway with Hermes's session authority (`docs/chat.md` §5).
///
/// The authority serves no `session.compress` (its handler table answers -32601, and the legacy
/// fallback refuses every `session.*` method it doesn't list), so compaction there is a
/// `session.mutate` with `operation: "compress"`, fenced by the session's `revision` and
/// `execution_generation` from `session.resume`, as Hermes Desktop sends it
/// (`gateway/session_mutations.py`, `gateway/session_mutation_compress.py` at `eb729a56`).
/// Gateways without the authority still take `session.compress`.
public struct SessionCompaction: Sendable, Equatable {
    /// The fences a mutate is checked against.
    public struct Fences: Sendable, Equatable {
        public var revision: Int
        public var generation: Int?

        public init(revision: Int, generation: Int?) {
            self.revision = revision
            self.generation = generation
        }

        /// From a `session.resume` answer: nil when it carries no revision (an older gateway).
        public init?(resume snapshot: JSONValue) {
            guard let revision = snapshot["revision"]?.truncatedIntValue else { return nil }
            self.init(revision: revision, generation: snapshot["execution_generation"]?.truncatedIntValue)
        }

        /// The fresh fences a `revision_conflict` or `stale_generation` refusal carries, so the
        /// mutate goes again once without another resume (`gateway/session_controls.py` `mutate`).
        public init?(retrying error: any Error) {
            guard let refusal = error as? GatewayRPCError, refusal.code == 4001,
                  ["revision_conflict", "stale_generation"].contains(SessionCompaction.reason(refusal)),
                  let revision = refusal.data?["revision"]?.truncatedIntValue else { return nil }
            self.init(revision: revision, generation: refusal.data?["execution_generation"]?.truncatedIntValue)
        }
    }

    /// One id for the whole compaction, kept across a retry: an exact retry returns Hermes's
    /// receipt instead of summarising the chat again.
    public let requestID: String

    public init(requestID: String = UUID().uuidString) {
        self.requestID = requestID
    }

    /// `session.mutate`'s params. `profile` routes it to the Bot's authority and is dropped there
    /// (`_PROFILE_IMPLICIT`); the authority refuses any other extra key as `invalid_params`.
    public func mutateParams(sessionID: String, profile: String?, fences: Fences, focus: String? = nil) -> [String: JSONValue] {
        var payload: [String: JSONValue] = [:]
        if let focus, !focus.isEmpty { payload["focus"] = .string(focus) }
        var params: [String: JSONValue] = [
            "session_id": .string(sessionID),
            "request_id": .string(requestID),
            "expected_revision": .number(Double(fences.revision)),
            "operation": .string("compress"),
            "payload": .object(payload),
        ]
        if let generation = fences.generation { params["expected_generation"] = .number(Double(generation)) }
        if let profile { params["profile"] = .string(profile) }
        return params
    }

    /// The legacy call, for a gateway without the authority.
    public static func legacyParams(sessionID: String, profile: String?) -> [String: JSONValue] {
        var params: [String: JSONValue] = ["session_id": .string(sessionID)]
        if let profile { params["profile"] = .string(profile) }
        return params
    }

    /// What the chat says when it's done: Hermes's headline, or plain words for a compaction
    /// that removed nothing.
    public static func headline(_ result: JSONValue) -> String? {
        if let headline = result["summary"]?["headline"]?.stringValue, !headline.isEmpty { return headline }
        if result["status"]?.stringValue == "noop" { return String(localized: "Nothing to compact yet.") }
        return nil
    }

    /// Hermes refused the compaction, in plain words. Its own type so a Bot Chat's send loop
    /// (`SendFailure.overSocket`) takes it as a refusal and gives the command back with the line;
    /// as an error it couldn't place, the loop sent it again unseen.
    public struct Refused: LocalizedError, Equatable, Sendable {
        public let line: String

        public init(_ line: String) { self.line = line }

        public var errorDescription: String? { line }
    }

    /// A refusal in plain words, or nil for an error that isn't one of Hermes's compaction refusals.
    public static func line(for error: any Error) -> String? {
        guard let refusal = error as? GatewayRPCError else { return nil }
        if refusal.code == -32601 {
            return String(localized: "This gateway can't compact chats.")
        }
        guard refusal.code == 4001 else { return nil }
        switch reason(refusal) {
        case "session_busy":
            return String(localized: "This chat is busy. Compact it when the Bot is done.")
        case "revision_conflict", "stale_generation":
            return String(localized: "The chat changed while compacting. Try again.")
        case "compression_checkpoint_required", "runtime_coordination_required":
            return String(localized: "Hermes couldn't compact this chat right now. Try again in a moment.")
        case "unsupported_compress_options":
            return String(localized: "Hermes doesn't support those compact options.")
        case "not_found":
            return String(localized: "Hermes doesn't have this chat anymore.")
        case "permission_denied":
            return String(localized: "This gateway doesn't let the app compact this chat.")
        default:
            return nil
        }
    }

    static func reason(_ refusal: GatewayRPCError) -> String {
        refusal.data?["reason"]?.stringValue ?? refusal.message
    }
}
