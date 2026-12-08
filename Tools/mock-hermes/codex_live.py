"""Hermes Neo: the box's `talk-desktop` plugin (Synero/hermes-live-voice), GPT-Live on the box's Codex sign-in
(docs/neo-codex-live.md).

Shaped like its dashboard API (dashboard/plugin_api.py, mounted at /api/plugins/talk-desktop/):
  - GET  codex/status: {ok, configured, lane, codexOauth, refreshRequired, preference, login}; "valid" when the
    Codex sign-in works, "expired" (refreshRequired) when its token needs renewing (the CLI renews it on use).
  - POST codexlive/session {profile?, voice?, offer, language?}: 400 "falta el SDP offer" without an offer, 400
    "perfil '<name>' no existe" for an unknown profile, else {ok, engine, profile, botName, answer, threadId,
    realtimeSessionId, version, handoff}. The answer is a fake SDP: WebRTC can't connect to it, so Talk falls
    back to Hermes Voice, as with the mock's own Realtime.
  - POST codexlive/interrupt {turnId, threadId?}: {ok}; {ok: false, error} without a turn.
  - POST codexlive/stop {threadId?}: {ok}.
The plugin isn't installed until switched on: every route answers FastAPI's 404 then.

Switch: POST /api/mock/codex-live {"installed": bool, "signed_in": bool, "expired": bool}; GET it for the calls made.
"""

import threading
import uuid

PREFIX = "/api/plugins/talk-desktop/"
LOCK = threading.Lock()
STATE = {"installed": False, "signed_in": True, "expired": False}
CALLS = []
B = {}

ANSWER = ("v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\na=group:BUNDLE 0 1\r\n"
          "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\nc=IN IP4 0.0.0.0\r\na=mid:0\r\na=recvonly\r\n"
          "a=ice-ufrag:mock\r\na=ice-pwd:mockmockmockmockmockmock\r\n"
          "a=fingerprint:sha-256 00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00\r\n"
          "a=setup:active\r\na=rtpmap:111 opus/48000/2\r\n"
          "m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\nc=IN IP4 0.0.0.0\r\na=mid:1\r\na=sctp-port:5000\r\n")


def _installed(route):
    def handler(query, body):
        with LOCK:
            installed = STATE["installed"]
            CALLS.append(route)
        if not installed:
            return 404, {"detail": "Not Found"}
        return route_handlers[route](query, body or {})
    return handler


def codex_status(query, body):
    with LOCK:
        signed_in, expired = STATE["signed_in"], STATE["expired"]
    oauth = ("expired" if expired else "valid") if signed_in else "missing"
    return 200, {"ok": True, "configured": signed_in, "lane": "codex-oauth" if signed_in else None,
                 "detail": None, "codexOauth": oauth, "refreshRequired": signed_in and expired,
                 "preference": "absent", "login": {"status": "idle", "url": None, "code": None, "message": None}}


def codexlive_session(query, body):
    profile = str(body.get("profile") or "").strip() or None
    if profile and profile not in B["PROFILES"]:
        return 400, {"detail": f"perfil '{profile}' no existe"}
    if not str(body.get("offer") or ""):
        return 400, {"detail": "falta el SDP offer"}
    with LOCK:
        signed_in = STATE["signed_in"]
    if not signed_in:
        return 502, {"detail": "codex live: not signed in to Codex"}
    return 200, {"ok": True, "engine": "codex", "profile": profile, "botName": profile or "Hermes",
                 "answer": ANSWER, "realtimeSessionId": f"rt_mock_{uuid.uuid4().hex[:8]}",
                 "threadId": f"thr_mock_{uuid.uuid4().hex[:8]}", "version": "v3", "handoff": "client"}


def codexlive_interrupt(query, body):
    if not str(body.get("turnId") or "").strip():
        return 200, {"ok": False, "error": "faltan turnId/threadId"}
    return 200, {"ok": True}


def codexlive_stop(query, body):
    return 200, {"ok": True}


route_handlers = {
    ("GET", "codex/status"): codex_status,
    ("POST", "codexlive/session"): codexlive_session,
    ("POST", "codexlive/interrupt"): codexlive_interrupt,
    ("POST", "codexlive/stop"): codexlive_stop,
}


def mock_switch(query, body):
    with LOCK:
        for key in ("installed", "signed_in", "expired"):
            if key in (body or {}):
                STATE[key] = bool(body[key])
        return 200, {"ok": True, **STATE}


def mock_calls(query, body):
    with LOCK:
        return 200, {"calls": [f"{method} {path}" for method, path in CALLS], **STATE}


def install(backend_globals):
    global B
    B = backend_globals
    routes = B["HTTP_ROUTES"]
    for method, path in route_handlers:
        routes[(method, PREFIX + path)] = _installed((method, path))
    routes[("POST", "/api/mock/codex-live")] = mock_switch
    routes[("GET", "/api/mock/codex-live")] = mock_calls
