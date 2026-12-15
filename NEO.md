# Hermes Neo

Hermes Neo is a fork of [vburojevic/hermes](https://github.com/vburojevic/hermes), the native iPhone, iPad and Mac client for your own Hermes Agent gateway. The fork's `main` tracks upstream; `neo` adds a shared place for Bot requests, a library of things Bots made, a run log, and voice and phone integrations.

## What Neo adds

### Home and Composer

**Home** is a Bot inbox. Open Needs You cards appear at the top only when there's something to answer. Tap a Bot to open its Bot Chat, or use its chevron to show recent sessions and subagents the gateway includes in its session list. Scheduled and automated runs aren't listed here.

In compact iOS layouts, Home, Chats, Library, Board, Projects, Skills, Tasks, Needs You and Routines share a top header with their own actions. Scroll down to hide it, scroll up to bring it back, or tap empty content to toggle it. When hidden it leaves no empty bar. Home's gateway picker and Settings gear sit beside **Home**; on regular iPad they stay beside **Your Bots**.

On iPhone, the **Search or ask** Composer stays visible on Home, Tasks, Library, Needs You, Board, Projects, Skills and Routines. Scroll down and the active tab's icon slides to the left of the Composer while the other three shrink away. Scroll back up or tap that icon to restore the four slots. With Reduce Motion, they switch without moving. Typing filters Home, Tasks, Library, Needs You and Skills; sending asks the gateway's default Bot. Tasks and Needs You start a fresh management chat that archives after its first turn, keeping the transcript without adding it to recents.

Mac screenshots: [Home](docs/neo-media/bot-home-mac-light.webp) · [Tasks](docs/neo-media/composer-tasks-mac-light.webp) · [Library](docs/neo-media/composer-library-mac-light.webp) · [Needs You](docs/neo-media/composer-needs-you-mac-light.webp).

On iPhone, the inset glass Composer and expanded bottom tabs share a soft fade to the canvas, with room for the last item to scroll clear. Collapsed, only the glass Composer and active tab button float over the content unless Increase Contrast is on. Drag down to dismiss the keyboard, or use the mic while typing to dictate. Chat sessions share the glass surface and controls while keeping their own message editor. The Composer's **+** opens the chat attachment options and adds actions for the current screen, such as New Bot on Home or New Card on Board.

### Needs You

Unlike the upstream Inbox filter, **Needs You** opens directly from either sidebar mode or from the fourth iPhone slot. It brings pending approvals and questions from connected gateways together — opening items that need your attention expanded by default — and links back to the chats that raised them. Answered requests move into **Earlier** collapsed with a semantic status ring, and expand on tap to reveal the same nested output and card tree as Tasks. [Request details](docs/neo-requests.md)

| Waiting for you (light) | Earlier expanded (dark) |
| --- | --- |
| ![Needs You in light mode with pending approval and Board cards expanded by default](docs/neo-media/needs-you-light.webp) | ![Needs You in dark mode with Earlier cards showing status rings and nested output trees](docs/neo-media/needs-you-dark.webp) |
| ![Needs You Earlier on iPhone in light mode with status rings and expanded nested link](docs/neo-media/needs-you-earlier-iphone-light.webp) | ![Needs You Earlier on iPhone in dark mode with status rings and expanded nested link](docs/neo-media/needs-you-earlier-iphone-dark.webp) |

[Watch a question move into Earlier](docs/neo-media/needs-you-earlier.webp).

### File and chart cards

Neo renders `MEDIA:` file references and `::preview` HTML pages as cards in a reply. Open a file from its card or view an interactive chart in the Inspector without leaving the chat. [Desktop surface details](docs/neo-desktop-surface.md)

![A Bot reply with PNG, PDF and CSV cards next to an HTML sign-ups chart in the Mac Inspector](docs/neo-media/desktop-file-cards.webp)

### Library and Tasks

**Library** collects media, artifacts, files and links from past chats in one searchable view. HTML and SVG snapshots, PDF thumbnails and rich web link previews are available in both cards and list rows. Files → See All puts Code first. Narrow the collection by Bot or chat and reopen items from their source. [Library details](docs/neo-library.md)

![Library on Mac showing media, artifacts and files indexed from Bot chats](docs/neo-media/library.webp)

**Tasks** is a read-only run log for work Bots did on their own: routines, follow-ups, Board work and helpers. Each task shows a semantic status ring (running, needs you, ready/done, blocked, failed, or idle), what it delivered or asked you, and a nested tree of produced artifacts, files, links, script outputs, spawned Board cards, helper sessions, and learned skills. Opening a task reveals an editorial detail view with a narrative summary, a checklist of what the Bot is doing or did, a decisions-and-updates timeline, and a Resources list. Conversations stay in Chats; schedules are managed in Routines. [Tasks details](docs/neo-tasks.md)

| Tasks (light) | Tasks (dark) |
| --- | --- |
| ![Tasks on Mac in light mode showing semantic status rings and nested output trees](docs/neo-media/tasks-run-log.webp) | ![Tasks on Mac in dark mode showing semantic status rings and nested output trees](docs/neo-media/tasks-run-log-dark.webp) |
| ![Task detail on Mac in light mode showing editorial summary, checklist, timeline and resources](docs/neo-media/tasks-detail-light.webp) | ![Task detail on Mac in dark mode showing editorial summary, checklist, timeline and resources](docs/neo-media/tasks-detail-dark.webp) |
| ![Tasks on iPhone in light mode showing semantic status rings and nested output trees](docs/neo-media/tasks-run-log-iphone-light.webp) | ![Tasks on iPhone in dark mode showing semantic status rings and nested output trees](docs/neo-media/tasks-run-log-iphone-dark.webp) |
| ![Task detail on iPhone in light mode showing editorial summary, checklist and timeline](docs/neo-media/tasks-detail-iphone-light.webp) | ![Task detail on iPhone in dark mode showing editorial summary, checklist and timeline](docs/neo-media/tasks-detail-iphone-dark.webp) |

### Switch boards on iPhone, iPad and Mac

Use **Switch board** in the Board toolbar to choose any board on the gateway, including project boards, the default board, and standalone boards like **Saiyan**. The Board pin on iPhone and **View → Board** (⇧⌘B) outside a project on Mac reopen the last board you used on that gateway, or the default.

Project boards still open from their project. In either Mac sidebar mode, **Board** opens the default board and other standalone boards appear by name.

![Neo on Mac with the Board switcher open, showing the current project board, Default, and Saiyan](docs/neo-media/board-switcher-mac.webp)

| Mac sidebar and Saiyan board (light) | Mac sidebar and Saiyan board (dark) |
| --- | --- |
| ![Neo on Mac in light mode with Saiyan selected in the sidebar and its Kanban cards visible](docs/neo-media/standalone-board-mac-light.webp) | ![Neo on Mac in dark mode with Saiyan selected in the sidebar and its Kanban cards visible](docs/neo-media/standalone-board-mac-dark.webp) |

### Four-slot iPhone navigation

The compact layout defaults to **Home**, **Tasks**, **Library** and **Needs You** with Bot Mode. Long-press one of the first three slots to pin another destination; each slot remembers its own navigation stack. Chats remains available in the first slot and is its default without Bot Mode. iPad and Mac use the sidebar at regular widths. [Navigation details](docs/neo-interface.md#bottom-navigation-iphone)

To change the Composer’s default Bot, open **Edit Bot** and choose **Set as default**.

## Voice and Phone

- **Talk:** On iPhone and iPad, the [Codex Live lane](docs/neo-codex-live.md) can use the box's Codex sign-in when the gateway's usual Realtime voice is unavailable. [Grok Live](docs/neo-grok-live.md) is a separate Talk engine that uses the box's xAI credentials. Both require a configured box and can fall back to Hermes Voice.
- **Incoming calls:** With [Calls from your Bots](docs/neo-calls.md) enabled, a paired box can ring your iPhone via CallKit, even when Neo isn't open.
- **Phone for your Bots:** Opt in on iPhone to share calendar events, reminders, alarms and timers created by Neo, and a list of allowed Shortcuts. Bots can ask for changes; by default you approve them before Neo acts. Running a Shortcut always asks. [Phone setup and permissions](docs/neo-phone.md)

## The proactive stack

[Box/](Box/) holds the services that run beside your gateway, including device pairing, push delivery and the server-held call hub. Neo's plugins in [Tools/](Tools/) connect those services to Hermes Agent: the [request ledger](Tools/hermes-bot-ledger/) tracks requests, and the [harness](Tools/hermes-bot-harness/) connects scheduled work and delivery receipts to the Tasks run log. See the [Neo handoff](docs/neo-handoff.md) for the rest of the stack and setup.

## Build Neo

From the `neo` branch, with Xcode and XcodeGen installed:

```sh
xcodegen generate --spec neo.yml
open Neo.xcodeproj
```

In Xcode, select the **Hermes** scheme and your destination. `project.yml` and `Hermes.xcodeproj` are the upstream project, not the Neo build. For local demo data, use [Tools/mock-hermes](Tools/mock-hermes/) with the [mock launch flags](docs/development.md#before-and-after-screenshots).
