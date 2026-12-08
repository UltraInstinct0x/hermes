import Foundation

@MainActor
final class NeoAppFeatures {
    let needsYou = NeedsYouFeed()
    private var ledgerRefresh: Task<Void, Never>?
    #if os(iOS)
    private let watchRelay = WatchPhoneRelay()
    #endif

    static func makeModel() -> AppModel {
        #if os(iOS)
        // A VoIP push can launch the app; PushKit and CallKit need to be ready for it.
        let box = NeoBox.shared
        #endif
        let model = AppModel()
        #if os(iOS)
        box.bindModel(model)
        #endif
        return model
    }

    func start(model: AppModel) {
        RealtimeTalk.alternateLane = CodexLiveLane.make
        #if os(iOS)
        watchRelay.start(model: model)
        NeoPhone.shared.start(model: model)
        #endif
    }

    func gatewayRemoved(_ id: UUID, installID: String?) {
        needsYou.forgetGateway(id, installID: installID)
        #if os(iOS)
        watchRelay.gatewayRemoved()
        #endif
    }

    func scheduleRefresh(model: AppModel) {
        cancelRefresh()
        ledgerRefresh = Task { [weak model] in
            do { try await Task.sleep(for: .milliseconds(150)) } catch { return }
            await model?.refreshLedger()
        }
    }

    func cancelRefresh() {
        ledgerRefresh?.cancel()
    }
}

extension AppModel {
    var needsYou: NeedsYouFeed { neo.needsYou }

    func refreshLedger() async {
        await needsYou.refresh(bots.compactMap { workspaces[$0.id] })
    }

    func invalidateLedger() {
        neo.scheduleRefresh(model: self)
    }
}
