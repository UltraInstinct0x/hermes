"""The desktop surface (`docs/neo-desktop-surface.md`): what Hermes's desktop platform hint teaches a
Bot, for the combined mock. A Bot Chat opens as the desktop (`source: gui`), so a Bot may hand over
files as `MEDIA:` lines, show a page with `::preview{file=…}` and call the `desktop_ui` tools.

Scripted Bot turns by message content:
  "desktop files" -> a reply with a `MEDIA:` recording, picture, PDF and CSV, and a
                     `::preview{file="launch-kit/usage-chart.html"}` widget written as the hint asks
                     (theme variables, no background, a `data-hermes-send` button)
  "desktop tools" -> calls every `desktop_ui` tool once, as Hermes Agent's session authority
                     relays them (eb729a56: `tools/*_tool.py`, `gateway/local_desktop_ui.py`):
                     events for `desktop_preview` open, `focus_pane`, `close_terminal` and
                     `show_tip`; server requests for `desktop_preview` read, `drive_preview`,
                     `annotate_preview`, `read_terminal`, `read_window_below`, `gui_tour` and
                     `set_theme`. Each step's result is what the gateway would hand the model for
                     the app's answer; a decline or no answer reads as Hermes's own words for it.

The files are in `~/launch-kit`, beside the chat's folder (`/api/fs/read-text`, `/api/fs/download`,
and `/api/files/stream` for the recording); the `::preview` path is relative to that folder.
"""

import json
import pathlib
import time
import uuid

B = None   # backend.py's globals
I = None   # inspector.py, whose project and processes this uses

# A Bot Chat works in the gateway's default folder (`projects.for_cwd`), where Hermes writes what it makes.
HOME = "/Users/studio"
FOLDER = f"{HOME}/launch-kit"


def chart_html():
    """A small inline widget written the way the desktop hint asks: the frame's theme variables for
    colour, no background, font or margins of its own, and a button that talks back."""
    bars = "".join(
        f'<div class="row"><span>{week}</span><i style="width:{n * 2}%"></i><b>{n}</b></div>'
        for week, n in (("Week 1", 12), ("Week 2", 19), ("Week 3", 31), ("Week 4", 44)))
    return ("<!doctype html><html><head><title>Sign-ups by week</title><style>"
            "h1{font-size:15px;margin:0 0 10px;color:var(--foreground)}"
            ".row{display:flex;align-items:center;gap:8px;margin:6px 0;color:var(--muted-foreground);font-size:13px}"
            ".row span{width:56px}.row i{display:block;height:10px;border-radius:5px;background:var(--accent)}"
            ".row b{color:var(--foreground)}"
            "button{margin-top:10px;border:1px solid var(--border);background:var(--card);color:var(--foreground);"
            "border-radius:8px;padding:6px 10px}"
            "</style></head><body><h1>Sign-ups by week</h1>" + bars
            + '<button data-hermes-send="Break week 4 down by day">Week 4 by day</button></body></html>')


def pdf_bytes():
    """A one-page PDF that says what it is, built by hand so the mock ships no binary."""
    text = "Launch plan: beta on Monday, changelog on Tuesday, press on Thursday."
    stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


FILES = {}   # absolute path -> (mime, bytes, is text)


def seed_files():
    here = pathlib.Path(__file__).resolve().parent
    FILES[f"{FOLDER}/usage-chart.html"] = ("text/html", chart_html().encode(), True)
    FILES[f"{FOLDER}/signups.csv"] = ("text/csv", b"week,signups\n1,12\n2,19\n3,31\n4,44\n", True)
    FILES[f"{FOLDER}/launch-plan.pdf"] = ("application/pdf", pdf_bytes(), False)
    FILES[f"{FOLDER}/launch-shot.png"] = ("image/png", I.png(960, 600, (139, 92, 246), (236, 72, 153),
                                                               [(0.08, 0.12, 0.84, 0.12), (0.08, 0.36, 0.40, 0.40),
                                                                (0.54, 0.36, 0.38, 0.10)]), False)
    FILES[f"{FOLDER}/briefing.m4a"] = ("audio/mp4", (here / "voice" / "essay.m4a").read_bytes(), False)


def language_of(path):
    return {"html": "html", "csv": "csv"}.get(path.rsplit(".", 1)[-1], "text")


