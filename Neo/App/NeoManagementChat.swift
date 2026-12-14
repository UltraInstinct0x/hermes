import HermesKit

extension BotWorkspace {
    func openManagementChat(_ message: String, profile: String) {
        startManagementChat(profile: profile).sendComposerText(message)
    }

    func startManagementChat(profile: String) -> ConversationModel {
        sidebarMode = .chats
        startNewChat()
        draft.scopeToLedgerProfile(profile)
        draft.neoAutoArchive = true
        return draft
    }
}

extension ConversationModel {
    func archiveManagementChat() {
        guard neoAutoArchive, let sessionID, let workspace, let backend = gatewayRoster?.backendClient else { return }
        let profile = gatewayProfile
        let key = workspace.unreadKey(forStoredSession: sessionID)
        neoAutoArchive = false
        Task { [weak self] in
            do {
                try await backend.archiveSession(storedSessionID: sessionID, profile: profile)
                workspace.removeAutoArchivedSession(key)
            } catch {
                guard let self else { return }
                self.showBanner(self.problem(error, .backend)) { [weak self] in
                    self?.neoAutoArchive = true
                    self?.archiveManagementChat()
                }
            }
        }
    }
}
