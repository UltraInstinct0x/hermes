"""Error visibility (spec S09 R1, R2): every formerly swallowed failure is one coded WARNING.

Each case triggers one site from the R1 table through a fake Hermes shim and asserts
exactly one ``telegram-bridge: code=<CODE> ... cause=<one line>`` record, no inline
traceback, and that the fake token never appears in any captured record.
"""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import asyncio
import json
import logging
import sys

import pytest

import botchat
import fake_hermes
import inbound
import presence
import typing_indicator as typing_mod
from fakes import FakeDB, FakeEvent, FakeSource, load_package

TOKEN = fake_hermes.FAKE_TOKEN
STATE = fake_hermes.STATE
OWNER = "555"


def _module(monkeypatch):
    module = load_package()
    module.reset_state()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("HERMES_BOT_OWNER_TELEGRAM_ID", OWNER)
    return module


class _BrokenThread:
    def is_alive(self):
        return True

    def join(self, timeout=None):
        raise RuntimeError(f"join failed for {TOKEN}")


class _RaisingDB(FakeDB):
    def get_session_by_title(self, title):
        raise RuntimeError(f"db locked {TOKEN}")


def _typing_send(monkeypatch, tmp_path, module):
    def leaky(chat_id):
        raise RuntimeError(f"bot{TOKEN} refused")

    leaky.has_token = True
    ind = typing_mod.TypingIndicator("555", sender=leaky, spawn_thread=False, cap_s=0.0)
    ind.start()
    ind.stop()


def _typing_stop(monkeypatch, tmp_path, module):
    ind = typing_mod.TypingIndicator("555", sender=lambda c: None)
    ind._thread = _BrokenThread()
    ind.stop()


def _nonowner(monkeypatch, tmp_path, module):
    inbound.decide(FakeEvent("secret words", FakeSource(user_id="999", chat_id="999")), owner_chat_id=OWNER)


def _owner_config(monkeypatch, tmp_path, module):
    import cron.scheduler_delivery as sched

    def boom(platform):
        raise RuntimeError(f"config broken {TOKEN}")

    monkeypatch.setattr(sched, "_get_config_home_channel", boom)
    assert inbound._default_config_home_channel() is None


def _owner_resolve(monkeypatch, tmp_path, module):
    def boom():
        raise RuntimeError(f"config broken {TOKEN}")

    inbound.resolve_owner_chat_id(env={}, config_home_channel=boom)


def _inbound_deliver(monkeypatch, tmp_path, module):
    def boom(_text):
        raise RuntimeError(f"mailbox down {TOKEN}")

    inbound.decide(FakeEvent("x", FakeSource(user_id=OWNER, chat_id=OWNER)), owner_chat_id=OWNER, deliver=boom)


def _profile(monkeypatch, tmp_path, module):
    STATE.profile_error = f"no profile {TOKEN}"
    assert module._profile_name() == ""


def _token(monkeypatch, tmp_path, module):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    STATE.secret_error = "vault sealed"
    assert module._telegram_token() == ""


def _mirror_import(monkeypatch, tmp_path, module):
    monkeypatch.setitem(sys.modules, "gateway.mirror", None)
    module._log_into_bot_chat(tmp_path, "reply mirror failed")


def _mirror_write(monkeypatch, tmp_path, module):
    STATE.mirror_error = f"disk full {TOKEN}"
    module._log_into_bot_chat(tmp_path, "reply mirror failed")


def _send_adapter(monkeypatch, tmp_path, module):
    STATE.adapter_lookup_error = f"no runner {TOKEN}"
    module._send_telegram("555", "hi", True)


def _send_failure(monkeypatch, tmp_path, module):
    STATE.adapter_error = f"flood wait {TOKEN}"
    result = module._send_telegram("555", "hi", True)
    assert "error" in result


def _send_oneshot(monkeypatch, tmp_path, module):
    STATE.adapter_present = False
    module._send_telegram("555", "hi", False)


def _stream(monkeypatch, tmp_path, module):
    def boom():
        raise RuntimeError(f"home unavailable {TOKEN}")

    monkeypatch.setattr(module, "_hermes_home", boom)
    module._on_stream_end(turn_id="t", session_id="s", final_text="hello")


def _cli_mirror(monkeypatch, tmp_path, module):
    def boom(path):
        raise RuntimeError(f"presence broken {TOKEN}")

    monkeypatch.setattr(module.presence, "read_surfaces", boom)
    module._mirror_cli_lane_reply(tmp_path, "555", {"lane": "cli", "result": {"reply_text": "hi"}}, "d1")


