#if os(iOS)
import HermesKit
import Observation
import SwiftUI

enum NeoComposerAction: Equatable {
    case photos, camera, files, gatewayFile, skills, commands, paste
}

struct NeoComposerMenuItems: View {
    let supportsImages: Bool
    let showsGatewayFile: Bool
    let showsCatalog: Bool
    let perform: (NeoComposerAction) -> Void

    var body: some View {
        Section {
            Button("Photos", systemImage: "photo.on.rectangle") { perform(.photos) }
                .disabled(!supportsImages)
            Button("Camera", systemImage: "camera") { perform(.camera) }
                .disabled(!supportsImages)
        } header: {
            if !supportsImages { Text("This chat can't send pictures.") }
        }
        Button("Files", systemImage: "folder") { perform(.files) }
        if showsGatewayFile {
            Button("File on Gateway…", systemImage: "externaldrive.connected.to.line.below") { perform(.gatewayFile) }
        }
        if showsCatalog {
            Divider()
            Button("Skills…", systemImage: "book.closed") { perform(.skills) }
            Button("Commands…", systemImage: "slash.circle") { perform(.commands) }
            Divider()
        }
        Button("Paste", systemImage: "doc.on.clipboard") { perform(.paste) }
            .disabled(!Pasteboard.hasImage || !supportsImages)
    }
}

@Observable
final class NeoComposerMedia {
    private var kind: InlineMediaKind?
    private var selection: InlineMediaSelection?

    func open(_ kind: InlineMediaKind, focused: Binding<Bool>) {
        focused.wrappedValue = false
        self.kind = kind
    }

    struct Presentation: ViewModifier {
        @Bindable var media: NeoComposerMedia
        let conversation: ConversationModel

        func body(content: Content) -> some View {
            content
                .fullScreenCover(item: $media.kind, onDismiss: attach) { kind in
                    InlineMediaPicker(kind: kind, onClose: { media.kind = nil }) { selection in
                        media.selection = selection
                        media.kind = nil
                    }
                    .presentationBackground(.clear)
                }
                .onChange(of: conversation.id) {
                    media.selection = nil
                    media.kind = nil
                }
        }

        private func attach() {
            guard let selection = media.selection else { return }
            media.selection = nil
            let target = conversation
            Task {
                var failures = false
                await selection.load { data in
                    if let data, let attachment = await ImageAttachment.make(from: data) {
                        target.attachments.append(attachment)
                    } else {
                        failures = true
                    }
                }
                if failures, target.id == conversation.id {
                    target.attachProblems.append(.attachPicture(name: nil))
                }
            }
        }
    }
}
#endif
