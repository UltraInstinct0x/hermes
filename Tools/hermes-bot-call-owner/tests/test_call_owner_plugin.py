"""The call_owner and end_call tools against a FAKE BFF (a real loopback HTTP server), no Hermes installed."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

SECRET = "s" * 48


class FakeBff:
    def __init__(self, status=200, answer=None):
        self.status = status
        self.answer = answer if answer is not None else {"ok": True, "decision": "ringing"}
        self.seen = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(length) or b"null")
                outer.seen.append({"path": self.path, "secret": self.headers.get("x-hermes-push-secret"), "body": body})
                payload = json.dumps(outer.answer).encode()
                self.send_response(outer.status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/bff/internal/call-owner"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A profile home with the BFF secret in place, and no env leaking in."""
    profile = tmp_path / "profiles" / "hermesbot"
    secret = profile / "runtime" / "bff" / "push-intake-secret"
    secret.parent.mkdir(parents=True)
    secret.write_text(SECRET + "\n", encoding="utf-8")
    for name in ("HERMES_BOT_PUSH_SECRET_FILE", "HERMES_BOT_CALL_OWNER_URL", "HERMES_BOT_CALL_OWNER_BOT", "HERMES_BOT_GATEWAY_ID", "HERMES_BOT_VOICE_AGENTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(profile))
    return profile


@pytest.fixture
def bff(monkeypatch, home):
    server = FakeBff()
    monkeypatch.setenv("HERMES_BOT_CALL_OWNER_URL", server.url)
    yield server
    server.close()


def decision(result: str) -> str:
    return json.loads(result)["decision"]


def test_register_wires_both_tools_and_not_set_alarm(pkg, ctx):
    pkg.register(ctx)
    assert [t["name"] for t in ctx.tools] == ["call_owner", "end_call"]
    assert all(callable(t["handler"]) and t["toolset"] == "call_owner" for t in ctx.tools)
    assert ctx.tools[0]["schema"]["parameters"]["required"] == ["reason"]
    assert ctx.tools[0]["schema"]["parameters"]["properties"]["urgency"]["enum"] == ["checkin", "urgent"]
    assert ctx.tools[1]["schema"]["parameters"]["required"] == []
    assert "set_alarm" not in {t["name"] for t in ctx.tools}


def test_descriptions_carry_the_rules(pkg):
    call = pkg.CALL_OWNER_DESCRIPTION
    assert "ONLY" in call and "asked to be called or woken" in call and "NEVER" in call and "progress" in call
    assert "ONLY" in pkg.END_CALL_DESCRIPTION and "hang up" in pkg.END_CALL_DESCRIPTION
    for text in (call, pkg.END_CALL_DESCRIPTION):
        assert "—" not in text and "–" not in text, "no dashes in tool copy"


def test_manifest_declares_the_tools():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "plugin.yaml").read_text(encoding="utf-8")
    assert "name: hermes-bot-call-owner" in text and "- call_owner" in text and "- end_call" in text and "- go_standby" in text


def test_call_owner_posts_reason_urgency_bot_and_secret_and_returns_the_decision(pkg, bff):
    result = pkg.call_owner({"reason": "Sunucu diski dolu", "urgency": "urgent"})
    assert decision(result) == "ringing"
    seen = bff.seen[0]
    assert seen["secret"] == SECRET
    assert seen["path"] == "/bff/internal/call-owner"
    assert seen["body"] == {"kind": "call_owner", "reason": "Sunucu diski dolu", "urgency": "urgent", "bot_key": "oracle::hermesbot"}
    assert SECRET not in result


def test_call_owner_defaults_and_cleans_its_input(pkg, bff):
    pkg.call_owner({"reason": "  uyan\n\tgoku  ", "urgency": "whenever"})
    assert bff.seen[0]["body"]["reason"] == "uyan goku"
    assert bff.seen[0]["body"]["urgency"] == "checkin"
    pkg.call_owner({"reason": "x" * 1000})
    assert len(bff.seen[1]["body"]["reason"]) == pkg.REASON_MAX


