"""hermes-fork-sync against local bare 'upstream' and 'fork' repositories in a temp dir.

No network, no Hermes. The regression step is replaced by REGRESSION_CMD (or, for the pristine
comparison tests, REGRESSION_GROUPS driving a real pytest over tiny fixture tests).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "hermes-fork-sync.sh"

IDENTITY = {
    "GIT_AUTHOR_NAME": "Fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
}


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
        env={**os.environ, **IDENTITY},
    )
    return result.stdout.strip()


def commit_file(repo: Path, name: str, content: str, message: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)


class World:
    """upstream.git (main), fork.git (main, hermes-bot with two patch commits), a seed clone."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.upstream = root / "upstream.git"
        self.fork = root / "fork.git"
        self.seed = root / "seed"
        self.home = root / "home"
        self.sync_dir = root / "sbx-sync"
        self.pushed_refs = root / "pushed-refs.log"
        self.home.mkdir()
        git(root, "init", "-q", "--bare", "-b", "main", str(self.upstream))
        git(root, "init", "-q", "--bare", "-b", "main", str(self.fork))
        git(root, "clone", "-q", str(self.upstream), str(self.seed))
        git(self.seed, "checkout", "-q", "-B", "main")
        commit_file(self.seed, "b.txt", "line one\nline two\nline three\n", "base b")
        commit_file(self.seed, "tests/test_known.py", "def test_known_upstream_failure():\n    assert False\n", "base known failure")
        git(self.seed, "push", "-q", "origin", "main")
        git(self.seed, "remote", "add", "fork", str(self.fork))
        git(self.seed, "push", "-q", "fork", "main")
        git(self.seed, "checkout", "-q", "-b", "hermes-bot")
        commit_file(self.seed, "ours.txt", "our patch\n", "ours: add ours.txt")
        commit_file(self.seed, "b.txt", "line one\nline TWO (ours)\nline three\n", "ours: edit b.txt")
        git(self.seed, "push", "-q", "fork", "hermes-bot")
        git(self.seed, "checkout", "-q", "main")
        # Record every ref any push updates on the fork.
        hook = self.fork / "hooks" / "update"
        hook.write_text(f'#!/bin/sh\necho "$1" >> "{self.pushed_refs}"\nexit 0\n')
        hook.chmod(0o755)

    def upstream_commit(self, name: str, content: str, message: str) -> None:
        git(self.seed, "checkout", "-q", "main")
        commit_file(self.seed, name, content, message)
        git(self.seed, "push", "-q", "origin", "main")

    def our_commit(self, name: str, content: str, message: str) -> None:
        """Add a patch commit to hermes-bot on the fork (fixture setup, not part of a run)."""
        git(self.seed, "checkout", "-q", "hermes-bot")
        commit_file(self.seed, name, content, message)
        git(self.seed, "push", "-q", "fork", "hermes-bot")
        git(self.seed, "checkout", "-q", "main")
        self.pushed_refs.unlink(missing_ok=True)

    def fork_ref(self, branch: str) -> str:
        result = subprocess.run(
            ["git", "rev-parse", "--verify", "-q", f"refs/heads/{branch}"],
            cwd=self.fork, capture_output=True, text=True,
        )
        return result.stdout.strip()

    def pushed(self) -> list[str]:
        return self.pushed_refs.read_text().split() if self.pushed_refs.exists() else []

    def run(self, script: Path = SCRIPT, **overrides: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "TMPDIR": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1",
            "SYNC_DIR": str(self.sync_dir),
            "FORK_URL": str(self.fork),
            "UPSTREAM_URL": str(self.upstream),
            "REGRESSION_CMD": "true",
            # The interpreter running these tests may need it to load libpython (setup-python builds).
            **({"LD_LIBRARY_PATH": os.environ["LD_LIBRARY_PATH"]} if os.environ.get("LD_LIBRARY_PATH") else {}),
            **overrides,
        }
        return subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=300)


