"""`/compact` as each gateway serves it (`docs/chat.md` §5): the session authority answers
`session.compress` -32601 and compacts through a fenced `session.mutate {operation: "compress"}`
(gateway/session_mutations.py@eb729a56); a gateway without the authority keeps `session.compress`.

    python3 -I -m unittest discover -s Tools/mock-hermes/tests -p test_session_compact.py
"""

import unittest

from test_sending import MockCase


class LegacyCompaction(MockCase):
    def test_session_compress_still_works_and_mutate_is_unknown(self):
        ws, sid, _ = self.open_chat()
        self.assertEqual(self.rpc(ws, "session.compress", {"session_id": sid})["result"]["status"], "compressed")
        self.assertEqual(self.rpc(ws, "session.mutate", {"session_id": sid})["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
