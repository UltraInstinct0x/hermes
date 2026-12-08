"""Hermes Neo: the box's `hermes-bot-grok-live` plugin, Grok Live on the box's SuperGrok sign-in
(docs/neo-grok-live.md). Shaped like its dashboard API (hermes-bot-app `box/hermes-bot-grok-live/dashboard/plugin_api.py`,
mounted at /api/plugins/hermes-bot-grok-live/):

  - GET  status: {ok, model, voice, transport: "relay", available, auth, reason}; `auth` is "subscription" (SuperGrok)
    or "api_key", `reason` names the fix when nothing is signed in.
  - WS   socket: the relay to xAI's realtime socket. The plugin accepts, then refuses with a close code:
      4401 "Dashboard sign-in required" without the session token; 4503 with the fix when the box has no xAI
      credential; 4400 when xAI refuses the credential; 4429 when rate limited; 4502 when xAI can't be reached;
      1009 "Frame too large" for a client frame over 256 KiB; 1000 "Idle for too long" after the idle limit with no
      client frame. Otherwise it plays xAI's part with a script (below). No real xAI call is ever made.

The script, after the session.update: `session.updated`; once about a second of microphone audio has come in, the
person "asks" ("what's on my calendar today"), and the voice calls `ask_hermes` with it; the function's output plus
`response.create` get a short spoken answer ("Asking Hermes now."); a "Hermes: ..." message plus `response.create`
get it read out ("Hermes says: ..."). Audio deltas are 24 kHz PCM16 silence.

The plugin isn't installed until switched on: every route answers FastAPI's 404 then.

Switch: POST /api/mock/grok-live {"installed": bool, "signed_in": bool, "refuse": null | 4400 | 4429 | 4502,
"idle_seconds": float, "ask": bool}; GET it for the log: the calls made, and each socket's client event types.
"""

import base64
import hashlib
import json
import threading
import time
import uuid

PREFIX = "/api/plugins/hermes-bot-grok-live/"
MAX_CLIENT_FRAME = 256 * 1024
LOCK = threading.Lock()
STATE = {"installed": False, "signed_in": True, "refuse": None, "idle_seconds": 60.0, "ask": True}
CALLS = []
SOCKETS = []
B = {}

NO_CREDENTIAL = ("Grok Live needs xAI on the Hermes box: sign in with SuperGrok "
                 "(`hermes auth add xai-oauth`) or set XAI_API_KEY.")
REFUSALS = {
    4400: "xAI refused the SuperGrok sign-in (HTTP 403)",
    4429: "xAI is rate limiting voice (HTTP 429)",
    4502: "Could not reach xAI",
}
ASKED = "what's on my calendar today"
# 100 ms of 24 kHz PCM16 silence: one audio delta.
SILENCE = base64.b64encode(bytes(4800)).decode()


def status(handler, query):
    with LOCK:
        CALLS.append("GET status")
        installed, signed_in = STATE["installed"], STATE["signed_in"]
    if not installed:
        return handler.send_json(404, {"detail": "Not Found"})
    if not handler.authorized(query):
        return handler.send_json(401, {"detail": "Unauthorized"})
    handler.send_json(200, {"ok": True, "model": "grok-voice-latest", "voice": "eve", "transport": "relay",
                            "available": signed_in, "auth": "subscription" if signed_in else None,
                            "reason": None if signed_in else NO_CREDENTIAL})


def accept(handler):
    """The plugin's own accept: it upgrades first, then refuses with its close codes."""
    key = handler.headers.get("Sec-WebSocket-Key")
    if not key or (handler.headers.get("Upgrade") or "").lower() != "websocket":
        handler.send_json(400, {"detail": "Expected a WebSocket upgrade"})
        return None
    digest = base64.b64encode(hashlib.sha1((key + B["WS_GUID"]).encode()).digest()).decode()
    handler.wfile.write((f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         f"Sec-WebSocket-Accept: {digest}\r\n\r\n").encode())
    handler.wfile.flush()
    handler.close_connection = True
    return B["Peer"](handler)


def socket_route(handler, query):
    with LOCK:
        CALLS.append("WS socket")
        installed, signed_in, refuse = STATE["installed"], STATE["signed_in"], STATE["refuse"]
        idle, ask = float(STATE["idle_seconds"]), STATE["ask"]
    if not installed:
        return handler.send_json(404, {"detail": "Not Found"})
    authorized = handler.authorized(query)
    peer = accept(handler)
    if peer is None:
        return
    if not authorized:
        return peer.close(4401, "Dashboard sign-in required")
    if not signed_in:
        return peer.close(4503, NO_CREDENTIAL)
    if refuse in REFUSALS:
        return peer.close(int(refuse), REFUSALS[refuse])
    log = {"id": uuid.uuid4().hex[:8], "events": [], "audio_chunks": 0, "closed": None}
    with LOCK:
        SOCKETS.append(log)
    print(f"[grok-live] socket open ({log['id']})", flush=True)
    Call(peer, log, idle, ask).run()


