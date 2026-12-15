"""Release gate against an actual Hermes Agent checkout and an isolated Hermes home."""
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier
from unittest import TestCase, main
from unittest.mock import patch

from gateway.kanban_watchers_notifier import TERMINAL_KINDS
from hermes_cli import goals, kanban_db as kb
from hermes_cli.kanban_db_connect import connect
from hermes_cli.kanban_db_dispatch import _record_task_failure, dispatch_once


class AutonomyContract(TestCase):
    def test_native_dispatch_and_claim_exclusion(self):
        from hermes_constants import get_hermes_home

        profile = get_hermes_home() / "profiles" / "hermesbot"
        profile.mkdir(parents=True, exist_ok=True)
        (profile / "config.yaml").write_text("{}\n")
        with closing(connect()) as conn:
            card = kb.create_task(conn, title="PR1 dispatcher fixture", assignee="hermesbot")
            spawned = []

            def spawn(task, *args, **kwargs):
                spawned.append(task.id)
                return os.getpid()

            with patch("hermes_cli.lifecycle.has_hook", side_effect=lambda event: event == "on_kanban_dispatch_tick"), \
                    patch("hermes_cli.lifecycle.invoke_hook") as hook:
                dispatch_once(conn, board="default", spawn_fn=spawn, reconcile_orphans=False)
            [tick] = [call for call in hook.call_args_list if call.args == ("on_kanban_dispatch_tick",)]
            self.assertEqual(
                {key: value for key, value in tick.kwargs.items() if key != "result"},
                {"board": "default", "profile_name": "default", "dry_run": False, "outcome": "ok"},
            )
            self.assertEqual(spawned, [card])
            self.assertEqual([e.kind for e in kb.list_events(conn, card)].count("spawned"), 1)
            # A second card tests the claim itself, not the dispatch tick's outer lock.
            race_card = kb.create_task(conn, title="PR1 claim race", assignee="hermesbot")
            path = Path(conn.execute("PRAGMA database_list").fetchone()[2])
            barrier = Barrier(2, timeout=5)

            def claim(_):
                with closing(connect(path)) as contender:
                    barrier.wait()
                    return bool(kb.claim_task(contender, race_card))

            with ThreadPoolExecutor(2) as pool:
                self.assertCountEqual(pool.map(claim, range(2)), [True, False])
            self.assertEqual(conn.execute("SELECT count(*) FROM task_runs WHERE task_id=?", (race_card,))
                             .fetchone()[0], 1)
            self.assertEqual([e.kind for e in kb.list_events(conn, race_card)].count("claimed"), 1)

    def test_gave_up_can_be_classified_in_place_only_once(self):
        with closing(connect()) as conn:
            card = kb.create_task(conn, title="PR1 failed worker", assignee="hermesbot")
            run = kb.claim_task(conn, card).current_run_id
            self.assertTrue(_record_task_failure(conn, card, "synthetic", outcome="spawn_failed",
                                                 force_trip=True, release_claim=True, end_run=True))
            parked = kb.get_task(conn, card)
            self.assertEqual((parked.status, parked.block_kind, parked.current_run_id), ("blocked", None, None))
            self.assertIn("gave_up", [e.kind for e in kb.list_events(conn, card)])
            snapshot = tuple(conn.execute("SELECT * FROM task_runs WHERE id=?", (run,)).fetchone())
            self.assertFalse(kb.block_task(conn, card, kind="needs_input", expected_run_id=run))
            self.assertTrue(kb.block_task(conn, card, kind="needs_input"))
            self.assertFalse(kb.block_task(conn, card, kind="transient"))
            self.assertEqual((kb.get_task(conn, card).status, kb.get_task(conn, card).block_kind),
                             ("blocked", "needs_input"))
            self.assertEqual(snapshot, tuple(conn.execute("SELECT * FROM task_runs WHERE id=?", (run,)).fetchone()))
            self.assertIs(kb.list_events(conn, card)[-1].payload.get("classified_in_place"), True)

    def test_second_same_typed_block_moves_to_triage(self):
        with closing(connect()) as conn:
            card = kb.create_task(conn, title="PR1 block recurrence")
            self.assertTrue(kb.block_task(conn, card, kind="needs_input"))
            self.assertEqual(kb.get_task(conn, card).status, "blocked")
            self.assertTrue(kb.unblock_task(conn, card))
            self.assertTrue(kb.block_task(conn, card, kind="needs_input"))
            self.assertEqual(kb.get_task(conn, card).status, "triage")
            event = kb.list_events(conn, card)[-1]
            self.assertEqual((event.kind, event.payload["limit"]), ("block_loop_detected", 2))

    def test_goal_block_reason_prefixes(self):
        for verdict, budget, prefix, turns in (
            ("blocked", 3, "Goal-mode judge ruled the goal unachievable:", 0),
            ("done", 3, "Goal-mode worker's output looked complete but it never called kanban_complete", 1),
            ("continue", 1, "Goal-mode worker exhausted its turn budget", 0),
        ):
            with self.subTest(verdict=verdict), patch.object(
                    goals, "judge_goal", return_value=(verdict, "synthetic", False, False, False)):
                continued, blocked = [], []
                result = goals.run_kanban_goal_loop(
                    task_id="pilot", goal_text="synthetic", run_turn=continued.append,
                    task_status_fn=lambda: "running", block_fn=blocked.append, max_turns=budget)
                self.assertEqual(len(continued), turns)
                self.assertEqual(result["turns_used"], turns + 1)
                self.assertEqual(len(blocked), 1)
                self.assertTrue(blocked[0].startswith(prefix), blocked)

    def test_notifier_event_list(self):
        self.assertCountEqual(TERMINAL_KINDS, (
            "completed", "blocked", "gave_up", "crashed", "timed_out", "status", "archived",
            "unblocked", "block_loop_detected", "review_requested", "changes_requested",
        ))


if __name__ == "__main__":
    main(verbosity=2)
