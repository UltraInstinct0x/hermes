"""PR 5 fixtures: Board-to-Vault checklist projection (dry-run default; writer behind a flag).

Run from Tools/hermes-bot-harness with the Hermes Agent checkout on PYTHONPATH:
    HERMES_SOURCE=/path/to/hermes-agent pytest -q tests/test_projection.py
"""
from __future__ import annotations

import importlib.util
import re
import json
import os
import shutil
import sqlite3
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

HARNESS = Path(__file__).resolve().parents[1]


def _load_projection():
    path = HARNESS / "projection.py"
    spec = importlib.util.spec_from_file_location("harness_projection_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


projection = _load_projection()

START = projection.start_marker("board")
END = projection.end_marker("board")
HEADER = "# Board checklist\n\nHuman text before the markers.\n\n"
FOOTER = "\nHuman text after the markers.\n"
ORIGINAL = HEADER + START + "\n" + END + FOOTER
_DEFAULT = object()


@pytest.fixture
def env(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("HERMES_"):
            monkeypatch.delenv(key, raising=False)
    root = tmp_path / "hermes"
    home = root / "profiles" / "hermesbot"
    home.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(root))
    monkeypatch.setenv("HERMES_PROFILE", "hermesbot")
    try:
        from agent import delegation_context as dc

        dc._DELEGATED_CHILD_CONTEXT.set(False)
    except Exception:
        pass
    from hermes_cli.kanban_db_connect import connect

    conn = connect(board="default")
    conn.close()
    vault = tmp_path / "vault"
    vault.mkdir()
    target = vault / "(600) Work" / "Projects" / "_boards" / "default.md"
    target.parent.mkdir(parents=True)
    target.write_text(ORIGINAL, encoding="utf-8")
    return SimpleNamespace(tmp=tmp_path, root=root, home=home, db=root / "kanban.db", vault=vault,
                           target=target, state_dir=tmp_path / "state",
                           projects_db=home / "projects.db", proj=projection)


def settings(env, *, writer=False, section="board", vault_root=None, state_dir=None,
             db_path=None, projects_db=_DEFAULT):
    return projection.ProjectionSettings(
        board="default", db_path=env.db if db_path is None else db_path,
        vault_root=env.vault if vault_root is None else vault_root, section=section,
        writer=writer, state_dir=env.state_dir if state_dir is None else state_dir,
        projects_db=env.projects_db if projects_db is _DEFAULT else projects_db)


def service(env, **kwargs):
    return projection.ProjectionService(settings(env, **kwargs))


def cli_args(env, *extra):
    return ["--db", str(env.db), "--board", "default", "--vault-root", str(env.vault),
            "--projects-db", str(env.projects_db), "--state-dir", str(env.state_dir), *extra]


def board(env):
    from hermes_cli.kanban_db_connect import connect

    conn = connect(board="default")
    conn.row_factory = sqlite3.Row
    return conn


def add_task(env, title="Card", body="Body text", **kwargs):
    from hermes_cli import kanban_db as kb

    conn = board(env)
    try:
        return kb.create_task(conn, title=title, body=body, **kwargs)
    finally:
        conn.close()


def claim_task(env, task_id):
    from hermes_cli import kanban_db as kb

    conn = board(env)
    try:
        assert kb.claim_task(conn, task_id, claimer="fixture-worker") is not None
    finally:
        conn.close()


def complete_task(env, task_id, result="Done."):
    from hermes_cli import kanban_db as kb

    conn = board(env)
    try:
        assert kb.complete_task(conn, task_id, result=result, force=True)
    finally:
        conn.close()


def archive_task(env, task_id):
    from hermes_cli import kanban_db as kb

    conn = board(env)
    try:
        assert kb.archive_task(conn, task_id)
    finally:
        conn.close()


def add_project(env, *, name="Neo", slug="neo", board_slug="default", folders=(), primary=None,
                extra_folders=()):
    from hermes_cli import projects_db as pdb

    conn = pdb.connect(env.projects_db)
    try:
        pid = pdb.create_project(conn, name=name, slug=slug, folders=list(folders),
                                 primary_path=str(primary) if primary is not None else None,
                                 board_slug=board_slug)
        for folder in extra_folders:
            pdb.add_folder(conn, pid, str(folder))
        return pid
    finally:
        conn.close()


def project_note(env, slug="neo"):
    return env.vault / "(600) Work" / "Projects" / slug / "BOARD.md"


def section_lines(text):
    _, body, _ = projection.split_section(text, "board")
    return [line for line in body.splitlines() if line]


def line_id(line):
    match = re.match(r"^- \[[ x]\] (\S+) ", line)
    assert match, line
    return match.group(1)


def row_ids(text):
    return [line_id(line) for line in section_lines(text)]


def stat_snapshot(path: Path):
    info = path.stat()
    return info.st_ino, info.st_mtime_ns


# -- dry-run is the default and writes nothing ---------------------------------------------------------

def test_dry_run_prints_diff_and_writes_nothing(env, capsys):
    done = add_task(env, title="Finished card")
    complete_task(env, done)
    running = add_task(env, title="Live card")
    claim_task(env, running)
    before_bytes = env.target.read_bytes()
    before_stat = stat_snapshot(env.target)

    svc = service(env)
    result = svc.run()

    assert result.status == "dry_run" and result.wrote is False
    assert result.plan.resolution.reason == projection.REASON_NO_PROJECT
    assert env.target.read_bytes() == before_bytes
    assert stat_snapshot(env.target) == before_stat
    assert not env.state_dir.exists()
    assert f"+- [x] {done} · done · [evidence](board://default/task/{done}?" in result.diff
    assert f"+- [ ] {running} · running · [evidence](board://default/task/{running}?" in result.diff

    code = projection.main(cli_args(env))
    out = capsys.readouterr()
    assert code == 0
    assert out.out.splitlines()[0] == f"target: {env.target.resolve()} (no project)"
    assert f"+- [x] {done} · done" in out.out
    assert env.target.read_bytes() == before_bytes


def test_writer_flag_is_off_by_default(env, monkeypatch):
    base = {"kanban_board": "default", "projection": {"vault_root": str(env.vault)}}
    parsed = projection.settings_from_config(lambda key, default: base.get(key, default), hermes_root=env.root)
    assert parsed.writer is False
    assert parsed.board == "default"
    assert parsed.projects_db == env.projects_db
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=False).apply(service(env).plan())
    assert exc.value.code == "writer_disabled"
    for value in (False, "true", 1, None):
        cfg = {"kanban_board": "default",
               "projection": {"vault_root": str(env.vault), "writer": value}}
        assert projection.settings_from_config(lambda key, default: cfg.get(key, default),
                                               hermes_root=env.root).writer is False
    enabled = {"kanban_board": "default",
               "projection": {"vault_root": str(env.vault), "writer": True}}
    assert projection.settings_from_config(lambda key, default: enabled.get(key, default),
                                           hermes_root=env.root).writer is True
    # The fixed-file setting is gone: the target comes from the Board's project.
    legacy = {"kanban_board": "default",
              "projection": {"vault_root": str(env.vault), "file": "BOARD.md"}}
    with pytest.raises(projection.ProjectionRefused) as exc:
        projection.settings_from_config(lambda key, default: legacy.get(key, default),
                                        hermes_root=env.root)
    assert exc.value.code == "config_invalid"


