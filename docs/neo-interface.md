# Neo interface

## Inbox and gateway header

Chats and Bots keep independent **Only** filters. Bots has no **Show** menu; counts and
**Mark All as Read** cover visible Bots and group chats on the current gateway, not hidden
Bots. A waiting approval, question or key belongs to Needs You, not Running; routines
belong to Running. Group chats use locally known waiting requests and working members,
without subscribing to closed rooms. Search narrows the results further, and keyboard
navigation follows that order. On iPad and Mac both tabs show the filter, its scope and
**Clear filter** above the existing rows; Increase Contrast strengthens the filtered surface's
edge. On iPhone Chats and Bots filter from their titles, while Home leads with pending requests.

**Filters:** a filter that narrows the whole screen lives in its title on iPhone
(`NeoFilterTitle`: "Tasks · Ada ▾") and in a toolbar filter button on iPad and Mac
(`NeoFilterToolbarMenu`), both on the same state: Chats, Bots, Tasks, Routines and Library's browse.
A filter for one section stays beside that section; Library's search keeps its pills with counts,
since each one is a section of the results.

On regular iPad and Mac the toolbar keeps the filter button in both modes. Compact Chats has
one gateway menu (the server-rack button) and Settings beside the title, with connection status
in the list.

Home, Chats, Library, Board, Projects, Skills, Tasks, Needs You and Routines use the same
compact header, with the screen's own actions. Scroll down to hide it and up to reveal it, or
tap empty content to toggle it without opening a row. In Chats, you can tap beside the connection
status, even when chats fill the list; pulling down from the top also reveals the header. Hiding
the header gives its space back to the content, with no empty bar at the top. With Reduce Motion
the header collapses and returns without animation. Home's gateway picker and Settings are
beside **Home**; regular iPad keeps them beside
**Your Bots** and keeps its system sidebar control. Mac keeps its sidebar gateway menu and app Settings.

## Sidebar and gateway menu

The gateway's scheduled jobs are **Routines**, as they are inside a Bot. The sidebar row,
⌘K, the View menu (⇧⌘1), Search's scope, the screen's title and the built-in tool all say
Routines. The code keeps `SidebarItem.tasks` and the `-HERMES_OPEN tasks` launch flag, so
links and shortcuts still work. It lists every job the gateway has: without Bot Mode as
upstream's [Tasks](tasks.md) list, with it beside each Bot's routines, filtered from its title to Automations,
All or one Bot ([Neo tasks](neo-tasks.md) §10).

On iPad and Mac the navigation rows are Home (with Bot Mode), Needs You, then (in Bots mode) New Bot and New Group
Chat, then Routines (`NeoSidebarRows`); on iPhone the nav's slots hold them and the list has no
rows above its own. **All Bots** and **Skills** sit at the bottom of the gateway
menu, below Edit Gateways, on every device. All Bots shows only in Bots mode, where its
row was: it opens Home. Skills opens Skills; on the Mac the menu item shows
⇧⌘2, which the View menu also carries. The place below Routines where Skills was is now
**Tasks**: each Bot's run log ([Neo tasks](neo-tasks.md)), with `SidebarItem.feed` and
`-HERMES_OPEN feed`; ⌘K lists it too. Below Tasks is **Library** (`SidebarItem.library`,
`-HERMES_OPEN library`; [Neo library](neo-library.md)). Upstream builds keep their rows
([design-to-swiftui.md](design-to-swiftui.md) §11).

On Mac, both sidebar modes show **Board** for the gateway's default board and a named row for
each other standalone board, below Library. **View → Board** (⇧⌘B) keeps the project shortcut
when a project or one of its chats is open; elsewhere it opens the last board used on this gateway,
or the default. Pressing it on a standalone board leaves that board open.

## Bottom navigation (iPhone)

