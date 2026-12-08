#if os(iOS)
import HermesKit
import Observation
import SwiftUI

@Observable
final class NeoComposerMedia {
    private var kind: InlineMediaKind?
    private var selection: InlineMediaSelection?

    @ViewBuilder
    func buttons(focused: Binding<Bool>, supportsImages: Bool) -> some View {
        Button("Photos", systemImage: "photo.on.rectangle") { self.open(.photos, focused: focused) }
            .disabled(!supportsImages)
        Button("Camera", systemImage: "camera") { self.open(.camera, focused: focused) }
            .disabled(!supportsImages)
    }

    private func open(_ kind: InlineMediaKind, focused: Binding<Bool>) {
        focused.wrappedValue = false
        self.kind = kind
    }

    struct Presentation: ViewModifier {
        @Bindable var media: NeoComposerMedia
        let conversation: ConversationModel
        @Binding var error: String?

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
                    error = String(localized: "A photo couldn't be opened. Try picking it again.")
                }
            }
        }
    }
}
#endif
