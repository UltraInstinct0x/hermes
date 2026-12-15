# Neo library

Library is where what the chats and Bots made can be found again: pictures and videos, artifacts,
files a reply named or the person attached, and links a reply gave, with search over them and the
chats. On iPhone it is slot 3's default
place ([Neo interface](neo-interface.md), Bottom navigation); on iPad and Mac it is a sidebar row
under Tasks. Hermes Neo only (`Neo/App/Library*.swift`, the logic in HermesKit `Library/`).

## 1. What it shows

The design is Library-Home, Library-Search and Library-Sources in the Neo design project.

- **The root on iPhone** (Library-Home): the gateway menu (`GatewayMenuContent`, as the chat
  list's) and Settings and the list/grid button beside **Library** in the shared compact header. Tapping **Library**
  opens its filters (`LibraryBrowseFilter`; a toolbar filter button on iPad and Mac): **Show** All,
  Media, Artifacts, Files or Links, then **Any Bot** or one Bot, then **Any chat** or one of its
  chats, newest first (`LibraryFilter`; each narrows everything below and the search). The title
  names what is on ("Library · Files, Ada"). The shared "Search or ask" Composer at the bottom filters the Library index as
  you type on iPhone, iPad and Mac. Send asks the default Bot.
- **Browse** (no query, All): **Media** (three tiles across), **Artifacts**, **Files**, then
  **Links**, newest first, a section only when it has something. Media shows one row of three tiles,
  the rest two rows of two preview cards by default, or three rows in list view. The layout button
  in the header (the toolbar on iPad and Mac) remembers the choice without changing Media. Each
  section has **See All**; picking a kind under Show shows that section whole.
- **Previews** show HTML and SVG snapshots, the first PDF page, the first lines of text, code
  and tables, and rich web link metadata (OpenGraph image, page title, and site icon via
  `LinkPresentation`) when content is available. If LinkPresentation yields no image or icon,
  Library reads up to 128 KiB of page HTML for metadata without gateway credentials; image and
  icon downloads are capped at 4 MiB each. Pull to refresh retries missing link previews.
  On iOS, serial HTML/SVG `WKWebView` snapshots are rendered behind the app in the active window;
  gateway file previews fall back to a bounded streaming `GET` when `HEAD /api/fs/download` is
  refused or omits `Content-Length`. Artifact cards show a badge when there are multiple versions.
  Cards fall back to type illustrations (and host/path for links) while loading or when content
  can't be previewed. List rows show small link, HTML, SVG and PDF thumbnails when available.
- **See All** keeps the grid or list choice, with a layout button in the toolbar except on Media.
  Files have type filters with counts; with All selected in grid view, multiple types get their
  own labeled grids, with Code first. Links have site filters with counts. Items within each group
  are newest first.
- **Rows** say where a thing came from: an artifact "HTML · v2 · Weekly summary · Hermes" (format
  by what it is: HTML, SVG, Table for CSV, Markdown, Python…; the chat left out for a Bot's own Bot
  Chat); a file "Research Buddy · Reading list"; one the person attached "From you · Trip"; a link
  its site first. The time is today's time, Yesterday, the weekday, or the date (`LibraryFormat`).
- **Search** (Library-Search): the large title goes inline; the pills are **All, Chats, Artifacts,
  Files, Media, Links** with counts. Results are today's search results (`ChatSearch`: full text
  with Bot Mode, titles without it) in a **Chats** section, then Artifacts, Files, Media and Links
  whose title, chat title, format, path or address holds every word typed. All shows every
  section; a section's See All turns on its pill.
- **Opening**: a chat opens over Library; an artifact opens on Library's own page; a picture,
  video or file opens its chat with the file in that chat's Inspector (§3); a link opens in the
  browser through `WebLink`.
- **Without Bot Mode** Library stays in the nav. It reads Hermes's own chats only, says Bot Mode
  adds the Bots' and opens files (`GatewaySetup.needsBotMode`), and its search is the title search
  the chat list has then. What Bots made that was found earlier stays listed.
- Loading is a shimmering line over skeleton rows (`ShimmerText`, `SkeletonRows`); while older
  chats are still being read a quiet "Reading older chats" line shimmers under the sections. Pull to
  refresh reads again.

## 2. Where it comes from

No new gateway routes and no box code: Library reads the routes the app already calls, a page at a
time, further back than Tasks does ([Neo tasks](neo-tasks.md) §5).

