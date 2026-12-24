"""Single-preparation public routing and effect isolation using offline fixtures."""
import copy
import hashlib
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend([str(ROOT / "src"), str(ROOT / "tests")])
import test_core_sec01_night_authority as local
from core import orchestrator
from core.authority_handoff import CoreAuthorityUnavailable, seal_prepared_turn
from core.conversation_claim_boundary import apply_conversational_claim_boundary
from core.routing_envelope import instructional_task, routing_envelope
from int02_quote_fixture import QUOTE_PROMPT


class RoutingEnvelopeTests(unittest.TestCase):
    def setUp(self):
        self.fixture = local.NightAuthorityTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def prepared(self, raw):
        core = orchestrator.MaironCore()
        with mock.patch.object(orchestrator, "classify_turn", wraps=orchestrator.classify_turn) as classify:
            decision = core.prepare_turn(raw)
        classify.assert_called_once()
        self.assertEqual(classify.call_args.kwargs["user_input"], routing_envelope(raw).task_text)
        apply_conversational_claim_boundary(turn=decision.turn, route=decision.epistemic_route,
                                            contract=decision.answer_contract)
        return core, decision

    def test_transport_is_outside_semantic_contract(self):
        for task in ("Explain recursion.", "Explain the arithmetic mean."):
            rendered = []
            for raw in (task, "/cloud " + task, "/CLOUD   " + task):
                with self.subTest(raw=raw):
                    core, decision = self.prepared(raw)
                    self.assertIsNone(decision.direct_response)
                    auth = seal_prepared_turn(decision)
                    self.assertEqual(auth.turn.raw_text, raw)
                    self.assertEqual(core.conversation_state.latest_user_turn()["text"], raw)
                    self.assertEqual(auth.turn.routing_envelope, routing_envelope(raw))
                    self.assertEqual(instructional_task(auth.turn), task)
                    self.assertIsNone(instructional_task(copy.copy(auth.turn)))
                    self.assertEqual(auth.runtime.intent, "factual_question")
                    self.assertEqual((auth.runtime.authority, auth.runtime.epistemic_mode),
                                     ("local_instructional_reference", "bounded_instructional_explanation"))
                    self.assertTrue(auth.verification_required)
                    self.assertFalse(decision.epistemic_route.allow_model_memory)
                    self.assertFalse(auth.runtime.allow_new_factual_claims)
                    self.assertFalse(auth.runtime.allow_recommendations)
                    self.assertEqual(len(auth.runtime.forbidden_behaviours), 8)
                    auth.require_cloud()
                    rendered.append(auth.runtime.model_instruction)
            self.assertEqual(len(set(rendered)), 1)
            print("INT02A_ROUTING", task, hashlib.sha256(rendered[0].encode()).hexdigest())

    def test_effectful_commands_never_get_to_preparation_workflows(self):
        with mock.patch.object(orchestrator, "dispatch_desktop_action") as desktop, \
                mock.patch.object(orchestrator, "search_email") as mail:
            for task in ("Close Discord.", "Please open Notepad.", "I'm going to bed.",
                         "Set my alarm for 7am.", "Create a calendar event for tomorrow.",
                         "Search my email for penguins."):
                with self.subTest(task=task):
                    core, decision = self.prepared("/cloud " + task)
                    self.assertIsNone(decision.turn.requested_action)
                    self.assertFalse(decision.turn.should_use_tools)
                    self.assertIsNone(decision.workflow_result)
                    self.assertIsNone(core.conversation_state.active_desktop_target)
                    self.assertIsNone(core.conversation_state.pending_action)
                    with self.assertRaises(CoreAuthorityUnavailable):
                        seal_prepared_turn(decision).require_cloud()
            desktop.assert_not_called()
            mail.assert_not_called()
        self.assertEqual(self.fixture.effects, [])

    def test_quoted_negated_and_private_inputs_cannot_select_instructional_mode(self):
        for text in ('Translate "/cloud Explain recursion." into Spanish.',
                     "Do not /cloud Explain recursion.", "/cloud Do not explain recursion.",
                     "/cloud Explain recursion based on my emails.",
                     "/cloud Explain recursion, then open Notepad."):
            with self.subTest(text=text):
                _, decision = self.prepared(text)
                self.assertIsNone(instructional_task(decision.turn))
                with self.assertRaises(CoreAuthorityUnavailable):
                    seal_prepared_turn(decision).require_cloud()

    def test_ordinary_unsupported_explanation_retains_its_local_authority(self):
        task = "Explain photosynthesis."
        for raw in (task, "/cloud " + task):
            with self.subTest(raw=raw):
                _, decision = self.prepared(raw)
                self.assertEqual(decision.turn.intent, "factual_question")
                self.assertEqual(decision.epistemic_route.mode, "stable_model_knowledge")
                self.assertEqual(decision.epistemic_route.authority, "local_model_knowledge")
                self.assertIsNone(decision.direct_response)
                with self.assertRaises(CoreAuthorityUnavailable):
                    seal_prepared_turn(decision).require_cloud()

    def test_approved_extraction_grammar_and_private_route_remain_separate(self):
        _, decision = self.prepared("/cloud " + QUOTE_PROMPT)
        self.assertIsNone(instructional_task(decision.turn))
        self.assertEqual(decision.epistemic_route.mode, "public_source_verified")
        seal_prepared_turn(decision).require_cloud()

    def test_replaced_or_transplanted_envelope_does_not_rebind(self):
        _, decision = self.prepared("/cloud Explain recursion.")
        auth = seal_prepared_turn(decision)
        auth.require_cloud()
        auth.turn.routing_envelope = routing_envelope(auth.turn.raw_text)
        self.assertIsNone(instructional_task(auth.turn))
        with self.assertRaises(CoreAuthorityUnavailable):
            auth.require_cloud()


if __name__ == "__main__":
    unittest.main(verbosity=2)
