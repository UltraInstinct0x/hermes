#if os(iOS)
import AVFoundation
import SwiftUI
import UIKit

@Observable
final class InlineCameraSession {
    enum Phase { case starting, running, denied, unavailable, paused }

    private(set) var phase = Phase.starting
    private(set) var isCapturing = false
    var flash = AVCaptureDevice.FlashMode.off
    private var position = AVCaptureDevice.Position.back
    private var generation = 0
    private var catcher: InlinePhotoCapture?

    @ObservationIgnored private let pipeline = InlineCapturePipeline()
    @ObservationIgnored private var sessionObservers: [any NSObjectProtocol] = []
    @ObservationIgnored var angle: CGFloat = 90
    var session: AVCaptureSession { pipeline.session }

    func start() async {
        generation += 1
        let attempt = generation
        guard DeviceCamera.isAvailable else { phase = .unavailable; return }
        phase = .starting
        let allowed = await Self.authorize()
        guard attempt == generation, !Task.isCancelled else { return }
        guard allowed else { phase = .denied; return }
        let wanted = position
        let configured: Bool = await withCheckedContinuation { continuation in
            pipeline.queue.async { [pipeline] in
                continuation.resume(returning: pipeline.configure(position: wanted))
            }
        }
        guard attempt == generation, !Task.isCancelled else { return }
        guard configured else { phase = .unavailable; return }
        observeSession(attempt: attempt)
        await withCheckedContinuation { continuation in
            pipeline.queue.async { [pipeline] in
                if !pipeline.session.isRunning { pipeline.session.startRunning() }
                continuation.resume()
            }
        }
        guard attempt == generation, !Task.isCancelled, phase == .starting else { return }
        updateSessionPhase()
    }

    func stop() {
        generation += 1
        removeSessionObservers()
        phase = .starting
        isCapturing = false
        catcher = nil
        pipeline.queue.async { [pipeline] in pipeline.session.stopRunning() }
    }

    private func observeSession(attempt: Int) {
        removeSessionObservers()
        let names: [Notification.Name] = [
            AVCaptureSession.wasInterruptedNotification, AVCaptureSession.interruptionEndedNotification,
            AVCaptureSession.runtimeErrorNotification, AVCaptureSession.didStartRunningNotification,
        ]
        sessionObservers = names.map { name in
            NotificationCenter.default.addObserver(forName: name, object: session, queue: nil) { [weak self] _ in
                DispatchQueue.main.async { [weak self] in
                    guard let self, self.generation == attempt else { return }
                    if name == AVCaptureSession.runtimeErrorNotification {
                        self.phase = .paused
                    } else {
                        self.updateSessionPhase()
                    }
                    if self.phase == .paused {
                        self.isCapturing = false
                        self.catcher = nil
                    }
                }
            }
        }
    }

    private func removeSessionObservers() {
        for observer in sessionObservers { NotificationCenter.default.removeObserver(observer) }
        sessionObservers.removeAll()
    }

    private func updateSessionPhase() {
        phase = session.isRunning && !session.isInterrupted ? .running : .paused
    }

    func flip() {
        let next: AVCaptureDevice.Position = position == .back ? .front : .back
        guard !isCapturing, AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: next) != nil else { return }
        position = next
        pipeline.queue.async { [pipeline] in _ = pipeline.configure(position: next) }
    }

    func capture(completion: @escaping @MainActor (Data?) -> Void) {
        guard phase == .running, !isCapturing else { return }
        isCapturing = true
        let captureID = UUID()
        let catcher = InlinePhotoCapture(id: captureID) { [weak self] data in
            Task { @MainActor in
                guard let self, self.catcher?.id == captureID else { return }
                self.isCapturing = false
                self.catcher = nil
                completion(data)
            }
        }
        self.catcher = catcher
        let requested = flash
        let angle = angle
        pipeline.queue.async { [pipeline] in
            guard pipeline.session.isRunning, !pipeline.session.isInterrupted else {
                catcher.completion(nil)
                return
            }
            let output = pipeline.output
            let settings = AVCapturePhotoSettings(format: [AVVideoCodecKey: AVVideoCodecType.jpeg])
            if output.supportedFlashModes.contains(requested) { settings.flashMode = requested }
            if let connection = output.connection(with: .video), connection.isVideoRotationAngleSupported(angle) {
                connection.videoRotationAngle = angle
            }
            output.capturePhoto(with: settings, delegate: catcher)
        }
    }

    private static func authorize() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized: true
        case .notDetermined: await AVCaptureDevice.requestAccess(for: .video)
        default: false
        }
    }

}

/// The queue owns capture configuration and I/O; only the preview layer binds the session on main.
private nonisolated final class InlineCapturePipeline: @unchecked Sendable {
    let queue = DispatchQueue(label: "hermes.composer.camera")
    let session = AVCaptureSession()
    let output = AVCapturePhotoOutput()

    func configure(position: AVCaptureDevice.Position) -> Bool {
        guard let camera = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: position) ?? AVCaptureDevice.default(for: .video),
              let input = try? AVCaptureDeviceInput(device: camera) else { return false }
        session.beginConfiguration()
        defer { session.commitConfiguration() }
        session.sessionPreset = .photo
        let previous = session.inputs
        for existing in previous { session.removeInput(existing) }
        guard session.canAddInput(input) else {
            for existing in previous where session.canAddInput(existing) { session.addInput(existing) }
            return false
        }
        session.addInput(input)
        if !session.outputs.contains(output) {
            guard session.canAddOutput(output) else { return false }
            session.addOutput(output)
        }
        return true
    }
}