# -- writer updates only the marker-bounded section ----------------------------------------------------

def test_writer_updates_only_between_markers(env):
    done = add_task(env, title="Finished card")
    complete_task(env, done)
    running = add_task(env, title="Live card")
    claim_task(env, running)

    svc = service(env, writer=True)
    result = svc.run()

    assert result.status == "written" and result.wrote is True
    text = env.target.read_text(encoding="utf-8")
    assert text.startswith(HEADER + START + "\n")
    assert text.endswith("\n" + END + FOOTER)
    lines = {line_id(line): line for line in section_lines(text)}
    assert row_ids(text) == sorted(row_ids(text))
    assert lines[done].startswith(f"- [x] {done} · done · [evidence](board://default/task/{done}?run=")
    assert lines[running].startswith(f"- [ ] {running} · running · [evidence](board://default/task/{running}?run=")
    state = json.loads((env.state_dir / "default.board.json").read_text(encoding="utf-8"))
    conn = board(env)
    max_event = conn.execute("SELECT MAX(id) FROM task_events").fetchone()[0]
    conn.close()
    assert state["cursor"] == max_event
    assert state["target"] == str(env.target.resolve())
    assert state["reason"] == projection.REASON_NO_PROJECT


def test_fixed_order_and_archived_card_leaves_checklist(env):
    ids = sorted([add_task(env, title="A"), add_task(env, title="B"), add_task(env, title="C")])
    svc = service(env, writer=True)
    svc.run()
    assert row_ids(env.target.read_text(encoding="utf-8")) == sorted(ids)

    archive_task(env, ids[1])
    result = svc.run()
    assert result.status == "written"
    assert row_ids(env.target.read_text(encoding="utf-8")) == [ids[0], ids[2]]


