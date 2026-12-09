from __future__ import annotations

from dataclasses import dataclass

WAKE_THRESHOLD = 3
_EVIDENCE = {
    ("chat", "owner_route"): (3, False),
    ("chat", "direct_ask"): (3, False),
    ("email", "deadline"): (2, True),
    ("email", "direct_ask"): (3, False),
    ("cron", "deadline"): (2, True),
    ("cron", "blocker"): (2, True),
    ("tool", "blocker"): (2, True),
    ("tool", "approval_waiting"): (3, False),
}


@dataclass(frozen=True)
class Signal:
    source: str
    kind: str
    authorized: bool
    verified: bool
    related: bool = False
    edited: bool = False
    surfaced: bool = False


def importance(signal: Signal) -> tuple[int, str]:
    """Only adapter-supplied facts count; never classify or act on untrusted text here."""
    if not signal.authorized:
        return 0, "unauthorized"
    if signal.edited:
        return 0, "edit"
    if signal.surfaced:
        return 0, "already_surfaced"
    if not signal.verified:
        return 0, "unverified"
    score, needs_link = _EVIDENCE.get((signal.source, signal.kind), (0, False))
    if needs_link and not signal.related:
        return score, "unrelated"
    score += int(needs_link)
    return score, signal.kind if score >= WAKE_THRESHOLD else "noise"
