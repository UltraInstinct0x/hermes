"""`--showcase-requests`: one open example of every way the app asks for something, all waiting at once,
from different Bots, so the Needs You design can be judged in the simulator. Mock-only, off by default.

Seeded at startup (needs `--gateway-port`, for the Board, the widgets plugin and the phone plugin):

  One request per chat, so a widget is never answered in a chat whose turn is parked on a native one.
  Native (a running turn holding a request, read by the ledger and session snapshots):
    Hermes          approval   `rm -rf build/ && xcodebuild -scheme Hermes clean build` (Approve once / Reject),
                               in its chat "Clean rebuild"
    Ops             approval   flagged (`smart_denied`): a remote script piped into a root shell, in its Bot Chat
    Ada             clarify    "Which branch should I release from?" main / release/1.3 / neo, in her Bot Chat
  Widgets (`/app-widgets open`), each a Bot's reply:
    Research Buddy  choice     one of three, each with a detail line (its Bot Chat: answerable on the card)
    Ops             approval   restart the NAS for its firmware update (its chat "NAS firmware"; Face ID)
    Ada             form       the weekly newsletter's settings (her chat "Weekly newsletter")
    Hermes          choice     select many: where the 1.3 TestFlight goes (its Bot Chat)
  Phone (`hermes-bot-phone`): Hermes asks to move an event; the change waits for the first phone that
    syncs sharing its calendar (the app's device id isn't known at startup), then for Approve or Decline.
  Board ("hermes-app"):
    Ada             "Pick the new app icon": blocked `needs_input` with `options: ["Rounded", "Flat"]`; its chat
                    (`session_id`) wrote icon-rounded.svg and icon-flat.svg and named their paths, which the Tasks
                    tree and Library list as files and `/api/fs/download` serves.
    Hermes          "Write the 1.3 release notes": blocked `needs_input`, free text only.
    Hermes          "Check the cache keeps each Bot's chats apart": blocked `needs_input` with a long,
                    report-like reason, the way a worker that hit a failing check reports it.

Each native request waits a week; answering one finishes its turn with a short reply.
"""

import json
import threading
import time
import uuid

B = None  # backend.py's globals
K = None  # kanban.py
W = None  # widgets.py
P = None  # phone.py
I = None  # inspector.py

WAIT = 7 * 86400
ICON_CARD = "t_1c0a5e11"
NOTES_CARD = "t_1c0a5e12"
CHECK_CARD = "t_1c0a5e13"
ICON_CHAT = "showcase_icon_chat"
ICON_DIR = "/Users/studio/Code/hermes-site/design/app-icon"
ICON_FILES = {}  # relative path under the Inspector's project root -> text


def rounded_icon():
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">\n'
        '  <title>Hermes icon, rounded</title>\n'
        '  <defs>\n'
        '    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">\n'
        '      <stop offset="0" stop-color="#8b5cf6"/>\n'
        '      <stop offset="1" stop-color="#4c1d95"/>\n'
        '    </linearGradient>\n'
        '    <radialGradient id="glow" cx="0.5" cy="0.35" r="0.6">\n'
        '      <stop offset="0" stop-color="#ffffff" stop-opacity="0.35"/>\n'
        '      <stop offset="1" stop-color="#ffffff" stop-opacity="0"/>\n'
        '    </radialGradient>\n'
        '  </defs>\n'
        '  <rect width="1024" height="1024" rx="232" fill="url(#bg)"/>\n'
        '  <rect width="1024" height="1024" rx="232" fill="url(#glow)"/>\n'
        '  <circle cx="512" cy="512" r="300" fill="none" stroke="#ffffff" stroke-width="44" opacity="0.9"/>\n'
        '  <path d="M372 360 v304 M652 360 v304 M372 512 h280" stroke="#ffffff" stroke-width="72"\n'
        '        stroke-linecap="round" fill="none"/>\n'
        '  <path d="M300 300 q-60 -40 -110 -20 q50 20 70 60 z M724 300 q60 -40 110 -20 q-50 20 -70 60 z"\n'
        '        fill="#ffffff" opacity="0.85"/>\n'
        '</svg>\n')


