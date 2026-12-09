# Neo interface

## Inbox and gateway header

Chats and Bots keep independent **Only** filters. Bots has no **Show** menu; counts and
**Mark All as Read** cover visible Bots and group chats on the current gateway, not hidden
Bots. A waiting approval, question or key belongs to Needs You, not Running; routines
belong to Running. Group chats use locally known waiting requests and working members,
without subscribing to closed rooms. Search narrows the results further, and keyboard
navigation follows that order. Both tabs show the filter, its scope and **Clear filter**
above the existing rows; Increase Contrast strengthens the filtered surface's edge.

The toolbar keeps the filter button in both modes. On iPhone the gateway name and status
are inline, with one gateway menu (the server-rack button). The title does not duplicate
the menu. At accessibility text sizes the status still moves to the first row.

## Sidebar and gateway menu

The gateway's scheduled jobs are **Routines**, as they are inside a Bot. The sidebar row,
⌘K, the View menu (⇧⌘1), Search's scope, the screen's title and the built-in tool all say
Routines. The code keeps `SidebarItem.tasks` and the `-HERMES_OPEN tasks` launch flag, so
links and shortcuts still work. It lists every job the gateway has: without Bot Mode as
upstream's [Tasks](tasks.md) list, with it beside each Bot's routines, with pills for Automations,
All and each Bot ([Neo tasks](neo-tasks.md) §10).

The navigation rows are Needs You, then (in Bots mode, on iPad and Mac) New Bot and New
Group Chat, then Routines. **All Bots** and **Skills** sit at the bottom of the gateway
menu, below Edit Gateways, on every device. All Bots shows only in Bots mode, where its
row was: it opens the Bots grid. Skills opens Skills; on the Mac the menu item shows
⇧⌘2, which the View menu also carries. The place below Routines where Skills was is now
**Tasks**: each Bot's run log ([Neo tasks](neo-tasks.md)), with `SidebarItem.feed` and
`-HERMES_OPEN feed`; ⌘K lists it too. Upstream builds keep their rows
([design-to-swiftui.md](design-to-swiftui.md) §11).

## Bottom navigation (iPhone)

A compact window (iPhone, a narrow iPad window, the iPhone Duo's outer display) has four
icon-only slots under the composer; regular widths keep the sidebar and show none of it. The
layout follows the window's width class, never the device (`NeoNavShell`, over `MainView`'s
split view; design canvas Option A and its navigation rules board).

| Slot | Places | Default |
|---|---|---|
| 1 | Chats · Bots | Chats |
| 2 | Tasks · Routines | Tasks |
| 3 | Board · Projects · Skills | Projects |
| 4 | Needs You | fixed, at the far right |

- **Tap** opens the slot's pinned place: Chats and Bots bring the list back on that side (the
  list's own switch still changes sides without changing the pin), the
  others open as the sidebar's rows do (`workspace.pick`), replacing the screen over the list.
  When a screen has pushed pages of its own (a Board over its project, a run's detail, Routines
  over Tasks) those are popped first and the place replaces the screen under them, without a slide
  (`NeoNavStack`). A tap on the slot whose place is on show does nothing; on a page pushed over
  that place it goes back to the place (a Board's card stays).
- **Long-press** shows the slot's places as a row of buttons just above the nav, with a tip at
  the slot held. It is the nav's own overlay, not a `Menu`. Everything but the nav dims; a tap or a
  drag elsewhere puts the row away and changes nothing. A tap on a place opens it and pins it to
  the slot, and the slot's icon becomes it. A slot with one place (Needs You; slots 1 and 2 without
  Bot Mode) does nothing on a long-press.
- **The lit slot follows the screen on show** (`NeoNavPlace`): the list and every chat are slot
  1's, Tasks and Routines slot 2's, All Projects, a project, its chats, its Board and Skills slot 3's,
  Needs You slot 4's. So a link (`hermesapp://chat…`, `hermesapp://board/…`), a notification or a
  `-HERMES_OPEN` flag lights the slot that owns its screen, and no pin changes.
