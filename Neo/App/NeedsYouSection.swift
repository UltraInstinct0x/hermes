import SwiftUI

struct NeedsYouSection<Sessions: View>: View {
    let app: AppModel
    let workspace: BotWorkspace
    let windowID: UUID?
    @ViewBuilder let sessions: Sessions

    var body: some View {
        if let ledger = app.needsYou.snapshot, ledger.open.isEmpty, ledger.recent.isEmpty,
           ledger.sources?.allSatisfy({ $0.state == .live }) != false, workspace.inboxSessions.isEmpty {
            // History shares the list with this message, so both grow and scroll together.
            CaughtUpState(filter: .needsYou)
                .fixedSize(horizontal: false, vertical: true)
                .modifier(SidebarRowInsets())
                .accessibilityIdentifier("needsYou.empty")
        }
        NeedsYouRows(app: app, windowID: windowID)
        sessions
        NeedsYouRows(app: app, windowID: windowID, history: true)
    }
}
