"""Publish push notices for the exact request opened by the mock ledger."""

import time
import uuid


def approval_hook(backend_globals, ledger, log):
    def respond(params):
        if "prompt_id" in params:
            return backend_globals["method_approval_respond"](params)
        request_id = params.get("request_id") or ""
        with backend_globals["LOCK"]:
            pending = backend_globals["PENDING"]
            rid = next((rid for rid, entry in pending.items() if entry.get("frame", {}).get("method") == "approval"
                        and entry["frame"]["params"].get("request_id") == request_id), None)
        if rid is None and backend_globals["prompt_shape"](params.get("session_id") or "") == "events":
            return backend_globals["method_approval_respond"](params)
        stamp = time.strftime("%H:%M:%S", time.gmtime())
        log(f"approval.respond {stamp}Z keys={sorted(params)} (older shape)")
        with backend_globals["LOCK"]:
            if rid is None or rid not in pending:
                return {"resolved": 0}
            by = backend_globals["CURRENT"].peer.identity
            row = ledger.settle(rid, result={"choice": params.get("choice") or "deny"}, by=by, via="approval.respond")
        return {"resolved": int(row is not None)}

    return respond


def request_hook(backend_globals, original_request, notices, gateway, state_by_kind,
                 log, chat_title, bot_of, profile_of, open_request, deliver, activity, withdraw):
    def request(sid, method, params, timeout=300):
        runtime = backend_globals["RUNTIME"].get(sid) or {}
        stored = runtime.get("stored", "")
        log(f"{method} requested in {stored or sid}")
        if method == "approval" and not params.get("request_id"):
            params = {**params, "request_id": f"ap_{uuid.uuid4().hex[:6]}"}
        notice = None

        def publish(open_params):
            nonlocal notice
            expires = open_params.get("expires_at", time.time() + timeout)
            if method == "approval":
                request_id = open_params["request_id"]
                # The plugin hears a card fill's surface from Hermes's hook; the socket's frame doesn't
                # carry it, so the mock knows web_turns.py's card fill by its command.
                command = str(open_params.get("command", ""))
                notice = notices.approval(request_id=request_id, session_id=stored, chat=chat_title(stored),
                                          gateway_name=gateway["name"], command=command,
                                          description=open_params.get("description", ""),
                                          choices=open_params.get("choices") or ["once", "deny"], expires_at=expires,
                                          surface="vault-payment" if command.startswith("Fill payment card '") else "",
                                          bot=bot_of(stored))
                notice.extra["answer"] = {"via": "socket", "session_id": stored}
                # Like the plugin: a card fill's Live Activity carries no request id (no Allow on the Lock Screen).
                state = {"phase": "needsYou", "command": notice.extra["command"],
                         "request_id": None if notices.opens_only(notice) else request_id,
                         "started_at": (state_by_kind["turns"].get(sid) or {}).get("start"),
                         "expires_at": expires, "title": chat_title(stored), "answer": notice.extra["answer"]}
            elif method == "clarify":
                request_id = open_params["request_id"]
                notice = notices.question(request_id=request_id, session_id=stored, chat=chat_title(stored),
                                          gateway_name=gateway["name"], questions=open_params.get("questions") or [],
                                          prompt="", expires_at=expires, bot=bot_of(stored))
                notice.extra["answer"] = {"via": "socket", "session_id": stored}
                state = {"phase": "needsYou", "question": notice.body, "request_id": request_id, "title": chat_title(stored)}
            elif method in ("sudo", "secret"):
                request_id = f"hi_{uuid.uuid4().hex[:8]}"
                notice = notices.password(request_id=request_id, session_id=stored, chat=chat_title(stored),
                                          gateway_name=gateway["name"],
                                          what=open_params.get("command", "") if method == "sudo" else "",
                                          expires_at=expires)
                state = {"phase": "needsYou", "question": "Needs a password", "request_id": request_id, "title": chat_title(stored)}
            if notice is not None:
                profile = profile_of(stored)
                if profile:
                    notice.extra["profile"] = profile
                if "ledger_id" in open_params:
                    notice.extra.update(ledger_id=open_params["ledger_id"], deadline=expires,
                                        gateway_id=backend_globals["LEDGER"].gateway_id, profile_id=profile or "default")
                open_request(notice.request_id, {"kind": notice.kind, "session": stored, "expires_at": expires},
                             alive=lambda: not (backend_globals["RUNTIME"].get(sid) or {}).get("dead"))
                deliver(notice)
                activity(stored, state, alert=True)

        try:
            return original_request(sid, method, params, timeout, on_open=publish)
        finally:
            if notice is not None:
                withdraw([notice.request_id])
                started = (state_by_kind["turns"].get(sid) or {}).get("start")
                activity(stored, {"phase": "working", "step": "Continuing", "title": chat_title(stored),
                                  **({"started_at": started} if started else {})})

    return request
