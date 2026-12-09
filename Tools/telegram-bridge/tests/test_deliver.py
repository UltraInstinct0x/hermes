"""Inbound delivery routing tests (spec D2/T3): live mailbox vs deferred/CLI lane."""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import logging

import pytest

import deliver

# Real banner/trailer variants, copied from the shapes in
# ``cron/scheduler_delivery.py`` (``_BOT_CHAT_BANNER_PREFIXES``) and
# ``tests/cron/test_cron_bot_chat_delivery.py``.
BANNER = '↻ Resumed session 20260905_121420_8084c7 "Bot Chat" (1 user message, 1 total messages)'
TRAILER = "session_id: 20260905_121420_8084c7"


def test_live_owner_uses_the_mailbox_and_not_the_cli_lane(tmp_path):
    live_calls = []
    cli_calls = []

    def find_live(_home):
        return {"session_id": "s1", "lease_id": "l1", "live_session_id": "s1"}

    def send_live(home, owner, text, *, delivery_id=None):
        live_calls.append((home, owner, text, delivery_id))
        return {"status": "queued", "delivery_id": delivery_id}

    result = deliver.deliver_inbound(
        tmp_path, "hi", delivery_id="abc",
        find_live_owner=find_live, send_live=send_live,
        send_cli=lambda *a, **k: cli_calls.append(a) or {"lane": "cli"},
    )
    assert result["lane"] == "live"
    assert result["receipt"]["status"] == "queued"
    assert live_calls and live_calls[0][2] == "hi" and live_calls[0][3] == "abc"
    assert cli_calls == []


def test_no_live_owner_falls_back_to_cli_lane(tmp_path):
    cli_calls = []

    def send_cli(home, profile, text, *, delivery_id=None):
        cli_calls.append((home, profile, text, delivery_id))
        return {"lane": "cli"}

    result = deliver.deliver_inbound(
        tmp_path, "still route me", profile="hermesbot", delivery_id="abc",
        find_live_owner=lambda _h: None, send_cli=send_cli,
    )
    assert result["lane"] == "cli"
    assert cli_calls == [(tmp_path, "hermesbot", "still route me", "abc")]


def test_live_lookup_failure_is_reported_not_swallowed(tmp_path):
    def boom(_h):
        raise RuntimeError("registry locked")

    result = deliver.deliver_inbound(tmp_path, "hi", find_live_owner=boom)
    assert result["lane"] == "lookup"
    assert "registry locked" in result["error"]


def test_lane_exception_is_reported(tmp_path):
    def boom(*_a, **_k):
        raise RuntimeError("no hermes bin")

    result = deliver.deliver_inbound(
        tmp_path, "hi", find_live_owner=lambda _h: None, send_cli=boom)
    assert result["lane"] == "cli"
    assert "no hermes bin" in result["error"]


# --- id + cli argv ----------------------------------------------------------------

def test_delivery_id_is_deterministic_and_hex():
    a = deliver.delivery_id_for("telegram", "555", "42")
    b = deliver.delivery_id_for("telegram", "555", "42")
    c = deliver.delivery_id_for("telegram", "555", "43")
    assert a == b and a != c
    assert len(a) == 64 and all(ch in "0123456789abcdef" for ch in a)


def test_build_cli_argv_matches_documented_cli_lane():
    argv = deliver.build_cli_argv("hermesbot", "/tmp/q.txt", hermes_bin="/usr/bin/hermes")
    assert argv[:3] == ["/usr/bin/hermes", "-p", "hermesbot"]
    assert argv[3:] == ["chat", "--in", "~", "-c", "Bot Chat", "--create-if-missing",
                        "-Q", "--query-file", "/tmp/q.txt"]


def test_build_cli_argv_bare_profile_has_no_flag():
    argv = deliver.build_cli_argv("", "/tmp/q.txt", hermes_bin="/usr/bin/hermes")
    assert "-p" not in argv
    assert argv[0] == "/usr/bin/hermes"


# --- CLI-lane stdout parsing (reply capture) --------------------------------------