| Source | Call (Hermes `eb729a56`) | Bound |
|---|---|---|
| Hermes's own chats | The chat list the app holds (`GET /api/sessions` on the gateway) | what the list has loaded |
| Each Bot's chats | `GET /api/sessions?order=recent&limit=30&offset=<n>&exclude_sources=cron&profile=<bot>` (`hermes_cli/web_routers/sessions.py` `get_sessions`, `_listing_filters`; Hermes Desktop's recents exclude `cron` the same way) | 12 Bots, 300 chats each, 2 pages a pass |
| Each Bot's Bot Chat (hidden from that list) | The roster the app holds (`canonical_session`) | one per Bot |
| A Hermes chat's rows | `GET /api/sessions/{id}/messages?limit=60&order=latest` on the gateway (`gateway/platforms/api_server.py`, `session_messages`), then `limit=200&offset=<rows read>` | newest 60, then back to 3000 rows |
| A Bot chat's rows | The same with `&profile=<bot>` (`get_session_messages`) | as above |
| Thumbnails | `GET /api/fs/download?path=` (`hermes_cli/web_routers/files.py`), as a reply's picture reads | in memory only |

A pass first reads the newest page of the chats whose last activity moved since they were read,
newest first, at most 12 (`LibraryRefresh`). Then it reads **the past** (`LibraryBackfill`): six
older pages of chats not yet read to their first row, newest chats first, and two more pages of
Bots' chat lists, so chats past the newest 30 are found. With `order=latest`, `offset` counts back
from the newest row, so a chat that grew since shifts its pages toward overlap, never a gap; an
item found twice is kept once (newest, most versions). How far each chat and list was read is in
the index, so a relaunch picks up where it stopped.

Passes run when Library comes on screen, every minute while it is there, every 2 seconds while
anything is left to read (on screen or not: the past fills in in the background), and on pull to
refresh. Leaving the gateway cancels them (`tearDown`). A first build shows its skeleton until
something is found. A chat that answers 404 is gone and its items with it; any other failure keeps
what was found and says "Couldn't read N chats".

**What Library leaves out:** a Bot's own work (routines, Board workers, helpers: `TaskFeedSource`,
Tasks has them) and tools' one-shot sessions (`source: tool`), from the lists and from the chat
list the app holds (`LibraryRefresh.lists`).

What a chat made is found by the transcript's own rules (`LibraryScanner`), so Library lists what
the chat shows:

- **Artifacts:** Hermes's replies' fenced blocks that `ArtifactDetector` lifts into a card (HTML,
  SVG, long code), with their versions (`Artifact.collect`, the most any page read saw). A CSV or
  TSV block is a Table, a Markdown one a Markdown document.
- **Files, pictures, videos:** gateway paths a reply links, writes as inline code or as a bare
  absolute or home path, hands over as `MEDIA:<path>`, or previews as `::preview{file=…}` (the
  desktop platform hint's forms, which Bot Chats get since they are created as `gui`), outside code
  blocks (`GatewayFileLink`). A preview's relative file is kept relative to the chat's folder. A
  picture or a video by its extension (`MediaFileType`); anything else is a file. Hidden rows
  aren't read.
- **The person's attachments** ("From you"): `@file:<path>` in their messages (as `file.attach`
  adds it), and the names of files inlined or sent as PDF pages (`AttachedFiles`), which have no
  path: those open their chat.
- **Links:** http and https addresses a reply links or writes out, outside code, each once, with
  the link's words or its address as the title.
- **Media cards:** a `widget` tool row's media widget (`WidgetReader`): its pictures and videos,
  by `hermes-file:` address or https. Audio has no viewer outside its card yet. A **private**
  widget, or one that falls back to text, adds nothing ([widgets](widgets.md) §8).

## 3. Opening, and the hand-off from the chat list

- **A chat** (a search hit, or an artifact's Open chat) opens over Library in slot 3
  (`NeoNavStacks.expectChat(over:)`): Back returns to Library, and leaving the slot and tapping it
  again brings the chat back there. A Bot's own Bot Chat opens as the Bot; any other Bot chat opens
  in Chats, read in its Bot's profile, as Tasks opens a run (`TaskFeedModel.openChat`'s rule).
- **An artifact** opens on Library's page: its newest version read again from the chat (the index
  never holds it), HTML and SVG in the Inspector's sandbox (`SandboxedArtifactView`: its policy as
  a response header, no network, links only through `WebLink`), code as read-only text. Open chat
  goes to the chat.
- **Grid previews** read artifacts from that same chat and files from the gateway download route
  (up to 2 MiB for HTML, SVG and PDFs, or 512 KiB for text). HTML and SVG snapshots run without scripts or
  network access. Only a limited number of thumbnails and excerpts are kept in memory; the index
  still contains metadata only.
- **A picture, video or file** with a full gateway path opens its chat with the file in that
  chat's Inspector, read-only through the gateway, where its card in the reply opens it: a page or
  PDF in the Preview, a picture or video as media, anything else as text
  ([neo-desktop-surface.md](neo-desktop-surface.md) §2). A page a reply previews by a path in its
  chat's folder opens the same way, once that folder is known. A media card's
  picture whose address is relative to its chat's folder, or one on the web, opens its chat, where
  its card is (a web picture loads only after a tap there).
