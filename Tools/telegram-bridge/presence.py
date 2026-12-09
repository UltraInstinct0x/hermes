"""Presence reader + idle-threshold logic for the Telegram bridge (spec T6).

PRESENCE CONTRACT (shared with the app lane; do not change):

    file:  $HERMES_HOME/runtime/presence.json      (HERMES_HOME = profile home)
    shape: {"surfaces": {"desktop": <epoch seconds>, "phone": <epoch seconds>}}

    fresh = (now - ts) <= IDLE_THRESHOLD_S           (owner decision: 90 s)
    missing / unreadable / corrupt file  => nobody present  => normal notifications
    ANY surface fresh                    => silent (owner decision, section F4)

The plugin only READS this file (spec guardrail, section G); the app is the single
writer. Pure functions so the decision is unit-testable without a gateway.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

try:  # loaded as a package submodule by the Hermes plugin loader
    from . import redact
except ImportError:  # imported top-level (unit tests / direct use)
    import redact  # type: ignore[no-redef]

log = logging.getLogger(__name__)

# Owner decision (S09 section 12): a stamp more than 5 s in the future is a bad writer
# clock and is NOT fresh, so it cannot silence the mirror forever.
PRESENCE_SKEW_TOLERANCE_S = 5.0

# Owner decision (spec section F2): 90 s of no fresh heartbeat resumes notifications.
IDLE_THRESHOLD_S = 90.0

PRESENCE_REL = "runtime/presence.json"


def presence_path(hermes_home: Path | str) -> Path:
    """``$HERMES_HOME/runtime/presence.json`` (read-only for the plugin)."""
    return Path(hermes_home) / "runtime" / "presence.json"


def read_surfaces(path: Path | str) -> Dict[str, float]:
    """Return ``{surface_name: epoch_seconds}``.

    Missing / unreadable / non-JSON / wrong-shape file returns ``{}`` — the fail-safe
    direction is "nobody present" (normal notifications), never "silent" (spec C).
    Booleans and non-numeric timestamps are dropped (never trusted as a time).
    """
    try:
        raw = Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        redact.log_code(log, "TB-PRESENCE-READ", exc)
        return {}

    try:
        data: Any = json.loads(raw)
    except ValueError as exc:
        redact.log_code(log, "TB-PRESENCE-CORRUPT", exc)
        return {}

    surfaces = data.get("surfaces") if isinstance(data, dict) else None
    if not isinstance(surfaces, Mapping):
        return {}

    clean: Dict[str, float] = {}
    for name, ts in surfaces.items():
        if isinstance(ts, bool):  # bool is an int subclass; never a timestamp
            continue
        if isinstance(ts, (int, float)):
            clean[str(name)] = float(ts)
    return clean


def fresh_surfaces(
    surfaces: Mapping[str, float], now: float, threshold: float = IDLE_THRESHOLD_S
) -> list[str]:
    """Names whose heartbeat is within ``threshold`` seconds of ``now``.

    Boundary: ``now - ts == threshold`` counts as FRESH (``<=``), matching the
    contract text "fresh = now - ts <= 90" (the BFF writer uses strict ``<``; the plugin
    contract stays ``<=``). A stamp more than ``PRESENCE_SKEW_TOLERANCE_S`` in the future
    is not fresh and is reported once per call as ``TB-PRESENCE-SKEW``.
    """
    fresh: list[str] = []
    worst_skew = 0.0
    for name, ts in surfaces.items():
        if ts - now > PRESENCE_SKEW_TOLERANCE_S:
            worst_skew = max(worst_skew, ts - now)
            continue
        if (now - ts) <= threshold:
            fresh.append(name)
    if worst_skew:
        redact.log_code(log, "TB-PRESENCE-SKEW", delta_s=int(worst_skew))
    return fresh


def is_present(
    surfaces: Mapping[str, float], now: float, threshold: float = IDLE_THRESHOLD_S
) -> bool:
    """ANY surface fresh => present (owner decision, section F4)."""
    return bool(fresh_surfaces(surfaces, now, threshold))


def is_silent(
    surfaces: Mapping[str, float], now: float, threshold: float = IDLE_THRESHOLD_S
) -> bool:
    """Silent iff a surface is present; otherwise the mirror send rings."""
    return is_present(surfaces, now, threshold)


def present_now(
    hermes_home: Path | str | None = None,
    *,
    now: Optional[float] = None,
    path: Path | str | None = None,
    threshold: float = IDLE_THRESHOLD_S,
) -> bool:
    """Convenience: read the file and decide presence at ``now`` (default: wall clock)."""
    if path is None:
        if hermes_home is None:
            raise ValueError("present_now needs hermes_home or path")
        p = presence_path(hermes_home)
    else:
        p = Path(path)
    return is_present(read_surfaces(p), time.time() if now is None else now, threshold)
