import Foundation
import HermesKit

extension BotWorkspace {
    /// The gateway's profile names, or nil before the roster has them.
    var profileNames: Set<String>? {
        guard let roster, !roster.profiles.isEmpty else { return nil }
        return Set(roster.profiles.map(\.name)).union([bot.profileName ?? "default"])
    }

    /// The profile a card's `session_id` lives in (`BoardCardChatOwner`), reading the cards it came
    /// from as needed; nil for the gateway's own.
    func cardChatOwner(_ card: BoardCard, board: String) async -> String? {
        guard let roster, roster.isConnected, card.sessionID != nil else { return nil }
        let client = roster.boardClient
        func origin(_ id: String) async -> BoardCardChatOwner.Origin? {
            (try? await client.boardCard(id, board: board)).map(BoardCardChatOwner.Origin.init)
        }
        // The board's card has no events: the detail says which card made it.
        let start = await origin(card.id) ?? .init(createdBy: card.createdBy, sessionID: card.sessionID, creatorTaskID: nil)
        return await BoardCardChatOwner.profile(for: start, profiles: profileNames) { await origin($0) }
    }

    /// Opens a chat in the profile it belongs to, as Needs You and Tasks do (#50): a Bot's own Bot
    /// Chat opens as that Bot, any other chat scoped to its profile. With no profile it opens like
    /// any chat, in the gateway's own.
    func openProfileChat(_ session: String, profile: String?, title: String?, source: String? = nil) {
        if let profile, let bot = roster?.bot(named: profile),
           bot.canonicalSession.map({ $0.id == session || $0.resolvedID == session }) == true {
            sidebarMode = .bots
            pick(.bot(profile))
            return
        }
        sidebarMode = .chats
        let key = unreadKey(forStoredSession: session)
        var chat = self.session(forKey: key) ?? HermesSession.opened(id: session)
        if !chat.hasRealTitle { chat.title = title }
        if chat.source == nil, let source { chat.source = source }
        if let profile {
            openLedgerChat(chat, profile: profile)
        } else {
            open(chat)
        }
    }

    /// Open Chat on a card (the chat badge, the Board, Needs You): its `session_id` in the profile
    /// that owns it (`BoardCardChatOwner`).
    func openCardChat(_ card: BoardCard, board: String) {
        guard let session = card.sessionID else { return }
        sidebarMode = .chats
        Task { [weak self] in
            let owner = await self?.cardChatOwner(card, board: board)
            self?.openProfileChat(session, profile: owner, title: card.title)
        }
    }
}
