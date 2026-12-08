from test_sending import MockCase, Socket, TOKEN


class NativeRequestAnswers(MockCase):
    backend_args = ("--session-authority", "--hermes-version", "0.23.4")

    def open_chat(self, **create):
        chat, runtime, session = super().open_chat(**create)
        chat.sock.settimeout(5)
        return chat, runtime, session

    def test_only_the_exact_subscribed_approval_is_settled(self):
        chat, runtime, session = self.open_chat()
        self.assertIn("result", self.submit(chat, runtime, "native approve", submission_id="native-approval"))
        prompt = self.until_event(chat, "approval.request")
        phone = Socket(self.port, f"/api/ws?token={TOKEN}")
        self.addCleanup(phone.close)
        params = dict(session_id=session, execution_generation=prompt["execution_generation"],
                      prompt_id=prompt["prompt_id"], choice="once")
        error = self.rpc(phone, "approval.respond", params)["error"]
        self.assertEqual(error["data"]["reason"], "permission_denied")
        snapshot = self.rpc(phone, "session.resume", {"session_id": session})["result"]
        self.assertEqual(snapshot["prompts"], [prompt])
        self.assertEqual(snapshot["open_requests"], [])
        self.assertEqual(snapshot["session_id"], session)
        self.assertEqual(snapshot["execution_generation"], prompt["execution_generation"])
        invalid = self.rpc(phone, "approval.respond", dict(params, choice="always"))
        self.assertEqual(invalid["error"]["data"]["reason"], "invalid_params")
        stale = self.rpc(phone, "approval.respond", dict(params, execution_generation=-1))
        self.assertEqual(stale["error"]["data"]["reason"], "stale_generation")
        wrong_kind = self.rpc(phone, "clarify.respond", {k: v for k, v in dict(params, answer="x").items() if k != "choice"})
        self.assertEqual(wrong_kind["error"]["data"]["reason"], "invalid_params")
        wrong_id = self.rpc(phone, "approval.respond", dict(params, prompt_id="different"))["result"]
        self.assertEqual(wrong_id, {"status": "already_resolved", "prompt_id": "different"})
        receipt = self.rpc(phone, "approval.respond", params)["result"]
        self.assertEqual(receipt, {"status": "resolved", "prompt_id": prompt["prompt_id"]})
        self.assertEqual(self.rpc(phone, "approval.respond", params)["result"],
                         {"status": "already_resolved", "prompt_id": prompt["prompt_id"]})
        self.assertEqual(self.rpc(phone, "session.resume", {"session_id": session})["result"]["prompts"], [])

    def test_native_clarify_takes_a_string_without_question_id(self):
        chat, runtime, session = self.open_chat()
        self.assertIn("result", self.submit(chat, runtime, "native clarify", submission_id="native-clarify"))
        prompt = self.until_event(chat, "clarify.request")
        self.rpc(chat, "session.resume", {"session_id": session})
        params = dict(session_id=session, execution_generation=prompt["execution_generation"],
                      prompt_id=prompt["prompt_id"], answer="Custom report")
        extra = self.rpc(chat, "clarify.respond", dict(params, question_id="other"))
        self.assertEqual(extra["error"]["data"]["reason"], "invalid_params")
        self.assertEqual(self.rpc(chat, "clarify.respond", params)["result"]["status"], "resolved")

    def test_unpublished_native_script_can_be_rejected_on_its_owning_profile(self):
        chat, runtime, session = self.open_chat(profile="writer")
        self.assertIn("result", self.submit(chat, runtime, "native approve script", submission_id="native-script", profile="writer"))
        prompt = self.until_event(chat, "approval.request")
        phone = Socket(self.port, f"/api/ws?token={TOKEN}")
        self.addCleanup(phone.close)
        self.assertEqual(self.rpc(phone, "session.resume", {"session_id": session, "profile": "writer"})["result"]["prompts"], [prompt])
        params = dict(session_id=session, profile="writer", execution_generation=prompt["execution_generation"],
                      prompt_id=prompt["prompt_id"], choice="deny")
        receipt = self.rpc(phone, "approval.respond", params)
        self.assertEqual(receipt.get("result"), {"status": "resolved", "prompt_id": prompt["prompt_id"]}, receipt)
        self.assertEqual(self.rpc(phone, "session.resume", {"session_id": session, "profile": "writer"})["result"]["prompts"], [])

    def test_empty_native_clarify_answer_settles_the_skipped_question(self):
        chat, runtime, session = self.open_chat()
        self.assertIn("result", self.submit(chat, runtime, "native clarify", submission_id="skip-clarify"))
        prompt = self.until_event(chat, "clarify.request")
        self.rpc(chat, "session.resume", {"session_id": session})
        params = dict(session_id=session, execution_generation=prompt["execution_generation"],
                      prompt_id=prompt["prompt_id"], answer="")
        self.assertEqual(self.rpc(chat, "clarify.respond", params)["result"],
                         {"status": "resolved", "prompt_id": prompt["prompt_id"]})
        self.assertEqual(self.rpc(chat, "session.resume", {"session_id": session})["result"]["prompts"], [])

    def test_chat_sync_resumes_the_stored_session_after_settlement(self):
        chat, runtime, session = self.open_chat()
        self.assertNotEqual(runtime, session)
        self.assertIn("result", self.submit(chat, runtime, "native clarify", submission_id="chat-sync"))
        prompt = self.until_event(chat, "clarify.request")
        self.assertEqual(self.rpc(chat, "session.resume", {"session_id": session})["result"]["prompts"], [prompt])
        params = dict(session_id=session, execution_generation=prompt["execution_generation"],
                      prompt_id=prompt["prompt_id"], answer="Other device")
        self.assertEqual(self.rpc(chat, "clarify.respond", params)["result"]["status"], "resolved")
        self.assertEqual(self.rpc(chat, "session.resume", {"session_id": runtime})["error"]["message"], "session not found")
        snapshot = self.rpc(chat, "session.resume", {"session_id": session, "omit_messages": True})["result"]
        self.assertEqual(snapshot["session_id"], runtime)
        self.assertEqual(snapshot["resumed"], session)
        self.assertEqual(snapshot["prompts"], [])

    def test_secondary_bot_clarify_requires_profile(self):
        chat, runtime, session = self.open_chat(profile="writer")
        self.assertIn("result", self.submit(chat, runtime, "clarify dose", submission_id="writer-clarify", profile="writer"))
        prompt = self.until_event(chat, "clarify.request")
        params = dict(session_id=runtime, execution_generation=prompt["execution_generation"],
                      prompt_id=prompt["prompt_id"], answer="2 with dinner")
        # Without profile, a host-scoped socket hits the primary authority and gets not_found.
        missing_profile = self.rpc(chat, "clarify.respond", params)
        self.assertEqual(missing_profile["error"]["data"]["reason"], "not_found")
        # With the secondary bot's profile, _sibling_for routes it and _PROFILE_IMPLICIT strips profile.
        answered = self.rpc(chat, "clarify.respond", dict(params, profile="writer"))
        self.assertEqual(answered["result"], {"status": "resolved", "prompt_id": prompt["prompt_id"]})


class NativeRequestAnswersWithPush(NativeRequestAnswers):
    relay = "simctl"
