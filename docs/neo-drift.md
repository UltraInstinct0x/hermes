# Neo drift (S36 §6.1)

## Upstream sync to `256227a89d5d`

| Snapshot | Modified upstream files | High-churn files | Changed lines |
| --- | ---: | ---: | ---: |
| Before merge, Neo `f9f6cc21593a` | 127 | 38 | 4,102 |
| After merge | 125 | 38 | 4,152 |

Both rows use the command below against `upstream/main` at `256227a89d5d` on 2026-12-15 UTC.
The before comparison uses the old merge base, `555a389cf263`; the after comparison uses the
new upstream parent. `TranscriptTests` and `VoiceMediaTests` left the list, as upstream now
draws `MEDIA:` files itself; the lines grew because the sidebar's Neo changes now pass through
upstream's new row views (`SidebarRows`, `ChatSessionRows`, `SidebarStateOverlay`).

## Upstream sync to `555a389cf263`

| Snapshot | Modified upstream files | High-churn files | Changed lines |
| --- | ---: | ---: | ---: |
| Before merge, Neo `2b3af9ff8612` | 96 | 31 | 2,493 |
| After merge | 94 | 30 | 2,380 |

Both rows use the command below against `upstream/main` at `555a389cf263` on 2026-12-13 UTC.
The before comparison uses the old merge base, `5cf0a5435c65`; the after comparison uses the
new upstream parent. The counts are lower after the sync but still above all three S36 targets.

## S36 cleanup baseline

| Snapshot | Modified upstream files | High-churn files | Changed lines |
| --- | ---: | ---: | ---: |
| S36 published baseline | 101 | 27 | 3,134 |
| Before cleanup, `d4955beaab1d` | 101 | 27 | 3,357 |
| First isolation pass | 74 | 25 | 1,910 |
| Second isolation pass | 59 | 20 | 1,367 |
| Third isolation pass | 45 | 18 | 997 |
| After PR #32 review fixes | 45 | 18 | 1,012 |
| Acceptance target | ≤50 | ≤15 | ≤600 |

Measured against upstream main at `5cf0a5435c65b61ec4cea730e8edecd9eb77544b` on
2026-12-08 UTC. The same command measured 3,357 lines on the checkout's starting
revision, rather than the 3,134 in S36. The third pass meets the modified-file
target but remains above the high-churn and changed-line targets. Deletions in
modified files, excluding the generated project, fell from 562 to 223 in the
third pass. Review removed the text-based question-answering fallback rather
than retain it solely to reduce measured deletions.
The S36 budget assumed upstream #244 and #28 had
landed; #28 remains held.

Run from the repository root in Bash. Set `N` to the revision being measured
(`origin/neo` for the starting branch, `HEAD` for the cleanup commit).
High churn means at least five changes on upstream main in the last four weeks;
this classification moves with the measurement date. The diff counts only
modified files, and the line total excludes generated `project.pbxproj`.

```bash
U=upstream/main N=HEAD; export LC_ALL=C
M=$(git diff --diff-filter=M --name-only $U...$N | sort)
echo "$M" | wc -l
comm -12 <(echo "$M") <(git log --since='4 weeks ago' --no-merges --name-only --format= $U \
  | grep . | sort | uniq -c | awk '$1>=5{print $2}' | sort) | wc -l
git diff --diff-filter=M --numstat $U...$N | grep -v pbxproj | awk '{s+=$1+$2}END{print s}'
```

## Build Neo

Use Xcode 27 or newer. From the repository root:

```sh
xcodegen generate --spec neo.yml
xcodebuild -project Neo.xcodeproj -scheme Hermes -configuration Debug \
  -destination 'platform=macOS' -jobs 5 CODE_SIGNING_ALLOWED=NO build
```

Open `Neo.xcodeproj` to run the Hermes app scheme or the HermesWatch companion
scheme. For iOS simulator test builds, use the HermesUITests scheme and
`-destination 'generic/platform=iOS Simulator' build-for-testing`. The checked-in
`Hermes.xcodeproj` and `project.yml` match upstream; do not regenerate them for Neo.

## Per-file drift at the S36 cleanup baseline

Additions and deletions come from the same `git diff --diff-filter=M --numstat
$U...$N` comparison. The separate `Neo.xcodeproj` is new, not a modification to
the upstream project.

