import Foundation

/// Neo's Routines suggestions in the gateway's own profile. The socket scopes dispatch to that
/// profile's Bot Chat on session-authority gateways.
public struct RoutineSuggestionsClient: Sendable {
    public typealias Transport = @Sendable (String, [String: JSONValue]) async throws -> JSONValue
    private let transport: Transport

    public enum Failure: Error, Equatable, Sendable {
        case unavailable
        case malformed
        case refused(String)
    }

    public init(transport: @escaping Transport) {
        self.transport = transport
    }

    public func list(seed: Bool = true) async throws -> [RoutineSuggestion] {
        let answer = try await run("list", ["seed": .bool(seed)])
        guard let rows = answer["suggestions"],
              let suggestions = try? JSONDecoder().decode([RoutineSuggestion].self, from: JSONEncoder().encode(rows))
        else { throw Failure.malformed }
        return suggestions
    }

    public func accept(_ id: String) async throws {
        let answer = try await run("accept", ["id": .string(id)])
        guard let id = answer["job"]?["id"]?.stringValue, !id.isEmpty else { throw Failure.malformed }
    }

    public func dismiss(_ id: String) async throws {
        let answer = try await run("dismiss", ["id": .string(id)])
        guard answer["dismissed"]?.boolValue == true else { throw Failure.malformed }
    }

    private func run(_ command: String, _ arguments: [String: JSONValue]) async throws -> JSONValue {
        let arg = command + " " + String(decoding: try JSONEncoder().encode(arguments), as: UTF8.self)
        let result: JSONValue
        do {
            result = try await transport(CommandDispatchSession.method, ["name": .string("neo-suggestions"), "arg": .string(arg)])
        } catch where CommandDispatchSession.isCommandMissing(error) {
            throw Failure.unavailable
        }
        guard let output = result["output"]?.stringValue,
              let line = output.split(whereSeparator: \.isNewline).first(where: { $0.hasPrefix("{") }),
              let answer = JSONValue.parse(Data(line.utf8)),
              let ok = answer["ok"]?.boolValue else { throw Failure.malformed }
        guard ok else {
            let error = answer["error"]?.stringValue ?? "refused"
            throw error == "unavailable" ? Failure.unavailable : Failure.refused(error)
        }
        return answer
    }
}
