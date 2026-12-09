"""Registration, the operator CLI, the mem0 REST client and the real hook payload names."""
from __future__ import annotations

import argparse
import io
import json
import urllib.error

import pytest

from support import FakeCtx, conversation, load_plugin, sub

adapters = sub("adapters")


def test_register_wires_exactly_the_two_real_hooks_and_a_cli(world):
    pkg = load_plugin()
    fabric = pkg.register(world.ctx, home=world.home, background=False)
    assert set(world.ctx.hooks) == {"on_session_finalize", "pre_auxiliary_call", "on_session_end"}
    assert "fabric" in world.ctx.cli and fabric.profile == "hermesbot"
    world.ctx.hooks["on_session_finalize"][0](session_id="s1", platform="x", reason="y", unknown_kw=1)
    world.ctx.hooks["pre_auxiliary_call"][0](aux_task="vision", model="m", request_messages=[], extra=1)


def test_the_real_on_session_end_payload_is_accepted_by_the_registered_hook(world):
    world.ctx.settings["checkpoint_every_turns"] = 1
    world.make_db([("s1", "desktop")], [])
    pkg = load_plugin()
    pkg.register(world.ctx, home=world.home, background=False)
    world.ctx.hooks["on_session_end"][0](session_id="s1", task_id="t", turn_id="u", completed=True, failed=False,
                                         interrupted=False, turn_exit_reason="done", model="m", platform="desktop")
    assert (world.home / "fabric" / "spool").is_dir()


def test_mem0_list_all_urlencodes_and_accepts_both_shapes():
    seen = []

    def opener(request, timeout):
        seen.append(request.full_url)
        return Resp(b'[{"id": "1"}]')
    assert client(opener, user_id="o w").list_all() == [{"id": "1"}]
    assert seen == ["https://mem0.example/memories?user_id=o%20w&agent_id=hermesbot"]


def test_register_survives_a_ctx_without_cli_support(world):
    class Bare:
        def get_config(self, key, default=None):
            return default

        def register_hook(self, name, cb):
            pass
    load_plugin().register(Bare(), home=world.home, background=False)


def run_cli(world, capsys, *argv):
    pkg = load_plugin()
    pkg.register(world.ctx, home=world.home, background=False)
    setup, handler = world.ctx.cli["fabric"]
    parser = argparse.ArgumentParser()
    setup(parser)
    code = handler(parser.parse_args(list(argv)))
    return code, json.loads(capsys.readouterr().out)


def test_cli_status_run_verify_and_idempotent_second_run(world, capsys, monkeypatch):
    monkeypatch.setattr(sub("runtime").Fabric, "_default_mem0", lambda self, settings: world.mem0)
    world.make_db([("s1", "desktop")], conversation(5))
    code, out = run_cli(world, capsys, "status")
    assert code == 0 and out["ok"] and out["vault_dir_exists"] and "api_key" not in json.dumps(out)
    code, out = run_cli(world, capsys, "run", "s1", "--tag", "fabric-plugin-test")
    assert code == 0 and out["status"] == "done"
    code, out = run_cli(world, capsys, "run", "s1")
    assert out["status"] == "nothing_new"
    code, out = run_cli(world, capsys, "verify", "fabric-plugin-decisions")
    assert len(out["notes"]) == 1 and len(out["mem0_hits"]) == 1
    code, out = run_cli(world, capsys, "run", "s1", "--dry-run")
    assert out["status"] == "nothing_new"


def test_cli_rejects_missing_targets(world, capsys):
    for action in ("run", "verify"):
        code, out = run_cli(world, capsys, action)
        assert code == 1 and out["ok"] is False


# ---- mem0 client -----------------------------------------------------------------------------

class Resp:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


def client(opener, **config):
    base = {"api_key": "KEY-NOT-PRINTED", "host": "https://mem0.example", "user_id": "owner"}
    return adapters.Mem0Client({**base, **config}, agent_id="hermesbot", opener=opener)


def test_mem0_add_posts_verbatim_facts_for_the_user_and_the_profile_agent():
    seen = {}

    def opener(request, timeout):
        seen.update(url=request.full_url, body=json.loads(request.data), key=request.headers["X-api-key"],
                    method=request.get_method())
        return Resp(b'{"results": []}')
    client(opener).add(["a fact"], metadata={"tag": "t"}, infer=False)
    assert seen["url"] == "https://mem0.example/memories" and seen["method"] == "POST"
    assert seen["body"] == {"messages": [{"role": "user", "content": "a fact"}], "user_id": "owner",
                            "agent_id": "hermesbot", "infer": False, "metadata": {"tag": "t"}}
    assert seen["key"] == "KEY-NOT-PRINTED"


def test_mem0_errors_never_carry_the_key_or_the_body():
    def http_error(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, "denied", {}, io.BytesIO(b"echo KEY-NOT-PRINTED"))

    def net_error(request, timeout):
        raise urllib.error.URLError("dns")
    for opener, expect in ((http_error, "http 401"), (net_error, "URLError")):
        with pytest.raises(adapters.Mem0Unavailable) as exc:
            client(opener).add(["x"], metadata={})
        assert str(exc.value) == expect and "KEY" not in str(exc.value)


def test_mem0_not_configured_is_unavailable_not_a_crash():
    c = client(lambda r, timeout: Resp(b"{}"), api_key="")
    assert c.ready is False
    with pytest.raises(adapters.Mem0Unavailable):
        c.add(["x"], metadata={})


def test_mem0_config_reads_env_then_file_without_returning_it_elsewhere(tmp_path):
    (tmp_path / "mem0.json").write_text(json.dumps({"base_url": "https://file.example", "api_key": "FILEKEY"}))
    config = adapters.load_mem0_config(tmp_path, environ={"MEM0_USER_ID": "owner", "MEM0_API_KEY": "ENVKEY"})
    assert config == {"api_key": "FILEKEY", "user_id": "owner", "host": "https://file.example"}
    assert adapters.load_mem0_config(tmp_path / "none", environ={}) == {"api_key": "", "user_id": "", "host": ""}


def test_mem0_search_returns_a_list_for_either_response_shape():
    assert client(lambda r, timeout: Resp(b'{"results": [{"id": "1"}]}')).search("q") == [{"id": "1"}]
    assert client(lambda r, timeout: Resp(b'[{"id": "2"}]')).search("q") == [{"id": "2"}]
    assert client(lambda r, timeout: Resp(b"null")).search("q") == []
