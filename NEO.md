# Hermes Neo

Hermes Neo is a fork of [vburojevic/hermes](https://github.com/vburojevic/hermes), the native iPhone, iPad and Mac client for your own Hermes Agent gateway. The fork's `main` tracks upstream; `neo` adds a shared place for Bot requests, a library of things Bots made, a run log, and voice and phone integrations.

## What Neo adds

### Needs You

Unlike the upstream Inbox filter, **Needs You** opens directly from either sidebar mode or from the fourth iPhone slot. It brings pending approvals and questions from connected gateways together and links back to the chats that raised them. Answered requests move into **Earlier** instead of disappearing. [Request details](docs/neo-requests.md)

| Pending and Earlier (light) | All caught up (dark) |
| --- | --- |
| ![Needs You with a pending approval and an answered question in Earlier](docs/neo-media/needs-you-light.webp) | ![Needs You in dark mode with two resolved requests in Earlier](docs/neo-media/needs-you-dark.webp) |

[Watch a question move into Earlier](docs/neo-media/needs-you-earlier.webp).

### File and chart cards

Neo renders `MEDIA:` file references and `::preview` HTML pages as cards in a reply. Open a file from its card or view an interactive chart in the Inspector without leaving the chat. [Desktop surface details](docs/neo-desktop-surface.md)

![A Bot reply with PNG, PDF and CSV cards next to an HTML sign-ups chart in the Mac Inspector](docs/neo-media/desktop-file-cards.webp)

### Library and Tasks

**Library** collects media, artifacts, files and links from past chats in one searchable view. Narrow the collection by Bot or chat and reopen items from their source. [Library details](docs/neo-library.md)

![Library on Mac showing media, artifacts and files indexed from Bot chats](docs/neo-media/library.webp)

**Tasks** is a read-only run log for work Bots did on their own: routines, follow-ups, Board work and helpers. See what woke a Bot, what it did, what it delivered or asked you, and when it wakes next. Conversations stay in Chats; schedules are managed in Routines. [Tasks details](docs/neo-tasks.md)

![Tasks on Mac showing the next scheduled wake, active Board work and today's routine runs](docs/neo-media/tasks-run-log.webp)

### Four-slot iPhone navigation

The compact layout defaults to **Chats**, **Tasks**, **Library** and **Needs You**. Long-press one of the first three slots to pin another destination; each slot remembers its own navigation stack. iPad and Mac use the sidebar at regular widths. [Navigation details](docs/neo-interface.md#bottom-navigation-iphone)

On the Chats or Bots list, scroll down to fold the navigation row into the active list's icon beside **Search or ask**. Tap the icon or scroll back up to restore the row. On Bots, the composer filters the roster as you type; Send and Talk open the gateway's default Bot Chat.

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