# -- idempotence --------------------------------------------------------------------------------------

def test_same_event_processed_twice_yields_identical_bytes_and_no_second_write(env):
    task = add_task(env, title="Replay card")
    claim_task(env, task)
    svc = service(env, writer=True)

    first = svc.run()
    assert first.status == "written" and first.wrote is True
    written_bytes = env.target.read_bytes()
    written_stat = stat_snapshot(env.target)

    second = svc.run()
    assert second.status == "unchanged" and second.wrote is False
    assert env.target.read_bytes() == written_bytes
    assert stat_snapshot(env.target) == written_stat

    # Replay the same events from scratch: same bytes, still no second write.
    state_file = env.state_dir / "default.board.json"
    state_file.unlink()
    replay = svc.run()
    assert replay.status == "unchanged" and replay.wrote is False
    assert replay.plan.new_event_ids, "replay must actually re-read the events"
    assert env.target.read_bytes() == written_bytes
    assert stat_snapshot(env.target) == written_stat

    # Applying the exact same plan twice is also a no-op the second time.
    state_file.unlink()
    fresh = service(env, writer=True)
    plan = fresh.plan()
    assert fresh.apply(plan).status == "unchanged"


def test_cursor_reads_only_new_events_and_dry_run_does_not_advance_it(env):
    first = add_task(env, title="First")
    svc = service(env, writer=True)
    svc.run()
    conn = board(env)
    cursor = conn.execute("SELECT MAX(id) FROM task_events").fetchone()[0]
    conn.close()

    second = add_task(env, title="Second")
    plan = svc.plan()
    assert plan.cursor_before == cursor
    assert plan.cursor_after > cursor
    assert set(plan.new_event_ids) == set(range(cursor + 1, plan.cursor_after + 1))
    assert row_ids(env.target.read_text(encoding="utf-8")) == [first]

    dry = service(env, writer=False).run()
    assert dry.status == "dry_run"
    assert json.loads((env.state_dir / "default.board.json").read_text())["cursor"] == cursor
    assert row_ids(env.target.read_text(encoding="utf-8")) == [first]

    assert svc.run().status == "written"
    assert row_ids(env.target.read_text(encoding="utf-8")) == sorted([first, second])


def test_cursor_ahead_of_a_reset_board_recovers(env):
    add_task(env, title="Card")
    env.state_dir.mkdir(parents=True, exist_ok=True)
    (env.state_dir / "default.board.json").write_text(
        json.dumps({"cursor": 999}), encoding="utf-8")
    svc = service(env, writer=True)
    plan = svc.plan()
    conn = board(env)
    max_event = conn.execute("SELECT MAX(id) FROM task_events").fetchone()[0]
    conn.close()
    assert plan.cursor_before == 999 and plan.cursor_after == max_event
    assert svc.apply(plan).status == "written"
    assert json.loads((env.state_dir / "default.board.json").read_text())["cursor"] == max_event


def test_empty_board_renders_an_empty_section(env):
    task = add_task(env, title="Only card")
    svc = service(env, writer=True)
    assert svc.run().status == "written"
    archive_task(env, task)
    assert svc.run().status == "written"
    text = env.target.read_text(encoding="utf-8")
    assert section_lines(text) == []
    assert text == HEADER + START + "\n" + END + FOOTER


# -- stale revision and concurrent human edits ---------------------------------------------------------

def test_stale_revision_is_rejected(env):
    add_task(env, title="Card")
    svc = service(env, writer=True)
    plan = svc.plan()

    human_text = env.target.read_text(encoding="utf-8").replace(
        START + "\n" + END, START + "\n- [ ] t_human · ready · hand edit\n" + END)
    env.target.write_text(human_text, encoding="utf-8")
    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.apply(plan)
    assert exc.value.code == "stale_revision"
    assert env.target.read_text(encoding="utf-8") == human_text