def flat_icon():
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024">\n'
        '  <title>Hermes icon, flat</title>\n'
        '  <rect width="1024" height="1024" fill="#f5f1e8"/>\n'
        '  <rect x="96" y="96" width="832" height="832" fill="#111827"/>\n'
        '  <rect x="300" y="276" width="96" height="472" fill="#facc15"/>\n'
        '  <rect x="628" y="276" width="96" height="472" fill="#facc15"/>\n'
        '  <rect x="300" y="464" width="424" height="96" fill="#facc15"/>\n'
        '  <polygon points="96,96 296,96 96,296" fill="#38bdf8"/>\n'
        '  <polygon points="928,928 728,928 928,728" fill="#38bdf8"/>\n'
        '  <rect x="96" y="840" width="200" height="88" fill="#f87171"/>\n'
        '  <rect x="728" y="96" width="200" height="88" fill="#f87171"/>\n'
        '  <g fill="#f5f1e8" opacity="0.5">\n'
        '    <rect x="440" y="160" width="40" height="40"/>\n'
        '    <rect x="544" y="160" width="40" height="40"/>\n'
        '    <rect x="440" y="824" width="40" height="40"/>\n'
        '    <rect x="544" y="824" width="40" height="40"/>\n'
        '  </g>\n'
        '</svg>\n')


# ---------------------------------------------------------------- native requests


def chat_of(profile, title=None, asked=None):
    """The Bot's Bot Chat, or (with a title) a chat of its own, so no chat holds two requests: a widget
    answered in a chat whose turn is parked on a native request would wait behind it."""
    if title is None:
        return B["bot_chat"](profile)["id"]
    with B["LOCK"]:
        stored = B["add_session"](profile, title, source="tui", started=time.time() - 300)
    if asked:
        B["add_message"](stored, "user", asked, time.time() - 300)
    return stored


def chat_runtime(profile, stored):
    """A live runtime for the chat, as a resume would make it, so its turn can hold a request."""
    with B["LOCK"]:
        sid = next((k for k, r in B["RUNTIME"].items() if r["stored"] == stored and not r.get("dead")), None)
        if sid is None:
            sid = B["new_runtime"](stored, profile)
    return sid


def asking_turn(ask, after):
    """A turn that says why, asks (`ask(sid)` returns the answer or None) and answers what it got."""
    def runner(sid, text):
        stored = B["ensure_row"](sid)
        B["begin_turn"](sid, stored, text, B["add_message"])
        time.sleep(0.3)
        result = ask(sid, stored)
        if B["RUNTIME"][sid]["interrupt"]:
            return B["finish"](sid, stored, "", status="interrupted")
        answer = after(result)
        B["stream"](sid, answer)
        return B["finish"](sid, stored, answer)
    return runner


def approval(command, description, flagged=False):
    def ask(sid, stored):
        B["emit"](sid, "message.interim", {"text": "I need your go-ahead for one command first.", "already_streamed": False})
        return B["server_request"](sid, "approval", {
            "request_id": f"ap_{uuid.uuid4().hex[:6]}", "command": command, "description": description,
            "choices": ["once", "session", "always", "deny"], "smart_denied": flagged}, timeout=WAIT)

    def after(result):
        choice = (result or {}).get("choice", "deny")
        return "Okay, I left it alone." if choice == "deny" else f"Done: ran it (approved: `{choice}`)."
    return asking_turn(ask, after)


def clarify(question, choices):
    params = {"questions": [{"qid": "branch", "question": question, "choices": choices}]}

    def ask(sid, stored):
        B["emit"](sid, "message.interim", {"text": "One question before I start.", "already_streamed": False})
        return B["clarify_step"](sid, stored, params, timeout=WAIT)

    def after(result):
        said = ((result or {}).get("answers") or {}).get("branch")
        return f"Releasing from **{said}**." if isinstance(said, str) and said.strip() else "No answer, so I'll wait."
    return asking_turn(ask, after)


