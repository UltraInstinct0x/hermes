import Foundation
import Testing

@testable import HermesBox

/// A transport that records requests and answers from a script, for `PhoneLink`.
private final class ScriptedTransport: HTTPTransport {
    let requests = Locked<[URLRequest]>([])
    private let answer: @Sendable (URLRequest) throws -> (Int, String)

    init(_ answer: @escaping @Sendable (URLRequest) throws -> (Int, String)) { self.answer = answer }

    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        requests.withLock { $0.append(request) }
        let (status, body) = try answer(request)
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
        return (Data(body.utf8), response)
    }
}

/// A change as the box's `store.py` `_wire` writes it.
private let addEventJSON = """
{"ok": true, "changes": [
  {"id": "ch_abcdefgh1234", "kind": "add_event", "summary": "Add \\"Lunch\\", Wed 9 Dec, 12:30 to 13:30",
   "fields": {"title": "Lunch", "start": "2026-12-09T12:30:00+03:00", "end": "2026-12-09T13:30:00+03:00", "all_day": false,
              "calendar_id": "c_home", "alarms_min": [10]},
   "auto": false, "created_at": 1765173600, "expires_at": 1765778400, "reason": "You asked me to"},
  {"id": "ch_future00001", "kind": "send_photo", "summary": "x", "fields": {}, "auto": false, "created_at": 1, "expires_at": 2},
  {"id": "ch_cancel00001", "kind": "cancel_alarm", "summary": "Cancel the alarm", "fields": {}, "target": {"alarm_id": "a_1"},
   "auto": false, "created_at": 1765173600, "expires_at": 1765778400}
]}
"""

@Suite("Phone for your Bots: the wire")
struct PhoneWireTests {
    @Test func changesDecodeAndUnknownKindsAreSkipped() throws {
        let changes = try PhoneChange.decodeList(Data(addEventJSON.utf8))
        #expect(changes.map(\.id) == ["ch_abcdefgh1234", "ch_cancel00001"])
        let add = changes[0]
        #expect(add.kind == .addEvent)
        #expect(add.fields.title == "Lunch")
        #expect(add.fields.allDay == false)
        #expect(add.fields.calendarID == "c_home")
        #expect(add.fields.alarmsMinutes == [10])
        #expect(add.reason == "You asked me to")
        #expect(add.expiresAt == Date(timeIntervalSince1970: 1_765_778_400))
        #expect(changes[1].target?.alarmID == "a_1")
    }

    @Test func aChangeNamesTheBotThatAsked() throws {
        let json = #"{"changes": [{"id": "ch_abcdefgh1234", "kind": "add_reminder", "fields": {"title": "Call"}, "summary": "Remind you", "auto": false, "created_at": 1765778000, "expires_at": 1765778400, "profile": "hermesbot"}, {"id": "ch_abcdefgh5678", "kind": "add_reminder", "summary": "Remind you", "created_at": 1765778000, "expires_at": 1765778400, "profile": ""}]}"#
        let changes = try PhoneChange.decodeList(Data(json.utf8))
        #expect(changes.map(\.profile) == ["hermesbot", nil])
        let again = try JSONDecoder().decode(PhoneChange.self, from: JSONEncoder().encode(changes[0]))
        #expect(again.profile == "hermesbot")
    }

    @Test func snapshotEncodesTheBoxsKeys() throws {
        let snapshot = PhoneSnapshot(
            device: .init(id: "dev-0123456789", name: "iPhone", timeZone: "Europe/Istanbul", appVersion: "1"),
            sharing: PhoneSharing(calendar: true, autoAdd: true),
            datasets: .init(calendars: [.init(id: "c_1", kind: "event", title: "Home", writable: true, isDefault: true)],
                            events: .init(from: "a", to: "b", items: [])))
        let object = try #require(try JSONSerialization.jsonObject(with: JSONEncoder().encode(snapshot)) as? [String: Any])
        let device = try #require(object["device"] as? [String: Any])
        #expect(device["time_zone"] as? String == "Europe/Istanbul")
        let sharing = try #require(object["sharing"] as? [String: Bool])
        #expect(sharing == ["calendar": true, "reminders": false, "alarms": false, "shortcuts": false, "auto_add": true])
        let datasets = try #require(object["datasets"] as? [String: Any])
        #expect(Set(datasets.keys) == ["calendars", "events"], "a dataset not sent stays out")
        #expect((datasets["calendars"] as? [[String: Any]])?.first?["default"] as? Bool == true)
    }
}

