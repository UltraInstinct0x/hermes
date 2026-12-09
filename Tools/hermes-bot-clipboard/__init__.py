"""hermes-bot-clipboard: the clipboard_bridge tool.

Move a clipboard value between the owner's Mac and this box (the Oracle host the
Hermes Bot profile runs on).

Transport
---------
* Mac side - the cua-driver MCP server, reached over ssh as a JSON-RPC stdio
  client (initialize, then tools/call). Same ssh entry point the profile already
  uses for its ``mcp_servers.mac-cua`` entry:

    ssh -o BatchMode=yes -o StrictHostKeyChecking=no \
        "$CLIPBOARD_MAC_HOST" "$CLIPBOARD_MAC_DRIVER" mcp

* Box side - two routes, chosen at call time:
  1. ``xclip -selection clipboard`` with a DISPLAY/XAUTHORITY resolved from the
     profile's Bot Desktop env (``tools.bot_desktop.runtime`` published env, or
     the ``bot-desktop/env`` file) - preferred whenever a display exists;
  2. the box's OWN cua-driver (``~/.hermes/tools/cua-driver-*/``), spoken over
     the same JSON-RPC stdio MCP transport, when ``xclip`` reports it cannot
     open a display and the box cua-driver daemon is running. This is the same
     binary the profile's ``computer_use`` uses.

  ``start_display`` brings the on-demand Bot Desktop up the same way the app
  does (``tools.bot_desktop.runtime.start``, the call behind the Desktop pane's
  Start button and ``hermes computer-use screen start``).

Honesty rules (see README.md)
-----------------------------
* the clipboard CONTENT is never returned beyond a bounded, opt-in preview
  (``preview=true``, first 120 chars); ``status`` reports lengths only;
* every failure names the step that failed (ssh / initialize / tools/call /
  box-xclip / box-cua-driver);
* image/file needs a real absolute path on the machine the bytes live on, and
  the bytes are copied across with the same ssh transport before the remote
  ``clipboard_write`` is called - a path that only exists on one side is never
  passed to the other. On the box, image/file still need an X display: the box
  cua-driver fallback covers plain TEXT only (it cannot dump clipboard image
  bytes), so a display-less image/file move fails with the named step.
"""

from __future__ import annotations

import glob
import json
import os
import shlex
import shutil
import subprocess
import uuid
from typing import Any, Optional

_PREVIEW_CHARS = 120
_MCP_VERSION = "0.1.0"
_DEFAULT_DRIVER_SOCKET = "~/.cache/cua-driver/cua-driver.sock"
_STATUS_TIMEOUT_S = 8.0


# --- configuration -----------------------------------------------------------


def _cfg() -> dict[str, Any]:
    """Resolve the transport configuration from the environment each call.

    The Mac host and driver path have no default (set them from env.example); the rest mirror the box's own
    Bot Desktop layout. Tests inject a fake runner (``_run``) rather than a fake
    host.
    """
    return {
        "ssh": os.environ.get("CLIPBOARD_MAC_SSH", "ssh"),
        "host": os.environ.get("CLIPBOARD_MAC_HOST", ""),
        "driver": os.environ.get(
            "CLIPBOARD_MAC_DRIVER", ""
        ),
        "ssh_opts": shlex.split(
            os.environ.get(
                "CLIPBOARD_SSH_OPTS", "-o BatchMode=yes -o StrictHostKeyChecking=no"
            )
        ),
        "xclip": os.environ.get("CLIPBOARD_BOX_XCLIP", "xclip"),
        "selection": os.environ.get("CLIPBOARD_BOX_SELECTION", "clipboard"),
        "box_tmpdir": os.environ.get("CLIPBOARD_BOX_TMPDIR", "/tmp"),
        "mac_tmpdir": os.environ.get("CLIPBOARD_MAC_TMPDIR", "/tmp"),
        "timeout": float(os.environ.get("CLIPBOARD_TIMEOUT_S", "30")),
        # Box-side environment / driver discovery (all optional overrides).
        "box_env_file": os.environ.get("CLIPBOARD_BOX_ENV") or None,
        "box_driver": os.environ.get("CLIPBOARD_BOX_DRIVER") or None,
        "box_driver_socket": os.environ.get(
            "CLIPBOARD_BOX_DRIVER_SOCKET", _DEFAULT_DRIVER_SOCKET
        ),
        "box_driver_name": os.environ.get("CLIPBOARD_BOX_DRIVER_NAME", "cua-driver"),
        "hermes_bin": os.environ.get("CLIPBOARD_HERMES_BIN", "hermes"),
    }


