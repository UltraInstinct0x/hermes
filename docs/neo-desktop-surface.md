# Neo: the desktop surface

A Bot Chat opens as the desktop (`source: gui` on the session authority, `docs/neo-handoff.md`), so
Hermes gives the Bot the desktop platform hint and the `desktop_ui` toolset. This doc says what the
hint teaches, how Hermes Desktop handles each part, and what Neo does with it on the Mac and on
iPhone. Sources are Hermes Agent at `eb729a56`: the hint is `agent/prompt_builder.py` ("desktop"),
the tools `tools/*_tool.py`, the relay `gateway/local_desktop_ui.py` and
`gateway/session_server_requests.py`, and the desktop app `apps/desktop/src/`.

The code is in `Neo/App/` (`NeoReplyFiles`, `InspectorModel+ReplyFiles`, `NeoDesktopRequests`,
`NeoPreviewTheme`) and `ReplyMarkers` in HermesKit, behind four seams in shared files: `ReplyBody`
hands a reply with marker lines to `NeoReplyMarkersBody`, `BotRoster.handle` asks
`NeoDesktopRequests` before its own branches, `InspectorModel.paneReveal` passes the panes it has no
tab for to it, and `PreviewController` adds `NeoPreviewTheme`'s script.

## 1. What the hint teaches, and where it goes

| The hint or tool | Hermes Desktop | Neo on the Mac | Neo on iPhone |
|---|---|---|---|
| Markdown with GitHub flavour, math, callouts, task lists | `markdown-text.tsx` | Upstream's `MarkdownView`, unchanged | The same |
| `![alt](https://…)` remote images | Inline | Upstream, unchanged | The same |
| A local Markdown image | Blocked; the hint says use `MEDIA:` | Upstream draws a gateway path's image (`GatewayFileLink`), unchanged | The same |
| `MEDIA:` audio | `<audio>` inline | A listen strip before the words (upstream, `docs/voice.md` §2) | The same |
| `MEDIA:` picture, video, PDF, any file | Picture and video inline; anything else a card with Download and Open preview (`preview-attachment.tsx`) | Upstream since the 2026-12-15 sync: a picture in the reply, any other file a card with Open in Inspector, Save and Share ([chat.md](chat.md) §2). Neo's own card for these lines was dropped | The same |
| `::preview{file="page.html"}` | The page inline in a sandboxed frame with the theme prelude, its height following the content (`inline-preview-directive.tsx`) | A preview card where the line was; Open shows the page in a Preview tab beside the chat, themed as Desktop's frame (§2.1) | The same card; Open shows the page in the Inspector's sheet |
| A widget's talk-back (`data-hermes-send`, `window.hermes.send`) | A hidden user turn (`prompt.submit`, `display_kind: hidden`) | Not wired: `send` answers `{ok: false, error: "undelivered"}` as Desktop's frame does when it can't deliver | The same |
| Other `::name{…}` plugin directives | A registry of renderers | Plain text, as before | The same |
| `desktop_preview` open / close / read, `drive_preview`, `read_terminal`, `close_terminal`, `read_window_below`, `focus_pane` files / terminal / review | Preview pane, terminal, review | Upstream's Inspector, unchanged (`docs/inspector.md` §2.1) | The same while the Inspector's sheet is up. A page Hermes opens waits behind the pill, so with the sheet down `desktop_preview` read, `drive_preview` and `read_terminal` decline with 4404 and Hermes tells the Bot no window answered (upstream, left as is: a value would pre-empt another viewer). `read_window_below` answers that one app shows at a time |
| `focus_pane` chat / sessions | Reveals the chat pane / the sessions sidebar | `sessions` brings out a hidden sidebar beside the chat, in the mode it's in (Bots in a Bot Chat); `chat` needs nothing | `chat` puts the Inspector's sheet away; `sessions` does nothing (a Bot never takes you out of its chat) |
| `annotate_preview` | Lasting marks in the preview | Answered "not available" (§3) | The same |
| `gui_tour` | A guided tour of the desktop window | Answered "not available" (§3) | The same |
| `show_tip` | An arrow bubble on a desktop element | An event the tool has already answered: nothing to show (§3, trim) | The same |
| `set_theme` values | Accent, mode and layout | `mode` sets the app's appearance; accent and layout answered "not available here" (§3) | The same |
| `set_theme` picker | A picker card that waits up to 5 minutes | Declined as before: Hermes reads "cancelled" (§3, trim) | The same |
| `desktop_project` | — | Gateway-side only: the move lands at the turn's end and the chat follows `session.info` | The same |

