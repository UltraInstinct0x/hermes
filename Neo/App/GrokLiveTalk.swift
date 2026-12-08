import Foundation
import HermesKit
import Observation
import os

/// Talk's Grok Live engine (`docs/neo-grok-live.md`): xAI's realtime voice through the box's
/// `hermes-bot-grok-live` relay, billed to the box's SuperGrok sign-in. A WebSocket of realtime events, not WebRTC:
/// the app sends the session (instructions, voice, the `ask_hermes` tool) and the microphone as 24 kHz PCM16, and
/// plays the voice's audio deltas on the call's graph (`GrokLiveAudio`). The server's turn detection takes turns and
/// lets the person talk over the voice.
///
/// The voice holds the call; real work goes to Hermes. An `ask_hermes` call is answered at once (Hermes has it), then
/// becomes the chat's next turn through `onDelegation`, as a GPT-Live delegation does, and the turn's result comes
/// back as a "Hermes:" message the voice tells.
///
/// xAI has no session resumption: a connection that drops mid-call ends the engine, and the call goes on as Hermes
/// Voice. Ported in part from Hermes Conduit's `GrokLiveSession` (MIT, see `GrokLive.swift` in HermesKit).
@MainActor
@Observable
final class GrokLiveTalk: TalkLiveEngine {
    enum State: Equatable {
        case idle
        case connecting
        case live
        case ended(String)
    }

    enum Failure: LocalizedError {
        case unavailable(GrokLiveAvailability)
        case refused(String)
        case couldNotConnect

        var errorDescription: String? {
            switch self {
            case .unavailable(.notInstalled): String(localized: "Grok Live isn't installed on the box.")
            case .unavailable(.notSetUp(let reason)): reason ?? String(localized: "The box isn't signed in to xAI.")
            case .unavailable: String(localized: "Couldn't ask the box about Grok Live.")
            case .refused(let reason): reason
            case .couldNotConnect: String(localized: "Grok Live couldn't connect.")
            }
        }
    }

    private(set) var state: State = .idle
    private(set) var heard = ""
    private(set) var saying = ""
    private(set) var isSpeaking = false
    var inputLevel: Float { audio?.inputLevel ?? 0 }
    var outputLevel: Float { audio?.outputLevel ?? 0 }
    var isLoudRoom: Bool { false }
    var title: String { String(localized: "Grok Live") }
    /// A result is said once, whole: Hermes clears narration it streamed before a tool, so pieces taken early can be
    /// words the answer no longer has (`DelegatedSpeech`).
    let wantsWholeResult = true
    /// The voice's words came under `captionHold` ago: its caption stays up between sentences, then clears by itself.
    private(set) var holdsLastWords = false
    @ObservationIgnored private var holdExpiry: Task<Void, Never>?
    var isConnecting: Bool { state == .connecting }
    var firstUseNote: (key: String, text: String) {
        ("talk.grokLiveExplained", String(localized: "Grok Live: your voice goes to xAI through your box's sign-in."))
    }

    var onDelegation: ((String, String, String, String?) -> Void)?
    var onEnded: ((String) -> Void)?

    private let speaker: String
    @ObservationIgnored private var socket: URLSessionWebSocketTask?
    @ObservationIgnored private var outbox: AsyncStream<String>.Continuation?
    @ObservationIgnored private var tasks: [Task<Void, Never>] = []
    @ObservationIgnored private var audio: GrokLiveAudio?
    @ObservationIgnored private var ready: CheckedContinuation<Void, any Error>?
    /// xAI is producing a response; a `response.create` while one runs is refused, so it waits.
    @ObservationIgnored private var responseActive = false
    @ObservationIgnored private var responseWanted = false
    @ObservationIgnored private var responseRequest: Task<Void, Never>?
    /// After the person talked over the voice, the cancelled response's late audio is dropped until the next one.
    @ObservationIgnored private var dropsAudio = false
    @ObservationIgnored private var answeredCalls: Set<String> = []
    @ObservationIgnored private var lastProgress: String?
    @ObservationIgnored private var hadTranscript = false
    @ObservationIgnored private var fragments: [(isUser: Bool, text: String, at: Date)] = []
    @ObservationIgnored private var speakingSince: Date?