@pytest.mark.parametrize("stdout,expected", [
    ("hello world", "hello world"),
    (f"{BANNER}\n\n{TRAILER}\n\nhello world", "hello world"),
    (f"{TRAILER}\nhello", "hello"),
    (f"{BANNER}\n\nfirst line\nsecond line", "first line\nsecond line"),
    (f"{BANNER}\n\n{TRAILER}", ""),      # banner/trailer only -> unparseable
    ("", ""),
    ("   \n\t\n", ""),
])
def test_parse_cli_reply_drops_banner_and_trailer(stdout, expected):
    assert deliver.parse_cli_reply(stdout) == expected


def test_default_send_cli_carries_parsed_reply_text(monkeypatch, tmp_path):
    import subprocess

    class _Proc:
        returncode = 0
        stdout = f"{BANNER}\n\nhello from the bot"
        stderr = ""

    monkeypatch.setattr(deliver, "build_cli_argv", lambda profile, qf: ["hermes"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc())
    result = deliver._default_send_cli(tmp_path, "", "hi")
    assert result["lane"] == "cli"
    assert result["reply_text"] == "hello from the bot"


def test_default_send_cli_unparseable_stdout_warns_and_sends_no_guess(monkeypatch, tmp_path, caplog):
    import subprocess

    class _Proc:
        returncode = 0
        stdout = f"{BANNER}\n\n{TRAILER}"
        stderr = ""

    monkeypatch.setattr(deliver, "build_cli_argv", lambda profile, qf: ["hermes"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc())
    with caplog.at_level(logging.WARNING):
        result = deliver._default_send_cli(tmp_path, "", "hi")
    assert result["reply_text"] == ""
    assert "not parseable" in result["warning"]
    assert any("not parseable" in record.getMessage() for record in caplog.records)


def test_live_lane_receipt_shape_is_unchanged(tmp_path):
    def send_live(home, owner, text, *, delivery_id=None):
        return {"status": "queued", "delivery_id": delivery_id}

    result = deliver.deliver_inbound(
        tmp_path, "hi", delivery_id="d1",
        find_live_owner=lambda _h: {"session_id": "s1"}, send_live=send_live,
    )
    assert result == {"lane": "live", "receipt": {"status": "queued", "delivery_id": "d1"}}


# --- S09: CLI-lane regression and lane exclusivity (R13, A17) -------------------------

def test_unparseable_stdout_no_guess(monkeypatch, tmp_path, caplog):
    import subprocess

    from fakes import load_package

    class _Proc:
        returncode = 0
        stdout = f"{BANNER}\n\n{TRAILER}"
        stderr = ""

    monkeypatch.setattr(deliver, "build_cli_argv", lambda profile, qf: ["hermes"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: _Proc())
    with caplog.at_level(logging.WARNING):
        result = deliver._default_send_cli(tmp_path, "", "hi")
    assert result["reply_text"] == "" and "not parseable" in result["warning"]
    assert any("raw tail" in r.getMessage() for r in caplog.records)

    module = load_package()
    module.reset_state()
    sent = []
    monkeypatch.setattr(module, "_send_telegram", lambda chat_id, text, silent: sent.append(text) or {})
    mirrored = module._mirror_cli_lane_reply(tmp_path, "555", {"lane": "cli", "result": result}, "d1")
    assert mirrored == {"sent": False, "reason": "no-reply-text"} and sent == []


def test_lane_exclusivity(monkeypatch, tmp_path):
    from fakes import load_package

    module = load_package()
    module.reset_state()
    sent = []
    monkeypatch.setattr(module, "_send_telegram", lambda chat_id, text, silent: sent.append(text) or {"ok": 1})
    # a live-lane delivery is mirrored by on_stream_end only: the CLI-lane path stays out
    live = {"lane": "live", "receipt": {"status": "queued"}, "result": {"reply_text": "would double post"}}
    assert module._mirror_cli_lane_reply(tmp_path, "555", live, "d-live") == {"sent": False, "reason": "not-cli-lane"}
    assert sent == []
    # a CLI-lane delivery is mirrored here exactly once, even when the result is replayed
    cli = {"lane": "cli", "result": {"reply_text": "hello"}}
    first = module._mirror_cli_lane_reply(tmp_path, "555", cli, "d-cli")
    second = module._mirror_cli_lane_reply(tmp_path, "555", cli, "d-cli")
    assert first["sent"] is True and second["reason"] == "duplicate"
    assert sent == ["hello"]
