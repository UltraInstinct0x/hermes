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
upstream's [Tasks](tasks.md) list, with it beside each Bot's routines, with pills for All, each
Bot and Automations ([Neo tasks](neo-tasks.md) §10).

The navigation rows are Needs You, then (in Bots mode, on iPad and Mac) New Bot and New
Group Chat, then Routines. **All Bots** and **Skills** sit at the bottom of the gateway
menu, below Edit Gateways, on every device. All Bots shows only in Bots mode, where its
row was: it opens the Bots grid. Skills opens Skills; on the Mac the menu item shows
⇧⌘2, which the View menu also carries. The place below Routines where Skills was is now
**Tasks**: each Bot's run log ([Neo tasks](neo-tasks.md)), with `SidebarItem.feed` and
`-HERMES_OPEN feed`; ⌘K lists it too. Upstream builds keep their rows
([design-to-swiftui.md](design-to-swiftui.md) §11).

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
