import Foundation
import HermesKit

/// Talk's Realtime through the box's `talk-desktop` plugin (`docs/neo-codex-live.md`): `gpt-live-1-codex` on the
/// box's Codex sign-in, for a Bot whose gateway has no OpenAI key for its own Realtime. The plugin trades the SDP;
/// the audio is WebRTC to OpenAI as before. GPT-Live's events differ (`CodexLiveEvents`), and the lane leaves
/// barge-in to the client, so this watches the levels and interrupts the voice when the person talks over it.
@MainActor
final class CodexLiveLane: RealtimeLane {
    private let backend: BackendClient
    private let profile: String?
    private var threadID: String?
    private var voiceTurnID: String?
    private var muted = false
    private var bargeWatch: Task<Void, Never>?
    #if DEBUG
    private weak var talk: RealtimeTalk?
    private let shapes = CodexEventShapes()
    #endif

    /// The person's level (0…1) that counts as talking over the voice, held for `bargeTicks` × 100 ms once the
    /// voice has spoken for `bargeAfter`; the plugin's desktop half uses 0.11 after 600 ms.
    private static let bargeLevel: Float = 0.11
    private static let bargeTicks = 3
    private static let bargeAfter: Duration = .milliseconds(600)

    /// Talking over the voice must also clear the gate Talk learned from the room, so a TV the gate keeps out of
    /// the call doesn't cut the reply either.
    private static func bargeThreshold(_ talk: RealtimeTalk) -> Float {
        #if os(iOS)
        max(bargeLevel, talk.nearSpeechLevel)
        #else
        bargeLevel
        #endif
    }

    init(backend: BackendClient, profile: String?) {
        self.backend = backend
        self.profile = profile
    }

    /// The lane for this Bot, when the plugin is installed and the box is signed in to Codex. iPhone and iPad
    /// only: the lane has no mute event, and only there does Talk silence the microphone itself when muted.
    static func make(_ backend: BackendClient, profile: String?) async -> (any RealtimeLane)? {
        #if os(iOS)
        await backend.codexLiveAvailable() ? CodexLiveLane(backend: backend, profile: profile) : nil
        #else
        nil
        #endif
    }

    func answer(offer: String, for talk: RealtimeTalk) async throws -> String {
        let session = try await backend.codexLiveSession(offer: offer, profile: profile)
        threadID = session.threadID
        #if DEBUG
        self.talk = talk
        shapes.start()
        #endif
        watchForBargeIn(talk)
        return session.answer
    }

    /// GPT-Live reads a handoff's context once: the plugin's own client sends the result whole, when it's done.
    let wantsWholeResult = true

    func incoming(_ event: JSONValue) -> JSONValue? {
        #if DEBUG
        shapes.record(event, speaking: talk?.isSpeaking ?? false)
        #endif
        if let turn = CodexLiveEvents.assistantTurnStarted(event) {
            voiceTurnID = turn
        } else if CodexLiveEvents.assistantTurnEnded(event) {
            voiceTurnID = nil
        }
        return CodexLiveEvents.incoming(event)
    }

    func outgoing(_ event: JSONValue) -> JSONValue? {
        switch event["type"]?.stringValue {
        case "session.input_audio.mute": muted = true
        case "session.input_audio.unmute": muted = false
        default: break
        }
        return CodexLiveEvents.outgoing(event)
    }

    func ended() {
        bargeWatch?.cancel()
        bargeWatch = nil
        // `RealtimeTalk` can finish twice (a close, then its 2 s timer): the thread is stopped once.
        guard let threadID else { return }
        let backend = backend
        self.threadID = nil
        Task { await backend.codexLiveStop(threadID: threadID) }
    }

    /// The person talking over the voice for a moment cuts its turn (`codexlive/interrupt`), once per turn.
    private func watchForBargeIn(_ talk: RealtimeTalk) {
        bargeWatch?.cancel()
        bargeWatch = Task { [weak self, weak talk] in
            var speakingSince: ContinuousClock.Instant?
            var loudTicks = 0
            var interrupted: String?
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(100))
                guard let self, let talk else { return }
                guard talk.isSpeaking, !self.muted, let turn = self.voiceTurnID, turn != interrupted else {
                    speakingSince = nil
                    loudTicks = 0
                    continue
                }
                let since = speakingSince ?? .now
                speakingSince = since
                loudTicks = talk.inputLevel > Self.bargeThreshold(talk) ? loudTicks + 1 : 0
                guard ContinuousClock.now - since > Self.bargeAfter, loudTicks >= Self.bargeTicks else { continue }
                interrupted = turn
                loudTicks = 0
                RealtimeTalk.logger.info("realtime (codex): the person talked over the voice, interrupting its turn")
                await self.backend.codexLiveInterrupt(threadID: self.threadID, turnID: turn)
            }
        }
    }
}

#if DEBUG
/// Debug builds only: the lane's events by shape (time, type, turn role, text length, whether the voice is heard),
/// never their words, in the app's Caches (`codex-events.log`), for tracing caption timing on a device:
/// `xcrun devicectl device copy from --device <id> --domain-type appDataContainer --domain-identifier <bundle id>
/// --source Library/Caches/codex-events.log --destination <file>`.
@MainActor
private final class CodexEventShapes {
    private var started = Date.now
    private var handle: FileHandle?

    private var url: URL? {
        FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first?.appending(path: "codex-events.log")
    }

    func start() {
        started = .now
        try? handle?.close()
        guard let url else { return }
        FileManager.default.createFile(atPath: url.path(), contents: nil)
        handle = try? FileHandle(forWritingTo: url)
    }

    func record(_ event: JSONValue, speaking: Bool) {
        let type = event["type"]?.stringValue ?? "?"
        guard type != "session.usage.updated", let handle else { return }
        let role = event["turn"]?["role"]?.stringValue ?? "-"
        let length = (event["item"]?["text"]?.stringValue ?? event["turn"]?["transcript"]?.stringValue)?.count ?? -1
        let ms = Int(Date.now.timeIntervalSince(started) * 1000)
        handle.write(Data("\(ms) \(type) role=\(role) len=\(length) speaking=\(speaking)\n".utf8))
    }
}
#endif