# --- process seam ------------------------------------------------------------


class McpError(Exception):
    """A bridge failure that names the step that failed."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(message)
        self.step = step


def _run(
    argv: list[str],
    stdin_bytes: Optional[bytes] = None,
    timeout: float = 30.0,
    env: Optional[dict[str, str]] = None,
) -> tuple[int, bytes, str]:
    """Run one subprocess. The single injection seam for tests.

    Returns ``(returncode, stdout_bytes, stderr_text)``. ``env=None`` inherits the
    process environment.
    """
    proc = subprocess.run(
        argv,
        input=stdin_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr.decode("utf-8", "replace")


# --- JSON-RPC stdio MCP core (shared by the Mac ssh transport and the box driver) --


def _mcp_payload(tool: str, arguments: dict[str, Any]) -> bytes:
    frames = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "hermes-bot-clipboard", "version": _MCP_VERSION},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    ]
    return ("\n".join(json.dumps(f) for f in frames) + "\n").encode("utf-8")


def _parse_mcp_replies(out: bytes) -> dict[int, dict[str, Any]]:
    replies: dict[int, dict[str, Any]] = {}
    for line in out.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("id") in (1, 2):
            replies[obj["id"]] = obj
    return replies


def _content_text(result: dict[str, Any]) -> str:
    parts = []
    for chunk in result.get("content") or []:
        if isinstance(chunk, dict) and chunk.get("type") == "text":
            parts.append(chunk.get("text") or "")
    return "\n".join(p for p in parts if p)


def _result_structured(result: dict[str, Any]) -> dict[str, Any]:
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    return {"text": _content_text(result)}


# --- Mac side: cua-driver MCP over ssh ---------------------------------------


def _ssh_argv(cfg: dict[str, Any], remote_command: str) -> list[str]:
    return [cfg["ssh"], *cfg["ssh_opts"], cfg["host"], remote_command]


def _mac_tool_call(
    cfg: dict[str, Any], tool: str, arguments: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """Call one cua-driver MCP tool over ssh. Returns (structuredContent, notes).

    Raises ``McpError`` naming the failed step: ssh, initialize or tools/call.
    """
    argv = [cfg["ssh"], *cfg["ssh_opts"], cfg["host"], cfg["driver"], "mcp"]

    try:
        rc, out, err = _run(argv, _mcp_payload(tool, arguments), cfg["timeout"])
    except FileNotFoundError as exc:
        raise McpError("ssh", f"ssh binary not found ({cfg['ssh']}): {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise McpError(
            "ssh", f"ssh call to {cfg['host']} timed out after {cfg['timeout']}s"
        ) from exc

    notes: list[str] = []
    for line in err.splitlines():
        if "Warning" in line or "Permanently added" in line:
            notes.append(line.strip())

    replies = _parse_mcp_replies(out)
    detail = err.strip()
    if 1 not in replies:
        step = "ssh" if (rc == 255 or "ssh:" in detail.lower()) else "initialize"
        raise McpError(step, detail or f"no initialize reply (exit {rc})")
    if "error" in replies[1]:
        raise McpError("initialize", json.dumps(replies[1]["error"]))

    if 2 not in replies:
        raise McpError("tools/call", detail or f"no tools/call reply (exit {rc})")
    call = replies[2]
    if "error" in call:
        raise McpError("tools/call", json.dumps(call["error"]))
    result = call.get("result") or {}
    if result.get("isError"):
        raise McpError("tools/call", _content_text(result) or "tool reported isError")
    return _result_structured(result), notes


def _raise_if_mac_error(structured: dict[str, Any]) -> None:
    for key in ("refusal", "status", "code"):
        if structured.get(key):
            raise McpError("tools/call", f"Mac refused: {structured[key]}")
    if structured.get("supported") is False:
        raise McpError("tools/call", "Mac clipboard tool reported unsupported")


def _mac_read_file(cfg: dict[str, Any], path: str) -> bytes:
    """Read an absolute file path that lives on the Mac."""
    argv = _ssh_argv(cfg, "cat " + shlex.quote(path))
    try:
        rc, out, err = _run(argv, None, cfg["timeout"])
    except FileNotFoundError as exc:
        raise McpError("ssh", f"ssh binary not found ({cfg['ssh']}): {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise McpError("ssh", f"read of Mac file {path} timed out") from exc
    if rc != 0:
        raise McpError("ssh", f"read of Mac file {path} failed: {err.strip() or rc}")
    return out


def _mac_write_file(cfg: dict[str, Any], data: bytes, mac_path: str) -> None:
    """Copy bytes to an absolute path on the Mac over the same ssh transport."""
    argv = _ssh_argv(cfg, "cat > " + shlex.quote(mac_path))
    try:
        rc, _out, err = _run(argv, data, cfg["timeout"])
    except FileNotFoundError as exc:
        raise McpError("ssh", f"ssh binary not found ({cfg['ssh']}): {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise McpError("ssh", f"copy to Mac path {mac_path} timed out") from exc
    if rc != 0:
        raise McpError("ssh", f"copy to Mac path {mac_path} failed: {err.strip() or rc}")


# --- box environment: DISPLAY / XAUTHORITY -----------------------------------


def _bot_desktop_runtime() -> Any:
    """The profile's Bot Desktop runtime module, or None when not importable.

    This is the same module the Desktop pane's Start button and
    ``hermes computer-use screen start`` call, so reusing it is the supported
    path (never an invented one). Absent outside a hermes-agent process (tests).
    """
    try:
        from tools.bot_desktop import runtime  # type: ignore

        return runtime
    except Exception:
        return None


def _parse_env_file(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, sep, value = line.partition("=")
                if sep:
                    out[key.strip()] = value.strip()
    except OSError:
        return {}
    return out


def _box_env_file(cfg: dict[str, Any]) -> Optional[str]:
    """The Bot Desktop env file to source DISPLAY/XAUTHORITY from, or None.

    Explicit ``CLIPBOARD_BOX_ENV`` wins; otherwise the profile's published env
    (``$HERMES_HOME/bot-desktop/env``) then the default ``~/.hermes`` layout.
    """
    explicit = cfg.get("box_env_file")
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    candidates: list[str] = []
    hermes_home = os.environ.get("HERMES_HOME")
    if hermes_home:
        candidates.append(os.path.join(hermes_home, "bot-desktop", "env"))
    candidates.append(os.path.expanduser("~/.hermes/bot-desktop/env"))
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return None


def _box_display_env(cfg: dict[str, Any]) -> tuple[dict[str, str], Optional[str]]:
    """Environment for the box clipboard tools, plus the env-file path used.

    Order: the process env, then the profile's published Bot Desktop env (the
    authoritative source, the same ``published_env`` the browser/cua-driver env
    builders use), then the ``bot-desktop/env`` file (explicit or discovered).
    """
    env = dict(os.environ)
    rt = _bot_desktop_runtime()
    if rt is not None:
        try:
            published = rt.published_env() or {}
        except Exception:
            published = {}
        if published:
            env.update({str(k): str(v) for k, v in published.items()})
            env.pop("WAYLAND_DISPLAY", None)
    used = _box_env_file(cfg)
    if used:
        env.update(_parse_env_file(used))
    return env, used


def _display_live(display: Optional[str]) -> bool:
    """True when the local X server socket for ``display`` exists (best effort)."""
    if not display or not display.startswith(":"):
        return False
    number = display[1:].split(".")[0]
    if not number.isdigit():
        return False
    return os.path.exists(f"/tmp/.X11-unix/X{number}")


def _is_display_error(message: str) -> bool:
    low = (message or "").lower()
    return (
        "can't open display" in low
        or "cannot open display" in low
        or "unable to open display" in low
        or "display variable not set" in low
        or "no display" in low
    )


# --- box cua-driver (its own, the same binary computer_use uses) --------------


def _box_driver_cmd(cfg: dict[str, Any]) -> Optional[str]:
    """Discover the box's own cua-driver binary (never a hardcoded version)."""
    explicit = cfg.get("box_driver")
    if explicit:
        path = os.path.expanduser(explicit)
        return path if os.path.isfile(path) else None
    patterns = (
        os.path.expanduser("~/.hermes/tools/cua-driver-*/*/cua-driver"),
        os.path.expanduser("~/.hermes/tools/cua-driver-*/cua-driver"),
    )
    for pattern in patterns:
        for hit in sorted(glob.glob(pattern)):
            if os.path.isfile(hit) and os.access(hit, os.X_OK):
                return hit
    return shutil.which(cfg.get("box_driver_name") or "cua-driver")