def test_concurrent_human_edit_outside_markers_is_preserved(env):
    task = add_task(env, title="Card")
    svc = service(env, writer=True)
    plan = svc.plan()

    edited = ("# Board checklist\r\n\r\nA human note added after the diff.\r\n" + START + "\r\n" +
              END + "\r\nA human note added after the diff too.\r\n")
    env.target.write_bytes(edited.encode("utf-8"))
    result = svc.apply(plan)
    assert result.status == "written" and result.wrote is True
    raw = env.target.read_bytes().decode("utf-8")
    assert raw.startswith("# Board checklist\r\n\r\nA human note added after the diff.\r\n" + START)
    assert raw.endswith(END + "\r\nA human note added after the diff too.\r\n")
    assert f"- [ ] {task} · ready · [evidence](board://default/task/{task}?" in raw


def test_concurrent_human_edit_inside_markers_stops_the_write(env):
    add_task(env, title="Card")
    svc = service(env, writer=True)
    plan = svc.plan()

    human_text = env.target.read_text(encoding="utf-8").replace(
        START + "\n" + END, START + "\n- [x] t_mine · done · my own line\n" + END)
    env.target.write_text(human_text, encoding="utf-8")
    before_stat = stat_snapshot(env.target)
    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.apply(plan)
    assert exc.value.code == "stale_revision"
    assert env.target.read_text(encoding="utf-8") == human_text
    assert stat_snapshot(env.target) == before_stat


# -- deleted markers, outside paths, closed service ----------------------------------------------------

def test_deleted_marker_stops_the_write(env):
    add_task(env, title="Card")
    svc = service(env, writer=True)
    plan = svc.plan()

    without_end = env.target.read_text(encoding="utf-8").replace(END + FOOTER, FOOTER)
    env.target.write_text(without_end, encoding="utf-8")
    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.apply(plan)
    assert exc.value.code == "marker_invalid"
    assert env.target.read_text(encoding="utf-8") == without_end

    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.plan()
    assert exc.value.code == "marker_invalid"


def test_duplicated_or_reversed_markers_are_refused(env):
    add_task(env, title="Card")
    svc = service(env, writer=True)

    duplicated = HEADER + START + "\n" + START + "\n" + END + FOOTER
    env.target.write_text(duplicated, encoding="utf-8")
    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.plan()
    assert exc.value.code == "marker_invalid"

    reversed_markers = HEADER + END + "\n" + START + FOOTER
    env.target.write_text(reversed_markers, encoding="utf-8")
    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.plan()
    assert exc.value.code == "marker_invalid"


def test_path_outside_root_is_refused(env, tmp_path):
    add_task(env, title="Card")
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_note = outside / "BOARD.md"
    outside_note.write_text("outside original\n", encoding="utf-8")

    # A linked Vault folder whose BOARD.md is a symlink out of the vault root.
    linked = env.vault / "Neo"
    linked.mkdir()
    (linked / "BOARD.md").symlink_to(outside_note)
    add_project(env, slug="neo", primary=env.tmp / "code", extra_folders=[linked])
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).plan()
    assert exc.value.code == "path_outside_root"
    assert outside_note.read_text(encoding="utf-8") == "outside original\n"
    assert not list(env.vault.glob(".hermes-projection-*"))
    assert not list(linked.glob(".hermes-projection-*"))


def test_closed_service_stops_the_write(env):
    add_task(env, title="Card")
    before = env.target.read_bytes()
    svc = service(env, writer=True)
    plan = svc.plan()
    svc.close()
    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.apply(plan)
    assert exc.value.code == "service_closed"
    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.run()
    assert exc.value.code == "service_closed"
    assert env.target.read_bytes() == before


def test_missing_vault_root_and_missing_board_stop_the_write(env, tmp_path):
    add_task(env, title="Card")
    before = env.target.read_bytes()
    svc = service(env, writer=True)
    plan = svc.plan()
    moved = tmp_path / "vault-unmounted"
    env.vault.rename(moved)
    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.apply(plan)
    assert exc.value.code == "vault_unavailable"
    assert (moved / "(600) Work" / "Projects" / "_boards" / "default.md").read_bytes() == before
    moved.rename(env.vault)  # put it back for the next check

    missing_board = service(env, writer=True, db_path=tmp_path / "nope.db")
    with pytest.raises(projection.ProjectionRefused) as exc:
        missing_board.plan()
    assert exc.value.code == "board_unavailable"
    assert env.target.read_bytes() == before


