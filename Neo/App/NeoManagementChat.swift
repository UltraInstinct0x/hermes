import HermesKit

extension BotWorkspace {
    func openManagementChat(_ message: String, profile: String) {
        sidebarMode = .chats
        startNewChat()
        draft.scopeToLedgerProfile(profile)
        draft.neoAutoArchive = true
        draft.sendComposerText(message)
    }
}

extension ConversationModel {
    func archiveManagementChat() {
        guard neoAutoArchive, let sessionID, let workspace, let backend = gatewayRoster?.backendClient else { return }
        let profile = gatewayProfile
        let key = workspace.unreadKey(forStoredSession: sessionID)
        neoAutoArchive = false
        Task {
            do {
                try await backend.archiveSession(storedSessionID: sessionID, profile: profile)
                workspace.removeAutoArchivedSession(key)
            } catch {
                showBanner(problem(error, .backend)) { [weak self] in
                    self?.neoAutoArchive = true
                    self?.archiveManagementChat()
                }
            }
        }
    }
}