def install(backend_globals, inspector_module):
    global B, I
    B, I = backend_globals, inspector_module
    seed_files()
    routes, raw = B["HTTP_ROUTES"], B["RAW_ROUTES"]
    read_text, download, project_media = routes[("GET", "/api/fs/read-text")], raw[("GET", "/api/fs/download")], B["PROJECT_MEDIA"]

    def fs_read_text(query, body):
        # hermes_cli/web_routers/files.py: a binary file answers its facts with no text.
        path = (query.get("path") or [""])[0]
        if path not in FILES:
            return read_text(query, body)
        mime, data, is_text = FILES[path]
        return 200, {"path": path, "text": data.decode() if is_text else "", "language": language_of(path),
                     "mimeType": mime, "byteSize": len(data), "truncated": False, "binary": not is_text}

    def fs_download(query):
        path = (query.get("path") or [""])[0]
        if path not in FILES:
            return download(query)
        mime, data, _ = FILES[path]
        return 200, mime, data

    routes[("GET", "/api/fs/read-text")] = fs_read_text
    raw[("GET", "/api/fs/download")] = fs_download
    B["PROJECT_MEDIA"] = lambda path: FILES[path][1] if path in FILES else project_media(path)

    original = B["run_turn"]

    def run_turn(sid, text):
        visible = text.split("\n\n[@mentions resolved", 1)[0].lower()
        if "desktop files" in visible:
            return files_turn(sid, text)
        if "desktop tools" in visible:
            return tools_turn(sid, text)
        return original(sid, text)

    B["run_turn"] = run_turn


def begin(sid, text):
    stored = B["ensure_row"](sid)
    B["add_message"](stored, "user", text)
    B["emit"](sid, "session.info", {"running": True})
    B["emit"](sid, "message.start", {})
    return stored


def files_turn(sid, text):
    stored = begin(sid, text)
    answer = (f"MEDIA:{FOLDER}/briefing.m4a\n\nHere's the launch pack: the hero shot, the plan and this week's sign-ups.\n\n"
              f"MEDIA:{FOLDER}/launch-shot.png\nMEDIA:{FOLDER}/launch-plan.pdf\nMEDIA:{FOLDER}/signups.csv\n\n"
              "Sign-ups by week, as a chart:\n\n::preview{file=\"launch-kit/usage-chart.html\"}\n\nWeek 4 is the best so far.")
    B["stream"](sid, answer)
    return B["finish"](sid, stored, answer)


def tool_error(message):
    return json.dumps({"error": message})


def step(sid, stored, name, args, context, act):
    """One tool call: its row and `tool.start`, the app's part (`act`, which returns the result Hermes
    hands the model), then the result's row and `tool.complete`."""
    call = f"call_{uuid.uuid4().hex[:8]}"
    B["add_message"](stored, "assistant", "", finish_reason="tool_calls",
                     tool_calls=[{"id": call, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}])
    B["emit"](sid, "tool.start", {"tool_id": call, "name": name, "context": context, "args": args})
    result = act()
    print(f"[desktop] {name} {json.dumps(args)} -> {result}", flush=True)
    B["add_message"](stored, "tool", result, tool_call_id=call, tool_name=name)
    B["emit"](sid, "tool.complete", {"tool_id": call, "name": name, "args": args, "duration_s": 0.2,
                                     **B["tool_complete_fields"](name, result, 0.2)})
    return result


def ask(sid, method, params, timeout):
    """A `ValueResult` request (gateway/local_desktop_ui.py `_ask`): the answer's `value`, "" for a
    decline, a skip or no answer."""
    answer = B["server_request"](sid, method, params, timeout=timeout) or {}
    value = answer.get("value") if isinstance(answer, dict) else None
    return value if isinstance(value, str) else (json.dumps(value) if value is not None else "")


def passthrough(raw):
    try:
        return json.dumps(json.loads(raw))
    except (TypeError, ValueError):
        return json.dumps({"text": str(raw)})


PREVIEW_ACTION_UNANSWERED = json.dumps({
    "success": False,
    "error": ("No Hermes Desktop window answered the preview action request. The drive_preview / "
              "annotate_preview bridge is served by the desktop app's renderer, which updates "
              "separately from this backend, so an app build older than the tool has nothing "
              "listening. Update the Hermes Desktop app, open a page with open_preview, and try "
              "again in this session after a short cooldown.")})
TOUR_UNANSWERED = json.dumps({
    "success": False,
    "error": ("No Hermes Desktop window answered the tour request. The tour is driven by the desktop app's "
              "renderer, which updates separately from this backend, so an app build older than the tour tool "
              "has nothing listening. Update the Hermes Desktop app and start a new session. Do not retry tour "
              "in this session.")})


