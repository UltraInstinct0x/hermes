"""A real proactive message is handed to the BFF intake once; everything else stays quiet."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from support import sub
from test_runtime import env  # noqa: F401  (fixture)

SECRET = "s" * 40


@pytest.fixture
def intake():
    got = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers["content-length"]))
            got.append({"secret": self.headers.get("x-hermes-push-secret"), "event": json.loads(body)})
            self.send_response(Handler.status)
            self.end_headers()

        def log_message(self, *args):
            pass
    Handler.status = 200
    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {"url": f"http://127.0.0.1:{server.server_address[1]}/bff/internal/push-event", "got": got, "handler": Handler}
    server.shutdown()


def profile_home(tmp_path):
    home = tmp_path / "profiles" / "hermesbot"
    (home / "runtime" / "bff").mkdir(parents=True)
    return home


def test_a_message_reaches_the_intake_with_the_secret(tmp_path, intake):
    push = sub("push")
    home = profile_home(tmp_path)
    (home / "runtime" / "bff" / "push-intake-secret").write_text(SECRET)
    status = push.send(home, "a" * 32, "Invoice 1042 is paid.\nNothing else.", env={"HERMES_BOT_PUSH_URL": intake["url"]})
    assert status == ("sent", "")
    (call,) = intake["got"]
    assert call["secret"] == SECRET
    assert call["event"] == {"type": "message.proactive", "profile": "hermesbot", "messageId": "a" * 32,
                             "text": "Invoice 1042 is paid. Nothing else."}


def test_the_secret_is_also_found_at_the_hermes_root(tmp_path, intake):
    push = sub("push")
    home = profile_home(tmp_path)
    (tmp_path / "runtime" / "bff").mkdir(parents=True)
    (tmp_path / "runtime" / "bff" / "push-intake-secret").write_text(SECRET)
    assert push.send(home, "b" * 32, "hi", env={"HERMES_BOT_PUSH_URL": intake["url"]})[0] == "sent"


def test_no_secret_or_a_remote_url_is_skipped_without_a_call(tmp_path, intake):
    push = sub("push")
    home = profile_home(tmp_path)
    assert push.send(home, "c" * 32, "hi", env={"HERMES_BOT_PUSH_URL": intake["url"]}) == (
        "skipped", "no intake secret (push not configured)")
    (home / "runtime" / "bff" / "push-intake-secret").write_text(SECRET)
    assert push.send(home, "c" * 32, "hi", env={"HERMES_BOT_PUSH_URL": "http://example.com/x"})[0] == "skipped"
    assert intake["got"] == []


def test_a_closed_intake_fails_quietly(tmp_path, intake):
    push = sub("push")
    home = profile_home(tmp_path)
    (home / "runtime" / "bff" / "push-intake-secret").write_text(SECRET)
    intake["handler"].status = 404
    assert push.send(home, "d" * 32, "hi", env={"HERMES_BOT_PUSH_URL": intake["url"]}) == ("failed", "http 404")
    assert push.send(home, "d" * 32, "hi", env={"HERMES_BOT_PUSH_URL": "http://127.0.0.1:1/x"})[0] == "failed"


def test_the_default_url_is_the_bff_port():
    assert sub("push").DEFAULT_URL == "http://127.0.0.1:8791/bff/internal/push-event"


# ---- the runtime pushes real messages only -----------------------------------------------------


@pytest.fixture
def pushed(env):  # noqa: F811
    calls = []
    env.runtime.pusher = lambda home, message_id, text: calls.append((message_id, text)) or ("sent", "")
    return calls


def test_a_settled_checkin_is_pushed_once_and_the_text_never_logged(env, pushed):  # noqa: F811
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.lane.results = [lanes.LaneResult("settled", "x" * 32, reply="Your report is due Friday. Want a draft?")]
    env.runtime.tick()
    assert pushed == [(env.state().last_wake["id"], "Your report is due Friday. Want a draft?")]
    log = env.runtime.decisions.path.read_text()
    assert '"kind": "push"' in log and "report is due" not in log


@pytest.mark.parametrize("result", ["silent", "failed", "accepted"])
def test_silence_failure_or_a_pending_delivery_is_never_pushed(env, pushed, result):  # noqa: F811
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.lane.results = [{"silent": lanes.LaneResult("settled", "x" * 32, reply="[SILENT]"),
                         "failed": lanes.LaneResult("failed", "x" * 32, detail="exit code 1"),
                         "accepted": lanes.LaneResult("accepted", "x" * 32)}[result]]
    env.runtime.tick()
    assert pushed == []


def test_the_free_test_line_posts_and_pushes_without_a_model(env, pushed, capsys):  # noqa: F811
    from types import SimpleNamespace
    posted = []
    env.runtime.notice_poster = lambda home, text, wake_id: posted.append(text) or ("queued", "live_owner")
    assert sub("cli").execute(env.runtime, SimpleNamespace(action="test-line")) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True, "outcome": "queued", "detail": "live_owner"}
    assert posted == [env.runtime.TEST_LINE] and pushed[0][1] == env.runtime.TEST_LINE
    assert env.asked == [] and env.lane.sent == []
    assert "—" not in env.runtime.TEST_LINE


def test_a_companion_line_is_pushed_too(env, pushed):  # noqa: F811
    lanes = sub("lanes")
    env.enable()
    env.arm()
    env.runtime.notice_poster = lambda home, text, wake_id: ("posted", "direct")
    env.runtime.write_issue("pr-7", writer="test", title="PR 7 waits on review")
    env.runtime.write_issue("pr-7", writer="test", detail="Merged", status="resolved")
    env.lane.results = [lanes.LaneResult("settled", "x" * 32, reply="[SILENT]")]
    env.runtime.tick()
    ((message_id, text),) = pushed
    assert message_id == sub("notice").notice_id(env.state().last_wake["id"])
    assert text.startswith("Update on what I track for you: PR 7 waits on review: resolved. Merged")
