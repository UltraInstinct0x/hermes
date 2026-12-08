#if os(iOS)
import PhotosUI
import SwiftUI
import UniformTypeIdentifiers

enum InlineMediaKind: String, Identifiable {
    case camera, photos

    var id: Self { self }
}

enum InlineMediaSelection {
    case capture(Data)
    case photos([PhotosPickerItem])
    case systemPhotos([NSItemProvider])

    func load(_ receive: (Data?) async -> Void) async {
        switch self {
        case .capture(let data):
            await receive(data)
        case .photos(let items):
            for item in items {
                await receive(try? await item.loadTransferable(type: Data.self))
            }
        case .systemPhotos(let providers):
            for provider in providers {
                let data: Data? = await withCheckedContinuation { continuation in
                    provider.loadDataRepresentation(forTypeIdentifier: UTType.image.identifier) { data, _ in
                        continuation.resume(returning: data)
                    }
                }
                await receive(data)
            }
        }
    }
}

struct InlineMediaPicker: View {
    let kind: InlineMediaKind
    let onClose: () -> Void
    let onSelect: (InlineMediaSelection) -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.colorSchemeContrast) private var contrast
    @State private var expanded = false
    @GestureState private var dragOffset: CGFloat = 0
    @State private var photos: [PhotosPickerItem] = []
    @State private var camera = InlineCameraSession()
    @State private var showsSystemPicker = false
    @State private var systemSelection: InlineMediaSelection?

    var body: some View {
        GeometryReader { proxy in
            let inset: CGFloat = 12
            let compact = ((proxy.size.height + proxy.safeAreaInsets.top) * 0.575).rounded()
            let large = max(compact, proxy.size.height - inset * 2)
            let height = min(large, max(compact, (expanded ? large : compact) - dragOffset))
            ZStack(alignment: .bottom) {
                Color.clear
                    .background {
                        Color(uiColor: .systemGray4)
                            .opacity(expanded ? 1 : 0)
                            .ignoresSafeArea()
                    }
                    .contentShape(Rectangle())
                    .onTapGesture(perform: onClose)
                    .accessibilityHidden(true)
                tray
                    .frame(height: height)
                    .padding(inset)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .ignoresSafeArea(edges: .bottom)
        .accessibilityAction(.escape, onClose)
        .fullScreenCover(isPresented: $showsSystemPicker, onDismiss: finishSystemSelection) {
            switch kind {
            case .camera:
                SystemCameraPicker { data in
                    if let data { systemSelection = .capture(data) }
                    showsSystemPicker = false
                }
                .ignoresSafeArea()
            case .photos:
                SystemPhotosPicker { providers in
                    if !providers.isEmpty { systemSelection = .systemPhotos(providers) }
                    showsSystemPicker = false
                }
                .ignoresSafeArea()
            }
        }
    }

    private var tray: some View {
        Group {
            switch kind {
            case .camera:
                InlineCameraPanel(camera: camera, active: !showsSystemPicker && systemSelection == nil, brandAccent: brandAccent, onClose: onClose) {
                    onSelect(.capture($0))
                }
                .overlay(alignment: .top) { header }
            case .photos:
                VStack(spacing: 0) {
                    header
                    gallery
                }
            }
        }
        .background(kind == .camera ? Color(uiColor: .systemGray6) : Color(uiColor: .systemBackground))
        .clipShape(.rect(cornerRadius: 40))
        .accessibilityElement(children: .contain)
        .accessibilityAddTraits(.isModal)
    }

    private var header: some View {
        ZStack(alignment: .trailing) {
            Capsule()
                .fill(Color(uiColor: .tertiaryLabel))
                .frame(width: 36, height: 5)
                .frame(width: 100, height: 44)
                .contentShape(Rectangle())
                .gesture(
                    DragGesture(minimumDistance: 8, coordinateSpace: .global)
                        .updating($dragOffset) { value, offset, _ in
                            if !reduceMotion { offset = value.translation.height }
                        }
                        .onEnded { value in
                            if value.predictedEndTranslation.height < -32 { setExpanded(true) }
                            if value.predictedEndTranslation.height > 32 { setExpanded(false) }
                        }
                        .exclusively(before: TapGesture().onEnded { setExpanded(!expanded) })
                )
                .accessibilityElement()
                .accessibilityLabel(expanded ? "Collapse picker" : "Expand picker")
                .accessibilityAddTraits(.isButton)
                .accessibilityAction { setExpanded(!expanded) }
                .accessibilityIdentifier("inlineMediaGrabber")
                .frame(maxWidth: .infinity)

            Button {
                if kind == .camera { camera.stop() }
                showsSystemPicker = true
            } label: {
                InlineMediaChrome(symbol: "arrow.up.right", size: 32, font: .system(size: 14, weight: .semibold))
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(kind == .camera && camera.phase != .running)
            .accessibilityLabel(kind == .camera ? "Open system Camera" : "Open system Photos")
            .padding(.trailing, 22)
        }
        .padding(.top, 10)
    }

    private var gallery: some View {
        ZStack(alignment: .bottom) {
            PhotosPicker(selection: $photos, maxSelectionCount: 4, selectionBehavior: .continuousAndOrdered, matching: .images) { EmptyView() }
                .photosPickerStyle(.inline)
                .photosPickerAccessoryVisibility(.hidden, edges: .all)
            HStack {
                Button(action: onClose) { InlineMediaChrome(symbol: "chevron.left") }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Close photos")
                Spacer()
                if !photos.isEmpty {
                    Button {
                        onSelect(.photos(photos))
                    } label: {
                        Text(photos.count == 1 ? "Add 1 photo" : "Add \(photos.count) photos")
                            .font(.body.weight(.semibold))
                            .padding(.horizontal, 12)
                            .frame(minHeight: 44)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(brandAccent)
                    .foregroundStyle(Color(uiColor: .systemBackground))
                }
            }
            .padding(22)
        }
    }

    private var brandAccent: Color {
        if colorScheme == .dark { return Color(red: 128 / 255, green: 128 / 255, blue: 1) }
        return Color(red: 0, green: 0, blue: (contrast == .increased ? 168 : 201) / 255)
    }

    private func setExpanded(_ value: Bool) {
        withAnimation(reduceMotion ? nil : .spring(duration: 0.38)) { expanded = value }
    }

    private func finishSystemSelection() {
        guard let selection = systemSelection else { return }
        systemSelection = nil
        onSelect(selection)
    }
}

struct InlineMediaChrome: View {
    let symbol: String
    var size: CGFloat = 56
    var font: Font = .title3.weight(.semibold)

    var body: some View {
        Image(systemName: symbol)
            .font(font)
            .foregroundStyle(Color(uiColor: .label))
            .frame(width: size, height: size)
            .modifier(InlineMediaGlass(shape: Circle(), interactive: true))
            .contentShape(Circle())
    }
}

struct InlineMediaGlass<Surface: Shape>: ViewModifier {
    let shape: Surface
    var interactive = false

    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.colorSchemeContrast) private var contrast

    func body(content: Content) -> some View {
        if reduceTransparency || contrast == .increased {
            content
                .background(Color(uiColor: .secondarySystemBackground), in: shape)
                .overlay { shape.stroke(Color(uiColor: .separator), lineWidth: 1) }
        } else if interactive {
            content.glassEffect(.regular.interactive(), in: shape)
        } else {
            content.glassEffect(.regular, in: shape)
        }
    }
}

private struct SystemPhotosPicker: UIViewControllerRepresentable {
    let onSelection: ([NSItemProvider]) -> Void

    func makeUIViewController(context: Context) -> PHPickerViewController {
        var configuration = PHPickerConfiguration()
        configuration.filter = .images
        configuration.selectionLimit = 4
        configuration.selection = .ordered
        let picker = PHPickerViewController(configuration: configuration)
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ picker: PHPickerViewController, context: Context) {}

    func makeCoordinator() -> Coordinator { Coordinator(onSelection: onSelection) }

    final class Coordinator: NSObject, PHPickerViewControllerDelegate {
        let onSelection: ([NSItemProvider]) -> Void

        init(onSelection: @escaping ([NSItemProvider]) -> Void) {
            self.onSelection = onSelection
        }

        func picker(_ picker: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
            onSelection(results.map(\.itemProvider))
        }
    }
}
#endif
