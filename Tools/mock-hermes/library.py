"""Library (`docs/neo-library.md`): what a Bot's chats made, for the combined mock. No routes of its
own: Library reads what the app already reads, so this only seeds stored chats that the existing
routes serve as the pinned Hermes would.

- `GET /api/sessions?profile=writer` (inbox.py) lists "Launch kit", Ada's chat.
- `GET /api/sessions/{id}/messages?profile=writer` (backend.py) returns its rows:
  - an HTML artifact in two versions, an SVG and a long Python file (`ArtifactDetector` lifts all three);
  - a reply naming project files as Hermes does, a link and inline code (`GatewayFileLink`): the
    README, the beta page, a diagram and the walkthrough video (inspector.py serves them through
    `/api/fs/download`), and a pairing recording it refuses as sensitive;
  - a `widget` tool row with a media card of two project shots (`hermes-file:` addresses relative to
    the chat's folder), and a private one (`sensitivity: private`) Library must leave out.

Hermes's own chats need nothing here: the gateway's Pricing chat (inspector.py) has its artifact.
"""

import json

B = None   # backend.py's globals
SESSION = {"id": None}

ROOT = "/Users/studio/Code/hermes-site"
CHAT_TITLE = "Launch kit"


def banner(headline):
    cards = "".join(f'<li class="card"><h2>{name}</h2><p>{line}</p></li>' for name, line in (
        ("Beta", "Sign up and try it first."), ("Docs", "Everything in one place."), ("Changelog", "What moved this week.")))
    return ("<!doctype html><html><head><title>Launch banner</title><style>body{font-family:system-ui;margin:0;padding:24px}"
            ".card{list-style:none;border:1px solid #ddd;border-radius:12px;padding:12px;margin:8px 0}</style></head>"
            f"<body><h1>{headline}</h1><ul>{cards}</ul></body></html>")


def badge_svg():
    rings = "".join(f'<circle cx="120" cy="120" r="{r}" fill="none" stroke="#8b5cf6" stroke-width="2" opacity="{o}"/>'
                    for r, o in ((20 + 6 * i, round(1 - i * 0.05, 2)) for i in range(16)))
    ticks = "".join(f'<rect x="{10 + 14 * i}" y="226" width="8" height="8" rx="2" fill="#2f8cf6"/>' for i in range(16))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="240" height="240" viewBox="0 0 240 240">'
            f'<title>Launch badge</title>{rings}{ticks}<text x="120" y="126" text-anchor="middle" font-size="18">v0.4</text></svg>')


def checklist_py():
    steps = [f"    ({i}, \"Step {i}: check the launch item number {i} before shipping\")," for i in range(1, 61)]
    return ("\"\"\"Launch checklist.\"\"\"\n\nSTEPS = [\n" + "\n".join(steps) + "\n]\n\n\n"
            "def remaining(done):\n    return [step for step in STEPS if step[0] not in done]\n")


def media_widget(widget_id, title, items, sensitivity="normal"):
    return {"type": "media", "v": 1, "id": widget_id, "title": title, "as_of": "2026-12-08T10:00:00Z",
            "sensitivity": sensitivity, "items": items, "fallback_text": f"{title}: {len(items)} pictures."}


def tool_row(payload):
    return json.dumps({"id": payload["id"], "rev": 1, "payload": payload})


def seed(now):
    add_session, add_message = B["add_session"], B["add_message"]
    sid = add_session("writer", CHAT_TITLE, source="tui", started=now - 3 * 3600)
    SESSION["id"] = sid
    t = now - 3 * 3600
    add_message(sid, "user", "Make a banner for the launch page.", t)
    add_message(sid, "assistant", f"Here's a first pass:\n\n```html\n{banner('Hermes 0.4 is here')}\n```", t + 20)
    add_message(sid, "user", "Punchier headline, please.", t + 300)
    add_message(sid, "assistant", f"Version 2:\n\n```html\n{banner('Meet Hermes 0.4')}\n```", t + 320)
    add_message(sid, "user", "And a badge, plus the checklist as a script.", t + 900)
    add_message(sid, "assistant", f"The badge:\n\n```svg\n{badge_svg()}\n```\n\nThe checklist:\n\n```python\n{checklist_py()}```",
                t + 940)
    add_message(sid, "user", "Where is everything?", t + 1800)
    add_message(sid, "assistant",
                f"The notes are in [the README]({ROOT}/README.md) and the page is `{ROOT}/public/beta.html`. "
                f"The flow is `{ROOT}/diagrams/launch-flow.png` and the walkthrough is [the video]({ROOT}/media/walkthrough.mp4). "
                f"The pairing recording `{ROOT}/pairing/screen.mp4` stays private.\n\n"
                f"Not files: `npm run dev`, and this example:\n\n```sh\nopen {ROOT}/docs/only-an-example.md\n```", t + 1830)
    shots = media_widget("w_launchshots1", "Launch shots", [
        {"media": {"src": "hermes-file:photos/home-hero.png", "alt": "The homepage hero in light mode", "kind": "image"}},
        {"media": {"src": "hermes-file:photos/pricing.png", "alt": "The pricing table with three plans", "kind": "image"}},
    ])
    add_message(sid, "assistant", "", t + 2400, finish_reason="tool_calls",
                tool_calls=[{"id": "call_lib_1", "type": "function", "function": {"name": "widget", "arguments": "{}"}}])
    add_message(sid, "tool", tool_row(shots), t + 2401, tool_call_id="call_lib_1", tool_name="widget")
    private = media_widget("w_passport01", "Passport scan", [
        {"media": {"src": "hermes-file:private/passport.png", "alt": "Passport photo page", "kind": "image"}}], sensitivity="private")
    add_message(sid, "assistant", "", t + 2500, finish_reason="tool_calls",
                tool_calls=[{"id": "call_lib_2", "type": "function", "function": {"name": "widget", "arguments": "{}"}}])
    add_message(sid, "tool", tool_row(private), t + 2501, tool_call_id="call_lib_2", tool_name="widget")
    add_message(sid, "assistant", "Both cards are above.", t + 2520)
    return sid


def install(backend_globals, now):
    global B
    B = backend_globals
    return seed(now)
