import HermesKit
import OSLog
import QuickLook
import SwiftUI
import UniformTypeIdentifiers

/// A reply with the files and pages a Bot handed over (`docs/neo-desktop-surface.md` §2): its words
/// and widgets as before (`ReplyBody`) between them, and a card where each `MEDIA:` or `::preview`
/// line was, as Hermes Desktop draws them in place.
struct NeoReplyMarkersBody: View {
    let reply: ReplyBody

    var body: some View {
        let segments = ReplyMarkers.split(reply.text, streaming: reply.streaming)
        VStack(alignment: .leading, spacing: 14) {
            ForEach(Array(segments.enumerated()), id: \.offset) { index, segment in
                Group {
                    switch segment {
                    case .markdown(let text):
                        ReplyBody(text: text, streaming: reply.streaming, caches: reply.caches,
                                  inlineWidgets: reply.inlineWidgets, typedAsText: reply.typedAsText)
                    case .marker(let marker):
                        NeoReplyFileCard(marker: marker)
                    }
                }
                .modifier(VoiceOverLandingEnds(isLast: index == segments.count - 1))
            }
        }
    }
}

/// `artifactCard`'s shape for a file a reply handed over or previews: Open shows it in the chat's
/// Inspector (`InspectorModel.openReplyFile`), and a file that isn't a page has Quick Look and
/// Share in its … menu, read through the gateway when the person asks.
struct NeoReplyFileCard: View {
    let marker: ReplyMarker

    @Environment(\.references) private var references
    @State private var export = NeoReplyFileExport()

    var body: some View {
        let file = marker.file
        let inspector = references.conversation?.inspector
        InspectorCard(
            symbol: Self.symbol(file),
            title: file.name,
            detail: Self.detail(marker),
            isShowing: inspector?.isShowing(file) == true,
            open: open,
            menu: offersExport ? AnyView(menu(file)) : nil
        )
        .quickLookPreview($export.quickLook)
        .alert(String(localized: "Couldn't get \(file.name)"), isPresented: $export.showsFailure) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(export.failure ?? "")
        }
        .onDisappear {
            // Not while Quick Look still shows the copy: it goes when the next one replaces it.
            if export.quickLook == nil { export.letGo() }
        }
    }

    /// Quick Look and Share hand a copy to the system, so never for a page: a page shows only in the
    /// Preview, where it reads only its own folder (`PreviewFileAccess`).
    private var offersExport: Bool {
        guard case .file(let file) = marker, file.kind != .page else { return false }
        return references.conversation?.inspector.backend != nil
    }

    private func menu(_ file: ReplyFile) -> some View {
        Menu {
            Button {
                Task { await fetch(file, then: .quickLook) }
            } label: {
                Label("Quick Look", systemImage: "eye")
            }
            Button {
                Task { await fetch(file, then: .share) }
            } label: {
                Label("Share…", systemImage: "square.and.arrow.up")
            }
        } label: {
            Image(systemName: "ellipsis")
                .font(.footnote.weight(.medium))
                .frame(height: 16)
        }
        .menuIndicator(.hidden)
        .cardButton()
        .fixedSize()
        .accessibilityLabel(Text("More for \(file.name)"))
        .background(NeoShareAnchor(url: $export.sharing))
    }

    private func open() {
        let file = marker.file
        if let inspector = references.conversation?.inspector {
            inspector.openReplyFile(file)
        } else if file.isAbsolute {
            // A group room has no Inspector: the file's preview, as a named file opens there.
            references.openInInspector(file.path)
        }
    }

    private func fetch(_ file: ReplyFile, then use: NeoReplyFileExport.Use) async {
        guard let inspector = references.conversation?.inspector, let backend = inspector.backend,
              let path = inspector.gatewayPath(of: file) else { return }
        await export.fetch(path: path, name: file.name, backend: backend, profile: inspector.profile, use: use)
    }

    static func symbol(_ file: ReplyFile) -> String {
        switch file.kind {
        case .picture: "photo"
        case .video: "play.rectangle"
        case .page: "globe"
        case .pdf: "doc.richtext"
        case .other: "doc"
        }
    }

    /// "PDF · from the gateway", "Preview · HTML".
    static func detail(_ marker: ReplyMarker) -> String {
        let file = marker.file
        let format = file.fileExtension.isEmpty ? String(localized: "File") : file.fileExtension.uppercased()
        switch marker {
        case .preview: return String(localized: "Preview · \(format)")
        case .file:
            let kind = switch file.kind {
            case .picture: String(localized: "Picture")
            case .video: String(localized: "Video")
            case .page: String(localized: "Page")
            case .pdf, .other: String(localized: "File")
            }
            return file.kind == .pdf ? String(localized: "PDF · on the gateway") : String(localized: "\(kind) · \(format) · on the gateway")
        }
    }
}