A compact window (iPhone, a narrow iPad window, the iPhone Duo's outer display) has four
icon-only slots under the composer; regular widths keep the sidebar and show none of it. The
layout follows the window's width class, never the device (`NeoNavShell`, which takes the place
of `MainView`'s split view there; design canvas Option A and its navigation rules board).

| Slot | Places | Default |
|---|---|---|
| 1 | Home · Chats | Home with Bot Mode; otherwise Chats |
| 2 | Tasks · Routines | Tasks |
| 3 | Library · Board · Projects · Skills | Library |
| 4 | Needs You | fixed, at the far right |

- **Each slot keeps its own stack** (`NeoNavStacks`, `NeoNavStacksView`: one `NavigationStack` per
  slot in a `TabView` whose bar stays hidden). Slot 1's root is Home or Chats, as pinned;
  the others' root is their pinned place. Back and the edge swipe only pop pages inside the place
  in front: a root has no Back, so a swipe there does nothing, and one place never goes back to
  another.
- **Where a screen opens:** in the slot that owns it (`NeoNavPlace`), with that slot brought in
  front. Chats, Bot Chats, group chats and the new-chat draft open over the first slot's root in slot
  1; Tasks and Routines are slot 2's; Library, Projects, a project, its chats, its Board and Skills
  slot 3's; Needs You slot 4's. A chat Library opens stays over Library in slot 3
  (`NeoNavStacks.expectChat(over:)`): its Back leads to Library, and a tap on another slot and back
  brings it again there ([Neo library](neo-library.md) §3). The slot's pinned place is its root; another of its places opens over the
  root (Skills from the gateway menu over Projects, a Board from a link or a card over a pinned
  Board of another project). So a link (`hermesapp://chat…`, `hermesapp://board/…`), a
  notification or a `-HERMES_OPEN` flag brings its slot in front, and no pin changes.
- **Tap** on another slot brings it back as it was left: its root, the pages its screens pushed
  (a run's detail, Routines over Tasks, Past runs, a job's detail) and its scroll. A screen the
  selection had opened over its root (a chat over the list, a project over Projects) is set aside
  when the slot is left and opens again with the tap. A slot never visited opens its pinned place.
  **Tap on the lit slot** goes back to its root: every page goes at once, as the back button's menu
  takes them (`NeoNavStacksModel.popToRoot`, which SwiftUI follows).
- **Long-press** shows the slot's places as a row of buttons just above the nav, with a tip at
  the slot held. It is the nav's own overlay, not a `Menu`. Everything but the nav dims; a tap or a
  drag elsewhere puts the row away and changes nothing. A tap on a place pins it to the slot, the
  slot's icon becomes it, and the slot opens at its root on it. A slot with one place (Needs You; slots 1 and 2 without
  Bot Mode) does nothing on a long-press.