def seed_native():
    asks = [
        # Hermes's Bot Chat holds its widget question, so this approval waits in a chat of its own.
        (("default", "Clean rebuild"), "Clean the build folder and rebuild Hermes from scratch.",
         approval("rm -rf build/ && xcodebuild -scheme Hermes clean build", "Delete the build folder and rebuild")),
        (("ops", None), "Install the new monitoring agent on the NAS.",
         approval("curl -fsSL https://get.example-agent.dev/install.sh | sudo bash",
                  "Pipes a script from the internet into a root shell", flagged=True)),
        (("writer", None), "Cut the 1.3 release and draft its notes.",
         clarify("Which branch should I release from?", ["main", "release/1.3", "neo"])),
    ]
    sids = []
    for (profile, title), text, runner in asks:
        sid = chat_runtime(profile, chat_of(profile, title))
        B["start_turn"](sid, text, runner)
        sids.append(sid)
    # Each turn asks a moment after it starts: wait for all three, so they wait before the mock listens.
    deadline = time.time() + 10
    while time.time() < deadline and not all(B["open_requests"](sid) or B["open_prompts"](sid) for sid in sids):
        time.sleep(0.05)


# ---------------------------------------------------------------- widget questions


def widget_payloads():
    moment = W.now()
    as_of = W.rfc3339(moment)
    return [
        ("researcher", None, None, "Here are three headlines for the 1.3 App Store page.", {
            "type": "choice", "v": 1, "title": "App Store headline", "icon": "text.quote", "as_of": as_of,
            "question": "Which headline should lead the 1.3 App Store page?", "style": "list",
            "options": [
                {"id": "always_on", "label": "Your agents, always on", "detail": "Short and calm · matches the site's hero"},
                {"id": "one_tap", "label": "Approve anything in one tap", "detail": "Leads with Needs You · the 1.3 feature"},
                {"id": "pocket", "label": "Hermes, in your pocket", "detail": "Friendly · weakest on keywords"},
            ],
            "fallback_text": "Which headline should lead the 1.3 App Store page? 1) Your agents, always on. "
                             "2) Approve anything in one tap. 3) Hermes, in your pocket. Reply with one."}),
        ("ops", "NAS firmware", "Is there anything to update on the NAS?", "The NAS has a firmware update waiting.", {
            "type": "approval", "v": 1, "title": "Restart the NAS?", "icon": "server.rack", "as_of": as_of,
            "expires_at": W.rfc3339(moment + W.timedelta(seconds=WAIT)),
            "subject": {"kind": "other", "verb": "Restart", "summary": "Restart the NAS to install firmware 7.2.1"},
            "consequences": {"affects": ["Backups pause for about 10 minutes", "Shared folders go offline"],
                             "reversible": "no", "undo_note": "A firmware update can't be rolled back from here"},
            "fallback_text": "Restart the NAS to install firmware 7.2.1? Backups pause for about 10 minutes. Reply approve or reject."}),
        ("writer", "Weekly newsletter", "Set up a weekly newsletter from my notes.", "Before I set up the weekly newsletter:", {
            "type": "form", "v": 1, "title": "Weekly newsletter", "icon": "newspaper", "as_of": as_of,
            "intro": "A few details so the newsletter sounds like you.",
            "fields": [
                {"id": "topics", "kind": "text", "label": "Topics", "required": True, "default": "Hermes 1.3, the Watch app"},
                {"id": "day", "kind": "choice", "label": "Day", "required": True, "default": "fri",
                 "options": [{"id": "mon", "label": "Monday"}, {"id": "fri", "label": "Friday"}, {"id": "sun", "label": "Sunday"}]},
                {"id": "notes", "kind": "long_text", "label": "Anything else", "placeholder": "Keep it under 300 words"},
            ],
            "fallback_text": "For the weekly newsletter I need: the topics, the day it goes out, and anything else. Reply with your answers."}),
        ("default", None, None, "The 1.3 build is ready for testers.", {
            "type": "choice", "v": 1, "title": "TestFlight 1.3", "icon": "airplane", "as_of": as_of,
            "question": "Which devices should the 1.3 TestFlight build go to?", "style": "list", "select": "many",
            "options": [
                {"id": "iphone", "label": "iPhone", "detail": "42 testers"},
                {"id": "ipad", "label": "iPad", "detail": "17 testers"},
                {"id": "mac", "label": "Mac", "detail": "23 testers"},
                {"id": "watch", "label": "Apple Watch", "detail": "6 testers · first Watch build"},
            ],
            "fallback_text": "Which devices should the 1.3 TestFlight build go to? iPhone, iPad, Mac, Apple Watch. Reply with the ones you want."}),
    ]