## 2. Files and previews in a reply

Since the 2026-12-15 upstream sync, upstream's `TranscriptBuilder.cleanAssistantText` turns every
`MEDIA:` file line into a link before a reply is drawn, and upstream draws it ([chat.md](chat.md)
§2), so Neo's `MEDIA:` card no longer shows; `ReplyMarkers` still reads `MEDIA:` lines in text
that wasn't cleaned. What follows holds for `::preview` lines, which Neo's card still draws ahead
of upstream's page card ([chat.md](chat.md) §3b).

`ReplyMarkers` finds the lines: `MEDIA:<path>` (quotes and backticks around the tag or the path
removed, a full stop after a bare path dropped) and `::preview{file="…"}` (`key="v"` or `key='v'`),
each on a line of its own and outside code blocks, each file once. Audio stays with `AgentAudio`. A
`MEDIA:` path must be a whole gateway path to a file (`GatewayFileLink`); a preview's may be relative
to the chat's working folder (the live session's `cwd`, else its project's folder, else the gateway's
default), never climbing out of it. Hermes Desktop also finds a `MEDIA:` tag inside a sentence; here
only whole lines count, as the hint and the TUI write them.

- **In the transcript** the line becomes a card in its place (`artifactCard`'s shape): the kind's
  glyph, the file's name, "PDF · on the gateway", "Picture · PNG · on the gateway" or "Preview ·
  HTML", and Open ("Showing" while it's the Inspector's tab). While the reply streams, a last line
  that could still become a marker waits.
- **Copy, Listen, Talk, the chat list and notifications** read a marker as "Attachment: name" or
  "Preview: name", and so does a step's narration. A reply with a card doesn't light up the
  sentence Listen is reading.
- A relative preview path opens once the chat's folder is known (it's the gateway's default folder
  when nothing else says); until then Open does nothing.
- **Where Open goes** (`InspectorModel.openReplyFile`, also Library's Open for a file, picture or
  video, `docs/neo-library.md` §3): a page (HTML, SVG) or a PDF in a Preview tab through `hermes-fs`
  and `PreviewFileAccess` (`docs/inspector.md` §2.4); a picture or video as media in a File tab
  (§2.8); anything else as text in a File tab. Beside the chat on the Mac and iPad in landscape, in
  the Inspector's sheet on iPhone. Outside a chat (a group room) a whole path opens its file preview.
- Hermes reads every file through the gateway, which refuses `.env` files and credential stores; the
  tab says so.

### 2.1 A widget page's theme

Hermes tells a Bot to write a `::preview` page that takes its colours from the frame and sets no
background, font or margins. In the Preview, a gateway page whose styles use `var(--foreground)`,
`--muted-foreground`, `--accent`, `--border` or `--card` gets Desktop's prelude ahead of its own
styles: those five in the app's colours for light and dark (primary and secondary text, ink,
hairline, raised surface), the font, no margins and a clear background. Unlike Desktop's frame, the
body keeps 16 pt of padding, since the Preview has no chat column around it, and a page without a
viewport of its own gets the device's width, as Desktop's frame gives it the chat's. Other pages, dev
servers and web pages are left as they are.

### 2.2 Quick Look and Share

