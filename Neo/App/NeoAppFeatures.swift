import Foundation

@MainActor
final class NeoAppFeatures {
    let needsYou = NeedsYouFeed()
    let needsYouBoard = NeedsYouBoardFeed()
    let needsYouWidgets = NeedsYouWidgetFeed()
    /// Each gateway's Tasks, by workspace id (`docs/neo-tasks.md`).
    var taskFeeds: [UUID: TaskFeedModel] = [:]
    /// Each gateway's Routines for every Bot, by workspace id (`docs/neo-tasks.md` §10).
    var routineBoards: [UUID: RoutineBoardModel] = [:]
    /// Each gateway's Library, by workspace id (`docs/neo-library.md`).
    var libraries: [UUID: LibraryModel] = [:]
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
        taskFeeds.removeValue(forKey: id)?.tearDown()
        routineBoards.removeValue(forKey: id)?.tearDown()
        // Its index goes with it, on disk too (`docs/neo-library.md` §4).
        libraries.removeValue(forKey: id)?.tearDown()
        LibraryStore.remove(id)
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
    var needsYouBoard: NeedsYouBoardFeed { neo.needsYouBoard }
    var needsYouWidgets: NeedsYouWidgetFeed { neo.needsYouWidgets }

    /// Reads the request ledger, the Boards' waiting cards and the widget questions together
    /// (`docs/neo-requests.md`).
    func refreshLedger() async {
        let gateways = bots.compactMap { workspaces[$0.id] }
        async let cards: Void = needsYouBoard.refresh(gateways)
        async let widgets: Void = needsYouWidgets.refresh(gateways)
        await needsYou.refresh(gateways)
        await cards
        await widgets
    }

    func invalidateLedger() {
        neo.scheduleRefresh(model: self)
    }
}
