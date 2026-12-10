import SwiftUI
import WebKit

/// The theme a Bot's widget page expects (`docs/neo-desktop-surface.md` §2.1). Hermes's desktop hint
/// tells a Bot to write a `::preview` page that takes its colours from the frame (`var(--foreground)`,
/// `--muted-foreground`, `--accent`, `--border`, `--card`) and sets no background, font or margins of
/// its own: Hermes Desktop puts that prelude first in the page's frame
/// (`components/assistant-ui/inline-preview-directive.tsx`). The Preview draws such a page with the
/// app's own colours the same way. Only a gateway file that uses those variables gets it, ahead of
/// its own styles, so they still win; a web page, a dev server or any other file is left as it is.
enum NeoPreviewTheme {
    static var script: WKUserScript {
        WKUserScript(source: source, injectionTime: .atDocumentEnd, forMainFrameOnly: true)
    }

    static var source: String {
        let light = variables(.light), dark = variables(.dark)
        let prelude = ":root{color-scheme:light;\(light)}"
            + "@media (prefers-color-scheme: dark){:root{color-scheme:dark;\(dark)}}"
            + "html,body{margin:0;padding:0;background:transparent;color:var(--foreground);"
            + "font-family:-apple-system,system-ui,sans-serif}body{padding:16px}"
        return """
        (function () {
          if (location.protocol !== '\(GatewayFileScheme.scheme):' || document.getElementById('__hermesTheme')) { return; }
          var uses = /var\\(\\s*--(foreground|muted-foreground|accent|border|card)\\b/;
          var styled = Array.prototype.some.call(document.querySelectorAll('style'), function (s) { return uses.test(s.textContent || ''); })
            || Array.prototype.some.call(document.querySelectorAll('[style]'), function (e) { return uses.test(e.getAttribute('style') || ''); });
          if (!styled) { return; }
          var style = document.createElement('style');
          style.id = '__hermesTheme';
          style.textContent = \(jsString(prelude));
          var head = document.head || document.documentElement;
          head.insertBefore(style, head.firstChild);
          // Desktop's frame is as wide as the chat; here the page is as wide as the Preview, so a
          // widget without its own viewport isn't drawn at a desktop page's width on iPhone.
          if (!document.querySelector('meta[name=viewport]')) {
            var viewport = document.createElement('meta');
            viewport.name = 'viewport';
            viewport.content = 'width=device-width, initial-scale=1';
            head.appendChild(viewport);
          }
          // The widget's way back to the chat (`data-hermes-send`, `window.hermes.send`) isn't wired
          // here: it answers as Hermes Desktop's frame does when a prompt can't be delivered.
          if (!window.hermes) {
            window.hermes = { send: function () { return Promise.resolve({ ok: false, error: 'undelivered' }); } };
          }
        })();
        """
    }

    /// The five variables, in the colours the Inspector draws with.
    private static func variables(_ scheme: ColorScheme) -> String {
        var environment = EnvironmentValues()
        environment.colorScheme = scheme
        func css(_ color: Color) -> String {
            let resolved = color.resolve(in: environment)
            func channel(_ value: Float) -> Int { Int((min(max(value, 0), 1) * 255).rounded()) }
            return "rgba(\(channel(resolved.red)),\(channel(resolved.green)),\(channel(resolved.blue)),\(String(format: "%.3f", resolved.opacity)))"
        }
        return [
            ("foreground", Theme.primaryText), ("muted-foreground", Theme.secondaryText), ("accent", Theme.ink),
            ("border", Theme.hairline), ("card", Theme.surfaceRaised),
        ].map { "--\($0.0):\(css($0.1))" }.joined(separator: ";")
    }

    private static func jsString(_ text: String) -> String {
        let data = (try? JSONEncoder().encode(text)) ?? Data("\"\"".utf8)
        return String(decoding: data, as: UTF8.self)
    }
}
