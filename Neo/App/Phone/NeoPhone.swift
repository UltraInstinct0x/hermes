#if os(iOS)
import Foundation
import HermesBox
import HermesKit
import HermesPush
import Observation
import OSLog
import UIKit
import UserNotifications

/// Hermes Neo: "Phone for your Bots" (docs/neo-phone.md). The person chooses what this iPhone shares with their Bots
/// (calendar, reminders, alarms and timers, a list of Shortcuts). Neo sends a copy to the box plugin
/// `hermes-bot-phone`; a Bot reads that copy and asks for changes there. Neo applies a change when it is woken by a
/// push or comes to the foreground: an add the person lets Bots make without asking applies at once, everything else
/// waits for Approve. The design follows Hermes Conduit's phone sharing (https://github.com/kaishi00/hermes-conduit,
/// MIT License, Copyright (c) 2026 kaishi00).
@MainActor
@Observable
final class NeoPhone {
    static let shared = NeoPhone()

    private(set) var sharing: PhoneSharing
    private(set) var shortcuts: [PhoneSnapshot.Shortcut]
    /// Changes waiting for the person's answer, oldest first.
    private(set) var waiting: [PhoneChange] = []
    /// The change shown for an answer in the app (a notification was tapped, or a row in Settings).
    var presented: PhoneChange?
    private(set) var lastSync: Date?
    private(set) var failure: CalmFailure?
    private(set) var boxInfo: PhoneBoxInfo?
    private(set) var isSyncing = false
    /// The last few changes Neo made or turned down, for Settings.
    private(set) var recent: [(summary: String, outcome: PhoneOutcome.Result, at: Date)] = []
    /// Every change this phone answered, by id, kept across launches: the asking Bot's step shows it (docs/neo-phone.md §2).
    private(set) var outcomes: PhoneChangeOutcomes
    /// Phone change alerts: the change's words, or only its kind (docs/neo-phone.md §4). Kept in the App Group, where
    /// the notification service reads it; Neo's own phone notifications follow it too.
    var alertDetail: PhoneNotice.AlertDetail = PhoneNotice.alertDetail(in: PushShared.current.defaults) {
        didSet { PhoneNotice.setAlertDetail(alertDetail, in: PushShared.current.defaults) }
    }

    @ObservationIgnored let calendar = NeoPhoneCalendar()
    @ObservationIgnored let alarms: any NeoPhoneAlarmSource
    @ObservationIgnored private let runner = NeoShortcutRunner()
    @ObservationIgnored private weak var app: AppModel?
    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private var handled: PhoneHandledChanges
    @ObservationIgnored private var observer: (any NSObjectProtocol)?
    @ObservationIgnored private var syncTask: Task<Void, Never>?
    @ObservationIgnored private let transport = NeoPhoneTransport()
    @ObservationIgnored private let log = Logger(subsystem: "dev.supersaiyan.hermesneo", category: "Phone")

    static let sharingKey = "neo.phone.sharing.v1"
    static let shortcutsKey = "neo.phone.shortcuts.v1"
    static let handledKey = "neo.phone.handled.v1"
    static let outcomesKey = "neo.phone.outcomes.v1"
    static let deviceKey = "neo.phone.device.v1"
    /// Foreground syncs closer together than this are skipped: switching apps shouldn't send the calendar each time.
    static let foregroundInterval: TimeInterval = 60
    static let shortcutLimit = 50