def test_call_owner_carries_an_optional_briefing_cleaned_and_capped(pkg, bff):
    pkg.call_owner({"reason": "Günaydın Goku", "briefing": "  Cumartesi\n Ankara yağmurlu — görevler gecikmiş  "})
    assert bff.seen[0]["body"]["briefing"] == "Cumartesi Ankara yağmurlu, görevler gecikmiş"
    pkg.call_owner({"reason": "Günaydın Goku", "briefing": "x" * 5000})
    assert len(bff.seen[1]["body"]["briefing"]) == pkg.BRIEFING_MAX
    pkg.call_owner({"reason": "Günaydın Goku"})
    pkg.call_owner({"reason": "Günaydın Goku", "briefing": " \n\t "})
    assert "briefing" not in bff.seen[2]["body"] and "briefing" not in bff.seen[3]["body"]


def test_the_schema_and_description_offer_the_briefing_without_requiring_it(pkg):
    schema = pkg.CALL_OWNER_SCHEMA["parameters"]
    assert "briefing" in schema["properties"] and schema["required"] == ["reason"]
    assert "briefing" in pkg.CALL_OWNER_DESCRIPTION and "cannot see the chat message" in pkg.CALL_OWNER_DESCRIPTION


def test_call_owner_without_a_reason_never_calls_the_bff(pkg, bff):
    assert decision(pkg.call_owner({})) == "refused: a reason is needed"
    assert decision(pkg.call_owner({"reason": "   "})) == "refused: a reason is needed"
    assert decision(pkg.call_owner("not a dict")) == "refused: a reason is needed"
    assert bff.seen == []


def test_end_call_posts_end_call_for_this_bot(pkg, bff):
    bff.answer = {"ok": True, "decision": "ended"}
    assert decision(pkg.end_call({})) == "ended"
    assert bff.seen[0]["body"] == {"kind": "end_call", "bot_key": "oracle::hermesbot"}


def test_the_bot_key_can_be_named_by_env(pkg, bff, monkeypatch):
    monkeypatch.setenv("HERMES_BOT_CALL_OWNER_BOT", "mac::goku")
    pkg.end_call({})
    assert bff.seen[0]["body"]["bot_key"] == "mac::goku"


def test_a_launch_process_under_the_shared_root_finds_the_profile_and_secret(pkg, home, monkeypatch):
    server = FakeBff()
    try:
        monkeypatch.setenv("HERMES_BOT_CALL_OWNER_URL", server.url)
        monkeypatch.setenv("HERMES_HOME", str(home.parent.parent))  # cron or `hermes serve` run under the root
        assert decision(pkg.call_owner({"reason": "gece uyandir"})) == "ringing"
        assert server.seen[0]["body"]["bot_key"] == "oracle::hermesbot"
        assert server.seen[0]["secret"] == SECRET
    finally:
        server.close()


def test_a_refusal_from_the_bff_is_passed_through(pkg, bff):
    bff.answer = {"ok": False, "decision": "refused: called too recently, try again later"}
    assert decision(pkg.call_owner({"reason": "merhaba"})) == "refused: called too recently, try again later"


def test_fail_quiet_when_the_bff_is_dead(pkg, home, monkeypatch):
    monkeypatch.setenv("HERMES_BOT_CALL_OWNER_URL", "http://127.0.0.1:9/bff/internal/call-owner")
    assert decision(pkg.call_owner({"reason": "merhaba"})) == "refused: the call service is not reachable"
    assert decision(pkg.end_call({})) == "refused: the call service is not reachable"


@pytest.mark.parametrize("status,expected", [(404, "refused: calls are switched off"), (403, "refused: the call service refused the request")])
def test_fail_quiet_on_http_errors(pkg, bff, status, expected):
    bff.status = status
    bff.answer = {"ok": False}
    assert decision(pkg.call_owner({"reason": "merhaba"})) == expected


def test_fail_quiet_on_a_garbled_answer(pkg, bff):
    bff.answer = ["not", "an", "object"]
    assert decision(pkg.call_owner({"reason": "merhaba"})) == "refused: the call service gave no answer"


