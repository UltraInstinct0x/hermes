"""The branch's profile ledger and the Neo box's authenticated federated read view."""

import base64
import json
import math
import re
import threading
import time
import uuid


UNKNOWN = {"client_id": "unknown", "label": None, "kind": None}
STATES = ("live", "unsupported", "not_authorized", "offline", "error")
SECRET = ("secret", "sudo")


class Ledger:
    gateway_id = "mock-gateway"

    def __init__(self, backend, experimental_rpc=False):
        self.b = backend
        self.rows = {}
        self.states = {}
        self.federation = True
        self.experimental_rpc = experimental_rpc
        self.settled_at = {}
        self.unreadable = {}
        # Profiles that exist but no gateway serves (scout, zztest1 on a real box), and profiles
        # whose ledger read didn't answer the box in time (a gateway that did answer /api/profiles).
        self.unserved = set()
        self.late = set()
        backend["METHODS"]["client.capabilities"] = self.capabilities
        if experimental_rpc:
            backend["METHODS"].update({
                "request.list": self.list_requests, "request.history": self.history, "request.answer": self.answer,
            })
        backend["GET_HANDLERS"].update({
            "/bff/ledger": lambda handler, query: self.bff_read(handler, query, history=False),
            "/bff/ledger/history": lambda handler, query: self.bff_read(handler, query, history=True),
        })
        backend["WS_ROUTES"][f"/gw/{self.gateway_id}/api/ws"] = self.bff_socket
        backend["HTTP_ROUTES"].update({
            ("POST", "/api/mock/ledger-source"): self.configure,
            ("POST", "/api/mock/answer-elsewhere"): self.answer_elsewhere,
        })

    def bff_read(self, handler, query, *, history):
        token = self.b["CONFIG"]["token"]
        if handler.cookies().get("bff_device") != token and handler.headers.get("Authorization") != f"Bearer {token}":
            return handler.send_json(401, {"error": {"code": "unauthorized", "message": "Unauthorized"}})
        return handler.send_json(*self.federated(query, history=history))

    def bff_socket(self, handler, query):
        token = self.b["CONFIG"]["token"]
        if handler.headers.get("Authorization") != f"Bearer {token}":
            return handler.send_json(403, {"error": {"code": "forbidden", "message": "Forbidden"}})
        return handler.websocket(query, device_authorized=True)

    approval_script = (
        "python3 - <<'PY'\nimport json,shutil,os\nfrom pathlib import Path\n"
        "h=Path.home()/'.hermes';p=h/'profiles/fitness';d=json.loads((h/'honcho.json').read_text())\n"
        "src=next(iter(d['hosts'].values()));x=dict(src);x['workspace']='hermes_fitness'\n"
        "print('Honcho host: hermes_fitness / aiPeer fitness')\n"
        "s=h/'skills';dest=h/'profiles/fitness/skills';restored=[];missing=[]\n"
        "for name in ['argus-cli-usage','reading-readiness','logging-meals','tracking-metrics']:\n"
        " hits=[q for q in dest.rglob(name) if q.is_dir()]\n if not hits:\n"
        "  cand=[q for q in s.rglob(name) if q.is_dir()]\n  q=dest/name\n"
        "  if q.is_symlink() and not q.exists():q.unlink()\n"
        "  if cand and not q.exists():shutil.copytree(cand[0],q);restored.append(name)\n"
        "  else:missing.append(name)\n"
        "print('restored',restored,'missing',missing)\n"
        "w=[q for q in dest.rglob('SKILL.md') if 'workspace' in q.read_text()]\nPY\n"
        "hermes -p fitness config set command_allowlist '[]'"
    )

    def server_request(self, sid, method, params, timeout=300, on_open=None):
        """Asks the person something and waits for the answer. Hermes's session authority (0.23.3 and newer)
        asks for approvals and clarifications with session events instead (`self.b["prompt_request"]`)."""
        if method in ("approval", "clarify") and self.b["prompt_shape"](sid) == "events":
            return self.b["prompt_request"](sid, method, params, timeout, on_open=on_open)
        rid = f"srq-{uuid.uuid4().hex[:12]}"
        params = {"session_id": sid, **params}
        entry = {"event": threading.Event(), "result": None, "sid": sid, "declined": set(), "frame": {
            "jsonrpc": "2.0", "id": rid, "method": method, "params": params}}
        with self.b["LOCK"]:
            entry["row"] = self.opened(rid, sid, method, params, timeout)
            self.b["PENDING"][rid] = entry
            peers = [p for p in self.b["RUNTIME"][sid]["peers"] if p in self.b["CLIENTS"] and p.answers_requests]
            entry["asked"] = set(peers)
        try:
            if on_open:
                on_open({**params, **({"request_id": rid} if method == "clarify" else {})})
            for peer in peers:
                peer.send(entry["frame"])
            if not entry["event"].wait(max(0, entry["row"]["expires_at"] - time.time())):
                self.cancel_request(rid, "timeout", "expired")
        except Exception:
            self.cancel_request(rid, "mock_error", "cancelled")
            raise
        return entry["result"]

    def cancel_request(self, rid, reason, state="withdrawn"):
        with self.b["LOCK"]:
            entry = self.b["PENDING"].get(rid)
            if entry is None:
                return
            row = self.settle(rid, state=state, reason=reason)
        payload = {"id": rid, "method": row["kind"], "reason": reason}
        if "ledger_id" in row:
            payload["ledger_id"] = row["ledger_id"]
        self.b["emit"](entry["sid"], "request.cancel", payload)

    def open_requests(self, sid):
        with self.b["LOCK"]:
            return [{"id": rid, "method": e["frame"]["method"], "params": e["frame"]["params"]}
                    for rid, e in self.b["PENDING"].items() if e["sid"] == sid and "native" not in e]

    def native_prompt_snapshot(self, sid):
        if not self.b["CONFIG"].get("session_authority"):
            return {}
        with self.b["LOCK"]:
            return {"prompts": [e["native"] for e in self.b["PENDING"].values() if e["sid"] == sid and "native" in e]}

    def native_request(self, sid, kind, fields, timeout=300, *, publish_ledger=True):
        prompt_id = uuid.uuid4().hex
        with self.b["LOCK"]:
            generation = self.b["RUNTIME"][sid]["generation"]
            self.b["RUNTIME"][sid]["neo_native_prompt"] = True
            prompt = {"prompt_id": prompt_id, "kind": kind, "execution_generation": generation, **fields}
            entry = {"sid": sid, "event": threading.Event(), "result": None, "native": prompt}
            entry["row"] = self.opened(prompt_id, sid, kind, fields, timeout)
            if not publish_ledger and (ledger_id := entry["row"].pop("ledger_id", None)):
                self.rows.pop(ledger_id)
            self.b["PENDING"][prompt_id] = entry
        self.b["emit"](sid, kind + ".request", prompt)
        if not entry["event"].wait(timeout):
            self.cancel_request(prompt_id, "timeout", "expired")
        return entry["result"]

    def run_native_request(self, sid, text):
        if not self.b["CONFIG"].get("session_authority"):
            return None
        if "native approve script" in text:
            # This prompt exists only in the canonical session authority, not the older box ledger.
            result = self.native_request(sid, "approval", {"command": self.approval_script, "choices": ["once", "deny"],
                                                      "description": "script execution via heredoc"},
                                    publish_ledger=False)
        elif "native approve" in text:
            result = self.native_request(sid, "approval", {"command": "git status", "choices": ["once", "deny"]})
        elif "native clarify" in text:
            result = self.native_request(sid, "clarify", {"question": "Which report should I open?",
                                                   "choices": ["Weekly", "Monthly"], "multi_select": False})
        else:
            return None
        return "Answered." if result else "No longer waiting."

    def answer_native_prompt(self, params, kind):
        def refuse(reason):
            raise self.b["RPCError"](4001, reason, {"reason": reason})

        field = "choice" if kind == "approval" else "answer"
        wanted = params.get("profile") or "default"
        if wanted not in self.b["PROFILES"]:
            refuse("profile_mismatch")
        if set(params) - {"profile"} != {"session_id", "execution_generation", "prompt_id", field}:
            refuse("invalid_params")
        if not isinstance(params["prompt_id"], str) or not isinstance(params[field], str):
            refuse("invalid_params")
        with self.b["LOCK"]:
            session = params["session_id"]
            sid = next((key for key, runtime in self.b["RUNTIME"].items()
                        if not runtime.get("dead") and runtime["stored"] == session), None)
            if sid is None or self.b["RUNTIME"][sid]["profile"] != wanted:
                refuse("not_found")
            runtime = self.b["RUNTIME"][sid]
            if getattr(self.b["CURRENT"], "peer", None) not in runtime["peers"]:
                refuse("permission_denied")
            generation = params["execution_generation"]
            if type(generation) is not int or generation != runtime["generation"] or not runtime["running"]:
                refuse("stale_generation")
            prompt_id = params["prompt_id"]
            entry = self.b["PENDING"].get(prompt_id)
            if entry is None or entry["sid"] != sid or "native" not in entry:
                return {"status": "already_resolved", "prompt_id": prompt_id}
            prompt = entry["native"]
            if prompt["kind"] != kind or (kind == "approval" and params[field] not in prompt["choices"]):
                refuse("invalid_params")
            result = {"choice": params[field]} if kind == "approval" else {"answers": {prompt_id: params[field]}}
            self.settle(prompt_id, result=result)
        self.b["emit"](sid, kind + ".settled", {"prompt_id": prompt_id, "execution_generation": generation})
        return {"status": "resolved", "prompt_id": prompt_id}

    def answer_elsewhere(self, _query, body):
        # Mock-only: another device answers the newest open request (of `method`, if given) the way
        # Hermes settles it: no event to the clients still showing its card (`RequestSync`).
        prompts = self.b["PROMPTS"]
        with self.b["LOCK"]:
            wanted = body.get("method")
            key = body.get("ledger_id")
            rid = next((r for r, e in reversed(list(self.b["PENDING"].items()))
                        if (not wanted or e["row"]["kind"] == wanted)
                        and (not key or e["row"].get("ledger_id") == key)), None)
            entry = self.b["PENDING"].get(rid) if rid else None
            prompt_id = None if entry or key else next(
                (p for p in reversed(list(prompts)) if not prompts[p]["event"].is_set()
                 and (not wanted or prompts[p]["kind"] == wanted)), None)
            prompt = prompts.get(prompt_id) if prompt_id else None
            if prompt is not None:
                # An authority prompt: answered as another device would, `<kind>.settled` to every
                # client, unless `"settle": false` keeps it quiet so the app's own answer comes second.
                first = (prompt["prompt"].get("choices") or [""])[0]
                prompt["result"] = body.get("result") or first
                if body.get("settle", True):
                    prompt["event"].set()
                else:
                    prompts.pop(prompt_id, None)
                    prompt["event"].set()
        if prompt is not None:
            return 200, {"ok": True, "id": prompt_id, "method": prompt["kind"]}
        if entry is None:
            return 404, {"detail": "No open request"}
        method = entry["row"]["kind"]
        questions = entry.get("frame", {}).get("params", {}).get("questions") or []
        default = ({"choice": "once", "all": False} if method == "approval" else
                   {"answers": {q.get("qid", ""): (q.get("choices") or ["Yes"])[0] for q in questions}} if method == "clarify" else
                   {"value": ""})
        self.settle(rid, result=body.get("result") or default, by=body.get("answered_by"),
                      via="external", notify=False)
        return 200, {"ok": True, "id": rid, "method": method}

    def problem(self, code, message, data=None):
        return self.b["RPCError"](code, message, data)

    def configure(self, _query, body):
        with self.b["LOCK"]:
            if body.get("clear_settled") is True:
                self.rows = {key: row for key, row in self.rows.items() if row["state"] == "open"}
                self.settled_at = {key: value for key, value in self.settled_at.items() if key in self.rows}
            if "federation" in body:
                self.federation = bool(body["federation"])
            if "unreadable_chats" in body:
                # The first N of a profile's chats fail session.resume, as a gateway does when a
                # chat's storage can't be read: the Needs You scan can't check them.
                profile, count = body.get("profile_id"), body["unreadable_chats"]
                if profile not in self.b["PROFILES"] or not isinstance(count, int) or count < 0:
                    return 400, {"detail": "Unknown source or count"}
                self.unreadable[profile] = count
                self.wrap_resume()
                return 200, {"ok": True}
            if "unserved" in body or "late" in body:
                profile = body.get("profile_id")
                if profile not in self.b["PROFILES"]:
                    return 400, {"detail": "Unknown source"}
                for key, names in (("unserved", self.unserved), ("late", self.late)):
                    if key in body:
                        (names.add if body[key] else names.discard)(profile)
                self.wrap_unserved()
                return 200, {"ok": True}
            if "profile_id" in body:
                profile, state = body["profile_id"], body.get("state")
                if profile not in self.b["PROFILES"] or state not in STATES:
                    return 400, {"detail": "Unknown source or state"}
                self.states[profile] = state
        return 200, {"ok": True}

    def wrap_unserved(self):
        """Every socket method refuses a profile nobody serves, before its handler runs, as the
        gateway does (`gateway/session_controls.py` `_sibling_for`: 4001 `profile_mismatch`)."""
        methods = self.b["METHODS"]
        for name, method in list(methods.items()):
            if getattr(method, "serves", False):
                continue

            def serving(params, method=method):
                profile = (params or {}).get("profile")
                if isinstance(profile, str) and profile in self.unserved:
                    raise self.problem(4001, "profile_mismatch", {"reason": "profile_mismatch"})
                return method(params)

            serving.serves = True
            if getattr(method, "unreadable", False):
                serving.unreadable = True
            methods[name] = serving

    def wrap_resume(self):
        methods = self.b["METHODS"]
        if getattr(methods["session.resume"], "unreadable", False):
            return
        resume = methods["session.resume"]

        def unreadable_resume(params):
            profile = (params.get("profile") or "default").strip() or "default"
            with self.b["LOCK"]:
                count = self.unreadable.get(profile, 0)
                stored = sorted(key for key, row in self.b["STORED"].items() if row["profile"] == profile)
            if params.get("session_id") in stored[:count]:
                # Shaped like tui_gateway/server.py `_db_unavailable_error` (code 5000 on resume).
                raise self.problem(5000, "Session storage is unavailable: the chat couldn't be read. Try again.",
                                   {"code": "storage_unavailable"})
            return resume(params)

        unreadable_resume.unreadable = True
        methods["session.resume"] = unreadable_resume

    def profile(self, params):
        profile = params.get("profile") or "default"
        state = self.states.get(profile, "live") if profile in self.b["PROFILES"] else "not_authorized"
        if state != "live":
            code, message = {
                "unsupported": (-32601, "Method not found"),
                "not_authorized": (403, "Not authorized"),
                "offline": (503, "Source offline"),
                "error": (5310, "Ledger unavailable"),
            }[state]
            raise self.problem(code, message)
        return profile

    def capabilities(self, params):
        peer = self.b["CURRENT"].peer
        if "server_requests" in params:
            peer.answers_requests = bool(params["server_requests"])
        if "client_id" in params:
            peer.identity = {"client_id": str(params["client_id"]) or "unknown",
                             "label": params.get("label"), "kind": params.get("kind")}
        return {"server_requests": ["approval", "clarify", "secret", "sudo"],
                "declines_not_shown": True, "canonical_clarify_batch": True,
                "client_id": peer.identity["client_id"],
                "identity_source": "declared" if peer.identity["client_id"] != "unknown" else "unknown"}

    def opened(self, rid, sid, kind, params, timeout):
        runtime = self.b["RUNTIME"][sid]
        profile, session = runtime["profile"], runtime["stored"]
        now = time.time()
        choices = None
        prompt = None
        if kind == "approval":
            prompt = "\n".join(value for key in ("command", "description") if (value := params.get(key))) or None
            choices = params.get("choices")
        elif kind == "clarify":
            choices = params.get("questions") or (
                [{"qid": rid, "question": params["question"], "choices": params.get("choices") or []}]
                if "question" in params else [])
            prompt = "\n".join(q.get("question") or "" for q in choices) or None
        row = {"request_id": rid, "kind": kind, "profile": profile, "session_id": session,
               "session_key": session, "call_id": None, "bot_key": None, "state": "open",
               "prompt": prompt, "choices": choices,
               "created_at": now, "expires_at": now + timeout, "answered_at": None,
               "outcome": None, "cancel_reason": None, "answered_by": None, "answered_via": None,
               "answers": None}
        if self.states.get(profile) != "unsupported":
            row["ledger_id"] = f"v1:mock-install-0001:{profile}:{rid}"
            self.rows[row["ledger_id"]] = row
            if self.experimental_rpc:
                params.update(ledger_id=row["ledger_id"], expires_at=row["expires_at"])
        return row

    def settle(self, rid, *, result=None, by=None, via=None, state="answered", reason=None, notify=True):
        with self.b["LOCK"]:
            entry = self.b["PENDING"].pop(rid, None)
            if entry is None:
                return None
            row = entry["row"]
            kind = row["kind"]
            answer = result if isinstance(result, dict) else {}
            answered = state == "answered"
            outcome = (answer.get("choice") if kind == "approval" else
                       "submitted" if answer.get("answers") else "skipped") if answered and kind not in SECRET else None
            if state == "expired":
                outcome = "timed_out"
            row.update(state=state, outcome=outcome, cancel_reason=reason,
                       answered_at=time.time() if answered else None, answered_by=(by or UNKNOWN) if answered else None,
                       answered_via=via if answered else None, answers=answer.get("answers") if kind == "clarify" else None)
            entry["result"] = result
            if not self.experimental_rpc and "ledger_id" in row:
                self.settled_at[row["ledger_id"]] = time.time()
        try:
            if self.experimental_rpc and answered and notify and "ledger_id" in row:
                self.b["emit"](entry["sid"], "request.resolved", self.settlement(row))
        finally:
            entry["event"].set()
        return row

    def settlement(self, row):
        return {"id": row["request_id"], "ledger_id": row["ledger_id"], "method": row["kind"],
                "kind": row["kind"], "session_id": row["session_id"], "outcome": row["outcome"],
                "choice": row["outcome"] if row["kind"] == "approval" else None,
                "answers": row["answers"], "answered_by": row["answered_by"], "at": row["answered_at"]}

    def legacy_answer(self, params):
        rid = params.get("id")
        if not isinstance(rid, str):
            return {"status": "expired"}
        with self.b["LOCK"]:
            entry = self.b["PENDING"].get(rid)
            if entry is None or "frame" not in entry:
                return {"status": "expired"}
            self.settle(rid, result=params.get("result"), by=self.b["CURRENT"].peer.identity,
                        via="request.answer", notify=False)
        return {"status": "ok"}

    def answer(self, params):
        key, result = params.get("id"), params.get("result")
        if not isinstance(key, str) or not key or not isinstance(result, dict):
            raise self.problem(4002, "id and an object result required")
        with self.b["LOCK"]:
            profile = self.profile(params) if params.get("profile") else None
            canonical = key.startswith("v1:")
            row = self.rows.get(key) if canonical else None
            if not canonical:
                entry = self.b["PENDING"].get(key)
                row = entry["row"] if entry else None
            if canonical and row is not None and row["profile"] != (profile or "default"):
                row = None
            if row is None or row["state"] != "open":
                if not canonical:
                    return {"status": "expired"}
                raise self.problem(4065, "no longer pending", {"settlement": dict(row)} if row else None)
            entry = self.b["PENDING"][row["request_id"]]
            if "native" in entry:
                raise self.problem(4002, "this request must be answered in its chat")
            if canonical and row["kind"] not in ("approval", "clarify"):
                raise self.problem(4002, "this request must be answered in its chat")
            if row["kind"] == "approval" and ("all" in result or
                                                result.get("choice") not in self.approval_choices(entry["frame"]["params"])):
                raise self.problem(4002, "choice was not offered for this approval")
            if canonical and row["kind"] == "clarify":
                answers = result.get("answers", {})
                if not isinstance(answers, dict):
                    raise self.problem(4002, "invalid answer for this request")
                if set(answers) - {question["qid"] for question in row["choices"]}:
                    raise self.problem(4002, "unknown question id")
            sid = entry["sid"]
            settled = self.settle(row["request_id"], result=result, by=self.b["CURRENT"].peer.identity,
                                  via="request.answer", notify=False)
            settlement = self.settlement(settled) if "ledger_id" in settled else None
        if settlement:
            self.b["emit"](sid, "request.resolved", settlement)
        return {"status": "ok", "answered_by": settled["answered_by"], "settlement": dict(settled)} if canonical else {"status": "ok"}

    @staticmethod
    def approval_choices(params):
        choices = set(params.get("choices") or ("once", "session", "always", "deny"))
        if params.get("smart_denied") or params.get("allow_session") is False:
            choices.discard("session")
        if params.get("smart_denied") or params.get("allow_permanent") is False:
            choices.discard("always")
        return choices | {"deny"}

    def scoped_rows(self, profile):
        return [dict(row) for row in self.rows.values() if row["profile"] == profile]

    @staticmethod
    def listing(rows, params):
        limit = int(params["answered_limit"]) if params.get("answered_limit") is not None else 20
        opened = sorted((r for r in rows if r["state"] == "open"), key=lambda r: r["created_at"])
        closed = sorted((r for r in rows if r["state"] != "open"),
                        key=lambda r: r["answered_at"] or r["created_at"], reverse=True)
        return {"open": opened, "recent": closed[:max(0, limit)], "open_count": len(opened)}

    @staticmethod
    def page(rows, params):
        cursor, session = params.get("before"), params.get("session_id")
        kinds, states = params.get("kind"), params.get("states")
        limit = max(1, min(200, int(params["limit"]))) if params.get("limit") is not None else 50
        matching = sorted((r for r in rows if (cursor is None or r["created_at"] < float(cursor))
                           and (not session or session in (r["session_id"], r["session_key"]))
                           and (not kinds or r["kind"] == kinds) and (not states or r["state"] in states)),
                          key=lambda r: r["created_at"], reverse=True)
        return {"requests": matching[:limit], "next_before": matching[limit - 1]["created_at"] if len(matching) > limit else None}

    def list_requests(self, params):
        with self.b["LOCK"]:
            return self.listing(self.scoped_rows(self.profile(params)), params)

    def history(self, params):
        with self.b["LOCK"]:
            return self.page(self.scoped_rows(self.profile(params)), params)

    def federated(self, query, *, history):
        with self.b["LOCK"]:
            if not self.federation:
                return 404, {"detail": "Not found"}
            # The box reads every profile `/api/profiles` lists, served or not. It reports the gateway's
            # `profile_mismatch` as not_authorized and a read its 3 s budget ran out on as offline
            # (`box/bff/ledger-rpc.mjs` `replyFor`, `readLedgerRpc`).
            sources = [{"gateway_id": self.gateway_id, "profile_id": profile,
                        "status": "not_authorized" if profile in self.unserved
                        else "offline" if profile in self.late else self.states.get(profile, "live")}
                       for profile in sorted(self.b["PROFILES"]) if self.states.get(profile) != "offline"]
            if "offline" in self.states.values():
                sources.append({"gateway_id": "mock-offline", "profile_id": None, "status": "offline"})
            rows = [dict(row, gateway_id=self.gateway_id, profile_id=profile, bot_key=f"{self.gateway_id}::{profile}")
                    for source in sources if source["status"] == "live"
                    for profile in [source["profile_id"]] for row in self.scoped_rows(profile)]
        if not history:
            page = self.listing(rows, {})
            page["open"].reverse()
            if not self.experimental_rpc:
                page.update(open=self.public_rows(page["open"]), recent=self.public_rows(page["recent"]))
                page["open_count"] = len(page["open"])
            return 200, {**page, "sources": sources}
        try:
            limit = int(query.get("limit", ["50"])[0])
            if not 1 <= limit <= 200:
                raise ValueError
            encoded = query.get("before", [None])[0]
            cursor = self.decode_cursor(encoded) if encoded is not None else {}
        except (TypeError, ValueError):
            return 400, {"error": {"code": "bad_request", "message": "Invalid ledger page parameters"}}
        matching = [row for row in rows if self.source_key(row) not in cursor or
                    (row["created_at"], row["request_id"]) < tuple(cursor[self.source_key(row)])]
        matching.sort(key=lambda row: row["request_id"], reverse=True)
        matching.sort(key=lambda row: (-row["created_at"], self.source_key(row)))
        page = matching[:limit]
        before = None
        if len(matching) > limit:
            for row in page:
                cursor[self.source_key(row)] = (row["created_at"], row["request_id"])
            before = base64.urlsafe_b64encode(json.dumps(cursor, separators=(",", ":")).encode()).decode().rstrip("=")
        return 200, {"requests": page if self.experimental_rpc else self.public_rows(page),
                     "next_before": before, "sources": sources}

    def public_rows(self, rows):
        return [dict({key: row[key] for key in ("ledger_id", "request_id", "gateway_id", "profile_id", "profile",
                                               "bot_key", "kind", "session_id", "created_at", "prompt", "choices")},
                     state=("open" if row["state"] == "open" else "unverified" if row["state"] == "lost_on_restart" else "settled"),
                     settled_at=self.settled_at.get(row["ledger_id"]), settlement_reason=row["cancel_reason"])
                for row in rows if row["kind"] in ("approval", "clarify")]

    @staticmethod
    def source_key(row):
        return json.dumps([row["gateway_id"], row["profile_id"]], separators=(",", ":"))

    @staticmethod
    def decode_cursor(encoded):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,8192}", encoded):
            raise ValueError
        cursor = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        if not isinstance(cursor, dict) or any(
            not isinstance(position, list) or len(position) != 2 or type(position[0]) not in (int, float)
            or not math.isfinite(position[0]) or position[0] < 0 or not isinstance(position[1], str)
            or len(position[1]) > 128 for position in cursor.values()
        ):
            raise ValueError
        return cursor
