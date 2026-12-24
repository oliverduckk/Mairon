"""Exercise the real terminal publication statements without booting its device loop."""
import ast
import copy
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend([str(ROOT / "src"), str(ROOT / "tests")])
import test_core_int02a_instruction_application as app
from int02_quote_fixture import prepared_authority
from core import router
from core.authority_handoff import CoreAuthorityUnavailable, seal_prepared_turn
from core.conversation_state import append_visible_turn_to_model_history
from core.critical_response_safety import sanitise_visible_response
from core.provider_state import bounded_local_history
from core.routing_envelope import routing_envelope
from core.cloud_export import CloudExportDenied, issue_cloud_export_grant
from core.evidence import Evidence, EvidenceBundle


def terminal_publication(result, prompt, owner, sanitizer):
    # Run the actual emitter and final-response tail of the top-level terminal
    # loop. Device startup, credential loading and all other loop stages are
    # deliberately absent. The sole persistent sink is a recording journal.
    path = ROOT / "src/main.py"
    module = ast.parse(path.read_text(encoding="utf-8"))
    emitter = next(n for n in module.body if isinstance(n, ast.FunctionDef)
                   and n.name == "emit_final_response")
    loop, = [n for n in module.body if isinstance(n, ast.While)]
    start = next(i for i, n in enumerate(loop.body)
                 if isinstance(n, ast.Assign) and ast.unparse(n) == "published_answer = result.answer")
    journal = mock.Mock()
    state = dict(user_input=prompt, result=result, TERMINAL_SESSION_ID=owner, cloud_state=None,
                 response_timer=None, speak_next_response=True, local_state=[], mairon_instructions="local",
                 record_conversation_turn=journal, print=mock.Mock(), speak_response=mock.Mock(),
                 sanitise_visible_response=sanitizer, bounded_local_history=bounded_local_history,
                 append_visible_turn_to_model_history=append_visible_turn_to_model_history)
    exec(compile(ast.Module([emitter, *loop.body[start:]], type_ignores=[]), str(path), "exec"), state)
    journal.assert_called_once_with(user_text=prompt, assistant_text=state["last_assistant_answer"],
                                    channel="voice", response_seconds=None)
    state["speak_response"].assert_called_once_with(state["last_assistant_answer"])
    return state


class PresentationAndFallbackTests(unittest.TestCase):
    def setUp(self):
        fixture = app.local.NightAuthorityTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(self.assertEqual, fixture.effects, [])

    def cloud_result(self, raw):
        sdk = app.cloud.SDK(app.completed_candidate(app.AVERAGE))
        authority = prepared_authority(raw)
        result = router.route_message(None, {"module": app.cloud.provider, "client": sdk},
                                      raw, "private context", core_authority=authority, state_owner_id="terminal")
        self.assertEqual(len(sdk.calls), 1)
        self.assertEqual(sdk.calls[0]["tools"], [])
        return result

    def test_terminal_publishes_exact_accepted_mean(self):
        raw = "/cloud " + app.MEAN
        result = self.cloud_result(raw)
        self.assertIn("arithmetic mean", result.answer)
        state = terminal_publication(result, raw, "terminal", sanitise_visible_response)
        self.assertEqual(result.status, "answered")
        self.assertEqual(state["last_assistant_answer"], result.answer)
        self.assertEqual(state["local_state"][-2:], [{"role":"user", "content":raw},
                                                      {"role":"assistant", "content":result.answer}])

    def test_terminal_rejects_alteration_foreign_owner_or_turn(self):
        raw = "/cloud " + app.MEAN
        for prompt, owner, change in ((raw, "terminal", True), (raw, "other", False),
                                       ("/cloud " + app.RECURSION, "terminal", False)):
            with self.subTest(prompt=prompt, owner=owner, change=change):
                result = self.cloud_result(raw)
                sanitizer = (lambda *_: ("Changed display.", None)) if change else sanitise_visible_response
                state = terminal_publication(result, prompt, owner, sanitizer)
                self.assertEqual(result.status, "error")
                self.assertNotIn(state["last_assistant_answer"], ("Changed display.", result.answer))
                self.assertEqual(state["local_state"][-1]["content"], state["last_assistant_answer"])
                self.assertIsNone(state["cloud_state"])

    def test_fallback_cannot_replay_after_cloud_dispatch(self):
        raw = "/cloud " + app.MEAN
        result = self.cloud_result(raw)
        local = mock.Mock()
        with self.assertRaises(CoreAuthorityUnavailable):
            router.decline_cloud_escalation({"module":local, "client":object()}, app.MEAN, "local",
                                             core_authority=result.core_authority)
        local.get_response.assert_not_called()

    def test_forged_expired_or_mutated_unsupported_turn_cannot_fall_back(self):
        raw = "/cloud Explain photosynthesis."
        for kind in ("copied", "expired", "envelope", "evidence"):
            with self.subTest(kind=kind):
                decision = app.local.MaironCore().prepare_turn(raw)
                if kind == "evidence":
                    decision.answer_contract.evidence = EvidenceBundle(authority="local_model_knowledge",
                        evidence=[Evidence(claim="Fixture", provenance="test", confidence="limited",
                                           data={"priority": 1})])
                auth = seal_prepared_turn(decision)
                if kind == "copied":
                    auth = copy.copy(auth)
                elif kind == "envelope":
                    auth.turn.routing_envelope = routing_envelope(raw)
                elif kind == "evidence":
                    decision.answer_contract.evidence.evidence[0].data["priority"] = 2
                local, sdk = mock.Mock(), app.cloud.SDK()
                now = app.cloud_obligations.time.monotonic() + (601 if kind == "expired" else 0)
                with mock.patch.object(app.cloud_obligations.time, "monotonic", return_value=now), \
                        self.assertRaises(CoreAuthorityUnavailable):
                    router.route_message({"module":local, "client":object()},
                        {"module":app.cloud.provider,"client":sdk},raw,"",core_authority=auth)
                local.get_response.assert_not_called()
                self.assertEqual(sdk.calls, [])

    def test_plain_preparation_cannot_issue_an_explicit_instruction_grant(self):
        auth = prepared_authority(app.MEAN)
        with self.assertRaises(CloudExportDenied):
            issue_cloud_export_grant(auth, app.MEAN, purpose="explicit_cloud_request")

    def test_optional_decline_cannot_transfer_pending_local_workflow(self):
        import test_core_int01_workflow_continuations as old
        original = old.WorkflowTests()
        original.setUp()
        self.addCleanup(original.doCleanups)
        application = original.f.app()
        original.route(application)
        original.e.calls.clear()
        text = "What if I go via Castle Hill?"
        sidecar = application.workflow_state
        sidecar.begin(text, application.session_id)
        with old.workflows.preparing(sidecar, application.session_id, text):
            authority = seal_prepared_turn(application.core.prepare_turn(text))
        for owner, state in (("other", sidecar), (application.session_id, None)):
            with self.assertRaises(CoreAuthorityUnavailable):
                router.decline_cloud_escalation(application.local_ai, text, application.instructions,
                    core_authority=authority, state_owner_id=owner, workflow_state=state)
        self.assertEqual(original.e.calls, [])
        sidecar.clear()
        with self.assertRaises(CoreAuthorityUnavailable):
            router.decline_cloud_escalation(application.local_ai, text, application.instructions,
                core_authority=authority, state_owner_id=application.session_id, workflow_state=sidecar)
        self.assertEqual(original.e.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