/// A file read through the gateway for Quick Look or Share: a copy in a folder of its own under the
/// app's temporary folder, named by the file's own name, removed when its card leaves the screen or
/// another copy replaces it (`docs/neo-desktop-surface.md` §2.2).
@MainActor
@Observable
final class NeoReplyFileExport {
    enum Use { case quickLook, share }

    var quickLook: URL?
    var sharing: URL?
    var showsFailure = false
    private(set) var failure: String?
    @ObservationIgnored private var folder: URL?

    static let root = FileManager.default.temporaryDirectory.appending(path: "reply-files", directoryHint: .isDirectory)
    private static let log = Logger(subsystem: "dev.supersaiyan.hermesneo", category: "reply-files")

    func fetch(path: String, name: String, backend: BackendClient, profile: String?, use: Use) async {
        do {
            // The same cap as a picture the Inspector shows (`MediaViewing.maxBytes`), asked before the bytes come.
            let (data, _) = try await backend.downloadPicture(path, profile: profile)
            letGo()
            Self.sweepOnce()
            let folder = Self.root.appending(path: UUID().uuidString, directoryHint: .isDirectory)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            let url = folder.appending(path: Self.safeName(name))
            try data.write(to: url, options: .atomic)
            self.folder = folder
            switch use {
            case .quickLook: quickLook = url
            case .share: sharing = url
            }
        } catch {
            Self.log.error("reply file: \((error as NSError).domain, privacy: .public) \((error as NSError).code)")
            failure = Self.describe(error)
            showsFailure = true
        }
    }

    /// Copies an earlier run left behind (it quit with Quick Look open, or was stopped).
    private static var swept = false
    private static func sweepOnce() {
        guard !swept else { return }
        swept = true
        try? FileManager.default.removeItem(at: root)
    }

    func letGo() {
        quickLook = nil
        sharing = nil
        if let folder { try? FileManager.default.removeItem(at: folder) }
        folder = nil
    }

    /// The file's own name, without anything that could step out of its folder.
    static func safeName(_ name: String) -> String {
        let cleaned = name.replacingOccurrences(of: "/", with: "-").replacingOccurrences(of: ":", with: "-")
            .trimmingCharacters(in: CharacterSet(charactersIn: ". ").union(.whitespacesAndNewlines))
        return cleaned.isEmpty ? "file" : cleaned
    }

    static func describe(_ error: any Error) -> String {
        if let error = error as? MediaTooBig {
            return String(localized: "It's \(ByteCountFormatter.string(fromByteCount: error.bytes, countStyle: .file)), more than the app reads at once.")
        }
        let problem = Problem.fileOpen(error, in: .init())
        return problem.cause ?? problem.headline
    }
}

/// Share for a file just read: the system's share sheet, anchored on the card's … button.
private struct NeoShareAnchor: View {
    @Binding var url: URL?

    var body: some View {
        #if os(macOS)
        NeoMacSharePicker(url: $url)
        #else
        Color.clear
            .sheet(item: Binding(get: { url.map(SharedFile.init) }, set: { if $0 == nil { url = nil } })) { file in
                NeoActivitySheet(url: file.url)
            }
        #endif
    }

    private struct SharedFile: Identifiable {
        let url: URL
        var id: URL { url }
    }
}

#if os(macOS)
private struct NeoMacSharePicker: NSViewRepresentable {
    @Binding var url: URL?

    func makeNSView(context: Context) -> NSView { NSView() }

    func updateNSView(_ view: NSView, context: Context) {
        guard let shared = url else { return }
        DispatchQueue.main.async {
            url = nil
            let picker = NSSharingServicePicker(items: [shared])
            picker.show(relativeTo: view.bounds, of: view, preferredEdge: .minY)
        }
    }
}
#else
private struct NeoActivitySheet: UIViewControllerRepresentable {
    let url: URL

    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [url], applicationActivities: nil)
    }

    func updateUIViewController(_ controller: UIActivityViewController, context: Context) {}
}
#endif
