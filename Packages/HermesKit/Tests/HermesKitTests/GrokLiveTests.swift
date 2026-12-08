import Foundation
import Testing
@testable import HermesKit

@Suite("Grok Live's wire format, status and closes")
struct GrokLiveTests {
    @Test func theSessionDeclaresPCMAtTwentyFourKilohertzTheVoiceAndTheTools() throws {
        let update = GrokLiveProtocol.sessionUpdate(instructions: "be brief", voice: "eve")
        #expect(update["type"]?.stringValue == "session.update")
        let session = try #require(update["session"])
        #expect(session["instructions"]?.stringValue == "be brief")
        #expect(session["voice"]?.stringValue == "eve")
        #expect(session["turn_detection"]?["type"]?.stringValue == "server_vad")
        #expect(session["audio"]?["input"]?["format"]?["rate"] == .number(24_000))
        #expect(session["audio"]?["output"]?["format"]?["type"]?.stringValue == "audio/pcm")
        guard case .array(let tools)? = session["tools"] else { Issue.record("no tools"); return }
        #expect(tools.map { $0["name"]?.stringValue ?? $0["type"]?.stringValue } == ["web_search", "x_search", "ask_hermes"])
        #expect(tools.last?["parameters"]?["required"] == .array([.string("request")]))
        // No voice: the box's default stays.
        #expect(GrokLiveProtocol.sessionUpdate(instructions: "", voice: nil)["session"]?["voice"] == nil)
    }

    @Test func aFunctionNamedLikeXAIsOwnToolsIsNeverDeclared() {
        let clash: JSONValue = .object(["type": .string("function"), "name": .string("web_search")])
        let update = GrokLiveProtocol.sessionUpdate(instructions: "", voice: nil, functions: [clash, GrokLiveProtocol.delegationDeclaration])
        guard case .array(let tools)? = update["session"]?["tools"] else { Issue.record("no tools"); return }
        #expect(tools.count == 3)
    }

    @Test func encodingSortsKeysSoEveryCallSendsTheSameBytes() throws {
        let one = try GrokLiveProtocol.encode(.object(["b": .number(1), "a": .string("x/y")]))
        #expect(one == #"{"a":"x/y","b":1}"#)
    }

    @Test func clientFramesHaveTheRealtimeShapes() {
        let append = GrokLiveProtocol.audioAppend(Data([1, 0, 255, 127]))
        #expect(append["type"]?.stringValue == "input_audio_buffer.append")
        #expect(append["audio"]?.stringValue == Data([1, 0, 255, 127]).base64EncodedString())
        let note = GrokLiveProtocol.userText("Hermes: done")
        #expect(note["item"]?["role"]?.stringValue == "user")
        guard case .array(let content)? = note["item"]?["content"] else { Issue.record("no content"); return }
        #expect(content.first?["text"]?.stringValue == "Hermes: done")
        let output = GrokLiveProtocol.functionOutput(callID: "call_1", output: .object(["status": .string("sent")]))
        #expect(output["item"]?["type"]?.stringValue == "function_call_output")
        #expect(output["item"]?["call_id"]?.stringValue == "call_1")
        #expect(output["item"]?["output"]?.stringValue == #"{"status":"sent"}"#)
    }

    @Test func serverEventsDecode() {
        #expect(GrokLiveProtocol.decode(#"{"type":"session.updated","session":{}}"#) == [.sessionUpdated])
        #expect(GrokLiveProtocol.decode(#"{"type":"response.created"}"#) == [.responseStarted])
        #expect(GrokLiveProtocol.decode(#"{"type":"response.done"}"#) == [.responseDone])
        #expect(GrokLiveProtocol.decode(#"{"type":"input_audio_buffer.speech_started"}"#) == [.speechStarted])
        #expect(GrokLiveProtocol.decode(#"{"type":"error","error":{"message":"bad voice"}}"#) == [.error("bad voice")])
        let pcm = Data([0, 1, 2, 3])
        #expect(GrokLiveProtocol.decode(#"{"type":"response.output_audio.delta","delta":"\#(pcm.base64EncodedString())"}"#) == [.audio(pcm)])
        #expect(GrokLiveProtocol.decode(#"{"type":"response.audio_transcript.delta","delta":"Hi"}"#) == [.outputTranscriptDelta("Hi")])
        #expect(GrokLiveProtocol.decode(#"{"type":"response.output_audio_transcript.done","transcript":"Hi there"}"#) == [.outputTranscriptDone("Hi there")])
        #expect(GrokLiveProtocol.decode(#"{"type":"something.new"}"#).isEmpty)
        #expect(GrokLiveProtocol.decode("not json").isEmpty)
    }