- **The lit slot is the slot in front**, whose stack is on show.
- **Titles and scroll:** Tasks, Routines and Needs You each open where they were left (per gateway
  for Tasks and Routines; for the app's run, not across launches). On iPhone their slots keep their
  scroll, and each uses the compact header above. Regular iPad's detail column still swaps them inside one
  page whose bar they share, so each sets its mode and scrolls to its own offset on appearing
  (`NeoPlaceScroll`).
- **Open chat from Tasks and Routines** (a run's detail, Routines → Past runs, a gateway job's
  runs, a Bot's Routines sheet) lands in slot 1's stack, over the list: a chat belongs to Chats, so
  its Back leads to the list, never back to the run, and the nav's lit slot says where it is. Tasks
  keeps the run's page for its next tap; the Routines sheet closes first, as before. Needs You
  and a card opened there land in their own slots the same way ([Neo tasks](neo-tasks.md) §4).
  Nothing has to be popped before a place opens, so #50's `NeoNavUnwind` is gone.
- **Tasks' top row opens Routines** (pushed over Tasks), so Routines is one tap away while
  Tasks holds slot 2; long-press slot 2 to pin Routines instead.
- **Board** opens the last board used on this gateway if it is standalone or its project is still
  listed. With none used yet, or if its project is gone, it opens the gateway's default board by
  slug (`NeoNavBoard`). That board stays slot 3's root until the nav opens the
  slot again, so a board a link opens over it never replaces it underneath.
- **Places stand alone:** Tasks, Routines, Projects, Skills, a pinned Board and Needs You are their
  stacks' roots, with no Back; a project, a Board or a chat pushed over them has its own.
- **Badges:** Needs You counts what its hub counts on every gateway (open requests, Board cards
  waiting for an answer, chats waiting on you; `NeedsYouHub.waitingCount`), orange, "9+", none at
  zero; it reads the requests on appear and every minute while the app is in front. Slot 1 shows
  the pinned side's unread chats; the other side's count is on its button in the row. Tasks shows
  a dot while a Bot's own work is live: a routine's run, a card's worker or a helper, by Tasks'
  allowlist (`TaskFeedSource.dotLights`). A chat at work, a Bot Chat included, leaves it off; so
  does a Bot's session whose source the app hasn't read yet (Tasks reads them). Library has none.
  The others have none.
- **Keyboard:** while a software keyboard is up the nav goes away and only the composer sits on
  the keyboard; it comes back with the keyboard's going. A hardware keyboard's shortcut bar
  doesn't count. Drag the page down to dismiss the keyboard interactively, or tap above the
  Composer; the text stays. While the keyboard is up, the mic lets you dictate into the field.
- **The chat list** has no Needs You, Routines or Tasks rows and no Chats | Bots switch: the nav
  holds them, and slot 1's pin is the list's side (`NeoNavPins.listMode`). Whenever the list is in
  front with nothing over it, it shows the pinned side, so a chat opened in Bots (a Bot's search
  result, a run's Bot Chat) leaves it on the pin's side, with its search kept. iPad and Mac keep the
  rows, the switch and the filter button.
- **Chats filters:** tap **Chats** to open its menu. **Show** selects This App, All, Other Platforms
  or Scheduled Tasks. **Only** narrows that source to Unread or Running. Tap the active Only option
  again to clear it without changing the source. The title reflects the active choices, and filtered
  chats use the same rows as the unfiltered list. Mark All as Read stays in the menu. For pending
  requests, open **Needs You** in the bottom navigation. Bots filters the same way from its
  title (`NeoBotsFilterTitle`): Only Unread, Needs You or Running, each with its count, and Mark All
  as Read.
- **Global Composer:** Home, Tasks, Library, Needs You, Board, Projects, Skills and Routines use the
  same "Search or ask" field (`NeoSearchOrAskPill`). The Composer stays visible when you scroll.
  Scroll down and the current tab's icon slides and resizes into the spot to the left of the
  Composer. The other three icons shrink and fade as the Composer widens; tap the active icon
  or scroll up to reverse it. With Reduce Motion, the controls switch immediately. Typing filters Home,
  Tasks, Library, Needs You and Skills. Compact Skills has no separate search input.
  Sending asks the default Bot in its Bot Chat (or opens a new Hermes chat without
  Bot Mode where available). Tasks and Needs You start a new chat in the
  default Bot's profile and archive it once the first turn ends, without closing the transcript.
  A message to the default Bot starts with the screen it came from, such as `[Board · Neo]`,
  `[Tasks]` or `[Library]` (`NeoSearchOrAsk.message(_:from:detail:to:)`); Home, Chats, an open
  project and a new chat send the words as typed.
  Chats keeps its existing search handoff and new-chat Send and Talk.
  An open project starts a new session in that project and Back returns to the project.
  When the Composer targets a new session, **+** names its model ("Model: …", opening the model
  picker) and, in an open project, its reasoning effort; a Bot Chat keeps its Bot's model. The
  picker is not shown above the field.
  In compact iOS, the inset glass Composer floats over the scrolling page, with the four
  expanded tabs in their own row below it. One seamless fade starts transparent at the top and
  reaches the canvas at the bottom, with a
  stronger fade under Increase Contrast. When the tabs collapse, only the glass Composer
  and active tab button float over the content; Increase Contrast keeps the fade.
  Bottom clearance lets the last row scroll above the
  controls. Sending while dictating finishes dictation and includes the recognized words.
  With an empty field, Send stays disabled until dictation starts listening.
  If a call takes the microphone, the words already heard stay in the field without sending.
  Chat sessions share the same glass surface, control sizing and dictation controls,
  with their own message editor and send or queue actions. **+** uses the same attachment
  menu as the receiving chat: Photos, Camera, Files and Paste, plus gateway files and
  Skills/Commands when that chat supports them. Picking an option opens that chat to finish
  composing; it does not send anything. An open project and Chats open a new chat; Tasks and Needs You open
  an auto-archiving chat; other places open the default Bot Chat (or a new Hermes chat without
  Bot Mode). Home and Chats also offer chat creation, Board offers New Card, Projects offers
  New Project, and Routines offers New Automation.
  **Edit Bot → Set as default** changes the target immediately and saves the choice for this gateway
  on the device. If the Bot is no longer listed, Neo falls back to the gateway's default profile.
  Neo also updates the backend's sticky active profile where supported, affecting future CLI
  invocations without changing the running gateway's root profile.
- **Search or ask:** on Chats the field reads "Search or ask Hermes". Typing searches as it
  changes: the list shows Library's results for it (`LibraryHandOffResults`: today's filters plus
  Artifacts, Media and Files; Chats, Artifacts, Media and Files sections) and comes back when the
  text is cleared (backspace or the clear button). **A tap on a result hands the search to Library:**
  the query and the pill move to Library's own search, slot 3 shows Library at its root (whatever
  is pinned there, until the nav opens the slot again), and the result opens there: a chat over
  Library, an artifact on Library's page, a file in its chat's Inspector. Send starts a new chat
  with the text and opens it over the list, so the nav stays on Chats. Empty, its button starts
  Talk in a new chat, as before.
  iPad and Mac keep upstream's results in the sidebar ([Neo library](neo-library.md) §3).
- **Hint:** the first time, "Touch and hold an icon to choose what it opens." sits above the
  slots until it's tapped, a row is opened or the nav goes; it is shown once per device.

**Pins** are kept per device, not per gateway (`NeoNavPins`, `NeoNavPinStore`, key
`neo.nav.pins`; tests in `NeoNavTests.swift`, the stacks' in `NeoNavStacksTests.swift`). Only a person's own picks are stored, so a slot
never pinned follows its default. Without Bot Mode, Bots, Tasks and the Board leave the slots'
places: a pin to one falls back to the slot's default (Chats, Routines, Library) without being
erased, and comes back with Bot Mode. Library stays without Bot Mode and says what it needs. A pin
this build doesn't know (from a later one) falls back the same way. Projects pinned before Library
came stays pinned: only unpinned slots moved to Library.

**Accessibility:** each slot reads its place and badge ("Needs You, 3 waiting", "Chats, 2
unread"), is selected when lit, and has a Show options action where it has a choice; the row's
buttons read "Board, pinned" and the escape gesture closes it. At the accessibility sizes the
slots keep their size and a long-press shows the Large Content Viewer, as a tab bar's does;
lifting there opens the slot's place, and the row is reached through Show options. Targets are 44 pt, the
selected pill slides (`Theme.snappy`, in place with Reduce Motion), with a selection haptic.

Debug flags: `-HERMES_NAV_PINS board,bots` pins those places, `-HERMES_NAV_HOLD 1|2|3` opens that
slot's row three seconds in, `-HERMES_NAV_HINT YES|NO` shows the hint again or puts it away, and
`-HERMES_OPEN needsYou` (or `library`) opens Needs You (or Library).

Deviations from the navigation rules board (drawn → this build → what unlocks it):

| Drawn | This build | Unlocked by |
|---|---|---|
| ~~Library in slot 3, its default~~ | Fixed: Library, Board, Projects and Skills; Library is the default | — |
| ~~No Chats \| Bots switch; filters as chips~~ | Fixed: slot 1's pin is the switch, the filters are in the title | — |
| ~~Search in Library~~ | Fixed: Library's search; the chat list's composer shows its results and hands them over on a tap | — |
| ~~Library's pills: All, Media, Artifacts, Files, Links; Any Bot and Any chat menus~~ | Fixed ([Neo library](neo-library.md) §1), now in Library's title; the chat list's search keeps its own filters before the kinds | — |
| ~~Library's search in a composer at the bottom~~ | Fixed: the shared Composer above the nav | — |
| ~~Each slot keeps its own stack~~ | Fixed: one stack per slot (`NeoNavStacks`) | — |
| Stacks restored with `SceneStorage` | Kept while the app runs; a relaunch opens the window's last screen in its slot | Per-slot `SceneStorage` |
| Tap the lit slot at its root: scroll to the top | Nothing | Scroll targets per screen |
| Gateway switcher and Settings on every slot's root | On the chat list and Library's root | The other slots' roots in a later PR |
| AX sizes: the row opens when the finger lifts | The hold shows the Large Content Viewer and lifting opens the place; the row is the Show options action | A press recogniser that works beside the viewer |
| ~~The list shows no Needs You, Routines or Tasks rows~~ | Fixed: the rows are gone on iPhone | — |
| Bots' grid and + in the top bar | Bots keep search and New in the bottom bar; All Bots is in the gateway menu | PR 3 (Bots) |
| The list's composer: mic and Talk | One line with Send or Talk, plus the in-app dictation mic while typing | — |
| Routines row with its count | The row without a count | A count of every Bot's and the gateway's jobs |
| A Board pin with no board used yet | Opens the gateway's default board (`board:default`, `BoardAddress`), never made from here; the last board used once there is one | — |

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