def theme_result(sid, args):
    """tools/set_theme_tool.py through `_theme`: values are `theme.apply`, a picker is `theme.pick`."""
    if "picker" in args:
        answer = B["server_request"](sid, "theme.pick", {"picker": args["picker"]}, timeout=300)
        if isinstance(answer, dict) and isinstance(answer.get("picked"), dict):
            return json.dumps({"success": True, "picked": answer["picked"]})
        if isinstance(answer, dict) and isinstance(answer.get("said"), str) and answer["said"].strip():
            return json.dumps({"said": answer["said"].strip()})
        return json.dumps({"cancelled": True})
    raw = ask(sid, "theme.apply", args, 15)
    if not raw:
        return json.dumps({"success": False, "error": "No Hermes Desktop window answered the theme request."})
    try:
        return json.dumps(json.loads(raw))
    except ValueError:
        return json.dumps({"success": True, "text": raw})


def tools_turn(sid, text):
    stored = begin(sid, text)
    page = f"{FOLDER}/usage-chart.html"
    pid = I.start_process(sid, "npm run dev", ["> hermes-site@0.4.0 dev\n", "> vite\n", "  VITE v6.2.0  ready in 412 ms\n"])

    def event(kind, payload, result):
        def act():
            B["emit"](sid, kind, payload)
            return json.dumps(result)
        return act

    def read(method, params, timeout, empty):
        def act():
            raw = ask(sid, method, params, timeout)
            return passthrough(raw) if raw else tool_error(empty)
        return act

    def preview_act(params, empty=None):
        def act():
            raw = ask(sid, "preview.act", params, 10)
            if raw:
                return passthrough(raw)
            return tool_error(empty) if empty else PREVIEW_ACTION_UNANSWERED
        return act

    steps = [
        ("desktop_preview", {"action": "open", "url": page, "label": "Sign-ups"}, page,
         event("preview.open", {"url": page, "label": "Sign-ups"}, {"success": True, "url": page, "label": "Sign-ups"})),
        ("desktop_preview", {"action": "read", "start": 0, "count": 2000}, "read",
         read("preview.read", {"start": 0, "count": 2000}, 45,
              "No preview tab answered: no page is loaded (call open_preview first), or the bridge timed out. "
              "If the pane IS open, the desktop app may be older than this backend — update it and retry.")),
        ("drive_preview", {"action": "elements"}, "elements", preview_act({"action": "elements"})),
        ("annotate_preview", {"action": "add", "selector": "button", "label": "try this"}, "button",
         preview_act({"action": "pin", "selector": "button", "text": "try this"},
                     "No GUI window answered with a page: no preview tab is open. Open a page with open_preview first. "
                     "If the pane IS open, the desktop app may be older than this backend — its bridge-unavailable "
                     "error names that case.")),
        ("annotate_preview", {"action": "clear"}, "clear", preview_act({"action": "unpin"})),
        ("read_terminal", {}, "", read("terminal.read", {}, 30,
                                       "No in-app terminal answered: nothing is open, or the bridge timed out.")),
        ("close_terminal", {"process_id": pid}, pid,
         event("terminal.close", {"process_id": pid}, {"status": "ok", "closed": pid,
                                                       "note": "The tab is hidden; the process keeps running."})),
        ("focus_pane", {"pane": "files"}, "files", event("pane.reveal", {"pane": "files"}, {"success": True, "pane": "files"})),
        ("focus_pane", {"pane": "sessions"}, "sessions",
         event("pane.reveal", {"pane": "sessions"}, {"success": True, "pane": "sessions"})),
        ("focus_pane", {"pane": "chat"}, "chat", event("pane.reveal", {"pane": "chat"}, {"success": True, "pane": "chat"})),
        ("read_window_below", {}, "", read("window.read", {}, 30,
                                           "Could not determine the window underneath (the desktop app did not answer, "
                                           "or window enumeration is unavailable on this system).")),
        ("gui_tour", {"action": "targets"}, "targets", lambda: ask(sid, "tour", {"action": "targets", "surface": "app"}, 10) or TOUR_UNANSWERED),
        ("show_tip", {"text": "Your launch pack is here", "selector": "[data-tour=library]"}, "library",
         event("tip.show", {"selector": "[data-tour=library]", "text": "Your launch pack is here"},
               {"success": True, "selector": "[data-tour=library]"})),
        ("set_theme", {"accent": "violet", "mode": "system"}, "violet, system",
         lambda: theme_result(sid, {"accent": "violet", "mode": "system"})),
        ("set_theme", {"picker": "accent"}, "accent picker", lambda: theme_result(sid, {"picker": "accent"})),
    ]
    for name, args, context, act in steps:
        step(sid, stored, name, args, context, act)
        if name == "desktop_preview" and args["action"] == "open":
            time.sleep(1.5)   # the page loads before Hermes reads it
    answer = "I tried each of the desktop tools; their results are in the steps above."
    B["stream"](sid, answer)
    return B["finish"](sid, stored, answer)