    static let logger = Logger(subsystem: "co.caffeinatedcode.hermes", category: "talk")
    /// How long the session may take to confirm the session.update.
    static let setupTimeout: Duration = .seconds(15)
    /// A pause before asking the voice to tell a result, so pieces sent together are told as one.
    static let responseDelay: Duration = .milliseconds(600)

    init(speaker: String) {
        self.speaker = speaker
    }

    // MARK: Starting and ending

    func start(graph: AudioGraph, backend: BackendClient, profile: String?, history: [JSONValue]) async throws {
        guard state == .idle else { return }
        state = .connecting
        let status = await backend.grokLiveStatus()
        // The call can end while the box answers: then nothing opens, so no xAI session runs on after it.
        guard state == .connecting else { throw CancellationError() }
        guard case .ready(_, _, let voice) = status else { throw Failure.unavailable(status) }
        let socket = try await backend.grokLiveSocket()
        guard state == .connecting else {
            socket.cancel(with: .normalClosure, reason: nil)
            throw CancellationError()
        }
        self.socket = socket
        socket.resume()
        let update = GrokLiveProtocol.sessionUpdate(
            instructions: GrokLiveProtocol.instructions(speaker: speaker, now: .now, timeZone: .current, recent: Self.recent(history)),
            voice: voice)
        do {
            try await socket.send(.string(try GrokLiveProtocol.encode(update)))
        } catch {
            // A refused upgrade surfaces on the first send.
            throw await refusal(socket) ?? Failure.couldNotConnect
        }
        startSending(on: socket)
        tasks.append(Task { [weak self] in await self?.receive(on: socket) })
        do {
            try await waitForSession()
        } catch {
            finish("setup_failed", notify: false)
            throw error
        }
        let audio = GrokLiveAudio(graph: graph) { [outbox] pcm in
            guard let frame = try? GrokLiveProtocol.encode(GrokLiveProtocol.audioAppend(pcm)) else { return }
            outbox?.yield(frame)
        }
        do {
            try audio.start()
        } catch {
            finish("audio_failed", notify: false)
            throw error
        }
        self.audio = audio
        state = .live
        startSpeakingWatch()
        Self.logger.info("grok live: session ready")
    }

    func close() {
        finish("close_requested", notify: true)
    }

    func failureNote(_ error: any Error) -> String {
        let reason = (error as? Failure)?.errorDescription ?? String(localized: "Grok Live couldn't connect.")
        return String(localized: "\(reason) Using Hermes Voice.")
    }

    // MARK: The conversation

    /// Progress is kept as a note the voice doesn't answer, said once per step.
    func think(_ delegation: String?, _ text: String) {
        guard text != lastProgress else { return }
        lastProgress = text
        send(GrokLiveProtocol.userText("Hermes progress, nothing to say yet: \(text)"))
    }

    /// A result to tell, whole (`wantsWholeResult`), asked about once.
    func speak(_ delegation: String, _ text: String, final: Bool = true) {
        let content = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !content.isEmpty else { return }
        send(GrokLiveProtocol.userText("Hermes: \(content)"))
        requestResponse()
    }

    func setMuted(_ muted: Bool) {
        audio?.isMuted = muted
    }

    func engineRestarted() {
        audio?.engineRestarted()
    }

    // MARK: Internals

    /// The recent chat as lines for the instructions (`TalkSession.realtimeHistory`'s items).
    static func recent(_ history: [JSONValue]) -> [(isUser: Bool, text: String)] {
        history.compactMap { item in
            guard let role = item["role"]?.stringValue, case .array(let content)? = item["content"],
                  let text = content.first?["text"]?.stringValue, !text.isEmpty else { return nil }
            return (role == "user", text)
        }
    }

    private func send(_ event: JSONValue) {
        guard let frame = try? GrokLiveProtocol.encode(event) else { return }
        outbox?.yield(frame)
    }