# -- the Vault is never a source of state --------------------------------------------------------------

def test_never_reads_state_from_vault(env):
    task = add_task(env, title="Running card")
    claim_task(env, task)
    lying = HEADER + START + "\n" + f"- [x] {task} · done · [evidence](board://default/task/{task})\n" + \
        "- [ ] t_invented · ready · [evidence](board://default/task/t_invented)\n" + END + FOOTER
    env.target.write_text(lying, encoding="utf-8")

    svc = service(env, writer=True)
    assert svc.run().status == "written"
    text = env.target.read_text(encoding="utf-8")
    lines = section_lines(text)
    assert len(lines) == 1
    assert lines[0].startswith(f"- [ ] {task} · running · [evidence](board://default/task/{task}?run=")
    assert "t_invented" not in text

    # With no Board there is no projection, even though the Vault still has a checklist.
    env.db.unlink()
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).plan()
    assert exc.value.code == "board_unavailable"
    assert f"{task} · running" in env.target.read_text(encoding="utf-8")


def test_section_carries_no_titles_bodies_or_results(env):
    task = add_task(env, title="SECRET TITLE", body="SECRET BODY")
    complete_task(env, task, result="SECRET RESULT")
    svc = service(env, writer=True)
    svc.run()
    text = env.target.read_text(encoding="utf-8")
    assert "SECRET" not in text
    assert "Body text" not in text
    lines = section_lines(text)
    assert lines == [line for line in lines if line.startswith(f"- [x] {task} · done · [evidence](board://default/task/{task}")]


# -- rollback: with the writer off Kanban is unchanged -------------------------------------------------

def test_writer_off_rollback_leaves_kanban_and_vault_unchanged(env):
    task = add_task(env, title="Card")
    conn = board(env)
    before_tasks = conn.execute("SELECT id, status FROM tasks ORDER BY id").fetchall()
    before_events = conn.execute("SELECT id, kind FROM task_events ORDER BY id").fetchall()
    conn.close()
    before_vault = env.target.read_bytes()

    result = service(env, writer=False).run()
    assert result.status == "dry_run" and result.wrote is False
    assert env.target.read_bytes() == before_vault
    assert not env.state_dir.exists()
    conn = board(env)
    assert [tuple(row) for row in conn.execute("SELECT id, status FROM tasks ORDER BY id")] == \
        [tuple(row) for row in before_tasks]
    assert [tuple(row) for row in conn.execute("SELECT id, kind FROM task_events ORDER BY id")] == \
        [tuple(row) for row in before_events]
    conn.close()
    assert task