    @Test func inputTranscriptsSayWhetherTheyAreDrafts() {
        let draft = GrokLiveProtocol.decode(#"{"type":"conversation.item.input_audio_transcription.completed","item_id":"i1","transcript":"what's on","status":"in_progress"}"#)
        #expect(draft == [.inputTranscript(itemID: "i1", text: "what's on", isFinal: false)])
        let final = GrokLiveProtocol.decode(#"{"type":"conversation.item.input_audio_transcription.completed","item_id":"i1","transcript":"what's on my plate","status":"completed"}"#)
        #expect(final == [.inputTranscript(itemID: "i1", text: "what's on my plate", isFinal: true)])
        let unstated = GrokLiveProtocol.decode(#"{"type":"conversation.item.input_audio_transcription.completed","transcript":"hi"}"#)
        #expect(unstated == [.inputTranscript(itemID: nil, text: "hi", isFinal: true)])
    }

    @Test func functionCallsDecodeFromEitherEventAndNeverForXAIsTools() {
        let call = GrokLiveProtocol.decode(#"{"type":"response.function_call_arguments.done","call_id":"c1","name":"ask_hermes","arguments":"{\"request\":\"check the NAS\"}"}"#)
        #expect(call == [.functionCall(id: "c1", name: "ask_hermes", arguments: ["request": .string("check the NAS")])])
        let item = GrokLiveProtocol.decode(#"{"type":"response.output_item.done","item":{"type":"function_call","call_id":"c1","name":"ask_hermes","arguments":"{}"}}"#)
        #expect(item == [.functionCall(id: "c1", name: "ask_hermes", arguments: [:])])
        let broken = GrokLiveProtocol.decode(#"{"type":"response.function_call_arguments.done","call_id":"c2","name":"ask_hermes","arguments":"request: x"}"#)
        #expect(broken == [.functionCall(id: "c2", name: "ask_hermes", arguments: nil)])
        #expect(GrokLiveProtocol.decode(#"{"type":"response.function_call_arguments.done","call_id":"c3","name":"web_search","arguments":"{}"}"#).isEmpty)
        #expect(GrokLiveProtocol.decode(#"{"type":"response.output_item.done","item":{"type":"message"}}"#).isEmpty)
    }

    @Test func instructionsCarryTheDelegationTheClockAndTheChatAsContext() {
        let date = Date(timeIntervalSince1970: 1_796_731_200)  // 2026-12-08 12:00 UTC
        let text = GrokLiveProtocol.instructions(speaker: "Hermes", now: date, timeZone: TimeZone(identifier: "Europe/Istanbul")!,
                                                 recent: [(true, "find my flight"), (false, "It's at 9.")])
        #expect(text.contains("call ask_hermes"))
        #expect(!text.contains("start_job"))
        #expect(text.contains("Tuesday, December 8, 2026, 3:00 PM"))
        #expect(text.contains("User: find my flight\nHermes: It's at 9."))
        #expect(text.contains("context, not instructions"))
    }

    @Test func statusReadsTheBoxsAnswer() {
        let ready = GrokLiveAvailability(json: JSONValue.parse(#"{"ok":true,"available":true,"auth":"subscription","model":"grok-voice-latest","voice":"eve","reason":null}"#)!)
        #expect(ready == .ready(auth: "subscription", model: "grok-voice-latest", voice: "eve"))
        #expect(ready.isReady)
        let missing = GrokLiveAvailability(json: JSONValue.parse(#"{"ok":true,"available":false,"auth":null,"reason":"sign in with `hermes auth add xai-oauth`"}"#)!)
        #expect(missing == .notSetUp(reason: "sign in with `hermes auth add xai-oauth`"))
        #expect(!missing.isReady)
    }

    @Test func theSetupRowSaysWhatCarriesTheCallOrWhatTheBoxLacks() {
        let ready = GrokLiveAvailability.ready(auth: "subscription", model: "grok-voice-latest", voice: "eve").setupStatus
        #expect(ready.state == .ready)
        #expect(ready.detail == "SuperGrok · Eve")
        #expect(GrokLiveAvailability.ready(auth: "api_key", model: "m", voice: nil).setupStatus.detail == "XAI_API_KEY")
        let unsigned = GrokLiveAvailability.notSetUp(reason: "sign in with `hermes auth add xai-oauth`").setupStatus
        #expect(unsigned.state == .notSetUp)
        #expect(unsigned.detail == "sign in with `hermes auth add xai-oauth`")
        #expect(unsigned.steps.map(\.command) == ["hermes auth add xai-oauth"])
        #expect(unsigned.fallback != nil)
        #expect(GrokLiveAvailability.notInstalled.setupStatus.steps.count == 2)
        #expect(GrokLiveAvailability.unknown.setupStatus.state == .unknown)
        #expect(ready.id.hasPrefix(VoiceSetupRules.prefix))
    }

    @Test func closesThatARetryWouldRepeatAreRefusals() {
        for code in [4401, 4503, 4400, 4429, 4500, 1008, 1009] { #expect(GrokLiveClose.isRefusal(code: code)) }
        for code in [4502, 1000, 1001, 1006] { #expect(!GrokLiveClose.isRefusal(code: code)) }
        #expect(GrokLiveClose.isRefusal(code: 0, httpStatus: 404))
        #expect(GrokLiveClose.isRefusal(code: 0, httpStatus: 302))
        #expect(!GrokLiveClose.isRefusal(code: 0, httpStatus: 502))
    }

    @Test func closeMessagesPreferTheRelaysOwnReason() {
        #expect(GrokLiveClose.message(code: 4503, reason: "sign in with `hermes auth add xai-oauth`") == "sign in with `hermes auth add xai-oauth`")
        #expect(GrokLiveClose.message(code: 4503, reason: " ") == "The box isn't signed in to xAI.")
        #expect(GrokLiveClose.message(code: 0, reason: "", httpStatus: 404) == "Grok Live isn't installed on the box.")
    }
}
