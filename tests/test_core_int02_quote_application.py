"""INT-02 quotation through the ordinary application ingress and final history.

Both external adapters record synthetic requests. No device, private store,
network, system GUI or live SDK client is used.
"""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend([str(ROOT / "src"), str(ROOT / "tests")])
import test_core_int02_cloud_tool_completion as cloud
import test_core_sec01_night_authority as local
import application_service


def typed(value):
    if isinstance(value, dict):
        return SimpleNamespace(**{key: typed(item) for key, item in value.items()})
    if isinstance(value, list):
        return [typed(item) for item in value]
    return value


class QuoteApplicationTests(unittest.TestCase):
    def setUp(self):
        self.local = local.NightAuthorityTests()
        self.local.setUp()
        self.addCleanup(self.local.doCleanups)
        self.external = cloud.fixture.ExternalDataTests()
        self.external.setUp()
        self.addCleanup(self.external.doCleanups)

    def submit(self, channel="text", final=None, source=None):
        app = self.local.app()
        sdk = cloud.SDK(typed(cloud.response(calls=[cloud.function()])),
                        final or (lambda payload: typed(cloud.select_first(payload))))
        app.cloud_ai = {"module": cloud.provider, "client": sdk}
        app.local_state = [{"role": "user", "content": cloud.PRIVATE}]
        text = "/cloud " + cloud.PROMPT
        with mock.patch.object(self.external, "extract", side_effect=cloud.recorded_extract(
                self.external, source or cloud.SOURCE)), mock.patch.object(
                app.core, "prepare_turn", wraps=app.core.prepare_turn) as prepare:
            reply = app.submit_text(text, channel=channel)
        prepare.assert_called_once_with(text)
        self.assertEqual(self.local.effects, [])
        self.assertNotIn(cloud.PRIVATE, json.dumps(sdk.calls))
        self.assertIsNone(app.cloud_state)
        return app, sdk, reply

    def test_text_and_voice_exact_visible_persisted_and_model_history(self):
        paragraph = 'The penguin habitat includes ![pic](https://example.com/pic) and <img src="x">.'
        for channel in ("text", "voice"):
            with self.subTest(channel=channel), mock.patch.object(application_service, "record_chat_turn") as write:
                self.external.calls.clear()
                app, sdk, reply = self.submit(channel, source=paragraph)
                self.assertEqual(reply.status, "answered", reply.answer)
                self.assertIn("\n" + paragraph + "\n", reply.answer)
                self.assertEqual((len(sdk.calls), len(self.external.calls)), (2, 1))
                self.assertTrue(all(call["store"] is False and call["previous_response_id"] is None
                                    for call in sdk.calls))
                write.assert_called_once()
                self.assertEqual(write.call_args.kwargs["assistant_text"], reply.answer)
                self.assertEqual([m["content"] for m in app.local_state if m["role"] == "assistant"],
                                 [reply.answer])
                print("INT02_APP_QUOTE", channel, "sdk=2 reads=1 persisted=1 history=1")

    def test_sanitizer_change_cannot_be_recorded_as_success(self):
        with mock.patch.object(application_service, "sanitise_visible_response",
                               return_value=("Changed after selection.", None)), mock.patch.object(
                                   application_service, "record_chat_turn") as write:
            app, sdk, reply = self.submit()
        self.assertEqual(reply.status, "error")
        self.assertIn("could not be safely displayed", reply.answer)
        self.assertEqual(write.call_args.kwargs["assistant_text"], reply.answer)
        self.assertEqual(app.local_state[-1]["content"], reply.answer)
        self.assertEqual((len(sdk.calls), len(self.external.calls)), (2, 1))

    def test_invalid_selection_after_read_has_no_local_replay(self):
        with mock.patch.object(local.provider, "get_response", side_effect=AssertionError("Unexpected replay")) as fallback:
            _, sdk, reply = self.submit(final=typed(cloud.final('{"selection":"unissued"}')))
        fallback.assert_not_called()
        self.assertEqual(reply.status, "error")
        self.assertIn("may have completed", reply.answer)
        self.assertEqual((len(sdk.calls), len(self.external.calls)), (2, 1))

    def test_pre_dispatch_fallback_uses_one_sealed_turn(self):
        from tools.tool_admission import current_turn_authority
        app = self.local.app()
        sdk = cloud.SDK()
        app.cloud_ai = {"module": cloud.provider, "client": sdk}
        observed = []
        def reply(client, prompt, instructions, history, **kwargs):
            observed.append((current_turn_authority(), kwargs["core_answer_contract"]))
            return "Local fixture answer.", history, None, None
        with mock.patch.object(app.core, "prepare_turn", wraps=app.core.prepare_turn) as prepare, \
                mock.patch.object(local.provider, "get_response", side_effect=reply), \
                mock.patch.object(application_service, "seal_prepared_turn",
                                  wraps=application_service.seal_prepared_turn) as seal:
            result = app.submit_text("/cloud Explain photosynthesis.")
        self.assertEqual(result.answer, "Local fixture answer.")
        self.assertEqual((prepare.call_count, seal.call_count, len(observed)), (1, 1, 1))
        authority, runtime = observed[0]
        self.assertIs(authority.runtime, runtime)
        self.assertIs(authority.contract, seal.call_args.args[0].answer_contract)
        self.assertEqual((sdk.calls, self.external.calls, self.local.effects), ([], [], []))

    def test_source_changed_after_admission_is_blocked_before_second_sdk(self):
        consume = cloud.cloud_export.CloudExportGrant.consume
        def change_after_packet(grant, stage, prompt):
            if stage == "followup":
                grant._catalogue.source["content"] += " synthetic alteration"
            return consume(grant, stage, prompt)
        with mock.patch.object(cloud.cloud_export.CloudExportGrant, "consume", change_after_packet):
            _, sdk, result = self.submit()
        self.assertEqual(result.status, "error")
        self.assertEqual((len(sdk.calls), len(self.external.calls)), (1, 1))

    def test_missing_reported_source_does_not_become_attribution(self):
        record = cloud.recorded_extract
        def without_reported_url(adapter, content):
            def extract(**payload):
                response = record(adapter, content)(**payload)
                del response["results"][0]["url"]
                return response
            return extract
        with mock.patch.object(cloud, "recorded_extract", without_reported_url):
            _, sdk, result = self.submit()
        self.assertEqual(result.status, "error")
        self.assertEqual((len(sdk.calls), len(self.external.calls)), (1, 1))

    def test_second_grant_cannot_repeat_dispatched_turn(self):
        from int02_quote_fixture import quote_authority
        from tools.tool_admission import provider_turn
        sdk = cloud.SDK(cloud.response("Unsupported initial prose"))
        auth = quote_authority()
        for _ in range(2):
            grant = cloud.cloud_export.issue_cloud_export_grant(
                auth, cloud.PROMPT, purpose="explicit_cloud_request", backend_client=sdk)
            initial = cloud.cloud_export.admit_cloud_initial(grant, cloud.PROMPT)
            with provider_turn(auth), self.assertRaises(cloud.cloud_export.CloudExportDenied):
                cloud.provider.get_response(sdk, cloud.PROMPT, initial.payload["instructions"],
                                            core_answer_contract=auth.runtime, cloud_export=grant)
        self.assertEqual((len(sdk.calls), len(self.external.calls)), (1, 0))

    def test_code_fence_interior_is_never_offered_as_a_paragraph(self):
        _, sdk, result = self.submit(source="A page\n\n~~~\n\npenguin habitat inside code\n\n~~~")
        self.assertEqual(result.status, "error")
        self.assertEqual((len(sdk.calls), len(self.external.calls)), (1, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