def test_cli_writer_and_refusal_exit_codes(env, capsys):
    task = add_task(env, title="Card")
    base = cli_args(env)
    assert projection.main(base) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"target: {env.target.resolve()} (no project)"
    assert f"+- [ ] {task} · ready" in out
    assert not any(line.startswith(f"- [ ] {task} ") for line in section_lines(env.target.read_text(encoding="utf-8")))

    assert projection.main(base + ["--writer", "--dry-run"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"target: {env.target.resolve()} (no project)"
    assert lines[1].startswith("--- ") and lines[1].endswith(" (current)")
    assert lines[2].startswith("+++ ") and lines[2].endswith(" (projected)")
    assert not any(line.startswith(f"- [ ] {task} ") for line in section_lines(env.target.read_text(encoding="utf-8")))

    assert projection.main(base + ["--writer"]) == 0
    assert capsys.readouterr().out.startswith("written:")
    assert any(line.startswith(f"- [ ] {task} · ready ") for line in section_lines(env.target.read_text(encoding="utf-8")))

    env.target.write_text(HEADER + FOOTER, encoding="utf-8")
    assert projection.main(base + ["--writer"]) == 2
    captured = capsys.readouterr()
    assert "marker_invalid" in captured.err


# -- project-scoped target resolution -------------------------------------------------------------------

def test_linked_vault_folder_is_the_target(env, capsys):
    code = env.tmp / "code" / "neo"
    code.mkdir(parents=True)
    linked = env.vault / "(600) Work" / "Projects" / "Hermes Neo"
    linked.mkdir(parents=True)
    add_project(env, slug="neo", name="Hermes Neo", primary=code, extra_folders=[linked])
    task = add_task(env, title="Card")
    note = linked / "BOARD.md"

    assert projection.main(cli_args(env)) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"target: {note.resolve()} (linked folder; project neo)"
    assert f"+- [ ] {task} · ready · [evidence](board://default/task/{task}?" in out
    assert not note.exists()
    assert not project_note(env, "neo").exists()
    assert not (env.vault / "BOARD.md").exists()
    assert not (code / "BOARD.md").exists()

    result = service(env, writer=True).run()
    assert result.status == "written" and result.wrote is True
    assert result.plan.target == note.resolve()
    assert result.plan.resolution.reason == projection.REASON_LINKED_FOLDER
    text = note.read_text(encoding="utf-8")
    assert text.startswith("---\ntags: [board, default]\ncreated: ")
    assert "# [Hermes Neo Board](board://default)" in text
    assert row_ids(text) == [task]
    assert not project_note(env, "neo").exists()
    assert not (code / "BOARD.md").exists()


def test_project_slug_fallback_creates_folder_and_note(env, capsys):
    code = env.tmp / "code" / "neo"
    code.mkdir(parents=True)
    add_project(env, slug="neo", name="Neo", primary=code)
    note = project_note(env, "neo")
    assert not note.parent.exists()
    task = add_task(env, title="Card")

    assert projection.main(cli_args(env)) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"target: {note.resolve()} (project slug; project neo)"
    assert not note.parent.exists()

    dry = service(env, writer=False).run()
    assert dry.status == "dry_run" and dry.wrote is False
    assert dry.plan.new_note is True
    assert dry.plan.target == note.resolve()
    assert dry.plan.resolution.reason == projection.REASON_PROJECT_SLUG
    assert not note.parent.exists()

    result = service(env, writer=True).run()
    assert result.status == "written" and result.wrote is True
    assert note.is_file()
    text = note.read_text(encoding="utf-8")
    today = date.today().isoformat()
    assert text.startswith(f"---\ntags: [board, default]\ncreated: {today}\nupdated: {today}\n---\n\n")
    assert text.count("# [Neo Board](board://default)") == 1
    assert row_ids(text) == [task]

    again = service(env, writer=True).run()
    assert again.status == "unchanged"
    assert note.read_text(encoding="utf-8") == text


def test_no_project_fallback_path_and_reason(env, capsys):
    task = add_task(env, title="Card")
    plan = service(env).plan()
    assert plan.target == env.target.resolve()
    assert plan.resolution.reason == projection.REASON_NO_PROJECT
    assert plan.resolution.project_slug is None

    assert projection.main(cli_args(env)) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"target: {env.target.resolve()} (no project)"
    assert f"+- [ ] {task} · ready" in out

    # No projects store at all is the same no-project case, and the store is never created.
    missing = env.tmp / "missing.db"
    plan = service(env, projects_db=missing).plan()
    assert plan.target == env.target.resolve()
    assert plan.resolution.reason == projection.REASON_NO_PROJECT
    assert not missing.exists()

    assert projection.main(cli_args(env, "--json")) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["target"] == str(env.target.resolve())
    assert payload["reason"] == projection.REASON_NO_PROJECT
    assert payload["project"] is None
    assert payload["new_note"] is False


def test_new_note_gets_frontmatter_and_header_once(env):
    shutil.rmtree(env.target.parent)
    task = add_task(env, title="Card")
    result = service(env, writer=True).run()
    assert result.status == "written" and result.plan.new_note is True
    assert env.target.is_file()
    text = env.target.read_text(encoding="utf-8")
    today = date.today().isoformat()
    expected_head = ("---\n"
                     "tags: [board, default]\n"
                     f"created: {today}\n"
                     f"updated: {today}\n"
                     "---\n\n"
                     "# [Board: default](board://default)\n\n"
                     + START + "\n")
    assert text.startswith(expected_head)
    assert text.count("tags: [board, default]") == 1
    assert text.count(START) == 1 and text.count(END) == 1
    assert f"- [ ] {task} · ready · [evidence](board://default/task/{task}?" in text

    again = service(env, writer=True).run()
    assert again.status == "unchanged"
    assert env.target.read_text(encoding="utf-8") == text

    # A human edit outside the markers stays, and the frontmatter is not written a second time.
    edited = "<!-- human note -->\n" + text + "\nHand added line.\n"
    env.target.write_text(edited, encoding="utf-8")
    claim_task(env, task)
    third = service(env, writer=True).run()
    assert third.status == "written"
    final = env.target.read_text(encoding="utf-8")
    assert final.startswith("<!-- human note -->\n" + expected_head)
    assert final.endswith("\nHand added line.\n")
    assert final.count("tags: [board, default]") == 1
    assert f"- [ ] {task} · running" in final


def test_existing_note_human_text_and_frontmatter_preserved(env):
    code = env.tmp / "code"
    code.mkdir()
    add_project(env, slug="neo", primary=code)
    note = project_note(env, "neo")
    note.parent.mkdir(parents=True)
    human = ("---\ntags: [my-own]\ncreated: 2020-01-01\nupdated: 2020-01-02\n---\n\n"
             "# My own page\n\nMine above.\n\n" + START + "\n" + END + "\n\nMine below.\n")
    note.write_text(human, encoding="utf-8")
    task = add_task(env, title="Card")
    result = service(env, writer=True).run()
    assert result.status == "written"
    text = note.read_text(encoding="utf-8")
    assert text.startswith("---\ntags: [my-own]\ncreated: 2020-01-01\nupdated: 2020-01-02\n---\n\n"
                           "# My own page\n\nMine above.\n\n" + START)
    assert text.endswith(END + "\n\nMine below.\n")
    assert "tags: [board, default]" not in text
    assert "# [Neo Board]" not in text
    assert row_ids(text) == [task]


def test_several_vault_folders_are_refused_and_named(env):
    code = env.tmp / "code"
    code.mkdir()
    first = env.vault / "(600) Work" / "Projects" / "Neo"
    second = env.vault / "Neo Extra"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    add_project(env, slug="neo", primary=code, extra_folders=[first, second])
    add_task(env, title="Card")
    before = sorted(p.relative_to(env.vault).as_posix() for p in env.vault.rglob("*"))
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).run()
    assert exc.value.code == "multiple_vault_folders"
    assert str(first) in exc.value.message and str(second) in exc.value.message
    after = sorted(p.relative_to(env.vault).as_posix() for p in env.vault.rglob("*"))
    assert after == before
    assert not (first / "BOARD.md").exists() and not (second / "BOARD.md").exists()
    assert not env.state_dir.exists()


def test_project_folder_traversal_is_refused(env, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    add_task(env, title="Card")
    pid = add_project(env, slug="neo", primary=outside)
    from hermes_cli import projects_db as pdb

    conn = pdb.connect(env.projects_db)
    try:
        conn.execute(
            "INSERT INTO project_folders (project_id, path, label, is_primary, added_at) "
            "VALUES (?, ?, NULL, 0, 0)", (pid, str(env.vault) + "/../outside"))
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).plan()
    assert exc.value.code == "path_outside_root"
    assert not (outside / "BOARD.md").exists()
    assert not env.state_dir.exists()


def test_project_folder_symlink_escape_is_refused(env, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = env.vault / "Linked"
    link.symlink_to(outside, target_is_directory=True)
    add_project(env, slug="neo", primary=env.tmp / "code", extra_folders=[link])
    add_task(env, title="Card")
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).run()
    assert exc.value.code == "path_outside_root"
    assert not (outside / "BOARD.md").exists()


def test_project_slug_traversal_is_refused(env):
    add_task(env, title="Card")
    from hermes_cli import projects_db as pdb

    conn = pdb.connect(env.projects_db)
    try:
        conn.execute(
            "INSERT INTO projects (id, slug, name, board_slug, created_at, archived) "
            "VALUES ('p_bad', '../escape', 'Bad', 'default', 0, 0)")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).plan()
    assert exc.value.code == "path_outside_root"
    assert not (env.vault / "(600) Work" / "escape").exists()
    assert not (env.vault.parent / "escape").exists()


