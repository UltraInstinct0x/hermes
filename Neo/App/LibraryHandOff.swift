#if os(iOS)
import HermesKit
import SwiftUI

/// The chat list's search results while its composer searches (`docs/neo-library.md` §3): Library's
/// results for what's typed, from the list's own chat search. A tap moves the search to Library in
/// slot 3, its query and pill with it, and opens the result there: a chat over Library, an artifact
/// on Library's own page. Send in the composer still starts a chat, in Chats.
struct LibraryHandOffResults: View {
    let workspace: BotWorkspace

    @Environment(AppModel.self) private var app
    @Environment(\.libraryNavigation) private var navigation
    @Environment(\.openURL) private var openURL
    @State private var scope = LibraryScope.all

    var body: some View {
        LibraryResults(workspace: workspace, library: app.library(for: workspace), search: workspace.search,
                       query: workspace.searchText, scope: $scope, place: .chatList) { pick in
            handOff(pick)
        }
    }

    private func handOff(_ pick: LibraryPick) {
        let library = app.library(for: workspace)
        library.query = workspace.searchText
        library.scope = scope
        navigation?.showLibrary()
        // The list is itself again when the person comes back to it.
        workspace.searchText = ""
        switch pick {
        case .hit(let hit):
            navigation?.expectChatOverLibrary()
            workspace.open(hit)
        case .project(let id):
            workspace.pick(.project(id))
        case .item(let item) where item.kind == .artifact:
            library.openedArtifact = item
            workspace.pick(.library)
        case .item(let item) where item.kind == .link:
            // A link goes to the web (`WebLink`); Library stays where the search moved.
            if let url = URL(string: item.ref), WebLink.isWeb(url) { openURL(url) }
        case .item(let item):
            navigation?.expectChatOverLibrary()
            library.openFile(item)
        }
    }
}
#endif
