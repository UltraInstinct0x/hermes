import Foundation

/// Why a call to the box plugin failed. `calmSentence` is what the app shows; `detail` is for Copy Details.
public enum PhoneLinkError: Error, Equatable, Sendable {
    /// 404 on the plugin's routes: `hermes-bot-phone` isn't installed or enabled for `hermes serve`.
    case notInstalled
    /// 401 or 403: Bot Mode's sign-in was refused.
    case signedOut
    /// The plugin's closed refusal (`{ok:false, error, message}`).
    case refused(code: String, message: String, status: Int)
    case unreachable(detail: String)
    case undecodable(detail: String)

    public var calmSentence: String {
        switch self {
        case .notInstalled: "Your gateway doesn't have the Phone for your Bots plugin yet."
        case .signedOut: "Bot Mode didn't accept this phone. Sign in to Bot Mode again."
        case .refused(let code, _, _) where code == "too_many_devices": "Four devices already share with this gateway."
        case .refused: "Your gateway turned the update down. Retry."
        case .unreachable: "Couldn't reach your gateway. Check the connection, then retry."
        case .undecodable: "Your gateway sent something Neo didn't understand."
        }
    }

    public var detail: String {
        switch self {
        case .notInstalled: "HTTP 404 on /api/plugins/hermes-bot-phone"
        case .signedOut: "HTTP 401"
        case .refused(let code, let message, let status): "HTTP \(status) \(code): \(message)"
        case .unreachable(let detail), .undecodable(let detail): detail
        }
    }
}

/// The box plugin's routes under Bot Mode (`/api/plugins/hermes-bot-phone/`), with Bot Mode's sign-in.
public struct PhoneLink: Sendable {
    public static let pluginPath = "api/plugins/hermes-bot-phone"

    public let baseURL: URL
    private let transport: any HTTPTransport
    private let headers: @Sendable () async -> [String: String]

    /// `headers`: Bot Mode's sign-in, as `BackendClient.authorizationHeaders()` gives it.
    public init(baseURL: URL, transport: any HTTPTransport, headers: @escaping @Sendable () async -> [String: String]) {
        self.baseURL = baseURL
        self.transport = transport
        self.headers = headers
    }

    /// Sends what this phone shares; answers the changes waiting for it.
    public func sync(_ snapshot: PhoneSnapshot) async throws -> [PhoneChange] {
        let data = try await send("sync", method: "POST", body: try JSONEncoder().encode(snapshot))
        return try decodeChanges(data, route: "sync")
    }

    /// The changes waiting for this device: what a wake fetches.
    public func changes(deviceID: String) async throws -> [PhoneChange] {
        let data = try await send("changes", method: "GET", query: [URLQueryItem(name: "device", value: deviceID)])
        return try decodeChanges(data, route: "changes")
    }

    public func report(_ outcome: PhoneOutcome) async throws {
        _ = try await send("outcome", method: "POST", body: try JSONEncoder().encode(outcome))
    }

    /// Sharing turned off: the box drops everything it kept for this device.
    public func forget(deviceID: String) async throws {
        _ = try await send("forget", method: "POST", body: try JSONEncoder().encode(["device_id": deviceID]))
    }

    public func info() async throws -> PhoneBoxInfo {
        let data = try await send("info", method: "GET")
        do {
            return try JSONDecoder().decode(PhoneBoxInfo.self, from: data)
        } catch {
            throw PhoneLinkError.undecodable(detail: "info: \(error)")
        }
    }

    private func decodeChanges(_ data: Data, route: String) throws -> [PhoneChange] {
        do {
            return try PhoneChange.decodeList(data)
        } catch {
            throw PhoneLinkError.undecodable(detail: "\(route): \(error)")
        }
    }

    func send(_ route: String, method: String, query: [URLQueryItem] = [], body: Data? = nil) async throws -> Data {
        var url = baseURL.appending(path: "\(Self.pluginPath)/\(route)")
        if !query.isEmpty { url.append(queryItems: query) }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        for (name, value) in await headers() { request.setValue(value, forHTTPHeaderField: name) }
        let data: Data
        let response: HTTPURLResponse
        do {
            (data, response) = try await transport.send(request)
        } catch {
            // A URLError's description carries its URL: log the domain and code only.
            let code = (error as? URLError)?.code.rawValue ?? (error as NSError).code
            throw PhoneLinkError.unreachable(detail: "\(method) \(route): \((error as NSError).domain) \(code)")
        }
        switch response.statusCode {
        case 200..<300: return data
        case 401, 403: throw PhoneLinkError.signedOut
        case 404 where Self.refusal(data) == nil: throw PhoneLinkError.notInstalled
        default:
            if let (code, message) = Self.refusal(data) {
                throw PhoneLinkError.refused(code: code, message: message, status: response.statusCode)
            }
            throw PhoneLinkError.refused(code: "http_\(response.statusCode)", message: "", status: response.statusCode)
        }
    }

    /// The plugin's own refusal, as opposed to Hermes' 404 for a route nobody mounted.
    static func refusal(_ data: Data) -> (String, String)? {
        struct Body: Decodable { let ok: Bool?; let error: String?; let message: String? }
        guard let body = try? JSONDecoder().decode(Body.self, from: data), body.ok == false, let code = body.error else { return nil }
        return (code, body.message ?? "")
    }
}