    /// One sender keeps the frames in order: the microphone's from the audio thread and the conversation's.
    private func startSending(on socket: URLSessionWebSocketTask) {
        let (frames, continuation) = AsyncStream<String>.makeStream(bufferingPolicy: .bufferingNewest(256))
        outbox = continuation
        tasks.append(Task { [weak self] in
            for await frame in frames {
                do {
                    try await socket.send(.string(frame))
                } catch {
                    self?.connectionLost(socket)
                    return
                }
            }
        })
    }

    private func waitForSession() async throws {
        let timeout = Task { [weak self] in
            try? await Task.sleep(for: Self.setupTimeout)
            guard !Task.isCancelled else { return }
            self?.sessionFailed(Failure.couldNotConnect)
        }
        defer { timeout.cancel() }
        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, any Error>) in
            ready = continuation
        }
    }

    private func sessionFailed(_ error: any Error) {
        ready?.resume(throwing: error)
        ready = nil
    }

    private func receive(on socket: URLSessionWebSocketTask) async {
        while !Task.isCancelled {
            let message: URLSessionWebSocketTask.Message
            do {
                message = try await socket.receive()
            } catch {
                connectionLost(socket)
                return
            }
            guard case .string(let text) = message else { continue }
            for event in GrokLiveProtocol.decode(text) {
                guard self.socket === socket else { return }
                handle(event)
            }
        }
    }

    private func handle(_ event: GrokLiveProtocol.ServerEvent) {
        switch event {
        case .sessionUpdated:
            ready?.resume()
            ready = nil
        case .error(let message):
            if ready != nil {
                // xAI refused the session (its instructions, voice or tools): a retry would send the same.
                sessionFailed(Failure.refused(String(localized: "Grok Live refused the call: \(String(message.prefix(200)))")))
                return
            }
            Self.logger.error("grok live: error event")
            // A refused response.create: nothing will end it, so later results would wait forever.
            responseActive = false
            if responseWanted { requestResponse() }
        case .responseStarted:
            responseActive = true
            dropsAudio = false
            hadTranscript = false
        case .responseDone:
            responseActive = false
            if responseWanted { requestResponse() }
        case .speechStarted:
            // The person talked over the voice: the server cancels its response; what's queued stops now.
            audio?.stopPlayback()
            dropsAudio = true
            saying = ""
        case .speechStopped:
            break
        case .inputTranscript(_, let text, let isFinal):
            heard = text
            saying = ""
            if isFinal { fragments.append((true, text, .now)) }
            if fragments.count > 400 { fragments.removeFirst(100) }
        case .audio(let pcm):
            guard !dropsAudio else { return }
            audio?.play(pcm)
        case .outputTranscriptDelta(let text):
            hadTranscript = true
            saying += text
            heard = ""
            holdLastWords()
            fragments.append((false, text, .now))
        case .outputTranscriptDone(let text):
            guard !hadTranscript else { return }
            saying = text
            holdLastWords()
            fragments.append((false, text, .now))
        case .functionCall(let id, let name, let arguments):
            called(id, name: name, arguments: arguments)
        }
    }

    /// The voice called a function. Each call id is answered once: it can come both as its arguments and as its item.
    private func called(_ id: String, name: String, arguments: [String: JSONValue]?) {
        guard answeredCalls.insert(id).inserted else { return }
        guard name == GrokLiveProtocol.delegationTool else {
            answer(id, .object(["error": .string("\(name) isn't available on this call.")]))
            return
        }
        guard let request = arguments?["request"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !request.isEmpty else {
            answer(id, .object(["error": .string("ask_hermes needs the request as a JSON object with a request string.")]))
            return
        }
        answer(id, .object(["status": .string("sent"), "note": .string("Hermes has the request. Its answer comes as a message that starts with \"Hermes:\".")]))
        let (prompt, context) = delegationPrompt()
        heard = ""
        Self.logger.info("grok live: handed a request to Hermes")
        onDelegation?(id, prompt, context, request)
    }

    private func answer(_ id: String, _ output: JSONValue) {
        send(GrokLiveProtocol.functionOutput(callID: id, output: output))
        requestResponse(after: .zero)
    }

    /// Asks the voice to respond, once the running response ends.
    private func requestResponse(after delay: Duration = GrokLiveTalk.responseDelay) {
        responseWanted = true
        responseRequest?.cancel()
        responseRequest = Task { [weak self] in
            if delay > .zero { try? await Task.sleep(for: delay) }
            guard !Task.isCancelled, let self, self.responseWanted, !self.responseActive else { return }
            self.responseWanted = false
            // Counted as running from the request on, so a second waits for it.
            self.responseActive = true
            self.send(GrokLiveProtocol.responseCreate)
        }
    }

    /// What the person said last and the spoken exchange of the last 5 minutes (as `RealtimeTalk` builds it).
    private func delegationPrompt() -> (String, String) {
        let recent = fragments.filter { Date.now.timeIntervalSince($0.at) < 300 }.suffix(80)
        var turns: [(isUser: Bool, text: String)] = []
        for fragment in recent {
            if let last = turns.last, last.isUser == fragment.isUser {
                turns[turns.count - 1].text += fragment.isUser ? " " + fragment.text : fragment.text
            } else {
                turns.append((fragment.isUser, fragment.text))
            }
        }
        let prompt = (turns.last(where: \.isUser)?.text ?? "").split(whereSeparator: \.isWhitespace).joined(separator: " ")
        let context = VoiceTurn.context(turns)
        return (prompt.isEmpty ? String(context.suffix(400)) : prompt, context)
    }

    /// The voice is speaking while its audio plays, or did in the last 0.4 s.
    private func startSpeakingWatch() {
        tasks.append(Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                if self.audio?.isPlaying == true { self.speakingSince = .now }
                let speaking = self.speakingSince.map { Date.now.timeIntervalSince($0) < 0.4 } ?? false
                if speaking != self.isSpeaking { self.isSpeaking = speaking }
                try? await Task.sleep(for: .milliseconds(100))
            }
        })
    }

    /// The relay's refusal, when the socket closed with one (or the upgrade was refused).
    private func refusal(_ socket: URLSessionWebSocketTask) async -> Failure? {
        // The close code lands a moment after the failed send or receive.
        try? await Task.sleep(for: .milliseconds(300))
        let http = (socket.response as? HTTPURLResponse)?.statusCode
        let status = http.flatMap { $0 == 101 ? nil : $0 }
        let code = socket.closeCode.rawValue
        let reason = socket.closeReason.map { String(decoding: $0, as: UTF8.self) } ?? ""
        guard GrokLiveClose.isRefusal(code: code, httpStatus: status) || code == 4502 else { return nil }
        Self.logger.error("grok live: closed \(code) http \(status ?? 0)")
        return .refused(GrokLiveClose.message(code: code, reason: reason, httpStatus: status))
    }

    private func connectionLost(_ socket: URLSessionWebSocketTask) {
        guard self.socket === socket else { return }
        Task { [weak self] in
            let failure = await self?.refusal(socket)
            guard let self, self.socket === socket else { return }
            if self.ready != nil {
                self.sessionFailed(failure ?? Failure.couldNotConnect)
                return
            }
            self.finish(failure?.errorDescription ?? "connection_lost", notify: true)
        }
    }

    /// Keeps the caption up for `RealtimeTalk.captionHold` from now, rearmed by each of the voice's words.
    private func holdLastWords() {
        holdsLastWords = true
        holdExpiry?.cancel()
        holdExpiry = Task { [weak self] in
            try? await Task.sleep(for: RealtimeTalk.captionHold)
            guard !Task.isCancelled else { return }
            self?.holdsLastWords = false
        }
    }

    private func finish(_ reason: String, notify: Bool) {
        holdExpiry?.cancel()
        holdsLastWords = false
        guard socket != nil || audio != nil || state == .connecting else { return }
        let wasLive = state == .live
        tasks.forEach { $0.cancel() }
        tasks = []
        responseRequest?.cancel()
        outbox?.finish()
        outbox = nil
        socket?.cancel(with: .normalClosure, reason: nil)
        socket = nil
        audio?.shutDown()
        audio = nil
        sessionFailed(Failure.couldNotConnect)
        isSpeaking = false
        state = .ended(reason)
        Self.logger.info("grok live: ended")
        if wasLive, notify { onEnded?(reason) }
    }
}
