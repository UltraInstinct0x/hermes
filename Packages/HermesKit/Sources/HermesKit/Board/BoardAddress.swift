import Foundation

/// A Board can be addressed by project ID or by its exact slug (`docs/board.md` §1).
public enum BoardAddress {
    public static let prefix = "board:"
    /// Hermes's board when none is picked (`kanban_db.DEFAULT_BOARD`).
    public static let defaultSlug = "default"

    /// The address of a board no project owns.
    public static func projectless(_ slug: String) -> String { bySlug(slug) }

    /// Opens an existing board, even when multiple boards have the same project ID.
    public static func bySlug(_ slug: String) -> String { prefix + slug }

    /// The slug an address names, or nil when it's a project's id.
    public static func slug(_ address: String) -> String? {
        guard address.hasPrefix(prefix) else { return nil }
        let slug = String(address.dropFirst(prefix.count))
        return slug.isEmpty ? nil : slug
    }

    /// Where a card on `board` opens: its project's Board, else the board itself.
    public static func of(board: BoardInfo) -> String {
        board.projectID ?? projectless(board.slug)
    }

    /// The existing board a project's Board screen opens.
    public static func projectBoard(in boards: [BoardInfo], projectID: String, rememberedSlug: String?,
                                    projectBoardSlug: String?) -> BoardInfo? {
        boards.first(where: { $0.slug == rememberedSlug && ($0.projectID == nil || $0.projectID == projectID) })
            ?? boards.first(where: { $0.slug == projectBoardSlug })
            ?? boards.first(where: { $0.projectID == projectID })
    }

    /// Keep the project route unless the card needs a different board.
    public static func cardTarget(boardSlug: String?, projectID: String, primaryBoardSlug: String?) -> String {
        guard let boardSlug, !boardSlug.isEmpty, boardSlug != primaryBoardSlug else { return projectID }
        return bySlug(boardSlug)
    }
}