- **Titles and scroll:** Tasks, Routines and Needs You each have the large title that collapses
  into the bar as the screen scrolls, and each opens where it was left (per gateway for Tasks and
  Routines; for the app's run, not across launches). On iPhone the three replace each other inside
  one page whose bar they share: one that set no title mode kept the screen before's, a chat's
  small title or All Bots' large bar with an empty band under the small title. Each now sets its
  mode and scrolls to its own offset on appearing, so the bar follows it (`NeoPlaceScroll`).
- **Openings from pushed pages:** a chat, Needs You or a card opened from a page Tasks or Routines
  pushed (a run's detail, Routines over Tasks, Past runs) pops those pages first, so it is never
  behind them (`NeoNavUnwind`, [Neo tasks](neo-tasks.md) §4).
- **Tasks' top row opens Routines** (pushed over Tasks), so Routines is one tap away while
  Tasks holds slot 2; long-press slot 2 to pin Routines instead.
- **Board** opens the last board used on this gateway while its project is listed. Opening a
  board makes it when it's missing, so with none used yet the pin opens Projects, where each
  project has its Board row (`NeoNavBoard`).
- **Places the nav opens stand alone:** Tasks, Routines, Projects, Skills and Needs You show no
  Back to the chat list (`NeoNavRootBack`); a project, a Board or a chat pushed over them keeps
  its own.
- **Badges:** Needs You counts what its hub counts on every gateway (open requests, Board cards
  waiting for an answer, chats waiting on you; `NeedsYouHub.waitingCount`), orange, "9+", none at
  zero; it reads the requests on appear and every minute while the app is in front. Slot 1 shows
  the pinned side's unread chats; the other side's count is on its button in the row. Tasks shows
  a dot while a chat or Bot is working. The others have none.
- **Keyboard:** while a software keyboard is up the nav goes away and only the composer sits on
  the keyboard; it comes back with the keyboard's going. A hardware keyboard's shortcut bar
  doesn't count.
- **The Chats list's composer** ("Ask Hermes anything") stands where the bottom bar's New Chat
  was: Send starts a new chat with the message and opens it, its empty button starts Talk in a new
  chat. Bots mode keeps its New menu in the bottom bar. The filter, search and the Chats | Bots
  switch stay where they were.
- **Hint:** the first time, "Touch and hold an icon to choose what it opens." sits above the
  slots until it's tapped, a row is opened or the nav goes; it is shown once per device.

**Pins** are kept per device, not per gateway (`NeoNavPins`, `NeoNavPinStore`, key
`neo.nav.pins`; tests in `NeoNavTests.swift`). Only a person's own picks are stored, so a slot
never pinned follows its default. Without Bot Mode, Bots, Tasks and the Board leave the slots'
places: a pin to one falls back to the slot's default (Chats, Routines, Projects) without being
erased, and comes back with Bot Mode. A pin this build doesn't know (Library, from a later one)
falls back the same way.

**Accessibility:** each slot reads its place and badge ("Needs You, 3 waiting", "Chats, 2
unread"), is selected when lit, and has a Show options action where it has a choice; the row's
buttons read "Board, pinned" and the escape gesture closes it. At the accessibility sizes the
slots keep their size and a long-press shows the Large Content Viewer, as a tab bar's does;
lifting there opens the slot's place, and the row is reached through Show options. Targets are 44 pt, the
selected pill slides (`Theme.snappy`, in place with Reduce Motion), with a selection haptic.

Debug flags: `-HERMES_NAV_PINS board,bots` pins those places, `-HERMES_NAV_HOLD 1|2|3` opens that
slot's row three seconds in, `-HERMES_NAV_HINT YES|NO` shows the hint again or puts it away, and
`-HERMES_OPEN needsYou` opens Needs You.

Deviations from the navigation rules board (drawn → this build → what unlocks it):

| Drawn | This build | Unlocked by |
|---|---|---|
| Library in slot 3, its default | Board, Projects and Skills; Projects is the default | PR 2 (Library) |
| No Chats \| Bots switch; filters as chips; search in Library | The list's switch, filter and search as before | PR 2 (search), PR 3 (Bots) |
| Each slot keeps its own stack, restored with `SceneStorage` | One stack: a slot's place replaces what was pushed over the list | A per-slot stack container |
| Tap the lit slot at its root: scroll to the top | Nothing | Scroll targets per screen |
| Gateway switcher and Settings on every slot's root | Only on the chat list, as before | PR 2 |
| AX sizes: the row opens when the finger lifts | The hold shows the Large Content Viewer and lifting opens the place; the row is the Show options action | A press recogniser that works beside the viewer |
| The list shows no Needs You, Routines or Tasks rows | The rows stay above the chats | PR 2 (the list's own redesign) |
| The list's composer: mic and Talk | One line with Send or Talk; dictation is the keyboard's | Reusing `ComposerView` on a draft that opens on send |
| Routines row with its count | The row without a count | A count of every Bot's and the gateway's jobs |
| A Board pin with no board used yet | Opens Projects | — (opening a board makes it) |

## Composer

On iPhone and iPad, Photos and Camera slide over the keyboard area. Drag or tap the
grabber to expand or collapse the picker; the arrow opens the full-screen system picker.
Photo selections survive both sizes and go into the draft, not the conversation, until
Send. Closing an empty picker leaves the draft unchanged. When camera access is off, the
tray links to Settings. Photos and Files still work on devices without a camera.

## Settings

Within a Setup group, exceptions precede ready features without changing the order
within each subset. Ready rows omit the repeated visual badge but keep their detail,
destination and full VoiceOver state. Feature pages still show the state explicitly.
[Neo requests](neo-requests.md#request-sources-in-setup) covers the separate Request
Sources group.

The Apps & Tools settings row shows a count of items needing attention when sign-in
expires or an enabled MCP server cannot connect. Otherwise it says “Manage connections
and tools”. App and MCP counts stay on the destination page. Memory and saved passwords
likewise keep their inventory counts on their own pages, rather than on settings rows.

## Calls

Talk's Lock Screen activity puts the face, title and timer above the status and last
words, with a 44-point Mute control and an End pill. The expanded Island gives both
controls a 44-point minimum height. A call from a Bot takes audio priority over Talk;
CallKit activates its audio session. See [Neo calls](neo-calls.md).
