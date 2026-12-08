#if os(iOS)
import Foundation
import UIKit

// Hermes Neo: runs a shortcut a Bot asked for and the person approved (docs/neo-phone.md §2). iOS lets one app run
// another's shortcut only by opening the Shortcuts app (its x-callback-url), and only while that app is on
// screen. The Shortcuts app opens Neo again when the shortcut ends, with its text
// (`hermesneo://shortcut-result/done?token=…&result=…`), or says it failed or was cancelled.
// Adapted from Hermes Conduit's `PhoneShortcutRunner.swift` (https://github.com/kaishi00/hermes-conduit,
// MIT License, Copyright (c) 2026 kaishi00).

enum NeoShortcutError: LocalizedError, Equatable {
    case notOnScreen, couldNotOpen, failed(String?), cancelled, noAnswer

    var errorDescription: String? {
        switch self {
        case .notOnScreen: "Open Neo to run this shortcut."
        case .couldNotOpen: "The Shortcuts app couldn't be opened."
        case .failed(let message): message.map { "The shortcut stopped with an error: \($0)" } ?? "The shortcut stopped with an error."
        case .cancelled: "The shortcut was cancelled."
        case .noAnswer: "The Shortcuts app didn't say how the shortcut went."
        }
    }
}

@MainActor
final class NeoShortcutRunner {
    /// The longest a run is waited for: a shortcut can ask the person things.
    static let timeout: Duration = .seconds(10 * 60)
    nonisolated static let resultHost = "shortcut-result"
    nonisolated static let scheme = "hermesneo"

    private var waiting: [String: CheckedContinuation<String?, any Error>] = [:]

    var canRun: Bool { UIApplication.shared.applicationState == .active }

    /// Runs `name` with `input` and waits for what it gives back. Waits a moment for Neo to come on screen: a run
    /// approved from a notification launches the app.
    func run(name: String, input: String?) async throws -> String? {
        for _ in 0..<20 where !canRun { try? await Task.sleep(for: .milliseconds(150)) }
        guard canRun else { throw NeoShortcutError.notOnScreen }
        let token = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        guard let url = Self.runURL(name: name, input: input, token: token) else { throw NeoShortcutError.couldNotOpen }
        return try await withCheckedThrowingContinuation { continuation in
            waiting[token] = continuation
            Task { @MainActor in
                guard await UIApplication.shared.open(url) else {
                    self.finish(token: token, with: .failure(NeoShortcutError.couldNotOpen))
                    return
                }
                try? await Task.sleep(for: Self.timeout)
                self.finish(token: token, with: .failure(NeoShortcutError.noAnswer))
            }
        }
    }

    /// The Shortcuts app's answer. True when `url` was one, so nothing else routes it. Only a token this run made
    /// finishes anything: a link from elsewhere can't fake a result.
    func handle(_ url: URL) -> Bool {
        guard url.scheme?.lowercased() == Self.scheme, url.host?.lowercased() == Self.resultHost,
              let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return false }
        let items = components.queryItems ?? []
        func value(_ name: String) -> String? { items.first { $0.name == name }?.value }
        guard let token = value("token") else { return true }
        switch components.path.trimmingCharacters(in: CharacterSet(charactersIn: "/")) {
        case "done": finish(token: token, with: .success(value("result")))
        case "cancelled": finish(token: token, with: .failure(NeoShortcutError.cancelled))
        default: finish(token: token, with: .failure(NeoShortcutError.failed(value("errorMessage"))))
        }
        return true
    }

    private func finish(token: String, with result: Result<String?, any Error>) {
        waiting.removeValue(forKey: token)?.resume(with: result)
    }

    /// `shortcuts://x-callback-url/run-shortcut`, with the text as input and the three answers coming back here.
    nonisolated static func runURL(name: String, input: String?, token: String) -> URL? {
        func callback(_ outcome: String) -> String { "\(scheme)://\(resultHost)/\(outcome)?token=\(token)" }
        var pairs = [("name", name)]
        if let input, !input.isEmpty { pairs += [("input", "text"), ("text", input)] }
        pairs += [("x-success", callback("done")), ("x-cancel", callback("cancelled")), ("x-error", callback("failed"))]
        // Every value encoded but the unreserved ASCII, so a callback's own `?`, `&` and `=` reach Shortcuts whole.
        let unreserved = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
        let query = pairs.compactMap { key, value in value.addingPercentEncoding(withAllowedCharacters: unreserved).map { "\(key)=\($0)" } }
        guard query.count == pairs.count else { return nil }
        return URL(string: "shortcuts://x-callback-url/run-shortcut?" + query.joined(separator: "&"))
    }
}
#endif
