"""Local independence, explicit grant purpose and stateless release boundaries."""
import copy
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend([str(ROOT / "src"), str(ROOT / "tests")])
import test_core_int02a_instruction_application as fixtures
from core import cloud_export, router
from core.authority_handoff import CoreAuthorityUnavailable, seal_prepared_turn
from int02_quote_fixture import prepared_authority, QUOTE_PROMPT
from tools.tool_admission import current_turn_authority


class LocalFirstReleaseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.InstructionApplicationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_native_local_explanations_with_no_cloud_backend(self):
        for task in (fixtures.RECURSION, fixtures.MEAN, "Explain photosynthesis."):
            with self.subTest(task=task):
                app, sdk = self.fixture.application()
                app.cloud_ai = None
                prose = "A complete synthetic local explanation."
                def ordinary(**options):
                    authority = current_turn_authority()
                    self.assertIs(authority.runtime, options["core_answer_contract"])
                    self.assertEqual(authority.runtime.authority, "local_model_knowledge")
                    self.assertEqual(authority.runtime.epistemic_mode, "stable_model_knowledge")
                    self.assertIs(options["allow_cloud_escalation"], False)
                    with self.assertRaises(CoreAuthorityUnavailable):
                        authority.require_cloud()
                    return prose, [], None, None
                with mock.patch.object(fixtures.local.provider, "_get_response_impl", side_effect=ordinary) as generate, \
                        mock.patch.object(fixtures.local.provider, "_instruction_proposal") as structured:
                    reply = app.submit_text(task)
                generate.assert_called_once()
                structured.assert_not_called()
                self.assertEqual(reply.answer, prose)
                self.fixture.assert_saved(app, task, reply)
                self.assertEqual(sdk.calls, [])

    def test_prose_only_local_model_with_optional_cloud_configured(self):
        for task, expected in ((fixtures.RECURSION, "The result is 2."), (fixtures.MEAN, "3/2")):
            with self.subTest(task=task):
                app, sdk = self.fixture.application()
                draft = "An unsupported model claim that must never be published."
                response = SimpleNamespace(done=True, message=SimpleNamespace(role="assistant", content=draft))
                with mock.patch.object(self.fixture.local.model, "chat", return_value=response) as model:
                    reply = app.submit_text(task)
                model.assert_called_once()
                self.assertNotIn("format", model.call_args.kwargs)
                self.assertNotIn("tools", model.call_args.kwargs)
                self.assertIn(expected, reply.answer)
                self.assertNotIn(draft, reply.answer)
                self.fixture.assert_saved(app, task, reply)
                self.assertEqual(sdk.calls, [])

    def test_grant_purpose_matches_raw_turn_for_both_cloud_capabilities(self):
        for task in (fixtures.RECURSION, QUOTE_PROMPT):
            for explicit in (False, True):
                with self.subTest(task=task, explicit=explicit):
                    authority = prepared_authority(("/cloud " if explicit else "") + task)
                    good = "explicit_cloud_request" if explicit else "approved_cloud_escalation"
                    bad = "approved_cloud_escalation" if explicit else "explicit_cloud_request"
                    sdk = fixtures.cloud.SDK()
                    with self.assertRaises(cloud_export.CloudExportDenied):
                        cloud_export.issue_cloud_export_grant(authority, task, purpose=bad, backend_client=sdk)
                    grant = cloud_export.issue_cloud_export_grant(authority, task, purpose=good, backend_client=sdk)
                    self.assertEqual(cloud_export.admit_cloud_initial(grant, task).payload["input"], task)
                    self.assertEqual(sdk.calls, [])

    def test_copied_plain_quote_turn_cannot_mint_an_approved_grant(self):
        decision = fixtures.local.MaironCore().prepare_turn(QUOTE_PROMPT)
        decision.turn = copy.copy(decision.turn)
        authority = seal_prepared_turn(decision)
        sdk = fixtures.cloud.SDK()
        with self.assertRaises(cloud_export.CloudExportDenied):
            cloud_export.issue_cloud_export_grant(authority, QUOTE_PROMPT,
                purpose="approved_cloud_escalation", backend_client=sdk)
        self.assertEqual(sdk.calls, [])

    def test_approved_context_only_followup_requests_restatement_without_dispatch(self):
        text = "Can you elaborate?"
        sdk = fixtures.cloud.SDK()
        local = mock.Mock()
        result = router.approve_cloud_escalation(
            {"module": fixtures.cloud.provider, "client": sdk}, text, "private context",
            local_ai={"module": local, "client": object()}, core_authority=prepared_authority(text),
            cloud_state={"previous_response_id": "opaque-private-history"}, state_owner_id="release")
        self.assertIn("restate", result.answer.lower())
        self.assertIsNone(result.cloud_state)
        local.get_response.assert_not_called()
        self.assertEqual(sdk.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