@Suite("Phone for your Bots: the link")
struct PhoneLinkTests {
    private func link(_ transport: ScriptedTransport) -> PhoneLink {
        PhoneLink(baseURL: URL(string: "http://127.0.0.1:19119")!, transport: transport,
                  headers: { ["X-Hermes-Session-Token": "test-only-token"] })
    }

    @Test func syncPostsToThePluginWithTheSignIn() async throws {
        let transport = ScriptedTransport { _ in (200, addEventJSON) }
        let snapshot = PhoneSnapshot(device: .init(id: "dev-0123456789", name: "iPhone", timeZone: "UTC", appVersion: nil),
                                     sharing: PhoneSharing(), datasets: .init())
        let changes = try await link(transport).sync(snapshot)
        #expect(changes.count == 2)
        let request = try #require(transport.requests.withLock { $0.first })
        #expect(request.url?.absoluteString == "http://127.0.0.1:19119/api/plugins/hermes-bot-phone/sync")
        #expect(request.httpMethod == "POST")
        #expect(request.value(forHTTPHeaderField: "X-Hermes-Session-Token") == "test-only-token")
    }

    @Test func changesAskForThisDevice() async throws {
        let transport = ScriptedTransport { _ in (200, #"{"ok": true, "changes": []}"#) }
        #expect(try await link(transport).changes(deviceID: "dev-0123456789").isEmpty)
        #expect(transport.requests.withLock { $0.first?.url?.query } == "device=dev-0123456789")
    }

    @Test func refusalsAreNamed() async {
        let missing = ScriptedTransport { _ in (404, #"{"detail": "Not Found"}"#) }
        await #expect(throws: PhoneLinkError.notInstalled) { try await link(missing).info() }
        let gone = ScriptedTransport { _ in (404, #"{"ok": false, "error": "not_found", "message": "No such change"}"#) }
        await #expect(throws: PhoneLinkError.refused(code: "not_found", message: "No such change", status: 404)) {
            try await link(gone).report(PhoneOutcome(deviceID: "dev-0123456789", changeID: "ch_x", outcome: .applied))
        }
        let signedOut = ScriptedTransport { _ in (401, #"{"detail": "Unauthorized"}"#) }
        await #expect(throws: PhoneLinkError.signedOut) { try await link(signedOut).changes(deviceID: "dev-0123456789") }
        let offline = ScriptedTransport { _ in throw URLError(.notConnectedToInternet) }
        do {
            _ = try await link(offline).info()
            Issue.record("expected a failure")
        } catch let error as PhoneLinkError {
            guard case .unreachable(let detail) = error else { Issue.record("\(error)"); return }
            #expect(!detail.contains("127.0.0.1"), "the detail never carries the URL")
        } catch {
            Issue.record("\(error)")
        }
    }

    @Test func outcomeUsesTheBoxsKeys() async throws {
        let transport = ScriptedTransport { _ in (200, #"{"ok": true, "state": "applied"}"#) }
        try await link(transport).report(PhoneOutcome(deviceID: "dev-0123456789", changeID: "ch_abcdefgh1234", outcome: .applied, itemID: "e_1"))
        let body = try #require(transport.requests.withLock { $0.first?.httpBody })
        let object = try #require(try JSONSerialization.jsonObject(with: body) as? [String: String])
        #expect(object == ["device_id": "dev-0123456789", "change_id": "ch_abcdefgh1234", "outcome": "applied", "item_id": "e_1"])
    }
}

@Suite("Phone for your Bots: the gate")
struct PhoneGateTests {
    private func change(_ kind: PhoneChange.Kind, auto: Bool = false, shortcut: String? = nil, expires: Date = .now.addingTimeInterval(60)) -> PhoneChange {
        var fields = PhoneChange.Fields()
        fields.shortcut = shortcut
        return PhoneChange(id: "ch_test", kind: kind, fields: fields, summary: "x", auto: auto, expiresAt: expires)
    }

    private let all = PhoneSharing(calendar: true, reminders: true, alarms: true, shortcuts: true, autoAdd: true)

    @Test func addsApplyOnlyWhenBothSidesAllowIt() {
        #expect(PhoneGate.decide(change(.addEvent, auto: true), sharing: all, listedShortcuts: [], handled: false) == .apply)
        var asks = all
        asks.autoAdd = false
        #expect(PhoneGate.decide(change(.addEvent, auto: true), sharing: asks, listedShortcuts: [], handled: false) == .ask,
                "the phone's own switch wins over the box's hint")
        #expect(PhoneGate.decide(change(.addEvent, auto: false), sharing: all, listedShortcuts: [], handled: false) == .ask)
        #expect(PhoneGate.decide(change(.deleteEvent, auto: true), sharing: all, listedShortcuts: [], handled: false) == .ask,
                "a delete always asks, whatever the wire says")
    }

    @Test func sharingTurnedOffOnThePhoneRefuses() {
        var noAlarms = all
        noAlarms.alarms = false
        guard case .refuse = PhoneGate.decide(change(.setTimer, auto: true), sharing: noAlarms, listedShortcuts: [], handled: false) else {
            Issue.record("expected a refusal")
            return
        }
    }

    @Test func onlyListedShortcutsRun() {
        #expect(PhoneGate.decide(change(.runShortcut, shortcut: "lights off"), sharing: all, listedShortcuts: ["Lights Off"], handled: false) == .ask)
        guard case .refuse = PhoneGate.decide(change(.runShortcut, shortcut: "Erase"), sharing: all, listedShortcuts: ["Lights Off"], handled: false) else {
            Issue.record("expected a refusal")
            return
        }
    }

    @Test func eachChangeIsHandledOnce() {
        var handled = PhoneHandledChanges()
        let first = handled.claim("ch_1")
        let again = handled.claim("ch_1")
        #expect(first && !again)
        #expect(handled.contains("ch_1"))
        #expect(PhoneGate.decide(change(.addEvent, auto: true), sharing: all, listedShortcuts: [], handled: true) == .skip)
        #expect(PhoneGate.decide(change(.addEvent, expires: .now.addingTimeInterval(-1)), sharing: all, listedShortcuts: [], handled: false) == .skip)
        for n in 0..<(PhoneHandledChanges.limit + 5) { handled.claim("ch_n\(n)") }
        #expect(handled.ids.count == PhoneHandledChanges.limit)
    }
}

@Suite("Phone for your Bots: dates")
struct PhoneDatesTests {
    private let istanbul = TimeZone(identifier: "Europe/Istanbul")!

    @Test func parsesTheBoxsForms() throws {
        let timed = try #require(PhoneDates.parse("2026-12-09T12:30:00+03:00"))
        #expect(!timed.isDay)
        #expect(timed.date == Date(timeIntervalSince1970: 1_796_808_600))
        #expect(PhoneDates.parse("2026-12-09T12:30+03:00")?.date == timed.date)
        let day = try #require(PhoneDates.parse("2026-12-09", timeZone: istanbul))
        #expect(day.isDay)
        #expect(PhoneDates.formatDay(day.date, timeZone: istanbul) == "2026-12-09")
        #expect(PhoneDates.parse("next tuesday") == nil)
    }

    @Test func clockAlarmsRingNextOnTheirDays() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = istanbul
        let monday = try #require(PhoneDates.parse("2026-12-07T09:00:00+03:00")?.date)
        let time = try #require(PhoneClockTime("06:30"))
        #expect(PhoneDates.format(try #require(time.nextRing(repeats: nil, after: monday, calendar: calendar)), timeZone: istanbul)
                == "2026-12-08T06:30:00+03:00")
        #expect(PhoneDates.format(try #require(time.nextRing(repeats: ["fri", "wed"], after: monday, calendar: calendar)), timeZone: istanbul)
                == "2026-12-09T06:30:00+03:00")
        #expect(PhoneClockTime("25:00") == nil)
    }
}
