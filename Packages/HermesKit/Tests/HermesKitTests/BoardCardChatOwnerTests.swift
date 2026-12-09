import Foundation
import Testing
@testable import HermesKit

struct BoardCardChatOwnerTests {
    typealias Origin = BoardCardChatOwner.Origin
    private let profiles: Set<String> = ["default", "hermesbot", "appdev", "writer"]

    @Test func theCreatorOwnsTheChatItStamped() async {
        // The reported card: hermesbot made it for appdev from its own chat.
        let card = Origin(createdBy: "hermesbot", sessionID: "local-9dc5e969", creatorTaskID: nil)
        #expect(await BoardCardChatOwner.profile(for: card, profiles: profiles) { _ in nil } == "hermesbot")
    }

    @Test func aWorkersCardFollowsItsCreatorWhileTheChatIsTheSame() async {
        let cards = [
            "t_root": Origin(createdBy: "hermesbot", sessionID: "s1", creatorTaskID: nil),
            "t_mid": Origin(createdBy: "appdev", sessionID: "s1", creatorTaskID: "t_root"),
        ]
        let child = Origin(createdBy: "writer", sessionID: "s1", creatorTaskID: "t_mid")
        #expect(await BoardCardChatOwner.profile(for: child, profiles: profiles) { cards[$0] } == "hermesbot")
        // An explicit session of its own stops the walk at the card that stamped it.
        let own = Origin(createdBy: "writer", sessionID: "s2", creatorTaskID: "t_mid")
        #expect(await BoardCardChatOwner.profile(for: own, profiles: profiles) { cards[$0] } == "writer")
    }

    @Test func identitiesThatAreNoProfileFallBack() async {
        for who in ["dashboard", "user", "worker", "someone-else"] {
            let card = Origin(createdBy: who, sessionID: "s1", creatorTaskID: nil)
            #expect(await BoardCardChatOwner.profile(for: card, profiles: profiles) { _ in nil } == nil)
        }
        // Without the gateway's profiles, any real-looking name is taken.
        let unknown = Origin(createdBy: "ops", sessionID: "s1", creatorTaskID: nil)
        #expect(await BoardCardChatOwner.profile(for: unknown, profiles: nil) { _ in nil } == "ops")
        // No chat, no owner.
        #expect(await BoardCardChatOwner.profile(for: Origin(createdBy: "appdev", sessionID: nil, creatorTaskID: nil), profiles: profiles) { _ in nil } == nil)
    }

    @Test func aLoopEnds() async {
        let cards = ["a": Origin(createdBy: "appdev", sessionID: "s", creatorTaskID: "b"),
                     "b": Origin(createdBy: "writer", sessionID: "s", creatorTaskID: "a")]
        let owner = await BoardCardChatOwner.profile(for: cards["a"]!, profiles: profiles) { cards[$0] }
        #expect(owner == "appdev" || owner == "writer")
    }

    @Test func theCreatorTaskComesFromTheCreatedEvent() {
        let card = BoardCard(id: "t_2", title: "Child", column: "ready", createdBy: "appdev", sessionID: "s1")
        let detail = BoardCardDetail(card: card, events: [
            BoardEvent(id: 1, cardID: "t_2", kind: "created", payload: .object(["creator_task_id": .string("t_1")])),
        ])
        #expect(detail.creatorTaskID == "t_1")
        #expect(Origin(detail) == Origin(createdBy: "appdev", sessionID: "s1", creatorTaskID: "t_1"))
    }
}
