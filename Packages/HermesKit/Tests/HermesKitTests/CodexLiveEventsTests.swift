import Foundation
import Testing
@testable import HermesKit

@Suite("Codex Live events as Talk reads them")
struct CodexLiveEventsTests {
    private func event(_ text: String) -> JSONValue {
        JSONValue.parse(text) ?? .null
    }

    @Test func transcriptsBecomeTalksDeltas() {
        let heard = CodexLiveEvents.incoming(event(#"{"type":"input_transcript.added","item":{"text":"saat kaç"}}"#))
        #expect(heard?["type"]?.stringValue == "session.input_transcript.delta")
        #expect(heard?["delta"]?.stringValue == "saat kaç")
        let said = CodexLiveEvents.incoming(event(#"{"type":"output_transcript.added","item":{"text":"Hemen bakıyorum"}}"#))
        #expect(said?["type"]?.stringValue == "session.output_transcript.delta")
        #expect(said?["delta"]?.stringValue == "Hemen bakıyorum")
        #expect(CodexLiveEvents.incoming(event(#"{"type":"output_transcript.added","item":{"text":""}}"#)) == nil)
    }

    @Test func aDelegationKeepsItsItemID() {
        let created = CodexLiveEvents.incoming(event(#"{"type":"delegation.created","item":{"id":"item_7","content":[{"text":"check the NAS"}]}}"#))
        #expect(created?["type"]?.stringValue == "session.delegation.created")
        #expect(created?["delegation"]?["id"]?.stringValue == "item_7")
        #expect(CodexLiveEvents.incoming(event(#"{"type":"delegation.created","item":{}}"#)) == nil)
    }

    @Test func aDelegationCarriesTheTaskInTheVoicesWords() {
        let created = CodexLiveEvents.incoming(event(#"{"type":"delegation.created","item":{"id":"item_7","content":[{"type":"input_text","text":"check the"},{"type":"input_text","text":" NAS\n"}]}}"#))
        #expect(created?["delegation"]?["prompt"]?.stringValue == "check the NAS")
        // No words of its own: Talk falls back to what it heard.
        let bare = CodexLiveEvents.incoming(event(#"{"type":"delegation.created","item":{"id":"item_8","content":[{"type":"input_text","text":"  "}]}}"#))
        #expect(bare?["delegation"]?["prompt"] == nil)
    }

    @Test func aSignInThatNeedsRenewingStillOpensASession() {
        #expect(CodexLiveEvents.signedIn("valid"))
        #expect(CodexLiveEvents.signedIn("expired"))
        #expect(!CodexLiveEvents.signedIn("missing"))
        #expect(!CodexLiveEvents.signedIn("invalid"))
        #expect(!CodexLiveEvents.signedIn(nil))
    }

    @Test func sessionEventsPassAndTheRestIsDropped() {
        #expect(CodexLiveEvents.incoming(event(#"{"type":"session.started"}"#))?["type"]?.stringValue == "session.started")
        #expect(CodexLiveEvents.incoming(event(#"{"type":"error","error":{"code":"x"}}"#))?["error"]?["code"]?.stringValue == "x")
        #expect(CodexLiveEvents.incoming(event(#"{"type":"session.usage.updated","usage":{}}"#)) == nil)
        #expect(CodexLiveEvents.incoming(event(#"{"type":"turn.delta"}"#)) == nil)
    }

    @Test func aResultGoesBackOnItsDelegation() {
        let reply = CodexLiveEvents.outgoing(event(#"{"type":"session.commentary.append","delegation_id":"item_7","event_id":"say_1","content":"The NAS is at 61%."}"#))
        #expect(reply?["type"]?.stringValue == "delegation.context.append")
        #expect(reply?["delegation_item_id"]?.stringValue == "item_7")
        guard case .array(let content)? = reply?["content"] else {
            Issue.record("the result has no content list")
            return
        }
        #expect(content.first?["type"]?.stringValue == "input_text")
        #expect(content.first?["text"]?.stringValue == "The NAS is at 61%.")
    }

    @Test func aLongResultIsCutToWhatTheVoiceTakes() {
        let long = String(repeating: "word ", count: 1000)
        let source: JSONValue = .object([
            "type": .string("session.commentary.append"), "delegation_id": .string("item_7"), "content": .string(long),
        ])
        guard case .array(let content)? = CodexLiveEvents.outgoing(source)?["content"] else {
            Issue.record("the result has no content list")
            return
        }
        #expect(content.first?["text"]?.stringValue?.count == CodexLiveEvents.resultLimit)
    }

    @Test func progressMuteAndCloseHaveNoCodexEvent() {
        #expect(CodexLiveEvents.outgoing(event(#"{"type":"session.thinking.append","delegation_id":"item_7","content":"Hermes is working"}"#)) == nil)
        #expect(CodexLiveEvents.outgoing(event(#"{"type":"session.input_audio.mute"}"#)) == nil)
        #expect(CodexLiveEvents.outgoing(event(#"{"type":"session.close"}"#)) == nil)
        #expect(CodexLiveEvents.outgoing(event(#"{"type":"session.commentary.append","delegation_id":"item_7","content":""}"#)) == nil)
    }

    @Test func theVoicesOwnTurnIsTrackedForInterrupts() {
        #expect(CodexLiveEvents.assistantTurnStarted(event(#"{"type":"turn.created","turn":{"role":"assistant","id":"turn_3"}}"#)) == "turn_3")
        #expect(CodexLiveEvents.assistantTurnStarted(event(#"{"type":"turn.created","turn":{"role":"user","id":"turn_2"}}"#)) == nil)
        #expect(CodexLiveEvents.assistantTurnEnded(event(#"{"type":"turn.done","turn":{"role":"assistant"}}"#)))
        #expect(!CodexLiveEvents.assistantTurnEnded(event(#"{"type":"turn.done","turn":{"role":"user"}}"#)))
    }
}
