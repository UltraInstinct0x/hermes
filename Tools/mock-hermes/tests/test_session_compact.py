"""`/compact` as each gateway serves it (`docs/chat.md` §5): the session authority answers
`session.compress` -32601 and compacts through a fenced `session.mutate {operation: "compress"}`
(gateway/session_mutations.py@eb729a56); a gateway without the authority keeps `session.compress`.

    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_session_compact.py
"""

import unittest

from test_sending import TOKEN, MockCase


class AuthorityCompaction(MockCase):
    flags = ("--session-authority", "--hermes-version", "0.23.4")

    def fences(self, ws, stored):
        resumed = self.rpc(ws, "session.resume", {"session_id": stored, "profile": "default", "omit_messages": True})["result"]
        return resumed["session_id"], resumed["revision"], resumed["execution_generation"]

    def mutate(self, ws, sid, request_id, revision, generation, **extra):
        params = {"session_id": sid, "request_id": request_id, "expected_revision": revision,
                  "expected_generation": generation, "operation": "compress", "payload": {}, "profile": "default", **extra}
        return self.rpc(ws, "session.mutate", params)

    def test_session_compress_is_unknown_on_the_authority(self):
        ws, sid, _ = self.open_chat()
        error = self.rpc(ws, "session.compress", {"session_id": sid})["error"]
        self.assertEqual(error["code"], -32601)

    def test_a_fenced_mutate_compacts_and_an_exact_retry_returns_its_receipt(self):
        ws, _, stored = self.open_chat()
        sid, revision, generation = self.fences(ws, stored)
        answer = self.mutate(ws, sid, "r1", revision, generation)["result"]
        self.assertEqual(answer["status"], "compressed")
        self.assertTrue(answer["summary"]["headline"].startswith("Compressed"))
        self.assertEqual(answer["revision"], revision + 1)
        # The same request id again (a lost answer): the receipt, not a second summary.
        self.assertEqual(self.mutate(ws, sid, "r1", revision, generation)["result"], answer)

    def test_a_stale_revision_is_refused_with_the_fresh_fences(self):
        ws, _, stored = self.open_chat()
        sid, revision, generation = self.fences(ws, stored)
        self.mutate(ws, sid, "first", revision, generation)
        error = self.mutate(ws, sid, "second", revision, generation)["error"]
        self.assertEqual((error["code"], error["message"]), (4001, "revision_conflict"))
        self.assertEqual(error["data"]["revision"], revision + 1)
        self.assertIn("result", self.mutate(ws, sid, "second", error["data"]["revision"], error["data"]["execution_generation"]))

    def test_refusals_as_hermes_sends_them(self):
        ws, _, stored = self.open_chat()
        sid, revision, generation = self.fences(ws, stored)
        extra = self.mutate(ws, sid, "x", revision, generation, focus="the API")["error"]
        self.assertEqual((extra["code"], extra["data"]["reason"]), (4001, "invalid_params"))
        stale = self.mutate(ws, sid, "y", revision, generation + 5)["error"]
        self.assertEqual(stale["data"]["reason"], "stale_generation")
        aggressive = self.rpc(ws, "session.mutate", {"session_id": sid, "request_id": "z", "expected_revision": revision,
                                                     "operation": "compress", "payload": {"focus": "--aggressive"}})["error"]
        self.assertEqual(aggressive["data"]["reason"], "unsupported_compress_options")
        self.call("POST", "/api/mock/mutate/refuse", {"reason": "session_busy"})
        busy = self.mutate(ws, sid, "w", revision, generation)["error"]
        self.assertEqual(busy["data"]["reason"], "session_busy")
        gone = self.mutate(ws, "nope", "v", revision, generation)["error"]
        self.assertEqual((gone["code"], gone["message"]), (4001, "not_found"))


class LegacyCompaction(MockCase):
    def test_session_compress_still_works_and_mutate_is_unknown(self):
        ws, sid, _ = self.open_chat()
        self.assertEqual(self.rpc(ws, "session.compress", {"session_id": sid})["result"]["status"], "compressed")
        self.assertEqual(self.rpc(ws, "session.mutate", {"session_id": sid})["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