@pytest.fixture()
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_script_text_has_no_raw_gateway_lifecycle_command() -> None:
    """Hermes' cron guard (cron/lifecycle_guard.py) refuses to register a job whose script text contains a
    gateway lifecycle command, even one that is only printed for the owner. This is a close copy of its
    patterns; the script points at the guarded ~/.local/bin/hermes-restart instead."""
    text = SCRIPT.read_text(encoding="utf-8")
    patterns = [
        r"systemctl\s+(?:--user\s+)?(?:restart|stop|start|reload|kill|try-restart)\b[^\n]*hermes[.\-]?gateway",
        r"launchctl\s+(?:kickstart|unload|load|stop|restart|submit|bootstrap|bootout|remove|disable)\b[^\n]*hermes[.\-]?gateway",
        r"hermes\s+gateway\s+(?:restart|stop|start)\b",
    ]
    for pattern in patterns:
        assert re.search(pattern, text) is None, f"script text matches the gateway lifecycle pattern {pattern!r}"
    assert "hermes-restart" in text


def test_clean_rebase_pushes_only_the_next_branch(world: World) -> None:
    bot_before = world.fork_ref("hermes-bot")
    main_before = world.fork_ref("main")
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")

    result = world.run()

    assert result.returncode == 0, result.stdout + result.stderr
    assert "hermes-bot-next is 3 commits ahead of hermes-bot" in result.stdout
    assert "1 new upstream commits" in result.stdout
    assert "our 2 patch commits" in result.stdout
    assert "0 behind upstream main" in result.stdout
    assert "git push --force-with-lease=hermes-bot:" + bot_before in result.stdout
    # Only the disposable branch was written on the fork.
    assert world.pushed() == ["refs/heads/hermes-bot-next"]
    assert world.fork_ref("hermes-bot") == bot_before
    assert world.fork_ref("main") == main_before
    # next = upstream main plus our commits, kept as separate commits.
    next_sha = world.fork_ref("hermes-bot-next")
    upstream_sha = git(world.upstream, "rev-parse", "main")
    assert git(world.fork, "merge-base", "--is-ancestor", upstream_sha, next_sha) == ""
    subjects = git(world.fork, "log", "--format=%s", f"{upstream_sha}..{next_sha}").splitlines()
    assert subjects == ["ours: edit b.txt", "ours: add ours.txt"]


def test_conflicting_rebase_aborts_leaves_hermes_bot_and_reports_once(world: World) -> None:
    bot_before = world.fork_ref("hermes-bot")
    world.upstream_commit("b.txt", "line one\nline TWO (upstream)\nline three\n", "upstream: edit b.txt")

    first = world.run()

    assert first.returncode == 1, first.stdout + first.stderr
    assert "b.txt" in first.stdout
    assert "ours: edit b.txt" in first.stdout
    assert world.fork_ref("hermes-bot") == bot_before
    assert world.fork_ref("hermes-bot-next") == ""
    assert world.pushed() == []
    assert not (world.sync_dir / ".git" / "rebase-merge").exists()
    assert not (world.sync_dir / ".git" / "rebase-apply").exists()

    second = world.run()  # same conflict again: no daily nagging

    assert second.returncode == 0
    assert second.stdout == ""
    assert world.pushed() == []


def test_no_new_upstream_commits_is_silent(world: World) -> None:
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")
    assert world.run().returncode == 0
    pushed_after_first = world.pushed()

    second = world.run()

    assert second.returncode == 0
    assert second.stdout == ""
    assert world.pushed() == pushed_after_first


def test_hermes_bot_already_containing_upstream_is_silent(world: World) -> None:
    # Fixture state: hermes-bot was built on the current upstream main.
    result = world.run()

    assert result.returncode == 0
    assert result.stdout == ""
    assert world.pushed() == []
    assert world.fork_ref("hermes-bot-next") == ""


def test_failing_regression_does_not_push(world: World) -> None:
    bot_before = world.fork_ref("hermes-bot")
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")

    result = world.run(REGRESSION_CMD="false")

    assert result.returncode == 1, result.stdout + result.stderr
    assert "did not pass" in result.stdout
    assert world.pushed() == []
    assert world.fork_ref("hermes-bot-next") == ""
    assert world.fork_ref("hermes-bot") == bot_before


def test_dry_run_pushes_nothing_and_does_not_silence_the_real_run(world: World) -> None:
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")

    dry = world.run(DRY_RUN="1")

    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert "[DRY RUN]" in dry.stdout
    assert world.pushed() == []
    assert world.fork_ref("hermes-bot-next") == ""

    real = world.run()

    assert real.returncode == 0
    assert "[DRY RUN]" not in real.stdout
    assert world.pushed() == ["refs/heads/hermes-bot-next"]