def _box_child_env(cfg: dict[str, Any]) -> dict[str, str]:
    env, _ = _box_display_env(cfg)
    return env


def _box_driver_running(cfg: dict[str, Any], command: Optional[str] = None) -> Optional[bool]:
    """``cua-driver status`` -> True/False; None when the binary is absent."""
    command = command or _box_driver_cmd(cfg)
    if not command:
        return None
    try:
        rc, _out, err = _run(
            [command, "status"], None, _STATUS_TIMEOUT_S, env=_box_child_env(cfg)
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if rc == 0:
        return True
    detail = (err + " " + _out.decode("utf-8", "replace")).lower()
    if "daemon is not running" in detail:
        return False
    return False


def _box_driver_mcp_call(
    cfg: dict[str, Any],
    command: str,
    tool: str,
    arguments: dict[str, Any],
    env: dict[str, str],
) -> dict[str, Any]:
    """Call a cua-driver MCP tool over stdio (proxying to the running daemon).

    Raises ``McpError`` naming the failed step (box-cua-driver / tools/call).
    """
    argv = [command, "mcp"]
    sock = os.path.expanduser(cfg["box_driver_socket"])
    if os.path.exists(sock):
        argv += ["--socket", sock]
    try:
        rc, out, err = _run(argv, _mcp_payload(tool, arguments), cfg["timeout"], env=env)
    except FileNotFoundError as exc:
        raise McpError("box-cua-driver", f"box cua-driver not found ({command}): {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise McpError("box-cua-driver", f"box cua-driver timed out after {cfg['timeout']}s") from exc

    replies = _parse_mcp_replies(out)
    detail = err.strip()
    if 1 not in replies:
        raise McpError("box-cua-driver", detail or f"no initialize reply (exit {rc})")
    if "error" in replies[1]:
        raise McpError("box-cua-driver", json.dumps(replies[1]["error"]))
    if 2 not in replies:
        raise McpError("tools/call", detail or f"no tools/call reply (exit {rc})")
    call = replies[2]
    if "error" in call:
        raise McpError("tools/call", json.dumps(call["error"]))
    result = call.get("result") or {}
    if result.get("isError"):
        raise McpError("tools/call", _content_text(result) or "box cua-driver reported isError")
    return _result_structured(result)


def _box_driver_unavailable_reason(structured: dict[str, Any]) -> Optional[str]:
    if structured.get("supported") is False or structured.get("status") == "unavailable":
        code = structured.get("error_code")
        return f"clipboard unavailable via box cua-driver ({code})" if code else (
            "clipboard unavailable via box cua-driver"
        )
    for key in ("refusal", "error_code"):
        if structured.get(key):
            return f"box cua-driver refused: {structured[key]}"
    return None


def _box_driver_text_read(cfg: dict[str, Any]) -> tuple[bool, Optional[str], Optional[str]]:
    """Read box plain text via the box cua-driver. (attempted, text, error)."""
    command = _box_driver_cmd(cfg)
    if not command:
        return False, None, "no box cua-driver binary found"
    if _box_driver_running(cfg, command) is not True:
        return False, None, "box cua-driver daemon is not running (cua-driver status)"
    try:
        structured = _box_driver_mcp_call(
            cfg, command, "clipboard_read", {"include_text": True}, _box_child_env(cfg)
        )
    except McpError as exc:
        return True, None, f"step '{exc.step}': {exc}"
    reason = _box_driver_unavailable_reason(structured)
    if reason:
        return True, None, reason
    text = structured.get("text")
    if not isinstance(text, str) or text == "":
        return True, None, "box cua-driver: clipboard has no plain text"
    return True, text, None


def _box_driver_text_write(
    cfg: dict[str, Any], text: str
) -> tuple[bool, Optional[str]]:
    """Write box plain text via the box cua-driver. (attempted, error)."""
    command = _box_driver_cmd(cfg)
    if not command:
        return False, "no box cua-driver binary found"
    if _box_driver_running(cfg, command) is not True:
        return False, "box cua-driver daemon is not running (cua-driver status)"
    try:
        structured = _box_driver_mcp_call(
            cfg, command, "clipboard_write", {"text": text}, _box_child_env(cfg)
        )
    except McpError as exc:
        return True, f"step '{exc.step}': {exc}"
    reason = _box_driver_unavailable_reason(structured)
    if reason:
        return True, reason
    return True, None


# --- box side: xclip with the resolved display, then the box cua-driver -------


def _box_xclip_argv(cfg: dict[str, Any], *extra: str) -> list[str]:
    return [cfg["xclip"], "-selection", cfg["selection"], *extra]


def _write_wait(cfg: dict[str, Any]) -> float:
    """xclip -i never exits (it owns the selection), so give a write a short leash."""
    return max(3.0, min(float(cfg["timeout"]), 6.0))


def _box_read_text(cfg: dict[str, Any]) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Read box plain text. ``(text, error, via)`` where via is xclip/cua-driver."""
    env, _file = _box_display_env(cfg)
    rc, out, err = _run(_box_xclip_argv(cfg, "-o"), None, cfg["timeout"], env=env)
    if rc == 0:
        return out.decode("utf-8", "replace"), None, "xclip"
    message = err.strip() or f"xclip exit {rc} (no text on the box clipboard?)"
    if _is_display_error(message):
        attempted, text, driver_err = _box_driver_text_read(cfg)
        if attempted and driver_err is None:
            return text, None, "cua-driver"
        return None, (
            f"xclip could not open a display ({message}); box cua-driver fallback: "
            + (driver_err or "not running")
        ), None
    return None, message, "xclip"


def _box_write_text(cfg: dict[str, Any], text: str) -> tuple[Optional[str], Optional[str]]:
    """Write box plain text. ``(error, via)``; via is xclip/cua-driver."""
    env, _file = _box_display_env(cfg)
    try:
        rc, _out, err = _run(
            _box_xclip_argv(cfg, "-i"), text.encode("utf-8"), _write_wait(cfg), env=env
        )
    except subprocess.TimeoutExpired:
        # xclip forks, keeps running as the selection owner, and holds our stdout
        # pipe open, so _run blocks until its timeout even though the write landed.
        return None, "xclip"
    if rc == 0:
        return None, "xclip"
    message = err.strip() or f"xclip exit {rc}"
    if _is_display_error(message):
        attempted, driver_err = _box_driver_text_write(cfg, text)
        if attempted and driver_err is None:
            return None, "cua-driver"
        return (
            f"xclip could not open a display ({message}); box cua-driver fallback: "
            + (driver_err or "not running")
        ), None
    return message, "xclip"


def _box_display_error_or_none(cfg: dict[str, Any], err: str) -> Optional[str]:
    """For image/file (text fallback unavailable): a display error gets a hint."""
    if _is_display_error(err):
        return (
            f"{err} (image/file need an X display; run action=start_display or "
            "start the Bot Desktop from the app, then retry)"
        )
    return None


def _box_dump_image(cfg: dict[str, Any], dest: str) -> Optional[str]:
    env, _file = _box_display_env(cfg)
    rc, out, err = _run(
        _box_xclip_argv(cfg, "-t", "image/png", "-o"), None, cfg["timeout"], env=env
    )
    if rc != 0 or not out:
        base = err.strip() or "box clipboard has no image/png"
        return _box_display_error_or_none(cfg, base) or base
    with open(dest, "wb") as fh:
        fh.write(out)
    return None


def _box_set_image(cfg: dict[str, Any], data: bytes) -> Optional[str]:
    env, _file = _box_display_env(cfg)
    try:
        rc, _out, err = _run(
            _box_xclip_argv(cfg, "-t", "image/png", "-i"), data, _write_wait(cfg), env=env
        )
    except subprocess.TimeoutExpired:
        return None
    if rc != 0:
        base = err.strip() or f"xclip exit {rc}"
        return _box_display_error_or_none(cfg, base) or base
    return None


def _box_set_file_url(cfg: dict[str, Any], box_path: str) -> Optional[str]:
    env, _file = _box_display_env(cfg)
    try:
        rc, _out, err = _run(
            _box_xclip_argv(cfg, "-t", "text/uri-list", "-i"),
            ("file://" + box_path).encode("utf-8"),
            _write_wait(cfg),
            env=env,
        )
    except subprocess.TimeoutExpired:
        return None
    if rc != 0:
        base = err.strip() or f"xclip exit {rc}"
        return _box_display_error_or_none(cfg, base) or base
    return None


# --- handlers ----------------------------------------------------------------


def _do_status(cfg: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"direction": "status", "reachable": False}
    try:
        structured, notes = _mac_tool_call(
            cfg, "clipboard_read", {"include_text": True}
        )
        out["reachable"] = bool(structured.get("supported"))
        out["mac_types"] = list(structured.get("types") or [])
        text = structured.get("text")
        out["mac_text_chars"] = len(text) if isinstance(text, str) else 0
        if notes:
            out["notes"] = notes
        if any(structured.get(k) for k in ("refusal", "status", "code")):
            out["mac_error"] = str(
                structured.get("refusal")
                or structured.get("status")
                or structured.get("code")
            )
    except McpError as exc:
        out["mac_error"] = f"step '{exc.step}': {exc}"

    # Box environment: display, env file and the box's own cua-driver.
    env, env_file = _box_display_env(cfg)
    display = env.get("DISPLAY")
    out["box_display"] = display or None
    out["box_display_live"] = _display_live(display)
    out["box_env_file"] = env_file
    driver_cmd = _box_driver_cmd(cfg)
    out["box_driver_path"] = driver_cmd
    out["box_driver_running"] = _box_driver_running(cfg, driver_cmd)

    box_text, box_err, box_via = _box_read_text(cfg)
    out["box_text_chars"] = len(box_text) if isinstance(box_text, str) else 0
    out["box_clipboard_via"] = box_via
    if box_err:
        out["box_error"] = box_err
    return out


def _start_display(cfg: dict[str, Any]) -> dict[str, Any]:
    """Start the on-demand Bot Desktop the way the app does.

    Preferred path is ``tools.bot_desktop.runtime.start()`` in-process - the exact
    call behind the Desktop pane's Start button and ``hermes computer-use screen
    start``. If that module is unavailable, the same command is run through the
    hermes CLI. If neither path exists, a clear error names what is missing.
    """
    out: dict[str, Any] = {"action": "start_display", "ok": False}
    runtime = _bot_desktop_runtime()
    if runtime is not None and hasattr(runtime, "start"):
        try:
            status = runtime.start()
        except Exception as exc:  # RuntimeError from missing packages / unsupported host
            out["error"] = f"tools.bot_desktop.runtime.start failed: {exc}"
            out["started_via"] = "tools.bot_desktop.runtime.start"
            return out
        out["started_via"] = "tools.bot_desktop.runtime.start"
        for key in ("display", "geometry", "pid", "socket", "profile"):
            value = getattr(status, key, None)
            if value is not None:
                out[key] = value
    else:
        argv = [cfg["hermes_bin"], "computer-use", "screen", "start"]
        try:
            rc, stdout, err = _run(argv, None, cfg["timeout"])
        except FileNotFoundError as exc:
            out["error"] = (
                "no supported start path: tools.bot_desktop.runtime is not importable and "
                f"the hermes CLI ({cfg['hermes_bin']}) was not found ({exc})"
            )
            return out
        except subprocess.TimeoutExpired:
            out["started_via"] = "hermes computer-use screen start"
            out["error"] = f"`hermes computer-use screen start` timed out after {cfg['timeout']}s"
            return out
        out["started_via"] = "hermes computer-use screen start"
        if rc != 0:
            stdout_text = stdout.decode("utf-8", "replace").strip()
            out["error"] = (
                f"`hermes computer-use screen start` exited {rc}: "
                + (err.strip() or stdout_text or "no output")
            )
            return out
        out["cli_output"] = stdout.decode("utf-8", "replace").strip()

    # Re-resolve the environment now that the launcher may have published it.
    if "display" not in out:
        env, _file = _box_display_env(cfg)
        out["display"] = env.get("DISPLAY") or None
    out["display_live"] = _display_live(out.get("display"))
    out["ok"] = bool(out.get("display"))
    if not out["ok"]:
        out["note"] = (
            "the start command returned, but no DISPLAY was published yet; "
            "check the Bot Desktop launcher log or retry status"
        )
    return out


def _mac_to_box(
    cfg: dict[str, Any], kind: str, path: Optional[str], preview: bool
) -> Any:
    if kind == "text":
        structured, notes = _mac_tool_call(
            cfg, "clipboard_read", {"include_text": True}
        )
        _raise_if_mac_error(structured)
        text = structured.get("text")
        if not isinstance(text, str) or text == "":
            raise McpError(
                "tools/call",
                "Mac clipboard has no plain text (types: "
                + ", ".join(structured.get("types") or []) + ")",
            )
        werr, via = _box_write_text(cfg, text)
        if werr:
            raise McpError("box-clipboard", f"write to box clipboard failed: {werr}")
        result: dict[str, Any] = {
            "ok": True,
            "direction": "mac_to_box",
            "kind": "text",
            "chars": len(text),
            "written_via": via,
            "mac_types": list(structured.get("types") or []),
        }
        if preview:
            result["preview"] = text[:_PREVIEW_CHARS]
        if notes:
            result["notes"] = notes
        return result

    if not path:
        raise McpError(
            "tools/call", "path is required for kind image/file with direction mac_to_box"
        )
    data = _mac_read_file(cfg, path)
    if not data:
        raise McpError("tools/call", f"Mac file is empty: {path}")

    if kind == "image":
        werr = _box_set_image(cfg, data)
    else:
        box_path = os.path.join(
            cfg["box_tmpdir"], "hermes-clipboard-" + uuid.uuid4().hex
        )
        with open(box_path, "wb") as fh:
            fh.write(data)
        werr = _box_set_file_url(cfg, box_path)
    if werr:
        raise McpError("box-clipboard", f"write to box clipboard failed ({kind}): {werr}")
    return {
        "ok": True,
        "direction": "mac_to_box",
        "kind": kind,
        "bytes": len(data),
        "written_via": "xclip",
        "note": "Mac file bytes copied to the box before the box clipboard was set.",
    }


def _box_to_mac(
    cfg: dict[str, Any], kind: str, path: Optional[str], preview: bool
) -> Any:
    if kind == "text":
        text, err, via = _box_read_text(cfg)
        if err:
            raise McpError("box-clipboard", f"read of box clipboard failed: {err}")
        if not text:
            raise McpError("box-clipboard", "box clipboard has no plain text")
        structured, notes = _mac_tool_call(cfg, "clipboard_write", {"text": text})
        _raise_if_mac_error(structured)
        result: dict[str, Any] = {
            "ok": True,
            "direction": "box_to_mac",
            "kind": "text",
            "chars": len(text),
            "read_via": via,
            "written_type": structured.get("written_type"),
            "mac_types": list(structured.get("types") or []),
        }
        if preview:
            result["preview"] = text[:_PREVIEW_CHARS]
        if notes:
            result["notes"] = notes
        return result

    box_src = path
    if kind == "image" and not box_src:
        box_src = os.path.join(
            cfg["box_tmpdir"], "hermes-clipboard-" + uuid.uuid4().hex + ".png"
        )
        err = _box_dump_image(cfg, box_src)
        if err:
            raise McpError("box-clipboard", f"dump of box clipboard image failed: {err}")
    if not box_src:
        raise McpError(
            "tools/call", "path is required for kind file with direction box_to_mac"
        )
    if not os.path.isfile(box_src):
        raise McpError("tools/call", f"box source file not found: {box_src}")
    with open(box_src, "rb") as fh:
        data = fh.read()
    if not data:
        raise McpError("tools/call", f"box source file is empty: {box_src}")

    suffix = os.path.splitext(box_src)[1] or (".png" if kind == "image" else "")
    mac_path = os.path.join(
        cfg["mac_tmpdir"], "hermes-clipboard-" + uuid.uuid4().hex + suffix
    )
    _mac_write_file(cfg, data, mac_path)
    arguments = {"image_path": mac_path} if kind == "image" else {"file_path": mac_path}
    structured, notes = _mac_tool_call(cfg, "clipboard_write", arguments)
    _raise_if_mac_error(structured)
    result = {
        "ok": True,
        "direction": "box_to_mac",
        "kind": kind,
        "bytes": len(data),
        "note": "box bytes copied to the Mac before clipboard_write was called.",
        "written_type": structured.get("written_type"),
        "mac_types": list(structured.get("types") or []),
    }
    if notes:
        result["notes"] = notes
    return result


def _as_text(value: Any) -> Any:
    """Hermes tool handlers must return a string result, not a dict."""
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return value


def _handler(args: Any, **_kw: Any) -> Any:
    from tools.registry import tool_error

    if not isinstance(args, dict):
        return tool_error("clipboard_bridge expects an object argument")
    cfg = _cfg()
    action = str(args.get("action", "sync") or "sync").strip()
    direction = str(args.get("direction", "") or "").strip()
    kind = str(args.get("kind", "text") or "text").strip()
    preview = bool(args.get("preview", False))
    path = args.get("path") or None

    if action not in ("sync", "status", "start_display"):
        return tool_error("action must be one of sync, status, start_display")

    try:
        if action == "start_display":
            return _as_text(_start_display(cfg))
        if action == "status" or direction == "status":
            return _as_text(_do_status(cfg))

        if direction not in ("mac_to_box", "box_to_mac"):
            return tool_error(
                "direction must be one of mac_to_box, box_to_mac, status "
                "(required when action=sync)"
            )
        if kind not in ("text", "image", "file"):
            return tool_error("kind must be one of text, image, file")
        if path is not None and not isinstance(path, str):
            return tool_error("path must be a string")

        if direction == "mac_to_box":
            return _as_text(_mac_to_box(cfg, kind, path, preview))
        return _as_text(_box_to_mac(cfg, kind, path, preview))
    except McpError as exc:
        return tool_error(f"clipboard_bridge failed at step '{exc.step}': {exc}")
    except OSError as exc:
        return tool_error(f"clipboard_bridge local error: {exc}")


# --- registration ------------------------------------------------------------


def register(ctx: Any) -> None:
    schema = {
        "name": "clipboard_bridge",
        "description": (
            "Move a clipboard value between the owner's Mac and this box. "
            "action=sync (default) moves a value: direction=mac_to_box reads the "
            "Mac clipboard (over ssh + cua-driver) and sets the box clipboard; "
            "direction=box_to_mac reads the box clipboard and sets the Mac "
            "clipboard. On the box, xclip is used when a DISPLAY is available and "
            "the box's own cua-driver (MCP over stdio) when xclip reports no "
            "display. action=status reports reachability, the box display, the box "
            "cua-driver and lengths only - never content. action=start_display "
            "starts the on-demand Bot Desktop the same way the app does "
            "(tools.bot_desktop.runtime.start / `hermes computer-use screen start`). "
            "kind=text moves plain text. kind=image/file needs an absolute path on "
            "the machine the bytes live on (mac_to_box: a Mac path; box_to_mac: a "
            "box path, optional for image where the box clipboard is dumped to a "
            "temp PNG); the bytes are copied across over the same ssh transport and "
            "then the remote clipboard_write is called. Content is never returned "
            "except the first 120 chars when preview=true. Failures name the step "
            "(ssh/initialize/tools/call/box-clipboard/box-cua-driver)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["sync", "status", "start_display"],
                    "default": "sync",
                    "description": (
                        "sync (default) moves a clipboard value in the given "
                        "direction; status reports the environment without moving "
                        "anything; start_display starts this profile's on-demand Bot "
                        "Desktop."
                    ),
                },
                "direction": {
                    "type": "string",
                    "enum": ["mac_to_box", "box_to_mac", "status"],
                    "description": (
                        "Which way to move the clipboard value, or status. Required "
                        "when action=sync (action=status / action=start_display do "
                        "not need it)."
                    ),
                },
                "kind": {
                    "type": "string",
                    "enum": ["text", "image", "file"],
                    "default": "text",
                    "description": "Clipboard type to move. Default text.",
                },
                "path": {
                    "type": "string",
                    "description": (
                        "Absolute path on the machine the bytes live on. Required for "
                        "image/file with mac_to_box (a Mac path); for box_to_mac it is a "
                        "box path and is optional for image (the box clipboard is dumped "
                        "to a temp PNG)."
                    ),
                },
                "preview": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "For text only: include the first 120 chars of the moved text in "
                        "the result. Default false; content is never returned otherwise."
                    ),
                },
            },
            "required": [],
        },
    }
    ctx.register_tool(
        name="clipboard_bridge",
        toolset="desktop_ui",
        schema=schema,
        handler=_handler,
        emoji="\U0001F4CB",
    )
