"""clipboard_bridge behaviour against a fully faked subprocess seam."""

from __future__ import annotations

import json
import types

import conftest  # noqa: F401
import pytest
from conftest import load_plugin
from fakes import FakeRunner


@pytest.fixture()
def plugin():
    return load_plugin()


@pytest.fixture()
def runner(plugin, monkeypatch, tmp_path):
    fake = FakeRunner()
    monkeypatch.setattr(plugin, "_run", fake)
    monkeypatch.setenv("CLIPBOARD_BOX_TMPDIR", str(tmp_path))
    monkeypatch.setenv("CLIPBOARD_MAC_TMPDIR", str(tmp_path))
    return fake


def call(plugin, **args):
    """Hermes tool handlers must return a string (JSON for structured results)."""
    result = plugin._handler(args)
    if isinstance(result, str) and result.startswith("{"):
        return json.loads(result)
    return result


def is_error(result):
    return isinstance(result, str) and result.startswith("ERROR:")


def mcp_call_args(runner, tool):
    """Return the arguments dict of the last tools/call for ``tool``."""
    found = None
    for argv, stdin in runner.calls:
        if not argv or argv[-1] != "mcp":
            continue
        for line in (stdin or b"").decode("utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if obj.get("method") == "tools/call" and obj["params"]["name"] == tool:
                found = obj["params"]["arguments"]
    return found


# -- argument validation ------------------------------------------------------


def test_bad_direction(plugin, runner):
    assert is_error(call(plugin, direction="sideways"))


def test_bad_kind(plugin, runner):
    assert is_error(call(plugin, direction="mac_to_box", kind="gif"))


# -- mac_to_box text ----------------------------------------------------------


def test_mac_to_box_text_sets_box_and_hides_content(plugin, runner):
    runner.mac_read["text"] = "hello from the mac"
    result = call(plugin, direction="mac_to_box")
    assert result["ok"] is True
    assert result["kind"] == "text"
    assert result["chars"] == len("hello from the mac")
    assert "preview" not in result
    assert "hello" not in json.dumps(result)
    assert runner.box_written[-1] == b"hello from the mac"


def test_mac_to_box_text_preview_when_asked(plugin, runner):
    runner.mac_read["text"] = "x" * 300
    result = call(plugin, direction="mac_to_box", preview=True)
    assert result["preview"] == "x" * 120


def test_mac_to_box_text_without_mac_text_is_error(plugin, runner):
    runner.mac_read["text"] = None
    result = call(plugin, direction="mac_to_box")
    assert is_error(result) and "no plain text" in result


# -- box_to_mac text ----------------------------------------------------------


def test_box_to_mac_text_writes_mac_clipboard(plugin, runner):
    runner.box_text = "hello from the box"
    result = call(plugin, direction="box_to_mac")
    assert result["ok"] is True
    assert result["chars"] == len("hello from the box")
    assert mcp_call_args(runner, "clipboard_write") == {"text": "hello from the box"}
    assert "hello from the box" not in json.dumps(result)


def test_box_to_mac_text_empty_is_error(plugin, runner):
    runner.box_text = None
    result = call(plugin, direction="box_to_mac")
    assert is_error(result)


# -- status -------------------------------------------------------------------


def test_status_reports_lengths_not_content(plugin, runner):
    runner.mac_read["text"] = "macsecret"
    runner.mac_read["types"] = ["public.utf8-plain-text"]
    runner.box_text = "boxsecret"
    result = call(plugin, direction="status")
    assert result["reachable"] is True
    assert result["mac_text_chars"] == len("macsecret")
    assert result["box_text_chars"] == len("boxsecret")
    assert result["mac_types"] == ["public.utf8-plain-text"]
    assert "macsecret" not in json.dumps(result)
    assert "boxsecret" not in json.dumps(result)


def test_status_unreachable_when_ssh_fails(plugin, runner):
    runner.mcp_rc = 255
    runner.mcp_stderr = "ssh: connect to host 192.0.2.10 port 22: Connection refused"
    result = call(plugin, direction="status")
    assert result["reachable"] is False
    assert "ssh" in result["mac_error"]


# -- fail-closed step naming --------------------------------------------------


def test_ssh_failure_names_ssh_step(plugin, runner):
    runner.mcp_rc = 255
    runner.mcp_stderr = "ssh: connect to host 192.0.2.10 port 22: No route to host"
    result = call(plugin, direction="mac_to_box")
    assert is_error(result) and "step 'ssh'" in result


def test_missing_initialize_names_initialize_step(plugin, runner):
    runner.mcp_missing_init = True
    runner.mac_read["text"] = "hi"
    result = call(plugin, direction="mac_to_box")
    assert is_error(result) and "step 'initialize'" in result


def test_missing_tools_call_reply_names_toolscall_step(plugin, runner):
    runner.mcp_missing_call = True
    runner.mac_read["text"] = "hi"
    result = call(plugin, direction="mac_to_box")
    assert is_error(result) and "step 'tools/call'" in result


def test_tools_call_error_names_toolscall_step(plugin, runner):
    runner.mcp_call_error = True
    runner.mac_read["text"] = "hi"
    result = call(plugin, direction="mac_to_box")
    assert is_error(result) and "step 'tools/call'" in result


def test_mac_refusal_surfaced(plugin, runner):
    runner.box_text = "hi"
    runner.mac_write = {"refusal": "clipboard_write unsupported"}
    result = call(plugin, direction="box_to_mac")
    assert is_error(result) and "step 'tools/call'" in result
    assert "unsupported" in result


def test_host_key_warning_surfaced_as_note(plugin, runner):
    runner.mcp_stderr = "Warning: Permanently added '192.0.2.10' to the list of known hosts."
    runner.mac_read["text"] = "hi"
    result = call(plugin, direction="mac_to_box")
    assert result["ok"] is True
    assert any("Permanently added" in n for n in result.get("notes", []))


# -- ssh argv matches the profile entry ---------------------------------------


def test_ssh_argv_matches_profile_mcp_entry(plugin, runner, monkeypatch):
    monkeypatch.setenv("CLIPBOARD_MAC_HOST", "owner@192.0.2.10")
    monkeypatch.setenv("CLIPBOARD_MAC_DRIVER", "/Users/owner/.local/bin/cua-driver")
    runner.mac_read["text"] = "hi"
    call(plugin, direction="mac_to_box")
    assert runner.ssh_mcp_argv() == [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=no",
        "owner@192.0.2.10",
        "/Users/owner/.local/bin/cua-driver",
        "mcp",
    ]


# -- image / file -------------------------------------------------------------


def test_mac_to_box_image_requires_path(plugin, runner):
    result = call(plugin, direction="mac_to_box", kind="image")
    assert is_error(result) and "path is required" in result


def test_mac_to_box_image_copies_then_sets_box(plugin, runner):
    runner.mac_file_bytes = b"\x89PNG-mac-image"
    result = call(plugin, direction="mac_to_box", kind="image", path="/Users/x/pic.png")
    assert result["ok"] is True and result["bytes"] == len(b"\x89PNG-mac-image")
    # the Mac file was read over ssh, then written to the box clipboard as image/png
    assert any(argv[-1].startswith("cat ") and "pic.png" in argv[-1] for argv, _ in runner.calls)
    last = runner.calls[-1]
    assert last[0][0] == "xclip" and "image/png" in last[0] and "-i" in last[0]
    assert last[1] == b"\x89PNG-mac-image"


def test_box_to_mac_image_dumps_copies_and_writes(plugin, runner):
    runner.box_image_bytes = b"\x89PNG-box-image"
    result = call(plugin, direction="box_to_mac", kind="image")
    assert result["ok"] is True
    assert result["bytes"] == len(b"\x89PNG-box-image")
    # a Mac temp path was created and the same path handed to clipboard_write
    assert len(runner.mac_written) == 1
    mac_path, data = next(iter(runner.mac_written.items()))
    assert data == b"\x89PNG-box-image"
    assert mcp_call_args(runner, "clipboard_write") == {"image_path": mac_path}


def test_box_to_mac_image_without_png_is_error(plugin, runner):
    runner.box_image_bytes = None
    result = call(plugin, direction="box_to_mac", kind="image")
    assert is_error(result) and "image/png" in result


def test_box_to_mac_file_uses_path_and_file_url(plugin, runner, tmp_path):
    src = tmp_path / "report.pdf"
    src.write_bytes(b"%PDF-1.4 fake")
    result = call(plugin, direction="box_to_mac", kind="file", path=str(src))
    assert result["ok"] is True
    assert len(runner.mac_written) == 1
    mac_path, data = next(iter(runner.mac_written.items()))
    assert data == b"%PDF-1.4 fake"
    assert mcp_call_args(runner, "clipboard_write") == {"file_path": mac_path}


# -- action parameter (status / start_display) --------------------------------


def test_action_status_needs_no_direction(plugin, runner):
    runner.box_text = "abc"
    result = call(plugin, action="status")
    assert result["direction"] == "status"
    assert result["box_text_chars"] == 3


def test_bad_action_is_error(plugin, runner):
    assert is_error(call(plugin, action="frobnicate"))


def test_sync_without_direction_is_error(plugin, runner):
    assert is_error(call(plugin))


# -- box display env file -----------------------------------------------------


def test_status_reports_box_display_from_env_file(plugin, runner, monkeypatch, tmp_path):
    env_file = tmp_path / "env"
    env_file.write_text("DISPLAY=:99\nXAUTHORITY=/tmp/xauth\n", encoding="utf-8")
    monkeypatch.setenv("CLIPBOARD_BOX_ENV", str(env_file))
    runner.box_text = "hi"
    result = call(plugin, direction="status")
    assert result["box_display"] == ":99"
    assert result["box_env_file"] == str(env_file)
    assert result["box_text_chars"] == 2


def test_xclip_receives_the_resolved_display(plugin, runner, monkeypatch, tmp_path):
    env_file = tmp_path / "env"
    env_file.write_text("DISPLAY=:42\n", encoding="utf-8")
    monkeypatch.setenv("CLIPBOARD_BOX_ENV", str(env_file))
    runner.box_text = "box value"
    call(plugin, direction="box_to_mac")
    assert any((e or {}).get("DISPLAY") == ":42" for e in runner.envs)


# -- box cua-driver fallback (no X display) -----------------------------------


@pytest.fixture()
def driver(plugin, monkeypatch):
    monkeypatch.setattr(plugin, "_box_driver_cmd", lambda cfg: "/opt/fake/cua-driver")
    return "/opt/fake/cua-driver"


def test_box_to_mac_text_uses_box_driver_when_no_display(plugin, runner, driver):
    runner.box_no_display = True
    runner.box_driver_running = True
    runner.box_driver_read["text"] = "from box driver"
    result = call(plugin, direction="box_to_mac")
    assert result["ok"] is True
    assert result["read_via"] == "cua-driver"
    assert result["chars"] == len("from box driver")
    assert mcp_call_args(runner, "clipboard_write") == {"text": "from box driver"}
    assert "from box driver" not in json.dumps(result)


def test_mac_to_box_text_uses_box_driver_when_no_display(plugin, runner, driver):
    runner.box_no_display = True
    runner.box_driver_running = True
    runner.mac_read["text"] = "hello via driver"
    result = call(plugin, direction="mac_to_box")
    assert result["ok"] is True
    assert result["written_via"] == "cua-driver"
    assert runner.box_driver_written == ["hello via driver"]
    assert runner.box_written == []  # xclip never accepted a write


def test_box_driver_not_running_is_honest_error(plugin, runner, driver):
    runner.box_no_display = True
    runner.box_driver_running = False
    result = call(plugin, direction="box_to_mac")
    assert is_error(result)
    assert "box cua-driver" in result
    assert "not running" in result


def test_no_driver_found_is_honest_error(plugin, runner, monkeypatch):
    monkeypatch.setattr(plugin, "_box_driver_cmd", lambda cfg: None)
    runner.box_no_display = True
    result = call(plugin, direction="box_to_mac")
    assert is_error(result)
    assert "no box cua-driver binary found" in result


def test_box_driver_unavailable_is_surfaced(plugin, runner, driver):
    runner.box_no_display = True
    runner.box_driver_running = True
    runner.box_driver_read = {
        "supported": False,
        "status": "unavailable",
        "error_code": "clipboard_unavailable",
    }
    result = call(plugin, direction="box_to_mac")
    assert is_error(result)
    assert "clipboard_unavailable" in result


def test_empty_box_clipboard_does_not_fall_back(plugin, runner, driver):
    # xclip ran fine but the clipboard is genuinely empty: no cua-driver retry.
    runner.box_text = None
    runner.box_driver_running = True
    result = call(plugin, direction="box_to_mac")
    assert is_error(result)
    assert "no text on the box clipboard" in result


# -- status environment report ------------------------------------------------


def test_status_reports_display_driver_and_env_file(plugin, runner, monkeypatch, tmp_path):
    monkeypatch.setattr(plugin, "_box_driver_cmd", lambda cfg: "/opt/fake/cua-driver")
    runner.box_driver_running = True
    env_file = tmp_path / "env"
    env_file.write_text("DISPLAY=:20\n", encoding="utf-8")
    monkeypatch.setenv("CLIPBOARD_BOX_ENV", str(env_file))
    runner.box_text = "s"
    result = call(plugin, action="status")
    assert result["box_display"] == ":20"
    assert result["box_display_live"] is False  # /tmp/.X11-unix/X20 absent in the test host
    assert result["box_env_file"] == str(env_file)
    assert result["box_driver_path"] == "/opt/fake/cua-driver"
    assert result["box_driver_running"] is True
    assert result["box_clipboard_via"] == "xclip"


# -- start_display ------------------------------------------------------------


class _FakeRuntime:
    def __init__(self) -> None:
        self.started = False

    def start(self):
        self.started = True
        return types.SimpleNamespace(
            display=":42", geometry="1280x800", pid=1234, socket="/run/x.sock", profile="test"
        )

    def published_env(self):
        return {}


def test_start_display_reuses_the_runtime_path(plugin, runner, monkeypatch):
    fake = _FakeRuntime()
    monkeypatch.setattr(plugin, "_bot_desktop_runtime", lambda: fake)
    result = call(plugin, action="start_display")
    assert fake.started is True
    assert result["ok"] is True
    assert result["started_via"] == "tools.bot_desktop.runtime.start"
    assert result["display"] == ":42"


def test_start_display_surfaces_runtime_failure(plugin, runner, monkeypatch):
    class _Boom:
        def start(self):
            raise RuntimeError("Bot Desktop packages missing")

    monkeypatch.setattr(plugin, "_bot_desktop_runtime", lambda: _Boom())
    result = call(plugin, action="start_display")
    assert result["ok"] is False
    assert "packages missing" in result["error"]


def test_start_display_falls_back_to_cli(plugin, runner, monkeypatch):
    monkeypatch.setattr(plugin, "_bot_desktop_runtime", lambda: None)
    result = call(plugin, action="start_display")
    assert result["started_via"] == "hermes computer-use screen start"
    assert any("computer-use" in argv for argv, _ in runner.calls)
    assert result["cli_output"].startswith("Bot Desktop")


def test_start_display_cli_failure_surfaced(plugin, runner, monkeypatch):
    monkeypatch.setattr(plugin, "_bot_desktop_runtime", lambda: None)
    runner.screen_start_rc = 1
    runner.screen_start_err = "no supported package manager"
    result = call(plugin, action="start_display")
    assert result["ok"] is False
    assert "exited 1" in result["error"]


def test_start_display_without_any_path_names_what_is_missing(plugin, runner, monkeypatch):
    monkeypatch.setattr(plugin, "_bot_desktop_runtime", lambda: None)

    def _boom(argv, stdin_bytes=None, timeout=30.0, env=None):
        raise FileNotFoundError("hermes not found")

    monkeypatch.setattr(plugin, "_run", _boom)
    result = call(plugin, action="start_display")
    assert result["ok"] is False
    assert "no supported start path" in result["error"]


# -- image/file still need a display ------------------------------------------


def test_box_to_mac_image_without_display_names_the_step(plugin, runner, driver):
    runner.box_no_display = True
    runner.box_driver_running = True
    result = call(plugin, direction="box_to_mac", kind="image")
    assert is_error(result)
    assert "start_display" in result
