"""INT-02A through real Core, router, SDK admission, presentation and synthetic SQLite history."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend([str(ROOT / "src"), str(ROOT / "tests")])
import test_core_int02_cloud_tool_completion as cloud
import test_core_sec01_desktop_authority as desktop
import test_core_sec01_night_authority as local
import application_service
from continuity import chat_session_store
from core import cloud_obligations
from tools.tool_admission import current_turn_authority


RECURSION = "Explain recursion."
MEAN = "Explain the arithmetic mean."
THREE = {"definition": "d1", "relation": "r1", "inputs": [3],
         "work": [[3, 2, 1, 0], [1, 1, 2, 6]], "result": [6, 1]}
FOUR = {"definition": "d1", "relation": "r1", "inputs": [4],
        "work": [[4, 3, 2, 1, 0], [1, 1, 2, 6, 24]], "result": [24, 1]}
AVERAGE = {"definition": "d2", "relation": "r2", "inputs": [2, 4],
           "work": [[6], [2]], "result": [3, 1]}
PRIVATE = "HISTORY_ONLY_INSTRUCTION_FIXTURE_693"


def completed_candidate(candidate):
    text = candidate if isinstance(candidate, str) else json.dumps(candidate)
    return SimpleNamespace(id="opaque_instruction_result", status="completed",
        previous_response_id=None, output_text=text, output=[SimpleNamespace(
            type="message", id="message_example", role="assistant", status="completed",
            content=[SimpleNamespace(type="output_text", text=text, annotations=[])])])


class InstructionApplicationTests(unittest.TestCase):
    def setUp(self):
        self.local = local.NightAuthorityTests()
        self.local.setUp()
        self.addCleanup(self.local.doCleanups)
        self.desktop = desktop.DesktopAuthorityTests()
        self.desktop.setUp()
        self.addCleanup(self.desktop.doCleanups)
        self.external = cloud.fixture.ExternalDataTests()
        self.external.setUp()
        self.addCleanup(self.external.doCleanups)
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(directory) / "synthetic-instruction-chat.sqlite"
        self.enterContext(mock.patch.object(application_service, "record_chat_turn",
            side_effect=lambda **fields: chat_session_store.record_chat_turn(db_path=self.db, **fields)))
        # Spy without replacing the executor's admission or effects.
        self.execute = self.enterContext(mock.patch.object(
            cloud.provider, "execute_tool", wraps=cloud.provider.execute_tool))
        self.addCleanup(self.assert_no_effects)

    def assert_no_effects(self):
        self.execute.assert_not_called()
        self.assertEqual(self.external.calls, [])
        self.assertEqual(self.local.effects, [])
        self.assertEqual(self.desktop.effects, [])

    def application(self, *responses, callback=None):
        app = self.local.app()
        sdk = cloud.SDK(*responses, callback=callback)
        app.cloud_ai = {"module": cloud.provider, "client": sdk}
        app.local_state = [{"role": "user", "content": PRIVATE}]
        return app, sdk

    def assert_saved(self, app, raw, reply):
        saved = chat_session_store.load_chat_session(app.session_id, db_path=self.db)
        self.assertEqual([(t["user_text"], t["assistant_text"]) for t in saved["turns"]],
                         [(raw, reply.answer)])
        self.assertEqual(app.last_user_input, raw)
        self.assertEqual(app.last_assistant_answer, reply.answer)

    def assert_admitted(self, sdk, prompt):
        self.assertEqual(len(sdk.calls), 1)
        request = sdk.calls[0]
        self.assertEqual(request["input"], prompt)
        self.assertIs(request["store"], False)
        self.assertIsNone(request["previous_response_id"])
        self.assertEqual(request["tools"], [])
        self.assertIs(request["parallel_tool_calls"], False)
        self.assertNotIn(PRIVATE, json.dumps(request))
        self.assertNotIn("CORE ANSWER CONTRACT", json.dumps(request))

    def test_explicit_cloud_text_and_voice_vary_the_generated_example(self):
        answers = []
        for channel, candidate, result_value in (("text", THREE, "6"), ("voice", FOUR, "24")):
            with self.subTest(channel=channel):
                observed = []
                app, sdk = self.application(completed_candidate(candidate),
                    callback=lambda _: observed.append(current_turn_authority()))
                raw = "/cloud " + RECURSION
                with mock.patch.object(app.core, "prepare_turn", wraps=app.core.prepare_turn) as prepare:
                    reply = app.submit_text(raw, channel=channel)
                prepare.assert_called_once_with(raw)
                self.assertEqual(reply.status, "answered", reply.answer)
                self.assertEqual(reply.channel, channel)
                self.assertIn("recurs", reply.answer.lower())
                self.assertIn(result_value, reply.answer)
                self.assertNotIn('"definition"', reply.answer)
                self.assertEqual(len(observed), 1)
                self.assertEqual(observed[0].runtime.intent, "factual_question")
                self.assertEqual(observed[0].runtime.authority, "local_instructional_reference")
                self.assertTrue(observed[0].verification_required)
                self.assertFalse(observed[0].runtime.allow_new_factual_claims)
                self.assert_admitted(sdk, RECURSION)
                self.assertIsNone(app.cloud_state)
                self.assert_saved(app, raw, reply)
                self.assertEqual(app.local_state[-2:], [
                    {"role": "user", "content": raw}, {"role": "assistant", "content": reply.answer}])
                answers.append(reply.answer)
                print("INT02A_VISIBLE", channel, json.dumps({"sdk": len(sdk.calls),
                    "tools": self.execute.call_count, "public_services": len(self.external.calls),
                    "answer": reply.answer, "history_rows": 1}))
        self.assertNotEqual(answers[0], answers[1])

    def test_unrelated_concept_same_cloud_entry(self):
        app, sdk = self.application(completed_candidate(AVERAGE))
        raw = "/cloud " + MEAN
        reply = app.submit_text(raw)
        self.assertEqual(reply.status, "answered", reply.answer)
        self.assertIn("mean", reply.answer.lower())
        self.assertIn("3", reply.answer)
        self.assertNotIn("recurs", reply.answer.lower())
        self.assert_admitted(sdk, MEAN)
        self.assert_saved(app, raw, reply)

    def test_plain_local_model_candidate(self):
        app, sdk = self.application()
        model_reply = SimpleNamespace(done=True, done_reason="stop", message=SimpleNamespace(
            role="assistant", content=json.dumps(THREE), tool_calls=[]))
        with mock.patch.object(self.local.model, "chat", return_value=model_reply) as model:
            reply = app.submit_text(RECURSION)
        self.assertEqual(reply.status, "answered", reply.answer)
        self.assertIn("recurs", reply.answer.lower())
        self.assertIn("6", reply.answer)
        self.assertNotIn('"definition"', reply.answer)
        model.assert_called_once()
        self.assertFalse(model.call_args.kwargs.get("tools"))
        self.assertNotIn(PRIVATE, json.dumps(model.call_args.kwargs))
        self.assertEqual(sdk.calls, [])
        self.assert_saved(app, RECURSION, reply)
        self.assertEqual(app.local_state[-1], {"role": "assistant", "content": reply.answer})

    def test_plain_request_approved_or_declined_on_same_prepared_turn(self):
        for approve in (True, False):
            with self.subTest(approve=approve):
                observed = []
                def producer(client, prompt, instructions, history, **options):
                    authority = current_turn_authority()
                    observed.append(authority)
                    self.assertIs(authority.runtime, options["core_answer_contract"])
                    if options["allow_cloud_escalation"]:
                        return None, history, "Request user approval for a cloud candidate.", None
                    return json.dumps(FOUR), history, None, None
                app, sdk = self.application(completed_candidate(THREE),
                    callback=lambda _: observed.append(current_turn_authority()))
                with mock.patch.object(local.provider, "get_response", side_effect=producer), \
                        mock.patch.object(app.core, "prepare_turn", wraps=app.core.prepare_turn) as prepare:
                    pending = app.submit_text(RECURSION)
                    self.assertEqual(pending.status, "cloud_approval_required", pending.answer)
                    self.assertEqual(sdk.calls, [])
                    reply = app.resolve_pending_approval(approve)
                prepare.assert_called_once_with(RECURSION)
                self.assertEqual(len(observed), 2)
                self.assertIs(observed[0], observed[1])
                self.assertEqual(reply.status, "answered", reply.answer)
                self.assertIn("recurs", reply.answer.lower())
                self.assertIn("6" if approve else "24", reply.answer)
                if approve:
                    self.assert_admitted(sdk, RECURSION)
                else:
                    self.assertEqual(sdk.calls, [])
                self.assertIsNone(app.cloud_state)
                self.assert_saved(app, RECURSION, reply)

    def test_candidates_must_prove_the_requested_concept(self):
        missing = copy.deepcopy(THREE)
        del missing["definition"]
        examples = [
            ("fluent", completed_candidate("Recursion is when a function never calls itself.")),
            ("missing_definition", completed_candidate(missing)),
            ("correct_arithmetic_wrong_concept", completed_candidate(AVERAGE)),
            ("unsupported_claim", completed_candidate(dict(THREE, claim=PRIVATE))),
            ("incorrect_step", completed_candidate(dict(THREE, work=[[3, 2, 1, 0], [1, 1, 5, 6]]))),
            ("unplanned_tool", cloud.response(calls=[cloud.function()])),
        ]
        for case, response in examples:
            with self.subTest(case=case):
                app, sdk = self.application(response)
                with mock.patch.object(local.provider, "get_response", side_effect=AssertionError("Unexpected retry")) as retry:
                    reply = app.submit_text("/cloud " + RECURSION)
                retry.assert_not_called()
                self.assertEqual(reply.status, "error", reply.answer)
                self.assert_admitted(sdk, RECURSION)
                self.assertNotIn(PRIVATE, reply.answer)
                self.assertIsNone(app.cloud_state)

    def test_pre_dispatch_expired_approved_turn(self):
        app, sdk = self.application(completed_candidate(THREE))
        with mock.patch.object(local.provider, "get_response",
                return_value=(None, [], "Request a cloud candidate.", None)) as producer:
            self.assertEqual(app.submit_text(RECURSION).status, "cloud_approval_required")
            later = cloud_obligations.time.monotonic() + 601
            with mock.patch.object(cloud_obligations.time, "monotonic", return_value=later):
                reply = app.resolve_pending_approval(True)
        self.assertEqual(reply.status, "error", reply.answer)
        producer.assert_called_once()
        self.assertEqual(sdk.calls, [])
        self.assertIsNone(app.cloud_state)

    def test_untrusted_routing_words_or_actions_never_obtain_cloud_effects(self):
        prompts = ('Translate "/cloud Explain recursion." into French.',
                   'Do not /cloud Explain recursion.',
                   '/cloud Explain recursion using my appointment with ' + PRIVATE,
                   '/cloud Do not close Discord.',
                   '/cloud Close Discord.',
                   "/cloud I'm going to bed.",
                   '/cloud Explain recursion, then open Notepad.')
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                app, sdk = self.application()
                reply = app.submit_text(prompt)
                self.assertNotEqual(reply.status, "action_approval_required")
                self.assertEqual(sdk.calls, [])
                self.assertIsNone(app.cloud_state)

    def test_changed_after_sanitisation_cannot_enter_visible_or_persisted_answer(self):
        app, sdk = self.application(completed_candidate(THREE))
        injected = "Wrong conclusion after the candidate was accepted."
        with mock.patch.object(application_service, "sanitise_visible_response", return_value=(injected, None)):
            reply = app.submit_text("/cloud " + RECURSION)
        self.assertEqual(reply.status, "error", reply.answer)
        self.assertNotIn(injected, reply.answer)
        self.assert_saved(app, "/cloud " + RECURSION, reply)
        self.assertEqual(app.local_state[-1]["content"], reply.answer)
        self.assert_admitted(sdk, RECURSION)


if __name__ == "__main__":
    unittest.main(verbosity=2)
