import Foundation

/// A Board the app shows by its slug, for a board no project owns (`docs/board.md` §1).
///
/// The app's Board screens are addressed by project (`SidebarItem.board(projectID)`), which left a
/// board without one unreachable: Hermes's own `default` board (`DEFAULT_BOARD` at `eb729a56`),
/// where cards made from chats land. Inspect on such a card did nothing but switch to the chats (an
/// empty new chat, 2026-12-09), and a Board pin with no board used yet opened Projects. Such a
/// board is addressed as `board:<slug>`: it opens the board with that slug and is never created
/// or tied to a project from here.
public enum BoardAddress {
    public static let prefix = "board:"
    /// Hermes's board when none is picked (`kanban_db.DEFAULT_BOARD`).
    public static let defaultSlug = "default"

    /// The address of a board no project owns.
    public static func projectless(_ slug: String) -> String { prefix + slug }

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
}
