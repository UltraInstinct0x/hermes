import Foundation

public struct RoutineSuggestion: Decodable, Sendable, Identifiable, Equatable {
    public let id: String
    public let title: String
    public let description: String
    public let source: String
    public let schedule: String
    public let dedupKey: String
    public let status: String
    public let createdAt: String

    private enum CodingKeys: String, CodingKey {
        case id, title, description, source, schedule, status
        case dedupKey = "dedup_key"
        case createdAt = "created_at"
    }
}
