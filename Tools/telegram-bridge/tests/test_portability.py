"""Static scan (spec S09 R15): the plugin is profile-generic; nothing is hard-coded.

Reads every ``Tools/telegram-bridge/*.py`` (tests excluded) and fails on a literal profile
name, absolute home path, hostname, cloud host label, or a Telegram chat id.
"""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import re
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parents[1]

FORBIDDEN = {
    "profile name": re.compile(r"hermesbot|skynet|freeworker|poke-mac", re.I),
    "absolute home path": re.compile(r"/Users/|/home/\w|~/\.hermes|\.hermes/profiles"),
    "hostname": re.compile(r"\.ts\.net|\.local\b", re.I),
    "cloud host label": re.compile(r"\boracle\b|\bubuntu\b", re.I),
    "telegram chat id": re.compile(r"(?<![\w.])-?\d{6,}(?![\w.])"),
}


def _modules():
    return sorted(p for p in BRIDGE_DIR.glob("*.py"))


def test_no_hardcoded_identity():
    assert _modules(), "no modules found to scan"
    hits = []
    for path in _modules():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for label, pattern in FORBIDDEN.items():
                if pattern.search(line):
                    hits.append(f"{path.name}:{number} {label}: {line.strip()[:80]}")
    assert hits == []


def test_scan_actually_detects_a_violation():
    assert FORBIDDEN["telegram chat id"].search("owner = 123456789")
    assert FORBIDDEN["profile name"].search("agent:hermesbot:telegram")
    assert FORBIDDEN["absolute home path"].search("/Users/someone/.hermes")
    assert not FORBIDDEN["telegram chat id"].search("limit = 4096")