| Upstream path | Added | Deleted | High churn |
| --- | ---: | ---: | :---: |
| `App/Design/SetupViews.swift` | 9 | 3 | — |
| `App/HermesApp.swift` | 7 | 3 | Yes |
| `App/Model/AppModel.swift` | 5 | 0 | Yes |
| `App/Model/BotRoster.swift` | 27 | 2 | Yes |
| `App/Model/BotWorkspace.swift` | 10 | 3 | Yes |
| `App/Model/ConversationModel.swift` | 43 | 16 | Yes |
| `App/Model/InboxList.swift` | 1 | 3 | — |
| `App/Model/SetupCenter.swift` | 7 | 2 | Yes |
| `App/Model/TalkCenter.swift` | 27 | 2 | — |
| `App/Model/TalkSession.swift` | 8 | 0 | — |
| `App/Views/Bots/BotRosterSections.swift` | 15 | 7 | — |
| `App/Views/Chat/ApprovalCard.swift` | 16 | 8 | — |
| `App/Views/Chat/ChatScreen.swift` | 6 | 2 | Yes |
| `App/Views/Composer/ComposerView.swift` | 11 | 0 | Yes |
| `App/Views/Inbox/InboxListParts.swift` | 22 | 20 | — |
| `App/Views/Requests/RequestCard.swift` | 13 | 1 | — |
| `App/Views/RootView.swift` | 6 | 0 | Yes |
| `App/Views/Settings/SettingsView.swift` | 10 | 8 | — |
| `App/Views/Setup/SetupOverviewView.swift` | 13 | 6 | Yes |
| `App/Views/Sidebar/SidebarChrome.swift` | 12 | 2 | — |
| `App/Views/Sidebar/SidebarOverChat.swift` | 7 | 9 | — |
| `App/Views/Sidebar/SidebarView.swift` | 48 | 22 | Yes |
| `App/Views/Talk/CallViews.swift` | 28 | 1 | — |
| `Packages/HermesKit/Package.swift` | 1 | 0 | — |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioCoordinator.swift` | 17 | 3 | — |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioGraph.swift` | 4 | 1 | — |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioPlatform.swift` | 14 | 6 | — |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioRole.swift` | 37 | 7 | — |
| `Packages/HermesKit/Sources/HermesKit/Networking/BackendClient.swift` | 30 | 1 | Yes |
| `Packages/HermesKit/Sources/HermesKit/Networking/GatewaySocket.swift` | 38 | 3 | Yes |
| `Packages/HermesKit/Sources/HermesKit/Voice/CallFolding.swift` | 11 | 0 | — |
| `Packages/HermesKit/Sources/HermesPush/NotificationCatalog.swift` | 25 | 6 | — |
| `Packages/HermesKit/Sources/HermesPush/PushNotice.swift` | 20 | 2 | — |
| `Packages/HermesKit/Sources/HermesPush/PushShared.swift` | 20 | 1 | Yes |
| `Push/App/MacNotifier.swift` | 4 | 0 | — |
| `Push/App/NotificationSettingsView.swift` | 9 | 1 | Yes |
| `Push/App/PushAppDelegate.swift` | 3 | 0 | — |
| `Push/App/PushCenter.swift` | 42 | 7 | Yes |
| `Push/App/PushResponder.swift` | 39 | 38 | — |
| `Push/NotificationContent/NotificationViewController.swift` | 15 | 5 | — |
| `Push/Widgets/HermesWidgets.swift` | 2 | 0 | — |
| `Push/Widgets/TalkActivityWidget.swift` | 15 | 1 | — |
| `Tools/mock-hermes/backend.py` | 52 | 36 | Yes |
| `Tools/mock-hermes/chats.py` | 10 | 3 | Yes |
| `Tools/mock-hermes/push.py` | 11 | 1 | — |

## Remaining integration changes

These are the largest shared integration surfaces, not a lower bound. The table
above includes smaller seams and policy that can still move.

| File | Lines | Remaining integration |
| --- | ---: | --- |
| `Tools/mock-hermes/backend.py` | 88 | The ledger still intersects session resume, prompt and frame settlement, interrupts, and restart. |
| `App/Views/Sidebar/SidebarView.swift` | 70 | Needs You refresh, empty states, session suppression, toolbar filtering and compact chrome. |
| `Push/App/PushResponder.swift` | 77 | Banner checks, profile routing and shared socket access still need seams; question actions answer only by exact ID. |
| `App/Model/ConversationModel.swift` | 59 | Observed ledger cards and profile are wired into snapshots, transcript loading and prompt settlement. |
| `Push/App/PushCenter.swift` | 49 | Request-only permission affects the shared registration lifecycle and category installation. |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioRole.swift` | 44 | The external-call role participates in audio routing and arbitration. |
| `Packages/HermesKit/Sources/HermesKit/Networking/GatewaySocket.swift` | 41 | The handshake owns authentication headers, client identity and server-request negotiation. |
| `Packages/HermesKit/Package.swift` | 1 | Watch links HermesKit directly, so the SwiftPM platform declaration remains with the package. |
