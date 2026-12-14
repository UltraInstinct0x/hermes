import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("neo_suggestions", Path(__file__).resolve().parents[1] / "__init__.py")
plugin = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = plugin
spec.loader.exec_module(plugin)


class SuggestionsCommandTests(unittest.TestCase):
    def setUp(self):
        ctx = Mock()
        plugin.register(ctx)
        self.assertEqual(ctx.register_command.call_args.args, ("neo-suggestions",))
        self.handler = ctx.register_command.call_args.kwargs["handler"]
        cron = ModuleType("cron")
        cron.suggestion_catalog = self.catalog = Mock()
        cron.suggestions = self.store = Mock()
        modules = patch.dict(sys.modules, {"cron": cron})
        modules.start()
        self.addCleanup(modules.stop)

    def call(self, arg):
        output = self.handler(arg)
        self.assertEqual(len(output.splitlines()), 1)
        return json.loads(output)

    def test_list_seeds_and_returns_pending_display_fields_only(self):
        row = {"id": "s1", "title": "Daily briefing", "description": "News\nand calendar",
               "source": "catalog", "dedup_key": "catalog:daily-briefing", "status": "pending",
               "created_at": "2026-01-01T09:00:00+00:00"}
        self.store.list_pending.return_value = [dict(row, job_spec={"schedule": "0 8 * * *", "prompt": "hidden"})]
        self.assertEqual(self.call("list"), {"ok": True, "suggestions": [dict(row, schedule="0 8 * * *")]})
        self.catalog.seed_catalog_suggestions.assert_called_once_with()

    def test_empty_list_can_skip_seeding(self):
        self.store.list_pending.return_value = []
        self.assertEqual(self.call('list {"seed":false}'), {"ok": True, "suggestions": []})
        self.catalog.seed_catalog_suggestions.assert_not_called()

    def test_accept_and_dismiss(self):
        self.store.accept_suggestion.side_effect = [{"id": "job-id"}, None]
        self.store.dismiss_suggestion.side_effect = [True, False]
        self.assertEqual(self.call('accept {"id":"s1"}'), {"ok": True, "job": {"id": "job-id"}})
        self.store.accept_suggestion.assert_called_once_with("s1")
        self.assertEqual(self.call('accept {"id":"missing"}'), {"ok": False, "error": "not_found"})
        self.assertEqual(self.call('dismiss {"id":"s2"}'), {"ok": True, "dismissed": True})
        self.store.dismiss_suggestion.assert_called_once_with("s2")
        self.assertEqual(self.call('dismiss {"id":"missing"}'), {"ok": False, "error": "not_found"})

    def test_invalid_input_does_not_call_hermes(self):
        for arg in ("", "list [", "list []", 'list {"seed":0}', "accept", 'dismiss {"id":" "}', 'dismiss {"id":1}'):
            with self.subTest(arg=arg):
                self.assertEqual(self.call(arg), {"ok": False, "error": "invalid_arguments"})
        self.assertEqual(self.call("unknown"), {"ok": False, "error": "unknown_command"})
        self.assertEqual(self.store.mock_calls, [])
        self.assertEqual(self.catalog.mock_calls, [])

    def test_hermes_error_stays_in_the_json_contract(self):
        self.store.list_pending.side_effect = OSError("private path")
        with self.assertLogs("neo_suggestions.core", level="WARNING"):
            self.assertEqual(self.call("list"), {"ok": False, "error": "internal_error"})
