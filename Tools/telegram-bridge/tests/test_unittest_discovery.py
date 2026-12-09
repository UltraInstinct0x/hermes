"""unittest-style smoke tests so ``python3 -m unittest discover`` runs real checks (spec A16).

The pytest-style modules need pytest fixtures; this file runs the same pure logic through
``unittest`` with no pytest dependency, plus the read-only live probe's offline helpers.
"""

import conftest  # noqa: F401  (path + fake_hermes setup under unittest discovery)

import json
import tempfile
import unittest
from pathlib import Path

import inbound
import outbound
import presence
import probe_live_telegram_bridge as probe
import ratelimit
import redact
from fakes import FakeEvent, FakeSource, RecordingSender


class BridgeSmoke(unittest.TestCase):
    def test_owner_dm_routes_and_non_owner_is_dropped(self):
        inbound.reset_counters()
        calls = []
        owner = FakeEvent("hi", FakeSource(user_id="555", chat_id="555"))
        stranger = FakeEvent("hi", FakeSource(user_id="999", chat_id="999"))
        self.assertEqual(inbound.decide(owner, owner_chat_id="555", deliver=calls.append)["reason"],
                         inbound.REASON_ROUTED)
        self.assertEqual(inbound.decide(stranger, owner_chat_id="555", deliver=calls.append)["reason"],
                         inbound.REASON_NON_OWNER)
        self.assertEqual(calls, ["hi"])

    def test_split_is_lossless_and_markup_passes_through(self):
        text = "a" * 5000
        self.assertEqual("".join(outbound.split_for_telegram(text)), text)
        sender = RecordingSender()
        result = outbound.mirror_reply(
            session_id="s", final_text="*x* <b>y</b>", turn_id="t", is_bot_chat_fn=lambda _s: True,
            owner_chat_id="555", send_fn=sender, surfaces={}, now=1.0, ledger=outbound.MemoryLedger())
        self.assertTrue(result["sent"])
        self.assertEqual(sender.calls[0]["text"], "*x* <b>y</b>")

    def test_presence_boundary_and_skew(self):
        self.assertTrue(presence.is_silent({"desktop": 910.0}, 1000.0))
        self.assertFalse(presence.is_silent({"desktop": 909.0}, 1000.0))
        self.assertFalse(presence.is_silent({"desktop": 2000.0}, 1000.0))

    def test_limiter_and_redaction(self):
        now = [0.0]
        limiter = ratelimit.SlidingWindowLimiter(1, 60, clock=lambda: now[0])
        self.assertTrue(limiter.allow("k"))
        self.assertFalse(limiter.allow("k"))
        self.assertEqual(len(redact.fingerprint_8("x")), 8)

    def test_probe_filters_bridge_lines_and_reports_presence(self):
        lines = ["noise\n", "telegram-bridge self-check: profile=p\n", "other\n"]
        self.assertEqual(probe.bridge_lines(lines), ["telegram-bridge self-check: profile=p"])
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "runtime").mkdir()
            (home / "runtime" / "presence.json").write_text(
                json.dumps({"surfaces": {"desktop": 990.0}}), encoding="utf-8")
            report = probe.presence_report(home, now=1000.0)
        self.assertEqual(report["verdict"], "silent")
        self.assertEqual(report["fresh"], ["desktop"])
        self.assertIn("COPYFILE_DISABLE=1", probe.DEPLOY_CHECKLIST)


if __name__ == "__main__":
    unittest.main()
