import Foundation
import HermesPush

/// Hermes Neo: a Bot's change for this phone, as the box pushes it (docs/neo-phone.md §4). Apple's push service sees
/// only kind-level text ("A Bot wants to change your phone") and ids; the Bot's name, its line and the change's
/// summary come sealed to this phone's own key (`neoPhone.sealed`, box/bff/phone-seal.mjs), with the same sealing as
/// upstream's notices (`PushDeviceKey`: X25519, HKDF-SHA256, ChaCha20-Poly1305). The notification service opens it
/// here; whenever it can't, the push's kind-level text stays. Pure and tested; the Keychain is the caller's.
public enum PhoneNotice {
    public static let changeCategory = "neo.phone.change"
    public static let runCategory = "neo.phone.run"
    public static let threadID = "neo.phone"
    /// The phone's key in the shared Keychain: HermesPush's device-key store (`PushShared.deviceKey(installation:)`)
    /// under a name no gateway installation has, so upstream's notices never try it and removing a gateway never
    /// deletes it. Made by the app when sharing starts; the notification service only reads it.
    public static let keySlot = "neo.phone"

    /// What the box seals.
    struct Sealed: Decodable {
        var changeId: String
        var kind: String
        var title: String
        var body: String
    }

    /// The notification's text once opened.
    public struct Filled: Equatable, Sendable {
        public var title: String
        public var body: String
        public var categoryIdentifier: String
        public var kind: PhoneChange.Kind
    }

    /// The change id a push or notification is about, from its `neoPhone` part.
    public static func changeID(_ userInfo: [AnyHashable: Any]) -> String? {
        (userInfo["neoPhone"] as? [String: Any])?["changeId"] as? String
    }

    /// Opens a phone change's sealed words with this phone's key. Nil, so the push's kind-level text stays, when it
    /// isn't a phone change, carries nothing sealed, doesn't open with this key, names another change than the push
    /// it came in, or holds a kind Neo doesn't know.
    public static func open(_ userInfo: [AnyHashable: Any], key: PushDeviceKey?) -> Filled? {
        guard let key, let phone = userInfo["neoPhone"] as? [String: Any], let changeID = phone["changeId"] as? String,
              let envelope = PushEnvelope(payload: phone["sealed"]),
              let sealed = try? key.open(Sealed.self, from: envelope),
              sealed.changeId == changeID, let kind = PhoneChange.Kind(rawValue: sealed.kind)
        else { return nil }
        let title = clip(VisibleText.of(sealed.title), 120)
        let body = clip(VisibleText.of(sealed.body), 400)
        guard !title.isEmpty || !body.isEmpty else { return nil }
        return Filled(title: title, body: body, categoryIdentifier: kind == .runShortcut ? runCategory : changeCategory, kind: kind)
    }

    private static func clip(_ text: String, _ limit: Int) -> String {
        let line = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return line.count > limit ? String(line.prefix(limit - 1)) + "…" : line
    }
}