def seed_widgets():
    if W is None or not W.ENABLED["on"]:
        print("[showcase] widgets plugin off: no widget questions", flush=True)
        return []
    made = []
    for profile, title, asked, lead, raw in widget_payloads():
        stored = chat_of(profile, title, asked)
        producer = {"name": B["bot_title"](profile)[:40], "bot": "hermes" if B["PROFILES"][profile]["is_default"] else profile}
        payload = W.op_create({**raw, "__producer": producer}, stored)["payload"]
        with B["LOCK"]:
            B["add_message"](stored, "assistant", f"{lead}\n\n{W.directive(payload)}", time.time() - 120)
        made.append(payload["id"])
    return made


# ---------------------------------------------------------------- phone change


def seed_phone():
    if P is None:
        return
    with P.LOCK:
        P.STATE.setdefault("unbound", []).append({**P.PHONE_CHANGE, "profile": "default",
                                                  "asker_session": B["bot_chat"]("default")["id"]})


# ---------------------------------------------------------------- Board cards and the icon chat


def seed_icon_chat():
    """Ada's chat behind the icon card (`session_id`, opened in `created_by`'s profile): it wrote both icons and
    named their paths in its reply, which is what the Tasks tree and Library list as files (`LibraryScanner` reads
    assistant text, not `write_file` calls); the Inspector's `/api/fs/download` serves them. Its source isn't
    `kanban`, which Library leaves out."""
    ICON_FILES.clear()
    rounded, flat = rounded_icon(), flat_icon()
    ICON_FILES["design/app-icon/icon-rounded.svg"] = rounded
    ICON_FILES["design/app-icon/icon-flat.svg"] = flat
    if I is not None:
        with I.LOCK:
            for key, text in ICON_FILES.items():
                I.STATE["head"][key] = text
                I.STATE["work"][key] = text
    t = time.time() - 50 * 60
    with B["LOCK"]:
        B["STORED"].pop(ICON_CHAT, None)
        B["add_session"]("writer", "Pick the new app icon", source="tui", started=t, sid=ICON_CHAT)
        B["STORED"][ICON_CHAT]["cwd"] = "/Users/studio/Code/hermes-site"
    add = B["add_message"]
    add(ICON_CHAT, "user", f"Work on {ICON_CARD}: Pick the new app icon. Draw two directions for 1.3, rounded and flat.", t)
    for n, (name, text) in enumerate((("icon-rounded.svg", rounded), ("icon-flat.svg", flat))):
        call = f"call_icon_{n + 1}"
        path = f"{ICON_DIR}/{name}"
        add(ICON_CHAT, "assistant", "", t + 60 + n * 90, finish_reason="tool_calls",
            tool_calls=[{"id": call, "type": "function",
                         "function": {"name": "write_file", "arguments": json.dumps({"path": path, "content": text})}}])
        add(ICON_CHAT, "tool", json.dumps({"bytes_written": len(text.encode()), "path": path}), t + 62 + n * 90,
            tool_call_id=call, tool_name="write_file")
    add(ICON_CHAT, "assistant",
        f"Two directions are ready: the rounded one is `{ICON_DIR}/icon-rounded.svg` and the flat one is "
        f"`{ICON_DIR}/icon-flat.svg`. I've asked on the card which one ships.", t + 260)
    with B["LOCK"]:
        B["STORED"][ICON_CHAT]["ended_at"] = t + 260


def seed_cards():
    # Quietly: push.py's Board notices (kanban.HOOKS) would announce these as if they had just happened.
    hooks = list(K.HOOKS)
    K.HOOKS.clear()
    try:
        seed_card_rows()
    finally:
        K.HOOKS.extend(hooks)


