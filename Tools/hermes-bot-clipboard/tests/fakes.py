"""Fake subprocess seam for the clipboard_bridge tests.

Everything the plugin shells out to - the ssh MCP server, ``xclip``, the box's own
cua-driver (status + MCP-over-stdio) and the ssh file transfers - is served here.
No network, no ssh, no real clipboard.
"""

from __future__ import annotations

import json
from typing import Any, Optional


def _mcp_lines(init: bool, call: Optional[dict[str, Any]], call_error: bool) -> bytes:
    out = []
    if init:
        out.append(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"serverInfo": {"name": "cua-driver", "version": "fake"}},
            }
        )
    if call is not None:
        if call_error:
            out.append({"jsonrpc": "2.0", "id": 2, "error": {"code": -32000, "message": "boom"}})
        else:
            out.append(
                {"jsonrpc": "2.0", "id": 2, "result": {"structuredContent": call}}
            )
    return ("\n".join(json.dumps(o) for o in out) + ("\n" if out else "")).encode("utf-8")


class FakeRunner:
    """Callable matching ``hermes_bot_clipboard._run(argv, stdin_bytes, timeout, env)``."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], Optional[bytes]]] = []
        self.envs: list[Optional[dict[str, str]]] = []
        # Mac clipboard_read / clipboard_write structuredContent.
        self.mac_read: dict[str, Any] = {
            "supported": True,
            "types": ["public.utf8-plain-text"],
            "text": None,
            "privacy_sensitive": True,
            "content_redacted_from_telemetry": True,
        }
        self.mac_write: dict[str, Any] = {
            "supported": True,
            "written_type": "public.utf8-plain-text",
            "types": ["public.utf8-plain-text"],
            "privacy_sensitive": True,
            "content_redacted_from_telemetry": True,
        }
        # Box side: xclip.
        self.box_text: Optional[str] = None
        self.box_write_rc = 0
        self.box_read_rc = 0
        self.box_no_display = False  # simulate xclip "Can't open display"
        self.box_written = []  # bytes written to xclip -i
        self.box_image_bytes: Optional[bytes] = b"\x89PNG-fake"
        # Mac file transfer.
        self.mac_file_bytes = b"MAC-FILE-BYTES"
        self.mac_written: dict[str, bytes] = {}
        # MCP breakage switches.
        self.mcp_rc = 0
        self.mcp_stderr = ""
        self.mcp_missing_init = False
        self.mcp_missing_call = False
        self.mcp_init_error = False
        self.mcp_call_error = False
        # Box's own cua-driver.
        self.box_driver_running = False
        self.box_driver_read: dict[str, Any] = {
            "supported": True,
            "types": ["text/plain"],
            "text": None,
            "content_redacted_from_telemetry": True,
        }
        self.box_driver_write: dict[str, Any] = {
            "supported": True,
            "written_type": "text/plain",
            "types": ["text/plain"],
            "content_redacted_from_telemetry": True,
        }
        self.box_driver_call_error = False
        self.box_driver_written: list[str] = []
        # hermes CLI `computer-use screen start` fallback.
        self.screen_start_rc = 0
        self.screen_start_out = b"Bot Desktop [test]: running on DISPLAY :30 (1280x800)\n"
        self.screen_start_err = ""

    # -- dispatch -------------------------------------------------------------
    def __call__(
        self,
        argv: list[str],
        stdin_bytes: Optional[bytes] = None,
        timeout: float = 30.0,
        env: Optional[dict[str, str]] = None,
    ) -> tuple[int, bytes, str]:
        self.calls.append((list(argv), stdin_bytes))
        self.envs.append(dict(env) if env is not None else None)
        if argv[0] == "xclip":
            return self._xclip(argv, stdin_bytes)
        if argv[0] == "ssh" and argv[-1] == "mcp":
            return self._mcp(stdin_bytes)
        if argv[0] == "ssh":
            return self._ssh_file(argv, stdin_bytes)
        if "computer-use" in argv:
            return self._screen_start()
        # Everything else is the box's own cua-driver.
        if "mcp" in argv:
            return self._box_driver_mcp(argv, stdin_bytes)
        if "status" in argv:
            return self._box_driver_status()
        return 1, b"", "unsupported box cua-driver invocation"

    def _xclip(self, argv: list[str], stdin_bytes: Optional[bytes]) -> tuple[int, bytes, str]:
        if self.box_no_display:
            return 1, b"", "Error: Can't open display: "
        if "-o" in argv:
            if "image/png" in argv:
                if self.box_image_bytes is None:
                    return 1, b"", "no image/png on the box clipboard"
                return 0, self.box_image_bytes, ""
            if self.box_read_rc != 0 or self.box_text is None:
                return 1, b"", "no text on the box clipboard"
            return 0, self.box_text.encode("utf-8"), ""
        if "-i" in argv:
            self.box_written.append(stdin_bytes or b"")
            if self.box_write_rc != 0:
                return self.box_write_rc, b"", "xclip write failed"
            return 0, b"", ""
        return 1, b"", "unsupported xclip invocation"

    def _mcp(self, stdin_bytes: Optional[bytes]) -> tuple[int, bytes, str]:
        if self.mcp_rc != 0:
            return self.mcp_rc, b"", self.mcp_stderr
        tool = ""
        for line in (stdin_bytes or b"").decode("utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("method") == "tools/call":
                tool = obj["params"]["name"]
        if tool == "clipboard_read":
            payload = dict(self.mac_read)
        elif tool == "clipboard_write":
            payload = None if self.mcp_missing_call else dict(self.mac_write)
        else:
            payload = {"refusal": "unknown tool " + tool}
        call = None if self.mcp_missing_call else payload
        out = _mcp_lines(
            init=not self.mcp_missing_init and not self.mcp_init_error,
            call=call,
            call_error=self.mcp_call_error,
        )
        if self.mcp_init_error:
            out = json.dumps(
                {"jsonrpc": "2.0", "id": 1, "error": {"code": -32000, "message": "init boom"}}
            ).encode("utf-8") + b"\n"
        return 0, out, self.mcp_stderr

    def _ssh_file(
        self, argv: list[str], stdin_bytes: Optional[bytes]
    ) -> tuple[int, bytes, str]:
        remote = argv[-1]
        if remote.startswith("cat > "):
            path = remote[len("cat > "):]
            self.mac_written[path] = stdin_bytes or b""
            return 0, b"", ""
        if remote.startswith("cat "):
            return 0, self.mac_file_bytes, ""
        return 1, b"", "unexpected ssh command"

    # -- box cua-driver -------------------------------------------------------
    def _screen_start(self) -> tuple[int, bytes, str]:
        return self.screen_start_rc, self.screen_start_out, self.screen_start_err

    def _box_driver_status(self) -> tuple[int, bytes, str]:
        if self.box_driver_running:
            return 0, b"Cua Driver daemon is running\n", ""
        return 1, b"", "Cua Driver daemon is not running"

    def _box_driver_mcp(
        self, argv: list[str], stdin_bytes: Optional[bytes]
    ) -> tuple[int, bytes, str]:
        tool = ""
        arguments: dict[str, Any] = {}
        for line in (stdin_bytes or b"").decode("utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if obj.get("method") == "tools/call":
                tool = obj["params"]["name"]
                arguments = obj["params"].get("arguments") or {}
        if tool == "clipboard_read":
            payload = dict(self.box_driver_read)
        elif tool == "clipboard_write":
            self.box_driver_written.append(str(arguments.get("text")))
            payload = dict(self.box_driver_write)
        else:
            payload = {"refusal": "unknown box tool " + tool}
        out = _mcp_lines(init=True, call=payload, call_error=self.box_driver_call_error)
        return 0, out, ""

    # -- helpers --------------------------------------------------------------
    def ssh_mcp_argv(self) -> list[str]:
        for argv, _stdin in self.calls:
            if argv[-1] == "mcp" and argv[0] == "ssh":
                return argv
        raise AssertionError("no MCP call recorded")
