import Foundation

/// `session.create` for a Bot's Bot Chat, the hidden forever chat Bot Mode keeps per profile.
///
/// Hermes picks the turn's platform hint from the session's `source`, and a create without one is
/// filed as `cli` (`gateway/session_policy.py` `build_policy`), whose hint tells the model it is in
/// a plain terminal where Markdown does not render (`agent/prompt_builder.py` `PLATFORM_HINTS`).
/// The app renders Markdown, so a Bot Chat is created as the desktop surface, as Hermes Desktop
/// creates every chat (`apps/desktop/src/api/canonical-protocol.ts`: `source: 'gui'`), and its
/// Bot gets the desktop's hint.
///
/// The session authority's create contract lists the surface as `gui`
/// (`tui_gateway/contracts/canonical_sessions.py` `CanonicalCreateParams`), which it runs as the
/// `desktop` platform (`SURFACES`); the legacy dispatcher takes a platform name as it is
/// (`tui_gateway/agent_factory.py` `_resolve_session_source`), so there it is `desktop`.
public enum BotChatCreate {
    /// The Bot Chat's `source`: `gui` on a session authority, `desktop` on the legacy dispatcher.
    public static func source(sessionAuthority: Bool) -> String {
        sessionAuthority ? "gui" : PreviewBridge.sessionSource
    }

    /// The params, `profile` nil for the gateway's own (Hermes reads a missing `profile` as its home).
    public static func params(profile: String?, title: String, sessionAuthority: Bool) -> [String: JSONValue] {
        var params: [String: JSONValue] = [
            "title": .string(title), "hidden": .bool(true), "follow_profile_config": .bool(true),
            "source": .string(source(sessionAuthority: sessionAuthority)),
        ]
        if let profile { params["profile"] = .string(profile) }
        return params
    }
}