- Nothing from a chat can open `hermesapp://` or `file://`: Library opens only gateway paths
  through the Inspector, and artifacts' links only through `WebLink`.
- **The chat list's composer** ("Search or ask Hermes") shows these same results while it has
  text (`LibraryHandOffResults`, using the list's own `workspace.search`). A tap on a result hands
  the search over: the query and the pill move to Library, slot 3 shows Library at its root
  (`NeoNavStacksModel.showLibrary`, until the nav opens the slot again, so a Board or Projects pin
  comes back on the next tap), the composer clears, and the result opens there as above. Send
  still starts a chat with the text, in Chats.
- iPad and Mac: Library is a detail screen; a chat opens beside the sidebar as any row's does. The
  sidebar's own search keeps upstream's results.

## 4. The index on this device

- One file per gateway: `Caches/Library/<gateway id>.json` (`LibraryStore`), written off the main
  thread, protected until first unlock. Removing the gateway removes it (`NeoAppFeatures.gatewayRemoved`).
- **Metadata only** (`LibraryIndex`, version 2): per item its kind, title (an artifact's title, a
  media card item's description, a file's name, a link's words), format, version count, address
  (an artifact's slug, a gateway path, an attached file's name or a web address), whether the
  person attached it, chat id, profile, chat title and date; per chat its last activity, how far
  back it was read and whether that reached its start; the chats listed (id, profile, title, last
  activity); and how far each Bot's chat list was read. Never a message's text or an artifact's
  content.
- The first open after a relaunch shows the file's items at once and goes on reading where it
  stopped.
- Bounded: the newest 3000 items and 1000 chats; 3000 rows back per chat and 300 chats per Bot. A
  file that is damaged or of another version (version 1 included) is dropped and built again from
  the chats.
- In memory, `LibraryModel` per gateway (`app.library(for:)`) holds the index, Library's query,
  pill and its own `ChatSearch`.

## 5. Navigation

- `NeoNavDestination.library`: slot 3's first place and its default, with or without Bot Mode.
  Projects pinned before Library came stays pinned. No badge.
- `SidebarItem.library`, `DetailRoute.library`, `-HERMES_OPEN library`; the iPad and Mac row sits
  under Tasks (`NeoSidebarRows`).

## 6. What's left

- **Changes** (a turn's changed files), and helper runs' own transcripts as sources.
- Video durations on Media tiles (the design's "0:12"): the index has no duration, and reading one
  means fetching the video.
- **Search hits by Bot:** the Any Bot and Any chat menus narrow Library's items; the Chats section
  of a search is still the whole gateway's (`ChatSearch` has no profile filter).
- Hermes's own chats past what the chat list has loaded: Library reads the list the app holds.
- **Thumbnails** for media cards' relative addresses (they need the chat's folder) and for
  videos; audio items.
- A deep link (`hermesapp://library?kind=&q=`), proposed by the navigation board.
- The chat list's results on iPad and Mac are still upstream's; the sidebar row is the way in.

## 7. Checking it

- `swift test` in `Packages/HermesKit`: `LibraryTests.swift` (scanner, index, query, layouts,
  file types and link hosts, the Tasks dot),
  `NeoNavTests.swift` and `NeoNavStacksTests.swift` (slot 3, a chat over Library).
- `--library-archive` adds Research Buddy's past: 45 older chats over four months (past the first
  page of 30), each with a table, a `MEDIA:` picture, a `::preview` page, a bare path, a link or an
  `@file:` attachment; "Field notes", 400 rows long, whose table is past the newest 60; and three
  routine runs (`source: cron`) Library leaves out. `test_library.py` checks the list's paging and
  `exclude_sources`, and a long chat's older pages.
- The mock seeds Ada's "Launch kit" chat (`Tools/mock-hermes/library.py`): an HTML artifact in two
  versions, an SVG, a long Python file, a reply naming project files, a media card and a private
  one. `python3 -m pytest Tools/mock-hermes/tests/test_library.py` checks the rows, the file reads and
  the refusals. Hermes's own Pricing chat (inspector.py) adds an artifact without Bot Mode.
- In the app against the mock (with `--library-archive`): Library-Home full with no query in light
  and dark; switch between two-column cards and thumbnail rows and relaunch to check the saved
  layout. Media stays three across. Open Files → See All, select a file type and return to All
  to see the grouped grids; open Links → See All, select a host and switch the layout from the
  toolbar. Also check the pills and the Any Bot / Any chat menus; open an artifact, a picture,
  a file and a link;
  the composer's results, a tap on a chat result (Library lit, the chat over it, Back to Library);
  Send still on Chats; slot 3 pinned to Board and back; Bot Mode off and on; light and dark.