def test_fallback_path_symlink_escape_is_refused(env, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    projects_dir = env.vault / "(600) Work" / "Projects"
    shutil.rmtree(projects_dir)
    projects_dir.symlink_to(outside, target_is_directory=True)
    add_project(env, slug="neo", primary=env.tmp / "code")
    add_task(env, title="Card")
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).run()
    assert exc.value.code == "path_outside_root"
    assert not (outside / "neo").exists()


def test_foreign_folder_outside_vault_uses_project_slug_fallback(env):
    code = env.tmp / "code" / "neo"
    code.mkdir(parents=True)
    add_project(env, slug="neo", primary=code)
    task = add_task(env, title="Card")
    result = service(env, writer=True).run()
    assert result.status == "written"
    assert result.plan.resolution.reason == projection.REASON_PROJECT_SLUG
    assert result.plan.target == project_note(env, "neo").resolve()
    assert not (code / "BOARD.md").exists()
    assert row_ids(project_note(env, "neo").read_text(encoding="utf-8")) == [task]


def test_root_board_md_is_never_written(env):
    root_board = env.vault / "BOARD.md"
    root_board.write_text("# Root board\n\nHand written.\n", encoding="utf-8")
    add_project(env, slug="neo", primary=env.vault)
    add_task(env, title="Card")
    plan = service(env).plan()
    assert plan.target == project_note(env, "neo").resolve()
    assert plan.resolution.reason == projection.REASON_PROJECT_SLUG
    result = service(env, writer=True).run()
    assert result.status == "written"
    assert root_board.read_text(encoding="utf-8") == "# Root board\n\nHand written.\n"
    assert "evidence" not in root_board.read_text(encoding="utf-8")