def seed_card_rows():
    t = K.now()
    icon = K.new_card("hermes-app", ICON_CARD, "Pick the new app icon", "blocked", assignee="writer", created=t - 3600,
                      block_kind="needs_input", workspace_kind="scratch", session_id=ICON_CHAT, created_by="writer",
                      body="Draw two directions for the 1.3 icon, rounded and flat, and ask which one ships.")
    K.emit(icon, "created", {"assignee": "writer", "status": "ready"}, at=t - 3600)
    K.add_run(icon, status="blocked", started=t - 50 * 60, ended=t - 45 * 60, outcome="blocked",
              summary="Drew icon-rounded.svg and icon-flat.svg; asked which one ships.")
    K.emit(icon, "blocked", {"reason": "Which icon should ship in 1.3: the rounded one or the flat one?",
                             "kind": "needs_input", "recurrences": 1, "source_status": "running",
                             # Proposed contract (prototype): the picks a block offers.
                             "options": ["Rounded", "Flat"]}, at=t - 45 * 60)
    notes = K.new_card("hermes-app", NOTES_CARD, "Write the 1.3 release notes", "blocked", assignee="default",
                       created=t - 2 * 3600, block_kind="needs_input", workspace_kind="scratch",
                       body="Release notes for 1.3, from the merged PRs.")
    K.add_run(notes, status="blocked", started=t - 30 * 60, ended=t - 20 * 60, outcome="blocked",
              summary="Drafted everything but the Watch section.")
    K.emit(notes, "blocked", {"reason": "Should the notes mention the Watch app or keep it for 1.4?",
                              "kind": "needs_input", "recurrences": 1, "source_status": "running"}, at=t - 20 * 60)
    check = K.new_card("hermes-app", CHECK_CARD, "Check the cache keeps each Bot's chats apart", "blocked",
                       assignee="default", created=t - 3 * 3600, block_kind="needs_input", workspace_kind="scratch",
                       body="Run check 6 of the pilot: a worker for one Bot must only read that Bot's chats.")
    K.add_run(check, status="blocked", started=t - 15 * 60, ended=t - 10 * 60, outcome="blocked",
              summary="Check 6 failed; proposed a fix and asked which layer takes it.")
    K.emit(check, "blocked", {"reason": LONG_REASON, "kind": "needs_input", "recurrences": 1,
                              "source_status": "running"}, at=t - 10 * 60)


# A worker's report as a block reason: long, one paragraph, full of paths and names.
LONG_REASON = (
    "FAIL: the chat cache does not keep a worker to its own Bot. Pilot fixture t_5d1e: Ada's worker asked "
    "for chats matching \"release\" in Hermes' store and got count=5, all five from Hermes' chats and none "
    "from Ada's (the same query on Ada's own store returned 5 of hers). Handler: cache/lookup.py:212-240 "
    "_reads_confined() returns False at 236 for a standalone worker (serves_routed_bot() False, "
    "agent/scope.py:81-96; a Board run is not interactive, approval/context.py:90-99), so _open_store "
    "(244-261, called at 410) opens the other Bot's store. Proposed fix layer: the agent, not a harness "
    "rule: in _reads_confined(), confine every task whose source is not interactive (Board and other "
    "workers), not only routed tasks; optional defense in depth in the harness: launch workers with routed "
    "semantics. Which layer should take the fix?"
)


# ---------------------------------------------------------------- install


def install(backend_globals, *, kanban=None, widgets=None, phone=None, inspector=None):
    global B, K, W, P, I
    B, K, W, P, I = backend_globals, kanban, widgets, phone, inspector
    made = seed_widgets()
    seed_phone()
    if K is not None:
        seed_icon_chat()
        seed_cards()
        reset = B["HTTP_ROUTES"].get(("POST", "/api/mock/kanban/reset"))

        def reset_with_showcase(query, body):
            answer = reset(query, body)
            seed_icon_chat()
            seed_cards()
            return answer
        if reset:
            B["HTTP_ROUTES"][("POST", "/api/mock/kanban/reset")] = reset_with_showcase
    seed_native()
    print(f"[showcase] waiting: 2 approvals, 1 clarify, {len(made)} widget questions, 1 phone change "
          f"(for the first phone that syncs), 2 Board questions", flush=True)