def test_second_day_replaces_next_with_a_lease_and_still_only_touches_next(world: World) -> None:
    world.upstream_commit("c.txt", "one\n", "upstream: add c.txt")
    assert world.run().returncode == 0
    first_next = world.fork_ref("hermes-bot-next")
    world.upstream_commit("d.txt", "two\n", "upstream: add d.txt")

    result = world.run()

    assert result.returncode == 0, result.stdout + result.stderr
    assert world.fork_ref("hermes-bot-next") != first_next
    assert set(world.pushed()) == {"refs/heads/hermes-bot-next"}


@pytest.mark.parametrize("branch", ["hermes-bot", "main", "master", "feature-x"])
def test_refuses_a_next_branch_name_that_could_hit_a_real_branch(world: World, branch: str) -> None:
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")

    result = world.run(NEXT_BRANCH=branch)

    assert result.returncode == 2
    assert world.pushed() == []


def test_refuses_to_work_in_the_live_checkout(world: World) -> None:
    live = world.home / ".hermes" / "hermes-agent"

    result = world.run(SYNC_DIR=str(live))

    assert result.returncode == 2
    assert not (live / ".git").exists()


def test_refuses_a_clone_whose_remotes_are_the_wrong_way_round(world: World) -> None:
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")
    assert world.run().returncode == 0
    # Same directory, but now origin points at upstream (the ~/sbx-fork naming trap).
    git(world.sync_dir, "remote", "set-url", "origin", str(world.upstream))
    world.upstream_commit("d.txt", "two\n", "upstream: add d.txt")

    result = world.run()

    assert result.returncode == 2
    assert "not the fork" in result.stdout


def test_only_the_last_seven_logs_are_kept(world: World) -> None:
    for _ in range(9):
        assert world.run().returncode == 0

    logs = list((world.sync_dir / "logs").glob("run-*.log"))
    assert len(logs) == 7


def _pytest_groups_env() -> dict[str, str]:
    return {"REGRESSION_CMD": "", "REGRESSION_GROUPS": "t|tests", "PYTHON": sys.executable}


def test_neo_contract_drift_blocks_publishing_the_candidate(world: World, tmp_path: Path) -> None:
    tools = tmp_path / "Tools"
    script = tools / "hermes-fork-sync" / SCRIPT.name
    contract = tools / "hermes-bot-harness/tests/agent_autonomy_contract.py"
    script.parent.mkdir(parents=True)
    contract.parent.mkdir(parents=True)
    script.write_bytes(SCRIPT.read_bytes())
    contract.write_text("import os\nfrom pathlib import Path\n"
                        "assert Path.home() == Path(os.environ['HERMES_HOME'])\n"
                        "assert Path('upstream-broke-contract').exists()\n"
                        "raise AssertionError('fixture contract drift')\n")
    world.upstream_commit("upstream-broke-contract", "drift\n", "upstream: break Neo contract")

    result = world.run(script, REGRESSION_CMD="", PYTHON=sys.executable)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "Neo autonomy contract failed" in result.stdout
    assert any("AssertionError: fixture contract drift" in log.read_text()
               for log in (world.sync_dir / "logs").glob("run-*.log"))
    assert world.pushed() == []


def test_known_upstream_failures_are_ignored_but_new_ones_are_not(world: World) -> None:
    # tests/test_known.py fails on pristine upstream too, so it must not block the push.
    world.our_commit("tests/test_ours.py", "def test_ours():\n    assert True\n", "ours: add passing test")
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")

    result = world.run(**_pytest_groups_env())

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 known failures that also fail on pristine upstream ignored" in result.stdout
    assert world.pushed() == ["refs/heads/hermes-bot-next"]


