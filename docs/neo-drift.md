# Neo drift (S36 §6.1)

| Snapshot | Modified upstream files | High-churn files | Changed lines |
| --- | ---: | ---: | ---: |
| S36 published baseline | 101 | 27 | 3,134 |
| Before cleanup, `d4955beaab1d` | 101 | 27 | 3,357 |
| First isolation pass | 74 | 25 | 1,910 |
| Second isolation pass | 59 | 20 | 1,367 |
| Acceptance target | ≤50 | ≤15 | ≤600 |

Measured against upstream main at `5cf0a5435c65b61ec4cea730e8edecd9eb77544b` on
2026-12-08 UTC. The same command measured 3,357 lines on the checkout's starting
revision, rather than the 3,134 in S36. The second pass reduced all three measures
but did not meet the target. The S36 budget assumed upstream #244 and #28 had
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

## Remaining per-file drift

Additions and deletions come from the same `git diff --diff-filter=M --numstat
$U...$N` comparison. The generated project is listed for the file and churn
counts only.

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
| `App/Resources/Assets.xcassets/AppIcon.appiconset/Contents.json` | 6 | 0 | — |
| `App/Views/Bots/BotRosterSections.swift` | 4 | 31 | — |
| `App/Views/Chat/ApprovalCard.swift` | 16 | 8 | — |
| `App/Views/Chat/ChatScreen.swift` | 6 | 2 | Yes |
| `App/Views/Composer/ComposerView.swift` | 12 | 74 | Yes |
| `App/Views/Inbox/InboxListParts.swift` | 22 | 20 | — |
| `App/Views/Requests/RequestCard.swift` | 13 | 1 | — |
| `App/Views/RootView.swift` | 6 | 0 | Yes |
| `App/Views/Settings/SettingsView.swift` | 10 | 8 | — |
| `App/Views/Setup/SetupOverviewView.swift` | 13 | 6 | Yes |
| `App/Views/Sidebar/SidebarChrome.swift` | 12 | 2 | — |
| `App/Views/Sidebar/SidebarOverChat.swift` | 7 | 9 | — |
| `App/Views/Sidebar/SidebarView.swift` | 43 | 24 | Yes |
| `App/Views/Talk/CallViews.swift` | 28 | 1 | — |
| `Hermes.xcodeproj/project.pbxproj` | 575 | 47 | Yes |
| `Packages/HermesKit/Package.swift` | 1 | 0 | — |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioCoordinator.swift` | 17 | 3 | — |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioGraph.swift` | 4 | 1 | — |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioPlatform.swift` | 14 | 6 | — |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioRole.swift` | 37 | 7 | — |
| `Packages/HermesKit/Sources/HermesKit/Networking/AppPushClient.swift` | 22 | 0 | — |
| `Packages/HermesKit/Sources/HermesKit/Networking/BackendClient.swift` | 30 | 1 | Yes |
| `Packages/HermesKit/Sources/HermesKit/Networking/GatewaySocket.swift` | 38 | 3 | Yes |
| `Packages/HermesKit/Sources/HermesKit/Networking/RunPrompts.swift` | 14 | 10 | — |
| `Packages/HermesKit/Sources/HermesKit/Voice/CallFolding.swift` | 11 | 0 | — |
| `Packages/HermesKit/Sources/HermesPush/NotificationCatalog.swift` | 13 | 0 | — |
| `Packages/HermesKit/Sources/HermesPush/PushNotice.swift` | 20 | 2 | — |
| `Packages/HermesKit/Sources/HermesPush/PushShared.swift` | 20 | 1 | Yes |
| `Packages/HermesKit/Tests/HermesKitTests/BotChatApprovalTests.swift` | 2 | 2 | — |
| `Packages/HermesKit/Tests/HermesKitTests/NotificationAnswerTests.swift` | 5 | 5 | — |
| `Packages/HermesKit/Tests/HermesKitTests/PushTests.swift` | 14 | 2 | — |
| `Push/App/MacNotifier.swift` | 4 | 0 | — |
| `Push/App/NotificationSettingsView.swift` | 1 | 1 | Yes |
| `Push/App/PushAppDelegate.swift` | 3 | 0 | — |
| `Push/App/PushCenter.swift` | 36 | 28 | Yes |
| `Push/App/PushResponder.swift` | 39 | 38 | — |
| `Push/NotificationContent/Info.plist` | 2 | 0 | — |
| `Push/NotificationContent/NotificationViewController.swift` | 13 | 5 | — |
| `Push/Widgets/HermesWidgets.swift` | 1 | 0 | — |
| `Push/Widgets/TalkActivityWidget.swift` | 4 | 50 | — |
| `Scripts/release.sh` | 1 | 0 | — |
| `Tools/mock-hermes/backend.py` | 52 | 97 | Yes |
| `Tools/mock-hermes/chats.py` | 10 | 3 | Yes |
| `Tools/mock-hermes/push.py` | 14 | 72 | — |
| `Tools/mock-hermes/tests/test_sending.py` | 2 | 1 | — |
| `UITests/GatewaySwitcherUITests.swift` | 15 | 0 | — |
| `UITests/InboxUITests.swift` | 3 | 3 | — |
| `docs/README.md` | 1 | 0 | — |
| `docs/development.md` | 0 | 1 | Yes |

## Remaining integration changes

The upstream files below contain stored state, serialization, or lifecycle and
transport integration that cannot be added in an extension alone. Counts are
the total additions and deletions in each file, not just the integration lines.
This is not a lower bound: some files also contain policy that can still move.

| File | Lines | Remaining integration |
| --- | ---: | --- |
| `App/Model/BotWorkspace.swift` | 13 | Observed inbox and ledger-source state plus workspace dispatch. |
| `App/Model/ConversationModel.swift` | 59 | Observed ledger cards and profile, wired into snapshots, transcript loading, and prompt settlement. |
| `App/Model/TalkCenter.swift` | 29 | Observed external call state and dispatch from the shared End control. |
| `App/Model/TalkSession.swift` | 8 | Codable external transcript lines in persisted call records. |
| `App/Views/Composer/ComposerView.swift` | 86 | The inline picker replaces the upstream iOS system picker; the removed path is counted alongside the new state and presentation seams. |
| `Packages/HermesKit/Package.swift` | 1 | Declares watchOS as a package platform. |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioGraph.swift` | 5 | Compile guards keep the app's audio engine out of the watch target. |
| `Packages/HermesKit/Sources/HermesKit/Audio/AudioRole.swift` | 44 | The external-call role participates in audio routing and arbitration. |
| `Packages/HermesKit/Sources/HermesKit/Networking/GatewaySocket.swift` | 41 | The handshake owns authentication headers, client identity and server-request negotiation. |
| `Packages/HermesKit/Sources/HermesKit/Networking/RunPrompts.swift` | 24 | Profile-aware routing changes the prompt answer API and serialized request. |
| `Packages/HermesKit/Sources/HermesPush/PushNotice.swift` | 22 | Extra notice fields participate in Codable and expiry. |
| `Push/App/PushCenter.swift` | 64 | Request-only permission affects the shared registration lifecycle and category installation. |
| `Push/Widgets/TalkActivityWidget.swift` | 54 | The extracted Lock Screen view replaces the original inline layout; those deletions still count. |
| `Tools/mock-hermes/backend.py` | 149 | Ledger routes, frame/session lifecycle dispatch and replacement of inline request bookkeeping. |
| `Tools/mock-hermes/push.py` | 86 | Removal of the inline publisher still counts after moving it; the legacy RPC registration remains at install. |
