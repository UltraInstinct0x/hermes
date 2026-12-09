import CryptoKit
import Foundation
import HermesPush
import Testing

@testable import HermesBox

/// The box seals a phone change's words to this phone's key (hermes-bot-app `box/bff/phone-seal.mjs`); the
/// notification service opens them here. A throwaway key, never the Keychain.
struct PhoneNoticeTests {
    /// Bytes 1...32: the same throwaway key as the box's `phone-seal.test.mjs`.
    private static let key = try! PushDeviceKey(rawRepresentation: Data(1...32))

    /// An approval alert as the BFF's `phoneChange` sends it, sealed by node:crypto (a fixed vector).
    private static var fromTheBox: [AnyHashable: Any] { [
        "aps": ["alert": ["title": "A Bot wants to run a shortcut", "body": "Open Neo to see it."], "category": "neo.phone.run",
                "mutable-content": 1, "content-available": 1],
        "neoPhone": [
            "changeId": "ch_vector00000002", "deviceId": "ph-0123456789abcdef01234567",
            "sealed": [
                "v": 1, "epk": "qN50LOAlbBA5JRmr4YQeIE7J9gsk+xkjZdxswDBqkxg=",
                "box": "PGVo0lWJCoA7s8nxHtXcSFEPWyjELma5aqjie6hC6zb5uRVuLXdR98N5RsG3BuBOQwlN5KTs2DVAyfYGllwAwQK165FDCD2udbPC+Gaq8rPThlZI84OgpCLniccSpFvzQKP/aJPhFVZjhaN1r2nt9ONifckgjiCptRtUvKrb5rLZG5KVz4JrQCuj0YmiheZK03nF/JyzbypvpDaZ+VcMfNCdo6IN/hk=",
            ] as [String: Any],
        ] as [String: Any],
    ] }

    private static func push(_ content: [String: String], changeID: String, key: PushDeviceKey = key) throws -> [AnyHashable: Any] {
        let envelope = try PushDeviceKey.seal(JSONEncoder().encode(content), to: key.privateKey.publicKey)
        return ["neoPhone": ["changeId": changeID, "deviceId": "ph-0123456789abcdef01234567",
                             "sealed": ["v": envelope.v, "epk": envelope.epk, "box": envelope.box] as [String: Any]] as [String: Any]]
    }

    @Test func opensTheBoxsSealedChangeIntoItsTextAndCategory() {
        let filled = PhoneNotice.open(Self.fromTheBox, key: Self.key)
        #expect(filled == PhoneNotice.Filled(title: "Ada wants to run a shortcut", body: "Run “Log Water” with “500 ml”",
                                             categoryIdentifier: "neo.phone.run", kind: .runShortcut))
        #expect(PhoneNotice.changeID(Self.fromTheBox) == "ch_vector00000002", "Approve and Decline answer this id")
    }

    @Test func aChangeThatAsksGetsApproveAndDecline() throws {
        let info = try Self.push(["changeId": "ch_abcdefgh1234", "kind": "add_event", "title": "Ada wants to add an event",
                                  "body": "Add \"Lunch\", Wed 9 Dec, 12:30 to 13:30"], changeID: "ch_abcdefgh1234")
        let filled = try #require(PhoneNotice.open(info, key: Self.key))
        #expect(filled.categoryIdentifier == PhoneNotice.changeCategory)
        #expect(filled.title == "Ada wants to add an event")
        #expect(filled.body == "Add \"Lunch\", Wed 9 Dec, 12:30 to 13:30")
    }

    @Test func anythingItCantOpenKeepsTheKindOnlyText() throws {
        let words = ["changeId": "ch_abcdefgh1234", "kind": "add_event", "title": "Ada wants to add an event", "body": "Lunch"]
        // No key yet, another phone's key, nothing sealed (an older box), or not a phone change at all.
        #expect(PhoneNotice.open(Self.fromTheBox, key: nil) == nil)
        #expect(PhoneNotice.open(Self.fromTheBox, key: PushDeviceKey()) == nil)
        #expect(PhoneNotice.open(["neoPhone": ["changeId": "ch_abcdefgh1234", "deviceId": "ph-0123456789abcdef01234567"]], key: Self.key) == nil)
        #expect(PhoneNotice.open(["aps": ["alert": "hi"]], key: Self.key) == nil)
        // Sealed for another change than the push names, a kind Neo doesn't know, or tampered with.
        #expect(PhoneNotice.open(try Self.push(words, changeID: "ch_otherchange01"), key: Self.key) == nil)
        var unknown = words
        unknown["kind"] = "erase_phone"
        #expect(PhoneNotice.open(try Self.push(unknown, changeID: "ch_abcdefgh1234"), key: Self.key) == nil)
        var info = try Self.push(words, changeID: "ch_abcdefgh1234")
        var phone = try #require(info["neoPhone"] as? [String: Any])
        var sealed = try #require(phone["sealed"] as? [String: Any])
        let encoded = try #require(sealed["box"] as? String)
        var box = try #require(Data(base64Encoded: encoded))
        box[box.count - 1] ^= 1
        sealed["box"] = box.base64EncodedString()
        phone["sealed"] = sealed
        info["neoPhone"] = phone
        #expect(PhoneNotice.open(info, key: Self.key) == nil)
    }

    @Test func hiddenCharactersShowAndLongTextIsClipped() throws {
        let info = try Self.push(["changeId": "ch_abcdefgh1234", "kind": "run_shortcut", "title": "Ada wants to run a shortcut",
                                  "body": "Run \u{202E}gnihtemos " + String(repeating: "x", count: 600)], changeID: "ch_abcdefgh1234")
        let filled = try #require(PhoneNotice.open(info, key: Self.key))
        #expect(filled.body.hasPrefix("Run ⟨U+202E⟩"))
        #expect(filled.body.count == 400)
    }
}