def test_captured_log_lines_with_random_ids_are_not_taken_for_failures(world: World) -> None:
    # A failing upstream test whose captured log carries a random id on an 'ERROR ...' line. The two runs
    # (ours and pristine) print different ids; only the test NAME may be compared, never the log text.
    log_test = (
        "import logging\nimport uuid\n\n\n"
        "def test_logs_a_random_id():\n"
        "    logging.getLogger('fixture').error('Job %r failed', uuid.uuid4().hex[:12])\n"
        "    assert False\n"
    )
    world.upstream_commit("tests/test_random_log.py", log_test, "upstream: add a failing test that logs a random id")

    result = world.run(**_pytest_groups_env())

    assert result.returncode == 0, result.stdout + result.stderr
    assert "ignored" in result.stdout
    assert world.pushed() == ["refs/heads/hermes-bot-next"]


def test_a_new_failing_test_of_ours_blocks_the_push(world: World) -> None:
    world.our_commit("tests/test_ours.py", "def test_ours():\n    assert False\n", "ours: add failing test")
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")

    result = world.run(**_pytest_groups_env())

    assert result.returncode == 1, result.stdout + result.stderr
    assert "tests/test_ours.py::test_ours" in result.stdout
    assert world.pushed() == []


def _stub_interpreter_env(tmp_path: Path, body: str) -> dict[str, str]:
    stub = tmp_path / "python"
    stub.write_text(f"#!/bin/sh\n{body}\n")
    stub.chmod(0o755)
    return {"REGRESSION_CMD": "", "REGRESSION_GROUPS": "t|tests", "PYTHON": str(stub)}


@pytest.mark.parametrize(
    "body",
    [
        # a setup-python build on the self-hosted runner without LD_LIBRARY_PATH: the loader fails
        "echo 'error while loading shared libraries: libpython3.12.so.1.0' >&2; exit 127",
        # an interpreter without pytest installed
        "echo 'No module named pytest' >&2; exit 1",
    ],
    ids=["interpreter-cannot-start", "pytest-not-installed"],
)
def test_an_interpreter_that_cannot_run_pytest_blocks_the_push(world: World, tmp_path: Path, body: str) -> None:
    # The same breakage happens on our branch and on pristine upstream, so a comparison between the two
    # must never decide it: nothing may be pushed when the tests could not run.
    world.our_commit("tests/test_ours.py", "def test_ours():\n    assert False\n", "ours: add failing test")
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")

    result = world.run(**_stub_interpreter_env(tmp_path, body))

    assert result.returncode == 2, result.stdout + result.stderr
    assert "cannot run pytest" in result.stdout
    assert "tests green" not in result.stdout
    assert world.pushed() == []


def test_a_group_that_aborts_is_never_ignored_as_a_known_failure(world: World, tmp_path: Path) -> None:
    # pytest itself is fine (the preflight passes) but a group dies with an internal error: the same
    # ABORT line shows up on pristine upstream and must still block the push.
    body = f'case "$*" in *--version*) exec "{sys.executable}" "$@" ;; esac\necho "INTERNALERROR> boom" >&2; exit 3'
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")

    result = world.run(**_stub_interpreter_env(tmp_path, body))

    assert result.returncode == 1, result.stdout + result.stderr
    assert "ABORT t exit=3" in result.stdout
    assert world.pushed() == []


def test_loader_variables_reach_the_interpreter(world: World, tmp_path: Path) -> None:
    # env -i must not strip LD_LIBRARY_PATH, or a setup-python interpreter cannot start (measured on the
    # runner: its python3.12 has RUNPATH /opt/hostedtoolcache/... which does not exist there).
    seen = tmp_path / "seen-loader-path"
    body = (
        '[ -n "$LD_LIBRARY_PATH" ] || { echo "no loader path" >&2; exit 127; }\n'
        f'echo "$LD_LIBRARY_PATH" >>"{seen}"\nexec "{sys.executable}" "$@"'
    )
    world.upstream_commit("c.txt", "new upstream file\n", "upstream: add c.txt")

    # Keep whatever the real interpreter behind the stub needs (on the runner that is its tool-cache lib);
    # only add a marker entry in front. Replacing the value would stop the real python from starting.
    loader_path = ":".join(filter(None, ["/opt/fixture/lib", os.environ.get("LD_LIBRARY_PATH", "")]))

    result = world.run(**_stub_interpreter_env(tmp_path, body), LD_LIBRARY_PATH=loader_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert set(seen.read_text().split()) == {loader_path}
    assert world.pushed() == ["refs/heads/hermes-bot-next"]
