"""Presence decision tests (spec D3, T6).

Presence contract: {"surfaces": {"desktop": <epoch>, "phone": <epoch>}}; fresh =
now - ts <= 90; missing/corrupt => nobody present; ANY surface fresh => silent.
"""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import json
import time

import presence


def _write(tmp_path, payload):
    path = tmp_path / "presence.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_fresh_surface_is_present_and_silent(tmp_path):
    now = 1_000_000.0
    path = _write(tmp_path, {"surfaces": {"desktop": now - 10}})
    surfaces = presence.read_surfaces(path)
    assert presence.is_present(surfaces, now) is True
    assert presence.is_silent(surfaces, now) is True


def test_stale_surface_rings(tmp_path):
    now = 1_000_000.0
    path = _write(tmp_path, {"surfaces": {"desktop": now - 200}})
    surfaces = presence.read_surfaces(path)
    assert presence.is_present(surfaces, now) is False
    assert presence.is_silent(surfaces, now) is False


def test_boundary_exactly_at_threshold_is_fresh(tmp_path):
    now = 1_000_000.0
    path = _write(tmp_path, {"surfaces": {"desktop": now - presence.IDLE_THRESHOLD_S}})
    assert presence.is_present(presence.read_surfaces(path), now) is True
    # one second past the threshold -> stale
    path2 = _write(tmp_path, {"surfaces": {"desktop": now - presence.IDLE_THRESHOLD_S - 1}})
    assert presence.is_present(presence.read_surfaces(path2), now) is False


def test_any_surface_fresh_wins(tmp_path):
    # Owner decision section F4: "ANY surface fresh => silent".
    now = 1_000_000.0
    path = _write(tmp_path, {"surfaces": {"desktop": now - 500, "phone": now - 5}})
    assert presence.is_silent(presence.read_surfaces(path), now) is True


def test_missing_file_is_nobody_present(tmp_path):
    assert presence.read_surfaces(tmp_path / "nope.json") == {}
    assert presence.is_present({}, 1_000_000.0) is False


def test_corrupt_file_is_nobody_present(tmp_path):
    path = tmp_path / "presence.json"
    path.write_text("{not json", encoding="utf-8")
    assert presence.read_surfaces(path) == {}
    assert presence.is_present(presence.read_surfaces(path), 1_000_000.0) is False


def test_wrong_shape_is_nobody_present(tmp_path):
    assert presence.read_surfaces(_write(tmp_path, {"active": True})) == {}
    assert presence.read_surfaces(_write(tmp_path, [1, 2, 3])) == {}
    # booleans / strings are not timestamps
    assert presence.read_surfaces(_write(tmp_path, {"surfaces": {"desktop": True, "phone": "x"}})) == {}


def test_present_now_reads_default_path(tmp_path):
    now = time.time()
    home = tmp_path / "home"
    (home / "runtime").mkdir(parents=True)
    (home / "runtime" / "presence.json").write_text(
        json.dumps({"surfaces": {"desktop": now}}), encoding="utf-8")
    assert presence.present_now(home, now=now) is True
    assert presence.present_now(home, now=now + 1000) is False


# --- S09: boundary, ANY-fresh, corrupt files, future-stamp guard (R10) ----------------

import logging


def _skew_lines(caplog):
    return [r.getMessage() for r in caplog.records if "code=TB-PRESENCE-SKEW" in r.getMessage()]


def test_skew_and_boundary(tmp_path, caplog):
    now = 1_000_000.0
    assert presence.is_present({"desktop": now - 90}, now) and presence.is_silent({"desktop": now - 90}, now)
    assert not presence.is_present({"desktop": now - 91}, now)
    assert presence.is_silent({"desktop": now - 600, "phone": now - 1}, now)  # ANY fresh
    assert presence.is_silent({"desktop": now + 5}, now)  # inside the 5 s tolerance
    with caplog.at_level(logging.WARNING):
        assert not presence.is_present({"desktop": now + 600}, now)
        assert not presence.is_silent({"desktop": now + 6}, now)
    lines = _skew_lines(caplog)
    assert "code=TB-PRESENCE-SKEW delta_s=600" in lines[0]
    assert len(lines) == 2
    # a future stamp does not hide a genuinely fresh surface
    assert presence.is_silent({"desktop": now + 600, "phone": now - 1}, now)


def test_unreadable_shapes_ring_and_corrupt_is_coded(tmp_path, caplog):
    assert presence.read_surfaces(tmp_path / "missing.json") == {}
    for payload in ({"active": True}, {"surfaces": {"desktop": True}}, {"surfaces": {"desktop": "now"}}):
        assert presence.read_surfaces(_write(tmp_path, payload)) == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert presence.read_surfaces(bad) == {}
    assert any("code=TB-PRESENCE-CORRUPT cause=" in r.getMessage() for r in caplog.records)
    unreadable = tmp_path / "dir.json"
    unreadable.mkdir()
    with caplog.at_level(logging.WARNING):
        assert presence.read_surfaces(unreadable) == {}
    assert any("code=TB-PRESENCE-READ cause=" in r.getMessage() for r in caplog.records)
    assert presence.PRESENCE_SKEW_TOLERANCE_S == 5.0