def _hook(monkeypatch, tmp_path, module):
    def boom():
        raise RuntimeError(f"home unavailable {TOKEN}")

    monkeypatch.setattr(module, "_hermes_home", boom)
    event = FakeEvent("hi", FakeSource(user_id=OWNER, chat_id=OWNER))
    assert asyncio.run(module._on_pre_gateway_dispatch(event=event)) == {"action": "allow"}


def _presence_read(monkeypatch, tmp_path, module):
    directory = tmp_path / "presence.json"
    directory.mkdir()
    presence.read_surfaces(directory)


def _presence_corrupt(monkeypatch, tmp_path, module):
    path = tmp_path / "presence.json"
    path.write_text("{oops", encoding="utf-8")
    presence.read_surfaces(path)


def _presence_skew(monkeypatch, tmp_path, module):
    presence.is_silent({"desktop": 2_000_000.0}, 1_000_000.0)


def _botchat_db(monkeypatch, tmp_path, module):
    assert botchat.resolve_tip(_RaisingDB()) is None


def _inbound_rate(monkeypatch, tmp_path, module):
    import ratelimit

    limiter = ratelimit.SlidingWindowLimiter(1, 60)
    event = FakeEvent("x", FakeSource(user_id=OWNER, chat_id=OWNER))
    inbound.decide(event, owner_chat_id=OWNER, rate_limiter=limiter)
    inbound.decide(event, owner_chat_id=OWNER, rate_limiter=limiter)


def _inbound_dup(monkeypatch, tmp_path, module):
    import outbound

    ledger = outbound.MemoryLedger()
    event = FakeEvent("x", FakeSource(user_id=OWNER, chat_id=OWNER), platform_update_id=9)
    inbound.decide(event, owner_chat_id=OWNER, ledger=ledger)
    inbound.decide(event, owner_chat_id=OWNER, ledger=ledger)


def _typing_notoken(monkeypatch, tmp_path, module):
    typing_mod.TypingIndicator("555", sender=typing_mod.bot_api_sender("")).start()


CASES = {
    "TB-TYPING-SEND": _typing_send,
    "TB-TYPING-STOP": _typing_stop,
    "TB-TYPING-NOTOKEN": _typing_notoken,
    "TB-INBOUND-NONOWNER": _nonowner,
    "TB-INBOUND-RATE": _inbound_rate,
    "TB-INBOUND-DUP": _inbound_dup,
    "TB-INBOUND-DELIVER": _inbound_deliver,
    "TB-OWNER-CONFIG": _owner_config,
    "TB-OWNER-RESOLVE": _owner_resolve,
    "TB-PROFILE": _profile,
    "TB-TOKEN": _token,
    "TB-MIRROR-IMPORT": _mirror_import,
    "TB-MIRROR-WRITE": _mirror_write,
    "TB-SEND": _send_failure,
    "TB-SEND-ADAPTER": _send_adapter,
    "TB-SEND-ONESHOT": _send_oneshot,
    "TB-STREAM": _stream,
    "TB-CLI-MIRROR": _cli_mirror,
    "TB-HOOK": _hook,
    "TB-PRESENCE-READ": _presence_read,
    "TB-PRESENCE-CORRUPT": _presence_corrupt,
    "TB-PRESENCE-SKEW": _presence_skew,
    "TB-BOTCHAT-DB": _botchat_db,
}


def _code_records(caplog, code):
    return [r.getMessage() for r in caplog.records if f"code={code} " in r.getMessage() + " "]


@pytest.mark.parametrize("code", sorted(CASES))
def test_each_site_emits_its_code_once(code, monkeypatch, tmp_path, caplog):
    module = _module(monkeypatch)
    with caplog.at_level(logging.WARNING):
        CASES[code](monkeypatch, tmp_path, module)
    lines = _code_records(caplog, code)
    assert len(lines) == 1, (code, [r.getMessage() for r in caplog.records])
    # TB-TYPING-SEND is aggregated into the single typing summary line (R12)
    prefix = "telegram-bridge: typing:" if code == "TB-TYPING-SEND" else "telegram-bridge: code=" + code
    assert lines[0].startswith(prefix)
    assert "\n" not in lines[0] and "Traceback" not in lines[0]
    assert all(TOKEN not in r.getMessage() for r in caplog.records)
    assert all(r.exc_info is None for r in caplog.records)


