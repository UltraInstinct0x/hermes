import Foundation

// Hermes Neo: GPT-Live through the `talk-desktop` plugin (Synero/hermes-live-voice) when the gateway's own
// Realtime has no OpenAI key. The plugin brokers `gpt-live-1-codex` with the box's Codex sign-in (a ChatGPT
// subscription) over the `codex app-server`, under `/api/plugins/talk-desktop/` (dashboard/plugin_api.py).
// The audio still goes device ↔ OpenAI over WebRTC; the gateway only trades the SDP.

/// The `codexlive` session the plugin opened: the SDP answer and the Codex thread it runs on.
public struct CodexLiveSession: Sendable, Equatable {
    public var answer: String
    public var threadID: String?

    public init(answer: String, threadID: String?) {
        self.answer = answer
        self.threadID = threadID
    }
}

extension BackendClient {
    private static let codexLive = "api/plugins/talk-desktop/"

    /// Whether the plugin can open a `codexlive` session (`GET …/codex/status`): installed (a 404 when it isn't)
    /// and the box is signed in to Codex. `expired` counts: the Codex CLI renews the token when it's used.
    public func codexLiveAvailable() async -> Bool {
        guard let json = try? await rest(Self.codexLive + "codex/status") else { return false }
        return json["ok"]?.boolValue == true && CodexLiveEvents.signedIn(json["codexOauth"]?.stringValue)
    }

    /// Opens a session (`POST …/codexlive/session`): the plugin starts the realtime thread with the Bot's
    /// persona and hands back the SDP answer. `language` picks the plugin's instruction set ("en" or its
    /// Spanish default); the box's `language_directive.txt` says which language to speak.
    public func codexLiveSession(offer: String, profile: String?, language: String = "en") async throws -> CodexLiveSession {
        var body: [String: JSONValue] = ["offer": .string(offer), "language": .string(language)]
        if let profile, !profile.isEmpty { body["profile"] = .string(profile) }
        let json = try await rest(Self.codexLive + "codexlive/session", method: "POST", body: .object(body), timeout: 60)
        guard let answer = json["answer"]?.stringValue, !answer.isEmpty else {
            throw Failure.http(502, "Realtime didn't answer the call.")
        }
        return CodexLiveSession(answer: answer, threadID: json["threadId"]?.stringValue)
    }

    /// Cuts the voice's current turn (`POST …/codexlive/interrupt`): the Codex lane leaves barge-in to the client.
    public func codexLiveInterrupt(threadID: String?, turnID: String) async {
        var body: [String: JSONValue] = ["turnId": .string(turnID)]
        if let threadID { body["threadId"] = .string(threadID) }
        _ = try? await rest(Self.codexLive + "codexlive/interrupt", method: "POST", body: .object(body))
    }

    /// Closes the realtime session on the thread (`POST …/codexlive/stop`).
    public func codexLiveStop(threadID: String?) async {
        let body: JSONValue = .object(threadID.map { ["threadId": .string($0)] } ?? [:])
        _ = try? await rest(Self.codexLive + "codexlive/stop", method: "POST", body: body)
    }
}

/// The Codex lane speaks GPT-Live's v3 "frameless" events, not the `session.*` ones Talk's Realtime engine reads
/// and sends. These map one onto the other, as the plugin's desktop half reads them (desktop/plugin.js).
public enum CodexLiveEvents {
    /// An event from the voice, as Talk reads it; nil for one it has no use for.
    public static func incoming(_ event: JSONValue) -> JSONValue? {
        guard let type = event["type"]?.stringValue else { return nil }
        switch type {
        case "session.started", "error", "session.closed":
            return event
        case "input_transcript.added", "output_transcript.added":
            guard let text = event["item"]?["text"]?.stringValue, !text.isEmpty else { return nil }
            let mapped = type == "input_transcript.added" ? "session.input_transcript.delta" : "session.output_transcript.delta"
            return .object(["type": .string(mapped), "delta": .string(text)])
        case "delegation.created":
            guard let id = event["item"]?["id"]?.stringValue, !id.isEmpty else { return nil }
            // The task in the voice's own words rides along as `prompt`; Talk uses it only when it heard nothing
            // from the person (RealtimeTalk), since the voice's summary can lose words.
            var delegation: [String: JSONValue] = ["id": .string(id)]
            if case .array(let content)? = event["item"]?["content"] {
                let task = content.compactMap { $0["text"]?.stringValue }.joined(separator: " ")
                    .split(whereSeparator: \.isWhitespace).joined(separator: " ")
                if !task.isEmpty { delegation["prompt"] = .string(task) }
            }
            return .object(["type": .string("session.delegation.created"), "delegation": .object(delegation)])
        default:
            return nil
        }
    }

    /// The most of a result the voice gets, as the plugin's own client sends it.
    public static let resultLimit = 3500

    /// What Talk sends, as the Codex lane takes it; nil for what it has no event for (progress, mute, close).
    /// A result goes back on the delegation it answers, as the voice's context, whole (`RealtimeLane.wantsWholeResult`)
    /// and at most `resultLimit` characters.
    public static func outgoing(_ event: JSONValue) -> JSONValue? {
        guard event["type"]?.stringValue == "session.commentary.append",
              let id = event["delegation_id"]?.stringValue,
              let whole = event["content"]?.stringValue, !whole.isEmpty else { return nil }
        let text = String(whole.prefix(resultLimit))
        return .object([
            "type": .string("delegation.context.append"), "delegation_item_id": .string(id),
            "content": .array([.object(["type": .string("input_text"), "text": .string(text)])]),
        ])
    }

    /// Whether the plugin's `codexOauth` state can open a session: `valid`, or `expired` (renewed on use); not
    /// `missing` or `invalid`.
    public static func signedIn(_ codexOauth: String?) -> Bool {
        codexOauth == "valid" || codexOauth == "expired"
    }

    /// The voice's own turn started (`turn.created`, role assistant): its id, for an interrupt.
    public static func assistantTurnStarted(_ event: JSONValue) -> String? {
        guard event["type"]?.stringValue == "turn.created", event["turn"]?["role"]?.stringValue == "assistant" else { return nil }
        return event["turn"]?["id"]?.stringValue
    }

    /// The voice's own turn is over (`turn.done`, role assistant).
    public static func assistantTurnEnded(_ event: JSONValue) -> Bool {
        event["type"]?.stringValue == "turn.done" && event["turn"]?["role"]?.stringValue == "assistant"
    }
}
