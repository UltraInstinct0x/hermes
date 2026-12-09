"""show_on_screen and clear_screen against a FAKE call hub (a real loopback HTTP server), no Hermes installed."""
from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

SECRET = "h" * 64
TITLE = "Servis ozeti"
TEXT = "| servis | durum |\n|---|---|\n| bff | up |"
LINK = "https://example.com/private/report?token=abc123"


class FakeHub:
    def __init__(self, status=200, answer=None):
        self.status = status
        self.answer = answer if answer is not None else {"ok": True, "call_id": "c1"}
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length) or b"null")
                outer.seen.append({"path": self.path, "secret": self.headers.get("x-hermes-hub-secret"), "body": body})
                payload = json.dumps(outer.answer).encode()
                self.send_response(outer.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/call/internal/display"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def hub():
    fake = FakeHub()
    yield fake
    fake.close()


@pytest.fixture
def setup(tmp_path, monkeypatch, hub):
    """A Hermes root with the hub secret, the profile `hermesbot` as home, and the plugin pointed at the fake hub."""
    root = tmp_path / ".hermes"
    (root / "runtime" / "bot-hub").mkdir(parents=True)
    (root / "runtime" / "bot-hub" / "hub-secret").write_text(SECRET + "\n")
    home = root / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_BOT_CALL_DISPLAY_URL", hub.url)
    for name in ("HERMES_BOT_CALL_DISPLAY_BOT", "HERMES_BOT_HUB_SECRET_FILE", "HERMES_BOT_VOICE_AGENTS", "HERMES_BOT_GATEWAY_ID", "HERMES_BOT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    return root


def decision(result):
    return json.loads(result)["decision"]


def test_registers_two_tools_in_the_call_display_toolset(pkg, ctx):
    pkg.register(ctx)
    assert [t["name"] for t in ctx.tools] == ["show_on_screen", "clear_screen"]
    assert {t["toolset"] for t in ctx.tools} == {"call_display"}
    show = ctx.tools[0]["schema"]
    assert show["parameters"]["required"] == ["kind", "title", "content"]
    assert show["parameters"]["properties"]["kind"]["enum"] == ["markdown", "url", "image"]
    for text in (show["description"], ctx.tools[1]["schema"]["description"]):
        assert "—" not in text and "–" not in text
    assert "NEVER" in show["description"] and "one item per request" in show["description"].lower()


def test_markdown_is_posted_to_the_hub_with_the_secret_and_the_bot_key(pkg, setup, hub):
    assert decision(pkg.show_on_screen({"kind": "markdown", "title": TITLE, "content": TEXT})) == "shown"
    seen = hub.seen[0]
    assert seen["path"] == "/call/internal/display"
    assert seen["secret"] == SECRET
    assert seen["body"]["bot_key"] == "oracle::hermesbot"
    assert seen["body"]["op"] == "show"
    item = seen["body"]["item"]
    assert item["kind"] == "markdown" and item["title"] == TITLE and item["body"] == TEXT and "url" not in item
    assert len(item["id"]) == 36


@pytest.mark.parametrize("kind", ["url", "image"])
def test_url_and_image_carry_the_https_address_as_url(pkg, setup, hub, kind):
    assert decision(pkg.show_on_screen({"kind": kind, "title": "Rapor", "content": f"  {LINK} "})) == "shown"
    item = hub.seen[0]["body"]["item"]
    assert item["kind"] == kind and item["url"] == LINK and "body" not in item


def test_clear_screen_posts_a_clear(pkg, setup, hub):
    assert decision(pkg.clear_screen({})) == "cleared"
    assert hub.seen[0]["body"] == {"op": "clear", "bot_key": "oracle::hermesbot"}


def test_the_voice_profile_files_under_the_bot_it_speaks_for(pkg, tmp_path, monkeypatch, hub, setup):
    voice_home = setup / "profiles" / "hermesvoice"
    voice_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(voice_home))
    assert decision(pkg.show_on_screen({"kind": "markdown", "title": TITLE, "content": TEXT})) == "shown"
    assert hub.seen[0]["body"]["bot_key"] == "oracle::hermesbot"


def test_the_voice_map_comes_from_the_hub_env_and_an_explicit_bot_wins(pkg, setup, monkeypatch):
    voice_home = setup / "profiles" / "othervoice"
    monkeypatch.setenv("HERMES_BOT_VOICE_AGENTS", json.dumps({"oracle::otherbot": "othervoice"}))
    assert pkg.bot_key(voice_home) == "oracle::otherbot"
    assert pkg.bot_key(setup / "profiles" / "plain") == "oracle::plain"
    monkeypatch.setenv("HERMES_BOT_CALL_DISPLAY_BOT", "box2::x")
    assert pkg.bot_key(voice_home) == "box2::x"


def test_no_live_call_is_a_refusal_not_an_exception(pkg, setup, hub):
    hub.status, hub.answer = 404, {"ok": False, "code": "not_found"}
    out = decision(pkg.show_on_screen({"kind": "markdown", "title": TITLE, "content": TEXT}))
    assert out == "refused: there is no live call with the owner right now"
    assert decision(pkg.clear_screen({})).startswith("refused: there is no live call")


def test_hub_validation_codes_become_plain_refusals(pkg, setup, hub):
    hub.status, hub.answer = 400, {"ok": False, "code": "bad_url"}
    out = decision(pkg.show_on_screen({"kind": "url", "title": "x", "content": "http://localhost/a"}))
    assert out.startswith("refused: ") and "https" in out


def test_a_dead_hub_is_a_refusal(pkg, setup, monkeypatch, hub):
    hub.close()
    out = decision(pkg.show_on_screen({"kind": "markdown", "title": TITLE, "content": TEXT}))
    assert out == "refused: the call service is not reachable"
    # the next fixture teardown closes an already closed fake; make that harmless
    hub.close = lambda: None


def test_missing_secret_and_non_loopback_url_are_refused_without_a_request(pkg, setup, monkeypatch, hub):
    monkeypatch.setenv("HERMES_BOT_HUB_SECRET_FILE", str(setup / "nope"))
    assert "not set up" in decision(pkg.clear_screen({}))
    monkeypatch.delenv("HERMES_BOT_HUB_SECRET_FILE")
    monkeypatch.setenv("HERMES_BOT_CALL_DISPLAY_URL", "http://example.com/call/internal/display")
    assert "not local" in decision(pkg.clear_screen({}))
    assert hub.seen == []


@pytest.mark.parametrize(
    "args",
    [
        {"kind": "video", "title": "t", "content": "c"},
        {"kind": "markdown", "title": "", "content": "c"},
        {"kind": "markdown", "title": "x" * 81, "content": "c"},
        {"kind": "markdown", "title": "t", "content": "   "},
        {"kind": "markdown", "title": "t", "content": "x" * 8001},
        {"kind": "url", "title": "t", "content": "https://example.com/" + "a" * 1000},
        {},
        None,
    ],
)
def test_bad_arguments_are_refused_locally_without_a_request(pkg, setup, hub, args):
    assert decision(pkg.show_on_screen(args)).startswith("refused: ")
    assert hub.seen == []


def test_nothing_the_owner_sees_is_logged(pkg, setup, hub, caplog):
    caplog.set_level(logging.DEBUG)
    hub.close()
    pkg.show_on_screen({"kind": "url", "title": TITLE, "content": LINK})
    pkg.show_on_screen({"kind": "markdown", "title": TITLE, "content": TEXT})
    logged = caplog.text
    for secret_text in (TITLE, TEXT, LINK, "abc123", SECRET):
        assert secret_text not in logged
    hub.close = lambda: None
