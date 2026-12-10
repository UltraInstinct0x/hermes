import Testing
@testable import HermesKit

struct BotChatCreateTests {
    @Test func aBotChatIsCreatedAsTheDesktopSoMarkdownRenders() {
        // The session authority's contract names the surface `gui`; without a source it files the chat as `cli`.
        #expect(BotChatCreate.params(profile: "writer", title: "Bot Chat", sessionAuthority: true) == [
            "profile": "writer", "title": "Bot Chat", "hidden": true, "follow_profile_config": true, "source": "gui",
        ])
        // The legacy dispatcher takes the platform's own name.
        #expect(BotChatCreate.params(profile: nil, title: "Bot Chat", sessionAuthority: false)["source"] == "desktop")
        #expect(BotChatCreate.params(profile: nil, title: "Bot Chat", sessionAuthority: false)["profile"] == nil)
    }
}