def test_codes_at_every_site_and_no_secret(monkeypatch, tmp_path, caplog):
    """Every code in the spec is exercised, none leaks the token, causes stay one short line."""
    module = _module(monkeypatch)
    expected = {
        "TB-TYPING-SEND", "TB-TYPING-STOP", "TB-TYPING-NOTOKEN", "TB-INBOUND-NONOWNER",
        "TB-INBOUND-RATE", "TB-INBOUND-DUP", "TB-INBOUND-DELIVER", "TB-OWNER-CONFIG",
        "TB-OWNER-RESOLVE", "TB-PROFILE", "TB-TOKEN", "TB-MIRROR-IMPORT", "TB-MIRROR-WRITE",
        "TB-SEND", "TB-SEND-ADAPTER", "TB-SEND-ONESHOT", "TB-STREAM", "TB-CLI-MIRROR",
        "TB-HOOK", "TB-PRESENCE-READ", "TB-PRESENCE-CORRUPT", "TB-PRESENCE-SKEW", "TB-BOTCHAT-DB",
    }
    assert set(CASES) == expected
    with caplog.at_level(logging.WARNING):
        for code in sorted(CASES):
            STATE.reset()
            module.reset_state()
            workdir = tmp_path / code.lower()
            workdir.mkdir()
            with monkeypatch.context() as scoped:
                scoped.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
                scoped.setenv("HERMES_BOT_OWNER_TELEGRAM_ID", OWNER)
                CASES[code](scoped, workdir, module)
    messages = [r.getMessage() for r in caplog.records]
    for code in expected:
        assert any(f"code={code}" in m for m in messages), code
    assert all(TOKEN not in m for m in messages)
    assert all(len(m) < 400 and "\n" not in m for m in messages if "code=TB-" in m)


def test_cause_is_scrubbed_truncated_and_single_line():
    import redact

    long_error = RuntimeError("x" * 500 + "\n  second line " + TOKEN)
    cause = redact.describe(long_error, extra_secrets=[TOKEN])
    assert len(cause) <= 200 and "\n" not in cause
    shaped = redact.describe(RuntimeError("https://api.telegram.org/bot123456789:" + "A" * 35 + "/send"))
    assert "123456789" not in shaped
    assert len(redact.fingerprint_8(TOKEN)) == 8 and TOKEN not in redact.fingerprint_8(TOKEN)


# --- R2: startup self-check ------------------------------------------------------------

class _Ctx:
    def __init__(self):
        self.hooks = []

    def register_hook(self, name, callback):
        self.hooks.append(name)


def _self_check_lines(caplog):
    return [r.getMessage() for r in caplog.records if "self-check:" in r.getMessage()]


def test_self_check_names_missing(monkeypatch, tmp_path, caplog):
    module = load_package()
    module.reset_state()
    STATE.home = str(tmp_path)
    # nothing configured: every input is MISSING
    with caplog.at_level(logging.WARNING):
        module.register(_Ctx())
    (line,) = _self_check_lines(caplog)
    assert "profile=fakeprofile" in line
    assert "owner_id=MISSING token=MISSING presence_file=MISSING" in line
    assert f"home={tmp_path}" in line

    caplog.clear()
    STATE.secrets["TELEGRAM_BOT_TOKEN"] = TOKEN
    monkeypatch.setenv("HERMES_BOT_OWNER_TELEGRAM_ID", OWNER)
    with caplog.at_level(logging.WARNING):
        module.register(_Ctx())
    (line,) = _self_check_lines(caplog)
    assert "owner_id=present token=present presence_file=MISSING" in line

    caplog.clear()
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "presence.json").write_text(json.dumps({"surfaces": {}}), encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        module.register(_Ctx())
    (line,) = _self_check_lines(caplog)
    assert "presence_file=present" in line
    for record in caplog.records:
        assert TOKEN not in record.getMessage() and OWNER not in record.getMessage().replace(str(tmp_path), "")


def test_register_still_wires_both_hooks_when_diagnostics_fail(monkeypatch):
    module = load_package()
    module.reset_state()
    STATE.profile_error = "boom"
    ctx = _Ctx()
    module.register(ctx)
    assert sorted(ctx.hooks) == ["on_stream_end", "pre_gateway_dispatch"]
