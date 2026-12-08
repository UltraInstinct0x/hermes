#if os(iOS)
import Foundation
import HermesBox
import HermesKit
import Observation
import OSLog

/// Hermes Neo: the box's call screen during one of the app's own Talk calls (`docs/neo-calls.md` §7).
///
/// A Bot puts things on the owner's call screen with `show_on_screen` and hangs up with `end_call`; both go to the
/// box's call hub, which refuses them ("no live call") unless it holds a call for that Bot. A Talk call runs on the
/// phone (Realtime, the Codex lane or Hermes Voice), so while it lasts this holds a silent `live` call on the hub
/// for the Bot: no audio and no voice chat, just the record the tools look for. What the Bot shows arrives as
/// `call.display` frames and goes on the Talk call's screen page; the Bot ending the call ends Talk.
@MainActor
@Observable
final class NeoTalkScreen {
    static let shared = NeoTalkScreen()

    /// What the Bot showed during this Talk call, newest first.
    private(set) var display = CallDisplayList()
    /// The Bot has shown something in this Talk call: from then on the call shows on the Neo call screen, the one
    /// with a screen page (`TalkPresentation`), whichever layout it had.
    private(set) var showsScreen = false

    @ObservationIgnored private var link: (any CallLink)?
    @ObservationIgnored private var listener: Task<Void, Never>?
    @ObservationIgnored private var callID: String?
    @ObservationIgnored private var talk: ObjectIdentifier?
    @ObservationIgnored private var generation = 0
    private static let logger = Logger(subsystem: Bundle.main.bundleIdentifier ?? "HermesNeo", category: "talk-screen")

    /// Follows `TalkCenter`: a Talk call to one of the box's Bots gets the hub call once its Bot's gateway is
    /// connected (a call started offline gets it when Try Again reconnects), and its end lets it go. A connection
    /// lost mid-call keeps the hub call: the socket comes back on its own.
    func follow(box: NeoBox) {
        Task { [weak self, weak box] in
            let calls = Observations { () -> (TalkSession?, Bool) in
                let session = TalkCenter.shared.session
                return (session, session?.conversation.audioBackend != nil)
            }
            for await (session, connected) in calls {
                guard let self else { return }
                if let session {
                    if connected, let box { await self.begin(session, box: box) }
                    else if talk != ObjectIdentifier(session) { self.end() }
                } else {
                    self.end()
                }
            }
        }
    }

    func clear() { display.clear() }

    private func begin(_ session: TalkSession, box: NeoBox) async {
        let id = ObjectIdentifier(session)
        guard talk != id else { return }
        end()
        talk = id
        generation += 1
        let mine = generation
        guard let backend = session.conversation.audioBackend, let profile = backend.profile, !profile.isEmpty else {
            Self.logger.notice("talk screen: the call has no Bot profile")
            return
        }
        guard let target = await box.screenTarget(for: backend.client), mine == generation else { return }
        guard let link = target.makeLink(target.gatewayId) else {
            Self.logger.notice("talk screen: no call socket for the box")
            return
        }
        Self.logger.notice("talk screen: starting the hub call")
        self.link = link
        let botKey = "\(target.gatewayId)::\(profile)"
        listener = Task { [weak self] in
            for await event in link.events {
                guard let self, mine == self.generation else { return }
                await self.handle(event, link: link, botKey: botKey)
            }
        }
        await link.open()
    }

    private func handle(_ event: CallLinkEvent, link: any CallLink, botKey: String) async {
        switch event {
        case .up:
            // A reconnect joins the hub's call again (taking a `live` call would start a GPT-Live handover the
            // phone never finishes); the first connection starts it.
            if let callID {
                await link.send(.join(id: UUID().uuidString, callId: callID, since: nil))
            } else {
                await link.send(.start(id: UUID().uuidString, botKey: botKey, engine: .live))
            }
        case .inbound(.started(_, let id, _, _)):
            callID = id
            Self.logger.notice("talk screen: the hub holds this Talk call")
        case .inbound(.display(_, let item)):
            display.apply(item)
            showsScreen = true
        case .inbound(.displayClear):
            display.clear()
        case .inbound(.ended(_, let reason)):
            callID = nil
            Self.logger.notice("talk screen: the hub ended its call (\(reason, privacy: .public))")
            stop()
            // The Bot hung up (`end_call`): the Talk call ends with it.
            if reason == "ended_by_bot" { TalkCenter.shared.end() }
        case .inbound(.error(let code, _, _, _)):
            // Another call holds this Bot (a ring), or the hub doesn't serve it: Talk goes on without a screen.
            Self.logger.notice("talk screen: the hub refused (\(code.rawValue, privacy: .public))")
            if callID == nil { stop() }
        case .failed:
            stop()
        default:
            break
        }
    }

    private func end() {
        talk = nil
        display.clear()
        showsScreen = false
        stop()
    }

    /// Ends the hub's call (when it holds one) and closes the socket.
    private func stop() {
        generation += 1
        listener?.cancel()
        listener = nil
        guard let link else { return }
        self.link = nil
        let callID = callID
        self.callID = nil
        Task {
            if let callID { await link.send(.end(id: UUID().uuidString, callId: callID)) }
            await link.close()
        }
    }
}
#endif
