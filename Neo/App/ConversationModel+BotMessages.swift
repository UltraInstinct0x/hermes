import HermesKit

extension ConversationModel {
    /// Opens the chat of the Bot a `message_agent` step went to, as its row in Bots does: a message
    /// to another Bot reads as a message, never as a Terminal job (`docs/background-processes.md` §4).
    /// Hermes names the gateway's own profile `hermes` there. Nothing opens for a Bot this gateway
    /// doesn't list.
    func openMessagedBot(_ target: String) {
        guard let workspace, let roster = workspace.roster else { return }
        let handle = String(target.drop { $0 == "@" })
        let bot = roster.bot(named: handle)
            ?? (["hermes", "default"].contains(handle.lowercased()) ? roster.profiles.first(where: \.isDefault) : nil)
        guard let bot else { return }
        workspace.sidebarMode = .bots
        workspace.pick(.bot(bot.name))
    }
}