private nonisolated final class InlinePhotoCapture: NSObject, AVCapturePhotoCaptureDelegate, @unchecked Sendable {
    let id: UUID
    let completion: @Sendable (Data?) -> Void

    init(id: UUID, completion: @escaping @Sendable (Data?) -> Void) {
        self.id = id
        self.completion = completion
    }

    func photoOutput(_ output: AVCapturePhotoOutput, didFinishProcessingPhoto photo: AVCapturePhoto, error: (any Error)?) {
        completion(error == nil ? photo.fileDataRepresentation() : nil)
    }
}

struct InlineCameraPanel: View {
    @Bindable var camera: InlineCameraSession
    let active: Bool
    let onClose: () -> Void
    let onPicture: (Data) -> Void

    @Environment(\.scenePhase) private var scenePhase
    @State private var failedShot = false

    var body: some View {
        ZStack(alignment: .bottom) {
            preview
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            VStack(spacing: 8) {
                if failedShot {
                    Text("That picture did not save. Try again.")
                        .font(.footnote)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .glassEffect(in: Capsule())
                        .accessibilityAddTraits(.updatesFrequently)
                }
                HStack {
                    Button(action: onClose) { InlineMediaChrome(symbol: "chevron.left") }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Close camera")
                    Spacer()
                    shutter
                    Spacer()
                    options
                }
            }
            .padding(22)
        }
        .task(id: active && scenePhase != .background) {
            if active && scenePhase != .background {
                await camera.start()
            } else {
                camera.stop()
            }
        }
        .onDisappear { camera.stop() }
    }

    @ViewBuilder
    private var preview: some View {
        switch camera.phase {
        case .starting:
            ProgressView().accessibilityLabel("Starting the camera")
        case .running:
            InlineVideoPreview(camera: camera)
        case .denied:
            VStack(spacing: 16) {
                Text("The camera is off. You can still pick photos from your library.")
                Button("Open Settings") { DeviceSetup.openSettings(.camera) }
                    .buttonStyle(.borderedProminent)
                    .frame(minHeight: 44)
            }
            .multilineTextAlignment(.center)
            .padding(24)
        case .unavailable:
            Text("This device has no camera to use here. You can still attach photos or files.")
                .multilineTextAlignment(.center)
                .padding(24)
                .accessibilityIdentifier("inlineCameraUnavailable")
        case .paused:
            Text("The camera is temporarily unavailable. You can still attach photos or files.")
                .multilineTextAlignment(.center)
                .padding(24)
        }
    }

    private var shutter: some View {
        Button {
            failedShot = false
            camera.capture { data in
                if let data { onPicture(data) } else { failedShot = camera.phase == .running }
            }
        } label: {
            ZStack {
                Circle().stroke(Color(uiColor: .systemBackground), lineWidth: 4).frame(width: 76, height: 76)
                Circle().fill(Color(uiColor: .systemBackground)).frame(width: 62, height: 62)
            }
            .frame(width: 80, height: 80)
            .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .disabled(camera.phase != .running || camera.isCapturing)
        .opacity(camera.phase == .running ? 1 : 0.4)
        .accessibilityLabel("Take picture")
    }

    private var options: some View {
        Menu {
            Button("Flip camera", systemImage: "arrow.triangle.2.circlepath.camera") { camera.flip() }
            Picker("Flash", selection: $camera.flash) {
                Text("Flash off").tag(AVCaptureDevice.FlashMode.off)
                Text("Flash on").tag(AVCaptureDevice.FlashMode.on)
                Text("Flash auto").tag(AVCaptureDevice.FlashMode.auto)
            }
        } label: {
            InlineMediaChrome(symbol: "ellipsis")
        }
        .disabled(camera.phase != .running || camera.isCapturing)
        .accessibilityLabel("Camera options")
    }
}

private struct InlineVideoPreview: UIViewRepresentable {
    let camera: InlineCameraSession

    func makeUIView(context: Context) -> PreviewView {
        let view = PreviewView()
        view.previewLayer.session = camera.session
        view.previewLayer.videoGravity = .resizeAspectFill
        view.camera = camera
        return view
    }

    func updateUIView(_ view: PreviewView, context: Context) { view.setNeedsLayout() }

    final class PreviewView: UIView {
        weak var camera: InlineCameraSession?
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
        var previewLayer: AVCaptureVideoPreviewLayer { layer as! AVCaptureVideoPreviewLayer }

        override func layoutSubviews() {
            super.layoutSubviews()
            let angle: CGFloat = switch window?.windowScene?.effectiveGeometry.interfaceOrientation {
            case .landscapeRight: 0
            case .landscapeLeft: 180
            case .portraitUpsideDown: 270
            default: 90
            }
            camera?.angle = angle
            if let connection = previewLayer.connection, connection.isVideoRotationAngleSupported(angle) {
                connection.videoRotationAngle = angle
            }
        }
    }
}

struct SystemCameraPicker: UIViewControllerRepresentable {
    let onFinish: (Data?) -> Void

    func makeUIViewController(context: Context) -> UIImagePickerController {
        let picker = UIImagePickerController()
        picker.sourceType = .camera
        picker.delegate = context.coordinator
        return picker
    }

    func updateUIViewController(_ controller: UIImagePickerController, context: Context) {}

    func makeCoordinator() -> Coordinator { Coordinator(onFinish: onFinish) }

    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        let onFinish: (Data?) -> Void

        init(onFinish: @escaping (Data?) -> Void) { self.onFinish = onFinish }

        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            guard let image = info[.originalImage] as? UIImage else { onFinish(nil); return }
            Task { @MainActor in
                let data = await Task.detached(priority: .userInitiated) { image.jpegData(compressionQuality: 0.9) }.value
                onFinish(data)
            }
        }

        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) { onFinish(nil) }
    }
}
#endif
