import Foundation
import Testing

@testable import HermesBox

@Suite("Hermes Neo call screen: transcript lines and the avatar's look")
struct CallScreenModelTests {
    private func row(_ id: String, _ speaker: CallSpeaker, _ text: String) -> CallTranscriptRow {
        CallTranscriptRow(callId: "c", seq: nil, rowId: id, speaker: speaker, text: text, final: id != "partial")
    }

    @Test func linesAreOldestFirstWithTheLiveLineOfThePersonLast() {
        var captions = CallCaptions()
        captions.apply(row("r1", .person, "Hi"))
        captions.apply(row("r2", .voice, "Hello, how can I help?"))
        captions.apply(row("r3", .voice, ""))
        captions.apply(row("partial", .person, "What is the wea"))
        let lines = CallTranscriptLine.lines(captions, botName: "Hermes Bot")
        #expect(lines.map(\.id) == ["r1", "r2", "partial"], "empty rows are left out")
        #expect(lines.map(\.speaker) == ["You", "Hermes Bot", "You"])
        #expect(lines.map(\.isPerson) == [true, false, true])
        #expect(lines.last?.isLive == true && lines.first?.isLive == false)
    }

    @Test func aBotWithoutANameIsBot() {
        var captions = CallCaptions()
        captions.apply(row("r1", .voice, "Hello"))
        #expect(CallTranscriptLine.lines(captions, botName: "").first?.speaker == "Bot")
    }

    @Test func theAvatarPlaysTheCallsState() {
        #expect(CallAvatarLook(.listening) == .waiting)
        #expect(CallAvatarLook(.speaking) == .speaking)
        #expect(CallAvatarLook(.processing) == .working && CallAvatarLook(.connecting) == .working)
        #expect(CallAvatarLook(.paused) == .sleeping && CallAvatarLook(.standby) == .sleeping)
        #expect(CallAvatarLook(.muted) == .idle && CallAvatarLook(.neutral) == .idle)
        // Every look is one the avatar engine knows (HermesAvatar.BotStatus raw values).
        #expect(Set(CallAvatarLook.allCases.map(\.rawValue)) == ["idle", "working", "waiting", "error", "speaking", "sleeping"])
    }

    @Test func theRingFollowsTheMicrophoneWhileListeningAndTheSpeakerWhileTalking() {
        #expect(CallAvatarLook.meter(.listening) == .microphone)
        #expect(CallAvatarLook.meter(.speaking) == .speaker)
        for state in CallOrbState.allCases where state != .listening && state != .speaking {
            #expect(CallAvatarLook.meter(state) == .none, "\(state)")
        }
    }

    @Test func talkLinesMapToCallTranscriptLinesWithLiveHeardLast() {
        let lines = CallTranscriptLine.fromTalk(
            lines: [
                (id: "u1", isUser: true, text: "Check the logs"),
                (id: "a1", isUser: false, text: "Checking now."),
                (id: "empty", isUser: false, text: ""),
            ],
            heard: "and also",
            botName: "Hermes"
        )
        #expect(lines.map(\.id) == ["u1", "a1", "partial"])
        #expect(lines.map(\.speaker) == ["You", "Hermes", "You"])
        #expect(lines.map(\.isPerson) == [true, false, true])
        #expect(lines.map(\.isLive) == [false, false, true])
    }

    @Test func talkLinesWithoutHeardOrBotNameUseDefaults() {
        let lines = CallTranscriptLine.fromTalk(
            lines: [(id: "a1", isUser: false, text: "Ready.")],
            heard: "",
            botName: ""
        )
        #expect(lines.count == 1)
        #expect(lines.first?.speaker == "Bot")
        #expect(lines.first?.isLive == false)
    }

    @Test func talkLinesIncludeLiveRealtimeSayingWhenPresent() {
        let lines = CallTranscriptLine.fromTalk(
            lines: [],
            heard: "",
            saying: "Sure, looking at that now.",
            botName: "Hermes"
        )
        #expect(lines.count == 1)
        #expect(lines.first?.id == "live-saying")
        #expect(lines.first?.isPerson == false)
        #expect(lines.first?.speaker == "Hermes")
        #expect(lines.first?.text == "Sure, looking at that now.")
        #expect(lines.first?.isLive == true)
    }

    @Test func talkCardWrapsMarkdownUnlessEmptyOrDismissed() {
        #expect(CallDisplayItem.talkCard(nil, speaker: "Hermes", dismissed: nil).isEmpty)
        #expect(CallDisplayItem.talkCard("", speaker: "Hermes", dismissed: nil).isEmpty)
        #expect(CallDisplayItem.talkCard("# Status", speaker: "Hermes", dismissed: "# Status").isEmpty)

        let items = CallDisplayItem.talkCard("# Status", speaker: "Hermes", dismissed: nil)
        #expect(items.count == 1)
        #expect(items.first?.kind == .markdown)
        #expect(items.first?.title == "Hermes showed you a card")
        #expect(items.first?.body == "# Status")
    }

    @Test func neoCallSheetPreferenceConstantsAreNonEmpty() {
        #expect(NeoCallSheetPreference.key == "neo.call.useNeoCallSheet")
        #expect(!NeoCallSheetPreference.title.isEmpty)
        #expect(!NeoCallSheetPreference.subtitle.isEmpty)
    }
}
