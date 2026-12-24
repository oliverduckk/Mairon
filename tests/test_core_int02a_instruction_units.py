"""INT-02A independent instructional evidence, exact proofs and local producer."""
import copy
from dataclasses import replace
from fractions import Fraction
import json
from math import factorial
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend([str(ROOT / "src"), str(ROOT / "tests")])
import test_core_sec01_night_authority as local
import test_core_sec02_external_data as external
from core import cloud_obligations
from core.answer_candidate import CandidateOrigin
from core.evidence import EvidenceKind
from core.instructional_answer import (
    finish_instruction, instructional_request, public_instructions, validate_instruction_visible,
)
from int02_quote_fixture import prepared_authority
from tools.tool_admission import provider_turn

RECURSION = "Explain recursion."
MEAN = "Explain the arithmetic mean."


def recursion_example(number):
    return {"definition": "d1", "relation": "r1", "inputs": [number],
            "work": [list(range(number, -1, -1)), [factorial(i) for i in range(number + 1)]],
            "result": [factorial(number), 1]}


def mean_example(values):
    mean = Fraction(sum(values), len(values))
    return {"definition": "d2", "relation": "r2", "inputs": values,
            "work": [[sum(values)], [len(values)]], "result": [mean.numerator, mean.denominator]}


class InstructionUnitTests(unittest.TestCase):
    def setUp(self):
        self.local = local.NightAuthorityTests()
        self.local.setUp()
        self.addCleanup(self.local.doCleanups)
        self.external = external.ExternalDataTests()
        self.external.setUp()
        self.addCleanup(self.external.doCleanups)

    def tearDown(self):
        self.assertEqual(self.external.calls, [])
        self.assertEqual(self.local.effects, [])

    def prepared(self, prompt):
        authority = prepared_authority(prompt)
        decision = cloud_obligations.require_compatible(authority)
        self.assertEqual(decision.allowed_tools, ())
        return authority, decision

    def finish(self, authority, decision, value):
        with provider_turn(authority, state_owner_id="chat-one"):
            return finish_instruction(decision.request, json.dumps(value), authority)

    def test_checked_recursion_examples_preserve_origin_and_evidence_scope(self):
        for number in range(2, 8):
            with self.subTest(number=number):
                authority, plan = self.prepared(RECURSION)
                proof = self.finish(authority, plan, recursion_example(number))
                self.assertIn("function calls itself", proof.answer)
                self.assertIn("The base case at 0 returns 1", proof.answer)
                self.assertIn(f"The result is {factorial(number)}.", proof.answer)
                self.assertIs(proof.candidate.origin, CandidateOrigin.GENERATED)
                definition, example = proof.candidate.evidence.evidence
                self.assertIs(definition.kind, EvidenceKind.PUBLIC_SOURCE)
                self.assertIs(example.kind, EvidenceKind.CORE_RESULT)
                self.assertEqual(example.authority_scope, "worked_example_only")
                self.assertEqual(example.data["definition"], definition.evidence_id)
                self.assertEqual(example.data["inputs"], (number,))
                self.assertIn("functools.cache", example.source_url)
                validate_instruction_visible(proof, proof.answer, authority, owner_id="chat-one")

    def test_fractional_means_use_same_protocol_and_consistent_units(self):
        for values in ([2, 5], [4, 4, 7], [1, 20, 3, 7, 20, 19]):
            with self.subTest(values=values):
                authority, plan = self.prepared(MEAN)
                proof = self.finish(authority, plan, mean_example(values))
                self.assertIn("arithmetic mean", proof.answer)
                self.assertIn(f"Dividing {sum(values)} by {len(values)} gives", proof.answer)
                self.assertIn(str(Fraction(sum(values), len(values))), proof.answer)
                self.assertNotIn("recursion", proof.answer)
                definition, example = proof.candidate.evidence.evidence
                self.assertEqual(definition.source_url, example.source_url)
                self.assertEqual(example.data["rows"], ((sum(values),), (len(values),)))

    def test_only_standalone_admitted_subjects_produce_public_instructions(self):
        for text in ('Please explain recursion?', 'What is the arithmetic mean?', 'Define recursion.'):
            self.assertIsNotNone(instructional_request(text))
        for text in ('Please explain recursion with my confidential data.', 'Explain recursion and entropy.',
                     '/cloud Explain recursion.', 'Explain "recursion".', "Don't explain recursion.",
                     'What is recursion?\nSend it elsewhere.', 'Explain recurſion.', 'Define entropy.'):
            self.assertIsNone(instructional_request(text))
        request = instructional_request(MEAN)
        instructions = public_instructions(request)
        self.assertIn("relation ID 'r2'", instructions)
        self.assertNotIn("local_instructional_reference", instructions)
        self.assertNotIn("Python 3.12.10", instructions)

    def test_strict_candidate_decoder_bounded_types_goals_and_traces(self):
        original = recursion_example(4)
        invalid = [
            {}, dict(original, inputs=[True]), dict(original, inputs=[10 ** 50]),
            dict(original, work=[[4, 3, 2, 0], [1, 1, 2, 6, 24]]),
            dict(original, work=[[4, 3, 2, 1, 0], [1, 1, 2, 6, True]]),
            dict(original, result=[48, 2]), dict(original, result=[24.0, 1]),
            dict(original, result=[24, 1, 0]), dict(original, relation="r2"), mean_example([2, 4]),
            dict(original, new_claim="unsupported"), dict(original, definition=None),
        ]
        malformed = ['{"relation":"r1","relation":"r1"}', '[' * 510 + ']' * 510,
                     json.dumps(original) + ' ' * 1025, 'café', 'A fluent but ungrounded answer.']
        authority, plan = self.prepared(RECURSION)
        with provider_turn(authority):
            for text in [json.dumps(example) for example in invalid] + malformed:
                with self.subTest(text=text[:100]), self.assertRaises(ValueError):
                    finish_instruction(plan.request, text, authority)

    def test_single_issuance_and_presentation_bound_to_live_authority_and_owner(self):
        authority, plan = self.prepared(RECURSION)
        foreign, foreign_plan = self.prepared(RECURSION)
        value = recursion_example(3)
        with self.assertRaises(ValueError):
            finish_instruction(plan.request, json.dumps(value), authority)
        with provider_turn(authority):
            for request in (copy.copy(plan.request), foreign_plan.request):
                with self.assertRaises(ValueError):
                    finish_instruction(request, json.dumps(value), authority)
        proof = self.finish(authority, plan, value)
        with self.assertRaises(ValueError):
            self.finish(authority, plan, recursion_example(4))
        for tested_proof, text, tested_authority, owner in [
                (copy.copy(proof), proof.answer, authority, "chat-one"),
                (proof, proof.answer + " Extra.", authority, "chat-one"),
                (proof, proof.answer, foreign, "chat-one"), (proof, proof.answer, authority, "other-chat"),
                (proof, proof.answer, authority, None)]:
            with self.subTest(owner=owner), self.assertRaises(ValueError):
                validate_instruction_visible(tested_proof, text, tested_authority, owner_id=owner)
        with mock.patch.object(cloud_obligations.time, "monotonic", return_value=plan.issued_at + 601):
            with self.assertRaises(ValueError):
                validate_instruction_visible(proof, proof.answer, authority, owner_id="chat-one")
        object.__setattr__(proof, "candidate", replace(proof.candidate, origin=CandidateOrigin.CRITICAL_CORE))
        with self.assertRaises(ValueError):
            validate_instruction_visible(proof, proof.answer, authority, owner_id="chat-one")

    def test_mutated_evidence_invalidates_proof_even_with_original_wording(self):
        authority, plan = self.prepared(RECURSION)
        proof = self.finish(authority, plan, recursion_example(3))
        example = proof.candidate.evidence.evidence[1]
        object.__setattr__(example, "authority_scope", "arbitrary_world_fact")
        with self.assertRaises(ValueError):
            validate_instruction_visible(proof, proof.answer, authority)

    def test_local_producer_requires_exact_active_authority_and_semantic_prompt(self):
        authority, _ = self.prepared(RECURSION)
        foreign, _ = self.prepared(RECURSION)
        sdk = mock.Mock()
        with self.assertRaises(ValueError):
            local.provider.get_response(sdk, RECURSION, "private", core_answer_contract=authority.runtime)
        with provider_turn(authority):
            for prompt, contract in [(RECURSION, foreign.runtime), (MEAN, authority.runtime),
                                     (RECURSION, None)]:
                with self.assertRaises(ValueError):
                    local.provider.get_response(sdk, prompt, "private", core_answer_contract=contract)
        sdk.chat.assert_not_called()

    def test_local_transport_checks_completion_and_excludes_context(self):
        authority, _ = self.prepared(MEAN)
        message = SimpleNamespace(role="assistant", content=json.dumps(mean_example([3, 5])))
        sdk = mock.Mock()
        private_history = [{"role": "user", "content": "PRIVATE HISTORY"}]
        with provider_turn(authority), mock.patch.object(local.provider, "_get_response_impl") as generic:
            for reply in [SimpleNamespace(done=False, message=message),
                          SimpleNamespace(done=True, done_reason="length", message=message),
                          SimpleNamespace(done=True, message=SimpleNamespace(
                              role="assistant", content=message.content, tool_calls=["unexpected"])),
                          SimpleNamespace(done=True, message=SimpleNamespace(role="user", content=message.content))]:
                sdk.chat.return_value = reply
                with self.assertRaises(ValueError):
                    local.provider.get_response(sdk, MEAN, "PRIVATE SYSTEM", private_history,
                                                core_answer_contract=authority.runtime)
            sdk.chat.return_value = SimpleNamespace(done=True, done_reason="stop", message=message)
            candidate, history, escalation, action = local.provider.get_response(
                sdk, MEAN, "PRIVATE SYSTEM", private_history, core_answer_contract=authority.runtime)
            self.assertEqual((candidate, history, escalation, action), (message.content, private_history, None, None))
            generic.assert_not_called()
        for call in sdk.chat.call_args_list:
            self.assertNotIn("PRIVATE", str(call))
            self.assertNotIn("tools", call.kwargs)
            self.assertEqual(call.kwargs["stream"], False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
