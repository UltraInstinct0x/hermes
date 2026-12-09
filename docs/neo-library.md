# Neo library

Library is where what the chats and Bots made can be found again: artifacts, pictures and videos,
and files a reply named, with search over them and the chats. On iPhone it is slot 3's default
place ([Neo interface](neo-interface.md), Bottom navigation); on iPad and Mac it is a sidebar row
under Tasks. Hermes Neo only (`Neo/App/Library*.swift`, the logic in HermesKit `Library/`).

## 1. What v1 is

- **Browse** (no query): Artifacts, Media and Files, newest first, a section only when it has
  something. Artifacts and Files show four rows, Media six tiles; each section has **See all** (a
  grid for media, a list for the rest).
- **Search**: one field at the top of Library. Results are today's search results (`ChatSearch`:
  full text with Bot Mode, titles without it) in a **Chats** section, then **Artifacts**,
  **Media** and **Files** whose title, chat title, format or path holds every word typed. The
  pills are today's filters (All, Chats, Projects, Bots, Routines) and then Artifacts, Media and
  Files, with counts. All shows every section; a section's See all turns on its pill.
- **Opening**: a chat opens over Library; an artifact opens on Library's own page; a picture,
  video or file opens its chat with the file in that chat's Inspector (§3).
- **Without Bot Mode** Library stays in the nav. It lists Hermes's own chats' artifacts and the
  files they name, says Bot Mode adds the Bots' and opens files (`GatewaySetup.needsBotMode`), and
  its search is the title search the chat list has then. Bots' items found earlier stay in the
  index, hidden until Bot Mode is back.
- Loading is a shimmering line over skeleton rows (`ShimmerText`, `SkeletonRows`); pull to refresh
  reads again.

## 2. Where it comes from

No new gateway routes and no box code: Library reads what the app already reads, with the calls
and bounds Tasks uses ([Neo tasks](neo-tasks.md) §5).

| Source | Call (Hermes `eb729a56`) | Bound |
|---|---|---|
| Hermes's own chats | The chat list the app holds (`GET /api/sessions` on the gateway) | its newest 30 |
| Each Bot's chats | `GET /api/sessions?order=recent&limit=30&profile=<bot>` (`hermes_cli/web_routers/sessions.py` `get_sessions`) | 12 Bots, 30 each |
| Each Bot's Bot Chat (hidden from that list) | The roster the app holds (`canonical_session`) | one per Bot |
| A Hermes chat's rows | `GET /api/sessions/{id}/messages?limit=60&order=latest` on the gateway (`gateway/platforms/api_server.py`, `session_messages`) | newest 60 rows |
| A Bot chat's rows | `GET /api/sessions/{id}/messages?limit=60&order=latest&profile=<bot>` (`get_session_messages`) | newest 60 rows |
| Thumbnails | `GET /api/fs/download?path=` (`hermes_cli/web_routers/files.py`), as a reply's picture reads | in memory only |

A refresh reads only the chats whose last activity moved since they were read, newest first, at
most 12 a refresh (`LibraryRefresh`); the rest wait for the next one. It runs when Library comes on
screen, every minute while it is there (every 2 seconds while chats are still waiting, as on a
first build, which shows its skeleton until something is found), and on pull to refresh. A chat that answers 404 is gone
and its items with it; any other failure keeps what was found and says "Couldn't read N chats".

What a chat made is found by the transcript's own rules (`LibraryScanner`), so Library lists what
the chat shows:

- **Artifacts:** Hermes's replies' fenced blocks that `ArtifactDetector` lifts into a card (HTML,
  SVG, long code), with their versions (`Artifact.collect`).
- **Files, pictures, videos:** gateway paths a reply links or writes as inline code
  (`GatewayFileLink`), outside code blocks. A picture or a video by its extension
  (`MediaFileType`); anything else is a file. The person's own messages and hidden rows aren't
  read.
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
- **A picture, video or file** with a full gateway path opens its chat with the file in that
  chat's Inspector, read-only through the gateway as a reply's link opens it. A media card's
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
- **Metadata only** (`LibraryIndex`): per item its kind, title (an artifact's title, a media card
  item's description, a file's name), format, version count, address (an artifact's slug, a
  gateway path or an https address), chat id, profile, chat title and date; per chat its last
  activity. Never a message's text or an artifact's content.
- Bounded: the newest 600 items and 400 chats. A file that is damaged or of another version is
  dropped and built again from the chats.
- In memory, `LibraryModel` per gateway (`app.library(for:)`) holds the index, Library's query,
  pill and its own `ChatSearch`.

## 5. Navigation

- `NeoNavDestination.library`: slot 3's first place and its default, with or without Bot Mode.
  Projects pinned before Library came stays pinned. No badge.
- `SidebarItem.library`, `DetailRoute.library`, `-HERMES_OPEN library`; the iPad and Mac row sits
  under Tasks (`NeoSidebarRows`).

## 6. What's left

- **Links** (web addresses a reply gave) and **Changes** (a turn's changed files), and helper runs'
  own transcripts as sources.
- The design's **Any Bot** and **Any chat** menus over Library.
- Library's search in a composer at the bottom, as drawn, and the gateway switcher and Settings
  on Library's root.
- **Older pages:** only each chat's newest 60 rows are read, and only the 30 newest chats per
  profile. An artifact further back is found by searching the chat itself.
- **Thumbnails** for media cards' relative addresses (they need the chat's folder) and for
  videos; audio items.
- A deep link (`hermesapp://library?kind=&q=`), proposed by the navigation board.
- The chat list's results on iPad and Mac are still upstream's; the sidebar row is the way in.

## 7. Checking it

- `swift test` in `Packages/HermesKit`: `LibraryTests.swift` (scanner, index, query, the Tasks dot),
  `NeoNavTests.swift` and `NeoNavStacksTests.swift` (slot 3, a chat over Library).
- The mock seeds Ada's "Launch kit" chat (`Tools/mock-hermes/library.py`): an HTML artifact in two
  versions, an SVG, a long Python file, a reply naming project files, a media card and a private
  one. `python3 -m pytest Tools/mock-hermes/tests/test_library.py` checks the rows, the file reads and
  the refusals. Hermes's own Pricing chat (inspector.py) adds an artifact without Bot Mode.
- In the app against the mock: Library browse, each See all, an artifact, a picture and a file;
  the composer's results, a tap on a chat result (Library lit, the chat over it, Back to Library);
  Send still on Chats; slot 3 pinned to Board and back; Bot Mode off and on; light and dark.