For a file that isn't a page, the card's … menu offers Quick Look and Share…. Only then is the file
read whole through the gateway (`GET /api/fs/download`, capped at the Inspector's 50 MB for a
picture, asked with a `HEAD` first) and written to a folder of its own in the app's temporary
folder, under its own name; the folder goes when the card leaves the screen (not while Quick Look
shows it) or another copy replaces it, and copies an earlier run left go with the first new one. A page never goes to Quick Look or Share: it shows only in the Preview, which reads only
its own folder. This is the one place a gateway file a reply names reaches the system rather than
only the Inspector (`GatewayFileLink`), because the person asked for it there; Hermes Desktop's
Download does the same. A refusal or a file too big says so in an alert. Without Bot Mode the menu isn't
there; Open still says what's missing in the Inspector.

## 3. The desktop tools the Inspector doesn't serve

Hermes relays the `desktop_ui` tools to the chat's attached viewers: window events on the turn's
stream (`preview.open`, `pane.reveal`, `terminal.close`, `tip.show`), and server requests answered with
`{value: "<json>"}` (`preview.read`, `preview.act`, `terminal.read`, `window.read`, `tour`,
`theme.apply`) or a structured result (`theme.pick`). A decline or no answer reads as "" on the
gateway, which then tells the Bot that no Hermes Desktop window answered and to update the desktop
app; for `tour` it also stops asking for the rest of the session. So `NeoDesktopRequests` answers
what Neo can't do at once, in words the Bot can pass on:

- **`tour`** (`gui_tour`): `{success: false, available: false, error}`: tours need the Hermes
  desktop app, nothing was shown, describe the steps in the chat instead.
- **`preview.act` with `pin`, `hold` or `unpin`** (`annotate_preview`): `{success: false,
  available: false, error}`: lasting marks aren't in the Preview yet, `drive_preview` works there.
  `drive_preview`'s own actions stay the Inspector's.
- **`theme.apply`** (`set_theme` with values): `mode` (`light`, `dark`, `system`) sets Settings →
  Appearance and answers `{success: true, applied: {mode}}`; `accent` or `layout` beside it are
  listed in `not_applied` with a `note`; alone they answer `{success: false, available: ["mode"],
  error}`. An unknown mode answers Desktop's `Unknown mode "…"` with the modes.

Hermes hands any non-empty value to the Bot as it is (`_tour`, `_theme` and `_preview_action` in
`gateway/local_desktop_ui.py`), and a tour that got one counts as answered, so it keeps asking. A
value settles the request for every viewer: these are answered even when the chat isn't on screen,
so a Hermes Desktop window watching the same Bot Chat wouldn't get them.

Left for a box-side trim, since the app can't answer them honestly:

- **`show_tip`** is an event: Hermes has already told the Bot it showed. Its selectors come from
  `gui_tour`'s targets, which Neo answers as not available. `display.in_app_tips: false` withdraws it
  (`check_tips_enabled`), and `display.in_app_tours: false` withdraws `gui_tour` too, but both are
  the gateway's settings, so they would also hide them from Hermes Desktop on that gateway.
- **`theme.pick`** (`set_theme` with `picker`) waits for `picked`, `said` or nothing: the app has no
  accent or layout picker and can't say "not available" there, so it declines as before and Hermes
  reads `{cancelled: true}`.

## 4. Checking it

The mock's Bot turns (`Tools/mock-hermes/desktop_surface.py`): "desktop files" in a Bot Chat answers
with a `MEDIA:` recording, picture, PDF and CSV and a `::preview` widget written as the hint asks;
"desktop tools" calls every `desktop_ui` tool once, as the session authority relays it, and logs
each result Hermes would hand the Bot (`[desktop] …` on the mock's output).

- The cards show in place, in light and dark, on the Mac and iPhone; Open shows each in the right
  tab (the Preview for the page and the PDF, media for the picture, text for the CSV), and the
  widget's bars and text take the app's colours in both appearances.
- Quick Look and Share hand over a copy, and the temporary folder is empty once the chat closes.
- Library's Open for the same files opens the same tabs.
- `gui_tour`, `annotate_preview` and `set_theme` with an accent come back with their "not
  available" words at once, never "No Hermes Desktop window answered"; `set_theme` with a mode
  changes the app's appearance.
- `swift test` covers `ReplyMarkers` (`ReplyMarkersTests`).
