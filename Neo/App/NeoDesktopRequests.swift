import HermesKit
import SwiftUI

/// Hermes's `desktop_ui` tools that reach a Bot Chat now that it opens as the desktop, beyond what the
/// Inspector already answers (`docs/neo-desktop-surface.md` §3). Each request the app can't carry out
/// is answered at once with a result that says so in plain words, never declined: Hermes reads a
/// decline as "no window answered" and tells the Bot to update Hermes Desktop, and for a tour stops
/// asking for the rest of the session.
@MainActor
enum NeoDesktopRequests {
    /// The answer to a server request this seam owns; nil leaves it to the app's own handling
    /// (approvals, questions, the Inspector's bridge, the decline for anything unknown).
    static func answer(_ request: GatewayServerRequest, in conversation: ConversationModel) -> JSONValue? {
        switch request.method {
        case "tour":
            // `gui_tour` (and `show_tip`'s targets): the desktop window's own elements (`data-tour`).
            return PreviewBridge.answer([
                "success": .bool(false), "available": .bool(false),
                "error": .string(String(localized: "Guided tours need the Hermes desktop app. This chat is open in the Hermes app on iPhone, iPad or Mac, which has no tour targets to point at, so nothing was shown. Describe the steps in the chat instead, and don't call gui_tour or show_tip in this chat.")),
            ])
        case "theme.apply":
            return applyTheme(request.params, in: conversation)
        case "preview.act":
            // `annotate_preview` (`pin`, `hold`, `unpin`); `drive_preview`'s actions are the Inspector's.
            guard let action = request.params["action"]?.stringValue, ["pin", "hold", "unpin"].contains(action) else { return nil }
            return PreviewBridge.answer([
                "success": .bool(false), "available": .bool(false),
                "error": .string(String(localized: "Lasting marks aren't available in the Hermes app's Preview yet, so nothing was marked. drive_preview works there (elements, click, type, scroll); name the element in the chat instead.")),
            ])
        default:
            return nil
        }
    }

    /// `set_theme` with values (`tools/set_theme_tool.py`; Hermes Desktop's `store/appearance-apply.ts`):
    /// the app has light, dark and system appearance (Settings → Appearance), and no accent swatches or
    /// layouts, so `mode` applies and the rest is named as not available here.
    static func applyTheme(_ params: JSONValue, in conversation: ConversationModel) -> JSONValue {
        let modes = AppearancePreference.allCases.map(\.rawValue)
        let mode = params["mode"]?.stringValue
        let others = ["accent", "layout"].filter { params[$0]?.stringValue?.isEmpty == false }
        if let mode, AppearancePreference(rawValue: mode) == nil {
            return PreviewBridge.answer(["success": .bool(false), "error": .string("Unknown mode \"\(mode)\"."),
                                         "available": .array(modes.map(JSONValue.string))])
        }
        let notHere = String(localized: "The Hermes app on iPhone, iPad and Mac has no accent colours or layouts; only mode (light, dark or system) can be set here.")
        guard let mode, let appearance = AppearancePreference(rawValue: mode) else {
            return PreviewBridge.answer(["success": .bool(false), "available": .array([.string("mode")]),
                                         "not_applied": .array(others.map(JSONValue.string)), "error": .string(notHere)])
        }
        // What Settings → Appearance writes; every window follows it (`RootView`).
        UserDefaults.standard.set(appearance.rawValue, forKey: PreferenceKey.appearance)
        var answer: [String: JSONValue] = ["success": .bool(true), "applied": .object(["mode": .string(mode)])]
        if !others.isEmpty {
            answer["not_applied"] = .array(others.map(JSONValue.string))
            answer["note"] = .string(notHere)
        }
        return PreviewBridge.answer(answer)
    }

    /// `focus_pane`'s panes the Inspector has no tab for (`pane.reveal`, `store/pane-focus.ts`). The
    /// tool has already answered by the time this arrives, so it does what fits and nothing else:
    /// `chat` puts the Inspector's sheet away on iPhone, so the chat shows; `sessions` brings out the
    /// sidebar beside the chat on the Mac, in the mode it's in. On iPhone a Bot never takes the person out of its chat.
    static func reveal(_ pane: String, in inspector: InspectorModel) {
        switch pane {
        case "chat":
            #if os(iOS)
            if inspector.isPresented, !inspector.showsAsPanel { inspector.isPresented = false }
            #endif
        case "sessions":
            #if os(macOS)
            inspector.workspace?.revealSidebar()
            #endif
        default:
            break
        }
    }
}
