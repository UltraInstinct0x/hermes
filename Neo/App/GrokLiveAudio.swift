@preconcurrency import AVFoundation
import Foundation
import HermesKit
import Synchronization

/// Grok Live's audio on the call's `AudioGraph` (`docs/neo-grok-live.md` §2): the microphone as 24 kHz PCM16 in
/// 100 ms chunks, and the voice's PCM16 played by a player in the same engine, so voice processing hears it and
/// keeps it out of the microphone. Muted, the chunks are silence: the relay closes a socket that goes quiet, and the
/// server's turn detection ends the person's turn on it.
@MainActor
final class GrokLiveAudio {
    private let graph: AudioGraph
    private let microphone: Microphone
    private var consumer: UUID?
    private var player: AudioPlayerChain?
    /// Buffers scheduled and not yet played; a new generation makes a stopped buffer's completion harmless.
    private var pending = 0
    private var generation = 0

    private static let format = AVAudioFormat(standardFormatWithSampleRate: GrokLiveProtocol.sampleRate, channels: 1)!

    init(graph: AudioGraph, chunk: @escaping @Sendable (Data) -> Void) {
        self.graph = graph
        microphone = Microphone(emit: chunk)
    }

    var inputLevel: Float { microphone.level }
    var outputLevel: Float { pending > 0 ? player?.currentLevel ?? 0 : 0 }
    var isPlaying: Bool { pending > 0 }

    var isMuted: Bool {
        get { microphone.muted }
        set { microphone.muted = newValue }
    }

    func start() throws {
        let microphone = microphone
        consumer = try graph.addInputConsumer(Self.tap(microphone))
        player = try graph.makePlayer(format: Self.format)
    }

    func shutDown() {
        stopPlayback()
        if let consumer { graph.removeInputConsumer(consumer) }
        if let player { graph.removePlayer(player) }
        consumer = nil
        player = nil
    }

    /// A media services reset drops the players: the voice's is made again (the tap comes back by itself).
    func engineRestarted() {
        guard let player, !graph.contains(player) else { return }
        self.player = try? graph.makePlayer(format: Self.format)
        pending = 0
    }

    /// One delta of the voice's audio, PCM16 little-endian at 24 kHz.
    func play(_ pcm16: Data) {
        guard let player else { return }
        let count = pcm16.count / 2
        guard count > 0, let buffer = AVAudioPCMBuffer(pcmFormat: Self.format, frameCapacity: AVAudioFrameCount(count)),
              let target = buffer.floatChannelData?[0] else { return }
        pcm16.withUnsafeBytes { raw in
            for index in 0..<count {
                target[index] = Float(Int16(littleEndian: raw.loadUnaligned(fromByteOffset: index * 2, as: Int16.self))) / 32768
            }
        }
        buffer.frameLength = AVAudioFrameCount(count)
        pending += 1
        player.schedule(buffer, completion: Self.played(self, generation: generation))
        if !player.isPlaying { try? player.play() }
    }

    /// The person talked over the voice: what's queued goes now.
    func stopPlayback() {
        generation += 1
        pending = 0
        player?.stop()
    }

    private func bufferPlayed(generation played: Int) {
        guard played == generation, pending > 0 else { return }
        pending -= 1
    }

    // MARK: Audio-thread closures, built outside the main actor

    nonisolated private static func tap(_ microphone: Microphone) -> @Sendable (AVAudioPCMBuffer, AVAudioTime) -> Void {
        { buffer, _ in microphone.take(buffer) }
    }

    /// The player's completion runs on its own queue: hop to the main actor explicitly.
    nonisolated private static func played(_ audio: GrokLiveAudio, generation: Int) -> @Sendable () -> Void {
        { [weak audio] in
            Task { @MainActor in audio?.bufferPlayed(generation: generation) }
        }
    }

    /// Runs on the tap's audio thread: buffers to 24 kHz PCM16 mono, sent in 100 ms chunks.
    nonisolated final class Microphone: @unchecked Sendable {
        private static let target = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: GrokLiveProtocol.sampleRate, channels: 1, interleaved: true)!
        private static let chunkBytes = Int(GrokLiveProtocol.sampleRate / 10) * 2
        private let emit: @Sendable (Data) -> Void
        private var converter: AVAudioConverter?
        private var held = Data()
        private let isMuted = Atomic<Bool>(false)
        private let levelBits = Atomic<UInt32>(0)

        init(emit: @escaping @Sendable (Data) -> Void) {
            self.emit = emit
        }

        var muted: Bool {
            get { isMuted.load(ordering: .relaxed) }
            set { isMuted.store(newValue, ordering: .relaxed) }
        }

        var level: Float { Float(bitPattern: levelBits.load(ordering: .relaxed)) }

        func take(_ buffer: AVAudioPCMBuffer) {
            let muted = muted
            levelBits.store((muted ? 0 : AudioLevel.level(of: buffer)).bitPattern, ordering: .relaxed)
            guard var pcm = convert(buffer) else { return }
            if muted { pcm = Data(count: pcm.count) }
            held.append(pcm)
            while held.count >= Self.chunkBytes {
                emit(Data(held.prefix(Self.chunkBytes)))
                held.removeFirst(Self.chunkBytes)
            }
        }

        private func convert(_ buffer: AVAudioPCMBuffer) -> Data? {
            if converter == nil || converter?.inputFormat != buffer.format {
                converter = AVAudioConverter(from: buffer.format, to: Self.target)
                converter?.primeMethod = .none
                // Voice processing can hand over several channels: the first one is the voice.
                if buffer.format.channelCount > 1 { converter?.channelMap = [0] }
            }
            guard let converter else { return nil }
            let capacity = AVAudioFrameCount((Double(buffer.frameLength) * Self.target.sampleRate / buffer.format.sampleRate).rounded(.up)) + 16
            guard let output = AVAudioPCMBuffer(pcmFormat: Self.target, frameCapacity: capacity) else { return nil }
            var supplied = false
            var error: NSError?
            let status = converter.convert(to: output, error: &error) { _, inputStatus in
                if supplied {
                    inputStatus.pointee = .noDataNow
                    return nil
                }
                supplied = true
                inputStatus.pointee = .haveData
                return buffer
            }
            guard status != .error, output.frameLength > 0, let samples = output.int16ChannelData?[0] else { return nil }
            return Data(bytes: samples, count: Int(output.frameLength) * 2)
        }
    }
}