    private init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        sharing = defaults.data(forKey: Self.sharingKey).flatMap { try? JSONDecoder().decode(PhoneSharing.self, from: $0) } ?? PhoneSharing()
        shortcuts = defaults.data(forKey: Self.shortcutsKey).flatMap { try? JSONDecoder().decode([PhoneSnapshot.Shortcut].self, from: $0) } ?? []
        handled = defaults.data(forKey: Self.handledKey).flatMap { try? JSONDecoder().decode(PhoneHandledChanges.self, from: $0) }
            ?? PhoneHandledChanges()
        outcomes = PhoneChangeOutcomes.decode(defaults.data(forKey: Self.outcomesKey))
        alarms = NeoPhoneAlarmSources.system(defaults: defaults)
    }

    /// The app is up: sync now and whenever it comes back to the foreground.
    func start(model: AppModel) {
        app = model
        guard observer == nil else { return }
        observer = NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { NeoPhone.shared.foregrounded() }
        }
        guard sharing.sharesAnything else { return }
        Task {
            await NeoBox.shared.ensurePaired(quietly: true)
            await NeoBox.shared.push.setDeviceTokenWanted(true, phoneDevice: deviceID, phoneKey: sealKey)
            await sync()
        }
    }

    /// The public half of this phone's key for its change notifications (made once, kept in the Keychain group the
    /// notification service reads): the box seals a change's words to it, so APNs carries only kind-level text
    /// (docs/neo-phone.md §4). Nil if the Keychain refuses; the alerts then say only what kind of change it is.
    private var sealKey: String? {
        do {
            return try PushShared.current.deviceKey(installation: PhoneNotice.keySlot, create: true)?.publicKeyBase64
        } catch {
            log.error("phone notification key unavailable: \(String(describing: type(of: error)), privacy: .public)")
            return nil
        }
    }

    private func foregrounded() {
        guard sharing.sharesAnything, (lastSync.map { Date.now.timeIntervalSince($0) > Self.foregroundInterval } ?? true) else { return }
        Task { await sync() }
    }

    /// This phone's id on the box: random, made once, never the device's own.
    var deviceID: String {
        if let id = defaults.string(forKey: Self.deviceKey) { return id }
        let id = "ph-" + UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased().prefix(24)
        defaults.set(id, forKey: Self.deviceKey)
        return id
    }

    // MARK: choices

    /// Turns one area on or off. On asks iOS for the permission first; a refusal leaves it off.
    func set(_ area: PhoneArea, _ on: Bool) async {
        var next = sharing
        if on {
            let granted: Bool = switch area {
            case .calendar: await calendar.requestEvents()
            case .reminders: await calendar.requestReminders()
            case .alarms: await alarms.requestAccess()
            case .shortcuts: true
            }
            guard granted else {
                failure = CalmFailure(sentence: Self.permissionSentence(area), details: "\(area.rawValue): permission refused", retry: .reconnect)
                return
            }
        }
        switch area {
        case .calendar: next.calendar = on
        case .reminders: next.reminders = on
        case .alarms: next.alarms = on
        case .shortcuts: next.shortcuts = on
        }
        await apply(next)
    }

    func setAutoAdd(_ on: Bool) async {
        var next = sharing
        next.autoAdd = on
        await apply(next)
    }

    private func apply(_ next: PhoneSharing) async {
        let wasSharing = sharing.sharesAnything
        sharing = next
        save(next, key: Self.sharingKey)
        failure = nil
        if next.sharesAnything {
            // Quietly: without a box the plugin is still reached through Bot Mode; only the wake waits for pairing.
            if !wasSharing { await NeoBox.shared.ensurePaired(quietly: true) }
            await NeoBox.shared.push.setDeviceTokenWanted(true, phoneDevice: deviceID, phoneKey: sealKey)
            await sync()
        } else {
            await NeoBox.shared.push.setDeviceTokenWanted(false)
            waiting = []
            await forget()
        }
    }

    func addShortcut(_ name: String, note: String?) async {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, shortcuts.count < Self.shortcutLimit,
              !shortcuts.contains(where: { $0.name.compare(trimmed, options: .caseInsensitive) == .orderedSame }) else { return }
        let cleanNote = (note ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        shortcuts.append(.init(name: String(trimmed.prefix(100)), note: cleanNote.isEmpty ? nil : String(cleanNote.prefix(200))))
        save(shortcuts, key: Self.shortcutsKey)
        if sharing.shortcuts { await sync() }
    }

    func removeShortcuts(at offsets: IndexSet) async {
        shortcuts.remove(atOffsets: offsets)
        save(shortcuts, key: Self.shortcutsKey)
        if sharing.shortcuts { await sync() }
    }

    private func save(_ value: some Encodable, key: String) {
        if let data = try? JSONEncoder().encode(value) { defaults.set(data, forKey: key) }
    }

    // MARK: the box

    /// The box plugin's routes: through the box's BFF with this phone's device token when it is paired with the box
    /// on this gateway, otherwise straight to Bot Mode with its own sign-in (both reach the same `hermes serve`).
    func link() -> PhoneLink? {
        guard let backend = botModeBackend() else { return NeoBox.shared.phoneLink(for: nil, transport: transport) }
        if let box = NeoBox.shared.phoneLink(for: backend, transport: transport) { return box }
        return PhoneLink(baseURL: backend.baseURL, transport: transport, headers: { await backend.authorizationHeaders() })
    }

    /// The waiting changes a Bot of `workspace`'s gateway asked for, by its profile, for Bots → Needs You: the box
    /// names the Bot (`PhoneChange.profile`), and the gateway must be the one this phone shares with.
    func waiting(in workspace: BotWorkspace, profiles: Set<String>) -> [PhoneChange] {
        guard let host = workspace.roster?.backendClient.baseURL.host(), link()?.baseURL.host() == host else { return [] }
        return waiting.filter { $0.profile.map(profiles.contains) == true }
    }

    private func botModeBackend() -> BackendClient? {
        guard let app else { return nil }
        let workspaces = [app.currentWorkspace].compactMap { $0 } + app.bots.compactMap { app.workspaces[$0.id] }
        return workspaces.lazy.compactMap { $0.roster?.backendClient }.first
    }

    /// Sends what this phone shares and handles the changes waiting for it.
    func sync() async {
        guard sharing.sharesAnything else { return }
        if let syncTask { return await syncTask.value }
        let task = Task { await runSync() }
        syncTask = task
        await task.value
        syncTask = nil
    }

    private func runSync() async {
        guard let link = link() else {
            failure = CalmFailure(sentence: "Add your gateway and turn on Bot Mode, then try again.", details: "no Bot Mode", retry: .reconnect)
            return
        }
        isSyncing = true
        defer { isSyncing = false }
        await resendOutcomes()
        do {
            let changes = try await link.sync(await snapshot())
            lastSync = .now
            failure = nil
            await handle(changes, from: link, viaPush: false)
        } catch let error as PhoneLinkError {
            failure = CalmFailure(sentence: error.calmSentence, details: error.detail, retry: .reconnect)
            log.error("sync failed: \(error.detail, privacy: .public)")
        } catch {
            let fault = error as NSError
            failure = CalmFailure(sentence: "Neo couldn't send what this phone shares. Retry.", details: "\(fault.domain) \(fault.code)", retry: .reconnect)
        }
        if boxInfo == nil { await checkBox() }
    }

    /// Reads whether the box can wake this phone (`GET /info`).
    func checkBox() async {
        guard let link = link() else { return }
        boxInfo = try? await link.info()
    }

    private func forget() async {
        guard let link = link() else { return }
        do {
            try await link.forget(deviceID: deviceID)
        } catch {
            log.error("forget failed: \((error as? PhoneLinkError)?.detail ?? "error", privacy: .public)")
        }
    }

    private func snapshot() async -> PhoneSnapshot {
        let now = Date.now
        var datasets = PhoneSnapshot.Datasets()
        if sharing.calendar || sharing.reminders {
            datasets.calendars = calendar.calendars(events: sharing.calendar, reminders: sharing.reminders)
        }
        if sharing.calendar { datasets.events = calendar.events(now: now) }
        if sharing.reminders { datasets.reminders = await calendar.reminders(now: now) }
        if sharing.alarms { datasets.alarms = alarms.alarms(now: now) }
        if sharing.shortcuts { datasets.shortcuts = shortcuts }
        let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String
        return PhoneSnapshot(device: .init(id: deviceID, name: UIDevice.current.model, timeZone: TimeZone.current.identifier, appVersion: version),
                             sharing: sharing, datasets: datasets)
    }

    // MARK: changes

    /// A push woke the app for a change (silent for an add, or with its approval notification).
    /// `info` is the push's `neoPhone` part. The completion runs on the main actor, as UIKit needs.
    static func wake(_ info: [String: Any], completion: @escaping @Sendable (UIBackgroundFetchResult) -> Void) {
        shared.wake(device: info["deviceId"] as? String, completion: completion)
    }

    private func wake(device: String?, completion: @escaping @Sendable (UIBackgroundFetchResult) -> Void) {
        Task {
            guard sharing.sharesAnything, let link = link() else { return completion(.noData) }
            if let device, device != deviceID { return completion(.noData) }
            do {
                let changes = try await link.changes(deviceID: deviceID)
                await handle(changes, from: link, viaPush: true)
                completion(.newData)
            } catch {
                completion(.failed)
            }
        }
    }

    private func handle(_ changes: [PhoneChange], from link: PhoneLink, viaPush: Bool) async {
        let names = shortcuts.map(\.name)
        var asking: [PhoneChange] = []
        for change in changes {
            switch PhoneGate.decide(change, sharing: sharing, listedShortcuts: names, handled: handled.contains(change.id)) {
            case .skip:
                continue
            case .refuse(let note):
                claim(change.id)
                await report(change, .failed, note: note, via: link, byPerson: false)
            case .apply:
                await perform(change, via: link, announce: true, byPerson: false)
            case .ask:
                asking.append(change)
            }
        }
        waiting = asking
        if presented.map({ shown in !asking.contains { $0.id == shown.id } }) ?? false { presented = nil }
        // A change found by a sync (no push, or the push was missed) still gets its notification.
        if !viaPush { await notifyMissing(asking) }
    }

    /// Changes waiting for an answer, read again (`GET /changes`) when Needs You opens: a change whose push never
    /// came still shows there and in the asking Bot's chat. Nothing is sent and no notification is posted again.
    /// A chat names a change Neo hasn't heard of: nothing woke this phone for it (no push on a simulator or with
    /// notifications off), so the box's changes are read once for it, and its card shows when it's waiting.
    func lookUp(_ id: String) {
        guard !waiting.contains(where: { $0.id == id }), !handled.contains(id), outcomes[id] == nil,
              lookedUp.insert(id).inserted else { return }
        Task { await refreshWaiting() }
    }

    @ObservationIgnored private var lookedUp: Set<String> = []

    func refreshWaiting() async {
        guard sharing.sharesAnything, let link = link(), let changes = try? await link.changes(deviceID: deviceID) else { return }
        await handle(changes, from: link, viaPush: true)
    }

    /// Approve, for the change the person saw.
    func approve(_ id: String) async {
        guard let (change, link) = await find(id) else { return }
        await perform(change, via: link, announce: false, byPerson: true)
    }

    /// Decline, for the change the person saw.
    func decline(_ id: String) async {
        guard let (change, link) = await find(id) else { return }
        claim(change.id)
        await report(change, .dismissed, note: nil, via: link, byPerson: true)
    }

    /// Opens the answer for a change in the app (a notification's tap).
    func present(_ id: String) async {
        guard let (change, _) = await find(id) else { return }
        presented = change
    }

    /// The change by id: in hand, or fetched (a notification answered from a cold start). Nil when it was answered
    /// already, is past its time, or the person stopped sharing what it needs.
    private func find(_ id: String) async -> (PhoneChange, PhoneLink)? {
        guard !handled.contains(id), let link = link() else { return nil }
        var change = waiting.first { $0.id == id }
        if change == nil {
            change = (try? await link.changes(deviceID: deviceID))?.first { $0.id == id }
        }
        guard let change else {
            waiting.removeAll { $0.id == id }
            return nil
        }
        if case .refuse(let note) = PhoneGate.decide(change, sharing: sharing, listedShortcuts: shortcuts.map(\.name), handled: false) {
            claim(id)
            await report(change, .failed, note: note, via: link, byPerson: false)
            return nil
        }
        return (change, link)
    }

    private func claim(_ id: String) {
        handled.claim(id)
        save(handled, key: Self.handledKey)
        waiting.removeAll { $0.id == id }
        if presented?.id == id { presented = nil }
        UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: [NeoPhoneNotifications.identifier(id)])
    }

    private func perform(_ change: PhoneChange, via link: PhoneLink, announce: Bool, byPerson: Bool) async {
        // Claimed first: a second wake while this one runs must not apply it again.
        claim(change.id)
        do {
            let result = try await run(change)
            await report(change, .applied, note: nil, result: result.output, itemID: result.itemID, via: link, byPerson: byPerson)
            if announce { await NeoPhoneNotifications.announce(change) }
        } catch {
            let note = (error as? any LocalizedError)?.errorDescription ?? "Neo couldn't make that change."
            await report(change, .failed, note: note, via: link, byPerson: byPerson)
            await NeoPhoneNotifications.announceFailure(change, note: note)
        }
    }

    private func run(_ change: PhoneChange) async throws -> (itemID: String?, output: String?) {
        switch change.kind.area {
        case .calendar, .reminders:
            return (try await calendar.apply(change), nil)
        case .alarms:
            return (try await alarms.apply(change, now: .now), nil)
        case .shortcuts:
            let output = try await runner.run(name: change.fields.shortcut ?? "", input: change.fields.input)
            return (nil, output.map { String($0.prefix(4000)) })
        }
    }

    private func report(_ change: PhoneChange, _ outcome: PhoneOutcome.Result, note: String?, result: String? = nil, itemID: String? = nil,
                        via link: PhoneLink, byPerson: Bool) async {
        recent.insert((change.summary, outcome, .now), at: 0)
        if recent.count > 10 { recent.removeLast(recent.count - 10) }
        record(change, outcome, note: note, byPerson: byPerson)
        do {
            try await link.report(PhoneOutcome(deviceID: deviceID, changeID: change.id, outcome: outcome, note: note, result: result, itemID: itemID))
        } catch {
            // The box keeps it waiting; the next sync hands it over again and `handled` answers it once more as done.
            log.error("outcome not sent: \((error as? PhoneLinkError)?.detail ?? "error", privacy: .public)")
            handledUnsent.append(PhoneOutcome(deviceID: deviceID, changeID: change.id, outcome: outcome, note: note, result: result, itemID: itemID))
        }
    }

    /// Keeps the answer by the change's id, for the asking Bot's step, and when the person answered, leaves a receipt in
    /// that Bot's chat as an answered request does (docs/neo-phone.md §2). Once per change: a resent outcome is the same.
    private func record(_ change: PhoneChange, _ outcome: PhoneOutcome.Result, note: String?, byPerson: Bool) {
        let answer: PhoneChangeOutcomes.Entry.Answer = switch outcome {
        case .applied: .applied
        case .dismissed: .declined
        case .failed: .failed
        }
        let isNew = outcomes[change.id] == nil
        let entry = PhoneChangeOutcomes.Entry(id: change.id, answer: answer, approvedByPerson: byPerson && answer != .declined,
                                              at: .now, summary: change.summary, kind: change.kind, note: note)
        outcomes.record(entry)
        if let data = outcomes.encoded() { defaults.set(data, forKey: Self.outcomesKey) }
        guard isNew, byPerson, let app else { return }
        for conversation in app.phoneChangeChats(change.id) {
            conversation.addReceipt("\(entry.line): \(VisibleText.of(entry.summary))", symbol: entry.symbol)
        }
    }

    /// Outcomes the box didn't get yet; sent again on the next sync.
    @ObservationIgnored private var handledUnsent: [PhoneOutcome] = []

    func resendOutcomes() async {
        guard !handledUnsent.isEmpty, let link = link() else { return }
        let pending = handledUnsent
        handledUnsent = []
        for outcome in pending {
            do { try await link.report(outcome) } catch PhoneLinkError.refused { continue } catch { handledUnsent.append(outcome) }
        }
    }

    /// Posts the approval notification for changes the box's push didn't bring (none delivered for that id).
    private func notifyMissing(_ changes: [PhoneChange]) async {
        guard !changes.isEmpty else { return }
        let delivered = Set(await UNUserNotificationCenter.current().deliveredNotifications().compactMap {
            NeoPhoneNotifications.changeID($0.request.content.userInfo)
        })
        for change in changes where !delivered.contains(change.id) {
            await NeoPhoneNotifications.ask(change)
        }
    }

    /// The Shortcuts app's answer to a run (`hermesneo://shortcut-result/…`).
    func open(_ url: URL) -> Bool { runner.handle(url) }

    // MARK: setup (docs/setup.md)

    var setup: SetupStatus {
        let id = "neo.phone"
        let title = "Phone for your Bots"
        guard sharing.sharesAnything else {
            return SetupStatus(id: id, state: .notSetUp, title: title, detail: "Nothing on this iPhone is shared with your Bots.")
        }
        if let failure, failure.details.hasPrefix("HTTP 404 on /api/plugins") {
            return SetupStatus(id: id, state: .notSetUp, title: title, detail: failure.sentence, steps: [
                SetupStep("On your gateway's computer, install the box plugin from hermes-bot-app and enable it:",
                          command: "hermes plugins enable hermes-bot-phone"),
                .restartGateway,
            ])
        }
        if let denied = deniedArea {
            return SetupStatus(id: id, state: .limited, title: title, detail: Self.permissionSentence(denied),
                               fallback: "Bots can't see or change \(denied.noun) until Neo is allowed.", fix: .openSettings)
        }
        if failure != nil { return SetupStatus(id: id, state: .unknown, title: title, detail: failure?.sentence) }
        if boxInfo?.wake != .ready || !NeoBox.shared.isPaired {
            return SetupStatus(id: id, state: .limited, title: title, detail: "Shared with your Bots.",
                               fallback: "Your box can't wake this phone yet, so changes wait until you open Neo.")
        }
        return SetupStatus(id: id, state: .ready, title: title, detail: "Shared with your Bots. Changes reach this phone right away.")
    }

    private var deniedArea: PhoneArea? {
        if sharing.calendar, !calendar.eventsAuthorized { return .calendar }
        if sharing.reminders, !calendar.remindersAuthorized { return .reminders }
        if sharing.alarms, !alarms.authorized { return .alarms }
        return nil
    }

    static func permissionSentence(_ area: PhoneArea) -> String {
        switch area {
        case .calendar: "Neo isn't allowed to use your calendar. Allow Full Access in Settings, Neo, Calendars."
        case .reminders: "Neo isn't allowed to use your reminders. Allow Full Access in Settings, Neo, Reminders."
        case .alarms: "Neo isn't allowed to set alarms. Allow it in Settings, Neo, Alarms."
        case .shortcuts: "Shortcuts need nothing from iOS."
        }
    }
}

/// HTTP for the box plugin: no cookies, no cache, and redirects only within the same server, so a sign-in never
/// follows one elsewhere.
nonisolated struct NeoPhoneTransport: HTTPTransport {
    private let session: URLSession

    init() {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpCookieStorage = nil
        configuration.httpShouldSetCookies = false
        configuration.urlCache = nil
        configuration.timeoutIntervalForRequest = 20
        session = URLSession(configuration: configuration, delegate: SameOriginRedirects.shared, delegateQueue: nil)
    }

    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        return (data, http)
    }
}
#endif
