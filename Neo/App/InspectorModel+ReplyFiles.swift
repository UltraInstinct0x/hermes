import HermesKit
import SwiftUI

/// Files a reply hands over (`MEDIA:`) or previews (`::preview{file=…}`), and the same files from
/// Library: one way to open them (`docs/neo-desktop-surface.md` §2). They open where Hermes Desktop's
/// preview pane would show them, read through the gateway: a page, PDF or SVG in a Preview tab
/// (`hermes-fs`, `PreviewFileAccess`), a picture or video as media and anything else as text in a
/// File tab. Beside the chat on the Mac and iPad in landscape, in the Inspector's sheet on iPhone.
extension InspectorModel {
    /// The gateway path: a relative one (a preview's) is in the chat's working folder, as Hermes
    /// resolves it against the session's folder. Nil while that folder isn't known.
    func gatewayPath(of file: ReplyFile) -> String? {
        if file.isAbsolute { return file.path }
        guard let folder = workingFolder, !folder.isEmpty else { return nil }
        return (folder as NSString).appendingPathComponent(file.path)
    }

    func openReplyFile(_ file: ReplyFile) {
        guard let path = gatewayPath(of: file) else { return }
        if file.opensInPreview {
            openPage(url: path, label: file.name)
        } else {
            openFile(path)
        }
    }

    /// The Inspector shows this file now ("Showing" on its card).
    func isShowing(_ file: ReplyFile) -> Bool {
        guard isPresented, let selected, let path = gatewayPath(of: file) else { return false }
        if file.opensInPreview { return selected.kind == .preview && PreviewTarget(path).matches(selected.key) }
        return selected.kind == .file && selected.key == path
    }
}