def test_fail_quiet_without_a_secret_and_never_posts(pkg, bff, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "empty-home"))
    assert decision(pkg.call_owner({"reason": "merhaba"})) == "refused: the call service is not set up on this machine"
    assert bff.seen == []


def test_refuses_a_non_loopback_url_so_the_secret_never_leaves_the_box(pkg, home, monkeypatch):
    monkeypatch.setenv("HERMES_BOT_CALL_OWNER_URL", "http://example.com/bff/internal/call-owner")
    assert decision(pkg.call_owner({"reason": "merhaba"})) == "refused: the call service address is not local"


def test_the_reason_is_never_logged(pkg, home, monkeypatch, caplog):
    monkeypatch.setenv("HERMES_BOT_CALL_OWNER_URL", "http://127.0.0.1:9/bff/internal/call-owner")
    with caplog.at_level("DEBUG"):
        pkg.call_owner({"reason": "cok gizli sebep"})
    assert "cok gizli sebep" not in caplog.text and SECRET not in caplog.text
    assert caplog.text, "one journal line is written"


# --------------------------------------------------------------------------- the voice profile

@pytest.fixture
def voice_home(home, monkeypatch):
    """The voice profile (`hermesvoice`) next to the bot profile that keeps the BFF secret."""
    voice = home.parent / "hermesvoice"
    voice.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(voice))
    return voice


def test_a_voice_profile_registers_end_call_and_go_standby_only(pkg, ctx, voice_home):
    pkg.register(ctx)
    assert [t["name"] for t in ctx.tools] == ["end_call", "go_standby"]


def test_a_bot_profile_still_registers_both_tools_and_never_go_standby(pkg, ctx, home):
    pkg.register(ctx)
    assert [t["name"] for t in ctx.tools] == ["call_owner", "end_call"]


def test_the_voice_profile_files_end_call_under_the_bot_key_of_the_hub(pkg, bff, voice_home):
    pkg.end_call({})
    assert bff.seen[0]["body"] == {"kind": "end_call", "bot_key": "oracle::hermesbot"}
    assert bff.seen[0]["secret"] == SECRET


def test_the_voice_map_comes_from_the_env_like_the_display_plugin(pkg, voice_home, monkeypatch):
    monkeypatch.setenv("HERMES_BOT_VOICE_AGENTS", json.dumps({"box2::otherbot": "hermesvoice"}))
    assert pkg.bot_key(voice_home) == "box2::otherbot"
    monkeypatch.setenv("HERMES_BOT_CALL_OWNER_BOT", "x::y")
    assert pkg.bot_key(voice_home) == "x::y"


def test_end_call_description_says_goodbye_aloud_first(pkg):
    text = pkg.END_CALL_DESCRIPTION
    assert "ONLY when the owner explicitly asks you to hang up or clearly says goodbye" in text
    assert "after saying a short goodbye aloud in the same turn" in text


def test_end_call_is_never_for_silence_and_points_to_standby(pkg):
    text = pkg.END_CALL_DESCRIPTION
    assert "NEVER call it because the owner is silent, quiet or thinking" in text
    assert "When in doubt, use go_standby, not end_call" in text


def test_go_standby_description_and_post(pkg, bff, voice_home):
    text = pkg.GO_STANDBY_DESCRIPTION
    assert text.startswith("Go to standby: say one short line aloud first")
    assert "The call stays open." in text and "—" not in text and "–" not in text
    pkg.go_standby({})
    assert bff.seen[0]["body"] == {"kind": "standby", "bot_key": "oracle::hermesbot"}
    assert bff.seen[0]["secret"] == SECRET


def test_go_standby_fails_quiet_when_the_bff_is_dead(pkg, voice_home, monkeypatch):
    monkeypatch.setenv("HERMES_BOT_CALL_OWNER_URL", "http://127.0.0.1:9/bff/internal/call-owner")
    assert decision(pkg.go_standby({})) == "refused: the call service is not reachable"