class Call:
    """xAI's side of one call, scripted."""

    def __init__(self, peer, log, idle, ask):
        self.peer, self.log, self.idle, self.ask = peer, log, idle, ask
        self.last_frame = time.time()
        self.asked = False
        self.answered = 0

    def run(self):
        threading.Thread(target=self.watch_idle, daemon=True).start()
        while self.peer.alive:
            message = self.peer.recv()
            if message is None:
                break
            self.last_frame = time.time()
            if len(message.encode() if isinstance(message, str) else message) > MAX_CLIENT_FRAME:
                return self.close(1009, "Frame too large")
            try:
                event = json.loads(message)
            except ValueError:
                continue
            self.take(event if isinstance(event, dict) else {})
        self.peer.alive = False
        with LOCK:
            self.log["closed"] = self.log["closed"] or "client"

    def close(self, code, reason):
        with LOCK:
            self.log["closed"] = f"{code} {reason}"
        print(f"[grok-live] socket closed {code} {reason}", flush=True)
        self.peer.close(code, reason)

    def watch_idle(self):
        while self.peer.alive:
            time.sleep(0.2)
            if time.time() - self.last_frame > self.idle:
                return self.close(1000, "Idle for too long")

    def take(self, event):
        kind = str(event.get("type") or "")
        with LOCK:
            if kind == "input_audio_buffer.append":
                self.log["audio_chunks"] += 1
            else:
                self.log["events"].append(note(event))
        if kind == "session.update":
            self.peer.send({"type": "session.updated", "session": event.get("session") or {}})
        elif kind == "input_audio_buffer.append" and self.ask and not self.asked and self.log["audio_chunks"] >= 10:
            self.asked = True
            self.ask_hermes()
        elif kind == "response.create":
            self.respond()

    def ask_hermes(self):
        item = f"item_{uuid.uuid4().hex[:6]}"
        for event in (
            {"type": "input_audio_buffer.speech_started", "item_id": item},
            {"type": "input_audio_buffer.speech_stopped", "item_id": item},
            {"type": "conversation.item.input_audio_transcription.completed", "item_id": item, "transcript": ASKED},
            {"type": "response.created", "response": {"id": f"resp_{uuid.uuid4().hex[:6]}"}},
            {"type": "response.function_call_arguments.done", "call_id": f"call_{uuid.uuid4().hex[:6]}",
             "name": "ask_hermes", "arguments": json.dumps({"request": ASKED})},
            {"type": "response.done"},
        ):
            self.peer.send(event)

    def respond(self):
        """A response to what came in last: the function's output, or Hermes's answer."""
        with LOCK:
            last = next((e for e in reversed(self.log["events"]) if e.get("item")), {})
        if last.get("item") == "function_call_output":
            words = "Asking Hermes now."
        elif str(last.get("text") or "").startswith("Hermes:"):
            words = "Hermes says: " + str(last["text"])[len("Hermes:"):].strip()[:200]
        else:
            words = "Okay."
        self.answered += 1
        self.peer.send({"type": "response.created", "response": {"id": f"resp_{uuid.uuid4().hex[:6]}"}})
        for _ in range(3):
            self.peer.send({"type": "response.output_audio.delta", "delta": SILENCE})
        self.peer.send({"type": "response.output_audio_transcript.delta", "delta": words})
        self.peer.send({"type": "response.output_audio_transcript.done", "transcript": words})
        self.peer.send({"type": "response.done"})


def note(event):
    """What the log keeps of a client event: its type, and an item's kind and text (never audio)."""
    kept = {"type": event.get("type")}
    item = event.get("item") if isinstance(event.get("item"), dict) else None
    if item:
        kept["item"] = item.get("type")
        if item.get("type") == "function_call_output":
            kept["call_id"], kept["output"] = item.get("call_id"), item.get("output")
        content = item.get("content") if isinstance(item.get("content"), list) else []
        if content and isinstance(content[0], dict):
            kept["text"] = content[0].get("text")
    session = event.get("session") if isinstance(event.get("session"), dict) else None
    if session:
        kept["tools"] = [t.get("name") or t.get("type") for t in session.get("tools") or [] if isinstance(t, dict)]
        kept["voice"] = session.get("voice")
    return kept


def mock_switch(query, body):
    with LOCK:
        for key in ("installed", "signed_in", "ask"):
            if key in (body or {}):
                STATE[key] = bool(body[key])
        if "refuse" in (body or {}):
            STATE["refuse"] = int(body["refuse"]) if body["refuse"] else None
        if "idle_seconds" in (body or {}):
            STATE["idle_seconds"] = float(body["idle_seconds"])
        return 200, {"ok": True, **STATE}


def mock_log(query, body):
    with LOCK:
        return 200, {"calls": list(CALLS), "sockets": json.loads(json.dumps(SOCKETS)), **STATE}


def install(backend_globals):
    global B
    B = backend_globals
    B["GET_HANDLERS"][PREFIX + "status"] = status
    B["WS_ROUTES"][PREFIX + "socket"] = socket_route
    B["HTTP_ROUTES"][("POST", "/api/mock/grok-live")] = mock_switch
    B["HTTP_ROUTES"][("GET", "/api/mock/grok-live")] = mock_log