def test_linked_folder_that_resolves_to_the_vault_root_is_refused(env):
    root_board = env.vault / "BOARD.md"
    root_board.write_text("# Root\n", encoding="utf-8")
    link = env.vault / "RootLink"
    link.symlink_to(env.vault, target_is_directory=True)
    add_project(env, slug="neo", primary=env.tmp / "code", extra_folders=[link])
    add_task(env, title="Card")
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).plan()
    assert exc.value.code == "root_board_forbidden"
    assert root_board.read_text(encoding="utf-8") == "# Root\n"


def test_projects_store_is_read_only(env):
    code = env.tmp / "code"
    code.mkdir()
    linked = env.vault / "Neo"
    linked.mkdir()
    add_project(env, slug="neo", primary=code, extra_folders=[linked])
    add_task(env, title="Card")
    before = env.projects_db.read_bytes()
    before_stat = stat_snapshot(env.projects_db)
    result = service(env, writer=True).run()
    assert result.status == "written"
    assert env.projects_db.read_bytes() == before
    assert stat_snapshot(env.projects_db) == before_stat
    assert not (env.home / "projects.db-wal").exists()
    assert not (env.home / "projects.db-shm").exists()
    assert not (env.home / "projects.db-journal").exists()


def test_new_note_that_appears_after_the_plan_is_not_overwritten(env):
    shutil.rmtree(env.target.parent)
    add_task(env, title="Card")
    svc = service(env, writer=True)
    plan = svc.plan()
    assert plan.new_note is True
    env.target.parent.mkdir(parents=True)
    env.target.write_text("human wrote this first\n", encoding="utf-8")
    with pytest.raises(projection.ProjectionRefused) as exc:
        svc.apply(plan)
    assert exc.value.code == "stale_revision"
    assert env.target.read_text(encoding="utf-8") == "human wrote this first\n"


def test_existing_file_without_markers_is_never_adopted(env):
    env.target.write_text("", encoding="utf-8")
    add_task(env, title="Card")
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).run()
    assert exc.value.code == "marker_invalid"
    assert env.target.read_text(encoding="utf-8") == ""


def test_symlinked_vault_root_still_matches_a_linked_folder(env, tmp_path):
    code = env.tmp / "code"
    code.mkdir()
    linked = env.vault / "Neo"
    linked.mkdir()
    add_project(env, slug="neo", primary=code, extra_folders=[linked])
    add_task(env, title="Card")
    link_root = tmp_path / "vault-link"
    link_root.symlink_to(env.vault, target_is_directory=True)
    result = service(env, writer=True, vault_root=link_root).run()
    assert result.status == "written"
    assert result.plan.resolution.reason == projection.REASON_LINKED_FOLDER
    assert result.plan.target == (linked / "BOARD.md").resolve()
    assert (linked / "BOARD.md").is_file()


def test_two_projects_on_one_board_are_refused(env):
    add_project(env, slug="neo", name="Neo")
    add_project(env, slug="neo-two", name="Neo Two", primary=env.tmp / "code2")
    add_task(env, title="Card")
    with pytest.raises(projection.ProjectionRefused) as exc:
        service(env, writer=True).run()
    assert exc.value.code == "project_ambiguous"
    assert "neo" in exc.value.message and "neo-two" in exc.value.message
