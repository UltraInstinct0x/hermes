import Foundation
import HermesKit

/// Hermes Neo: what a call needs from a live voice engine (`docs/neo-grok-live.md` §1): GPT-Live over WebRTC
/// (`RealtimeTalk`, unchanged) or Grok Live over the box's relay (`GrokLiveTalk`). `TalkSession` holds one in its
/// Realtime slot; the voice listens and talks itself, and hands work to Hermes through `onDelegation`.
@MainActor
protocol TalkLiveEngine: AnyObject {
    /// The engine's name in the call's header ("2:14 · Realtime").
    var title: String { get }
    var isConnecting: Bool { get }
    /// What the voice heard, and what it's saying.
    var heard: String { get }
    var saying: String { get }
    var isSpeaking: Bool { get }
    var inputLevel: Float { get }
    var outputLevel: Float { get }
    var isLoudRoom: Bool { get }
    /// The voice reads a request's result once, whole, when Hermes is done (`DelegatedSpeech`).
    var wantsWholeResult: Bool { get }
    /// The voice's caption stays up between its sentences; off at its deadline by itself (`docs/neo-codex-live.md` §5).
    var holdsLastWords: Bool { get }
    /// The person asked for something: the request's id, what they said last, the recent spoken exchange and, when
    /// the voice words it itself, the task.
    var onDelegation: ((String, String, String, String?) -> Void)? { get set }
    /// The session ended or failed (its reason).
    var onEnded: ((String) -> Void)? { get set }
    /// Said once, the first time this engine carries a call: where the person's voice goes.
    var firstUseNote: (key: String, text: String) { get }
    /// Said when it couldn't start and the call goes on as Hermes Voice.
    func failureNote(_ error: any Error) -> String
    func start(graph: AudioGraph, backend: BackendClient, profile: String?, history: [JSONValue]) async throws
    func close()
    /// Quiet progress for a request.
    func think(_ delegation: String?, _ text: String)
    /// A request's result for the voice to tell; `final` marks its last piece.
    func speak(_ delegation: String, _ text: String, final: Bool)
    func setMuted(_ muted: Bool)
    func engineRestarted()
}

extension RealtimeTalk: TalkLiveEngine {
    var title: String { String(localized: "Realtime") }
    var isConnecting: Bool { state == .connecting }
    var wantsWholeResult: Bool { lane?.wantsWholeResult == true }
    var firstUseNote: (key: String, text: String) {
        (TalkPreferences.Key.realtimeExplained, String(localized: "Realtime: your voice goes to OpenAI through your gateway's key."))
    }

    func failureNote(_ error: any Error) -> String {
        String(localized: "Realtime couldn't connect. Using Hermes Voice.")
    }
}

/// The live engine a call uses, when it isn't the gateway's own Realtime.
enum NeoTalkEngines {
    /// Whether the engine the person chose runs, when it's one Neo adds; nil keeps Talk's own choice (Realtime or
    /// Hermes Voice). Grok Live always tries when there's a box to ask: when it isn't set up there, its start fails
    /// with the box's reason, which the call shows as it goes on in Hermes Voice.
    static func offered(_ backend: (client: BackendClient, profile: String?)?) -> Bool? {
        guard TalkPreferences.engine == .grokLive else { return nil }
        return backend != nil
    }

    static func make(speaker: String) -> (any TalkLiveEngine)? {
        TalkPreferences.engine == .grokLive ? GrokLiveTalk(speaker: speaker) : nil
    }
}
