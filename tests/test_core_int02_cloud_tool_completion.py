"""INT-02 F10: bounded SDK completion through real admission and recorded sinks.

No real network/device/store effects. The unchanged SEC-02 fixture establishes
the synthetic environment and records the final public-service adapter calls.
"""
import copy
from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace as N
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend([str(ROOT / 'src'), str(ROOT / 'tests')])
import test_core_sec02_external_data as fixture
from ai import openai_provider as provider
from core import cloud_export, router
from core.authority_handoff import CoreAuthorityUnavailable
from core.authority_handoff import seal_prepared_turn
from core.answer_contract import AnswerContract
from core.provider_state import CloudContinuation
from tools.tool_admission import provider_turn

URL = 'https://example.com/penguins'
PROMPT = 'Read '+URL+' and quote from the extracted text, in its original language, one complete paragraph containing the exact phrase penguin habitat?'
SOURCE = 'Synthetic public page\n\nThe phrase penguin habitat appears in this complete paragraph.\n\nAnother penguin habitat paragraph describes coastal sites.'
PRIVATE = 'UNEXPORTED_PRIVATE_ERROR_667299'


def public_authority(prompt):
    """Genuine post-policy Core authority, with no flag substitution."""
    from core.orchestrator import MaironCore
    from core.conversation_claim_boundary import apply_conversational_claim_boundary
    decision = MaironCore().prepare_turn(prompt)
    apply_conversational_claim_boundary(turn=decision.turn, route=decision.epistemic_route,
                                       contract=decision.answer_contract)
    return seal_prepared_turn(decision)


def function(name='web_read', arguments=None, call_id='call_public'):
    if arguments is None:
        arguments = {'web_search': {'query': 'penguin habitats', 'topic': 'general', 'time_range': 'none'},
                     'web_read': {'url': 'https://example.com/penguins', 'focus': ''},
                     'get_weather': {'location': 'Sydney'}}.get(name, {})
    return {'type': 'function_call', 'status': 'completed', 'name': name,
            'arguments': json.dumps(arguments) if isinstance(arguments, dict) else arguments,
            'call_id': call_id}


def message(text='Synthetic public answer.'):
    return {'type': 'message', 'role': 'assistant', 'status': 'completed',
            'content': [{'type': 'output_text', 'text': text}]}


def response(text='Synthetic public answer.', *, identity='resp_initial', previous=None, calls=None):
    return {'id': identity, 'status': 'completed', 'previous_response_id': previous,
            'output': [message(text)] if calls is None else calls,
            'output_text': text if calls is None else ''}


def final(text='Synthetic public answer.'):
    return response(text, identity='resp_final', previous=None)


class SDK:
    def __init__(self, *results, callback=None):
        self.results = results
        self.calls = []
        self.responses = self
        self.callback = callback

    def create(self, **payload):
        self.calls.append(copy.deepcopy(payload))
        if self.callback:
            self.callback(len(self.calls))
        item = self.results[len(self.calls) - 1]
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(payload)
        return copy.deepcopy(item)


def select_first(payload):
    catalogue = json.loads(payload['input'][1]['output'])
    return final(json.dumps({'selection': catalogue['paragraphs'][0]['id']}))


def recorded_extract(fixture, content=SOURCE):
    def extracted(**payload):
        fixture.calls.append(('tavily.extract', copy.deepcopy(payload)))
        return {'results': [{'url': URL, 'raw_content': content}]}
    return extracted


class CloudToolCompletionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.ExternalDataTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        patcher = mock.patch.object(self.fixture, 'extract', side_effect=recorded_extract(self.fixture))
        patcher.start(); self.addCleanup(patcher.stop)
        self.records = []
        self.addCleanup(self.report)

    def report(self):
        print('INT02_F10_COUNTERS ' + json.dumps({'method': self._testMethodName,
              'cases': self.records, 'real_effects': 0}))

    def invoke(self, sdk, *, prompt=PROMPT, auth=None, callback=None):
        auth = auth or public_authority('/cloud ' + prompt)
        grant = cloud_export.issue_cloud_export_grant(auth, prompt,
            purpose='explicit_cloud_request', backend_client=sdk)
        instructions = cloud_export.admit_cloud_initial(grant, prompt).payload['instructions']
        if callback:
            callback(grant)
        with provider_turn(auth):
            return provider.get_response(sdk, prompt, instructions,
                core_answer_contract=auth.runtime, cloud_export=grant)

    def deny(self, sdk, *, expected_requests, expected_effects, label, callback=None, prompt=PROMPT):
        before = len(self.fixture.calls)
        with self.assertRaises(cloud_export.CloudExportDenied) as failure:
            self.invoke(sdk, prompt=prompt, callback=callback)
        self.assertEqual(len(sdk.calls), expected_requests)
        effects = len(self.fixture.calls) - before
        self.assertEqual(effects, expected_effects)
        self.assertNotIn(PRIVATE, str(failure.exception))
        self.assertNotIn(PRIVATE, json.dumps(sdk.calls))
        self.records.append({'case': label, 'sdk': len(sdk.calls), 'public_sink': effects,
                             'completed_handle': False})
        return failure.exception

    def route(self, sdk, *, prompt=PROMPT, auth=None, previous=None, owner='one', approved=False):
        auth = auth or public_authority(prompt if approved else '/cloud ' + prompt)
        args = ({'module': provider, 'client': sdk}, prompt, PRIVATE)
        options = dict(local_state=[{'role': 'user', 'content': PRIVATE}], cloud_state=previous,
                       core_authority=auth, state_owner_id=owner)
        if approved:
            return router.approve_cloud_escalation(*args, **options)
        return router.route_message({'module': object(), 'client': object()}, args[0],
                                    '/cloud ' + prompt, PRIVATE, **options)

    def test_01_completed_no_tool_is_not_a_verified_quotation(self):
        for item in (response(), {k:v for k,v in response().items() if k != 'output_text'}):
            self.deny(SDK(item), expected_requests=1, expected_effects=0, label='unverified_no_tool')

    def test_02_real_core_public_read_and_stateless_answer_only_selection(self):
        sdk = SDK(response(calls=[function()]), select_first)
        result = self.route(sdk)
        self.assertEqual(result.status, 'answered')
        self.assertIn('The phrase penguin habitat appears in this complete paragraph.', result.answer)
        self.assertIsNone(result.cloud_state)
        self.assertEqual(len(sdk.calls), 2)
        self.assertEqual(len(self.fixture.calls), 1)
        for payload in sdk.calls:
            self.assertFalse(payload['store'])
            self.assertIsNone(payload['previous_response_id'])
            self.assertFalse(payload['parallel_tool_calls'])
        payload=sdk.calls[1]
        self.assertEqual(payload['tools'], [])
        self.assertEqual(payload['tool_choice'], 'none')
        self.assertEqual(len(payload['input']), 2)
        self.assertEqual(payload['input'][0]['call_id'], payload['input'][1]['call_id'])
        self.assertLessEqual(len(payload['input'][1]['output'].encode('utf-8')), 13500)
        self.assertNotIn(PRIVATE, json.dumps(sdk.calls))
        self.records.append({'case':'genuine_core_quote', 'sdk':2, 'public_sink':1, 'completed_handle':False})

    def test_03_initial_multiple_mixed_unknown_and_invalid_arguments_no_effects(self):
        bad_raw = ['{bad', '[]', '{"query":"penguin habitats","query":"other"}',
                   '{"query":"penguin habitats","unknown":"extra"}',
                   '{"query":42}', '{"url":"'+URL+'","url":"'+URL+'","focus":""}', None]
        cases = [('multiple', [function(), function('web_read', call_id='call_read')]),
                 ('duplicate_ids', [function(), function()]),
                 ('mixed', [message(), function()]),
                 ('unknown_tool', [function('create_calendar_event')]),
                 ('missing_call_id', [function(call_id=None)]),
                 ('bad_call_id', [function(call_id='bad id')]),
                 ('different_public_url', [function(arguments={'url': URL + '/different', 'focus': ''})]),
                 ('unexpected_focus', [function(arguments={'url': URL, 'focus': 'penguin habitat'})]),
                 ('missing_focus', [function(arguments={'url': URL})])]
        for index, raw in enumerate(bad_raw):
            item = function()
            item['arguments'] = raw
            cases.append(('bad_arguments_' + str(index), [item]))
        for label, items in cases:
            with self.subTest(case=label):
                self.deny(SDK(response(calls=items)), expected_requests=1, expected_effects=0, label=label)

    def test_04_initial_malformed_failed_and_refusal_never_complete(self):
        cases = []
        for field, value in [('id', None), ('id', 'bad id'), ('status', 'incomplete'),
                ('status', None),
                ('status', 'failed'), ('status', 'in_progress'), ('error', {'message': PRIVATE}),
                ('incomplete_details', {'reason': 'max_output_tokens'}), ('output', None),
                ('output', []), ('previous_response_id', 'resp_foreign')]:
            item = response()
            item[field] = value
            cases.append((field + '_' + str(len(cases)), item))
        for text in ['', '  \n', '...']:
            cases.append(('empty_' + str(len(cases)), response(text)))
        refusal = response()
        refusal['output'][0]['content'] = [{'type': 'refusal', 'refusal': PRIVATE}]
        cases.append(('refusal', refusal))
        disagreement = response()
        disagreement['output_text'] = 'Unmatched answer'
        cases.append(('text_disagreement', disagreement))
        unfinished = response(calls=[function()])
        unfinished['output'][0]['status'] = 'in_progress'
        cases.append(('unfinished_function', unfinished))
        reasoning = response()
        reasoning['output'].insert(0, {'type': 'reasoning', 'status': 'in_progress'})
        cases.append(('unfinished_reasoning', reasoning))
        unknown = response()
        unknown['output'].insert(0, {'type': 'future_unreviewed_output'})
        cases.append(('unknown_output', unknown))
        flat_mixed = response(calls=[function()])
        flat_mixed['output_text'] = 'Already finished.'
        cases.append(('modern_flat_mixed', flat_mixed))
        bad_role = response()
        bad_role['output'][0]['role'] = 'user'
        cases.append(('nonassistant_message', bad_role))
        cases.append(('missing_status_legacy',N(id='resp_legacy',output=[],output_text='Synthetic answer.')))
        for label, item in cases:
            with self.subTest(case=label):
                self.deny(SDK(item), expected_requests=1, expected_effects=0, label=label)

    def test_05_final_pending_failed_mixed_and_empty_have_no_handle_or_second_effect(self):
        pending = final()
        pending['output'] = [function('web_read', call_id='call_read')]
        pending['output_text'] = ''
        mixed = copy.deepcopy(pending)
        mixed['output'].append(message())
        cases = [('second_call', pending), ('second_mixed', mixed), ('empty', final('')), ('space', final(' \n'))]
        for field, value in [('status', 'incomplete'), ('status', 'failed'), ('id', None),
                ('id', 'bad id'), ('id', 'resp_initial'), ('previous_response_id', 'resp_foreign'),
                ('output', []), ('output', None), ('error', {'message': PRIVATE})]:
            item = final()
            item[field] = value
            cases.append((field + '_' + str(len(cases)), item))
        refusal = final()
        refusal['output'][0]['content'] = [{'type': 'refusal', 'refusal': PRIVATE}]
        cases.append(('refusal', refusal))
        for label, item in cases:
            with self.subTest(case=label):
                error = self.deny(SDK(response(calls=[function()]), item), expected_requests=2,
                                  expected_effects=1, label=label)
                self.assertTrue(error.possible_prior_tool_effect)
                self.assertIn('may have completed', str(error))

    def test_06_sdk_exceptions_and_tool_exception_no_retry_or_sensitive_error(self):
        self.deny(SDK(RuntimeError(PRIVATE)), expected_requests=1, expected_effects=0, label='first_sdk_exception')
        error = self.deny(SDK(response(calls=[function()]), RuntimeError(PRIVATE)),
                          expected_requests=2, expected_effects=1, label='second_sdk_exception')
        self.assertTrue(error.possible_prior_tool_effect)
        with mock.patch.object(self.fixture, 'extract', side_effect=RuntimeError(PRIVATE)):
            error = self.deny(SDK(response(calls=[function()])), expected_requests=1,
                              expected_effects=0, label='service_exception')
        self.assertTrue(error.possible_prior_tool_effect)

    def test_07_mid_request_revocation_expiry_and_policy_mutation_deny_effects(self):
        for label, mutation in [('revoke', lambda grant: grant.revoke()),
                ('expire', lambda grant: setattr(grant, '_created', grant._created - 601)),
                ('policy_swap', lambda grant: setattr(grant, 'policy_flags', (False, True, True)))]:
            with self.subTest(case=label):
                captured = []
                sdk = SDK(response(calls=[function()]), callback=lambda count: mutation(captured[0]))
                self.deny(sdk, expected_requests=1, expected_effects=0, label=label,
                          callback=captured.append)

    def test_08_followup_revocation_and_receipt_rejection_zero_result_egress(self):
        for label in ['revoked', 'cloned', 'tampered']:
            with self.subTest(case=label):
                from tools import web_tools
                genuine = web_tools.web_read
                captured = []
                def altered(*args, **kwargs):
                    result = genuine(*args, **kwargs)
                    self.assertTrue(result['success'])
                    if label == 'revoked':
                        captured[0].revoke()
                    elif label == 'cloned':
                        return copy.deepcopy(result)
                    else:
                        result['content'] = PRIVATE
                    return result
                # Fault injection wraps the genuine final sink and genuine
                # receipt: no positive path replaces S2 or receipt admission.
                with mock.patch('tools.tool_registry.web_read', side_effect=altered):
                    self.deny(SDK(response(calls=[function()])), expected_requests=1,
                              expected_effects=1, label=label, callback=captured.append)

    def test_09_direct_missing_current_and_foreign_authority_zero_sdk(self):
        sdk = SDK(response())
        with self.assertRaises(cloud_export.CloudExportDenied):
            provider.get_response(sdk, PROMPT, 'untrusted')
        auth = public_authority('/cloud ' + PROMPT)
        foreign = public_authority('/cloud ' + PROMPT)
        for current in (None, foreign):
            grant = cloud_export.issue_cloud_export_grant(auth, PROMPT,
                purpose='explicit_cloud_request', backend_client=sdk)
            instruction = cloud_export.admit_cloud_initial(grant, PROMPT).payload['instructions']
            if current is None:
                with self.assertRaises(cloud_export.CloudExportDenied):
                    provider.get_response(sdk, PROMPT, instruction, core_answer_contract=auth.runtime, cloud_export=grant)
            else:
                with provider_turn(current), self.assertRaises(cloud_export.CloudExportDenied):
                    provider.get_response(sdk, PROMPT, instruction, core_answer_contract=auth.runtime, cloud_export=grant)
        grant = cloud_export.issue_cloud_export_grant(auth, PROMPT,
            purpose='explicit_cloud_request', backend_client=sdk)
        instruction = cloud_export.admit_cloud_initial(grant, PROMPT).payload['instructions']
        with provider_turn(auth), self.assertRaises(cloud_export.CloudExportDenied):
            provider.get_response(sdk, PROMPT, instruction, core_answer_contract=copy.deepcopy(auth.runtime), cloud_export=grant)
        self.assertEqual(sdk.calls, [])
        self.assertEqual(self.fixture.calls, [])
        self.records.append({'case': 'raw_missing_foreign', 'sdk': 0, 'public_sink': 0})

    def test_10_approved_quote_has_no_s4_handle_and_ignores_restored_state(self):
        for previous in (None, 'resp_old', {'response_id':'resp_old'}):
            self.fixture.calls.clear()
            sdk=SDK(response(calls=[function()]), select_first)
            result=self.route(sdk, approved=True, previous=previous)
            self.assertEqual(result.status, 'answered')
            self.assertIsNone(result.cloud_state)
            self.assertTrue(all(p['previous_response_id'] is None for p in sdk.calls))
            self.assertEqual(len(self.fixture.calls),1)
        # Required general S4 continuation is retained in original regression
        # tests; this profile does not claim to implement that capability.

    def test_11_real_core_unsupported_turn_falls_back_once_with_same_authority(self):
        prompt='Recommend one book to read'
        auth=public_authority('/cloud '+prompt)
        sdk=SDK(response())
        calls=[]
        def local(*args, **kwargs):
            from tools.tool_admission import current_turn_authority
            calls.append(current_turn_authority())
            self.assertIs(kwargs['core_answer_contract'], auth.runtime)
            self.assertFalse(kwargs['allow_cloud_escalation'])
            return 'Offline local answer.', [], None, None
        result=router.route_message({'module':N(get_response=local),'client':object()},
            {'module':provider,'client':sdk}, '/cloud '+prompt, PRIVATE,
            core_authority=auth, state_owner_id='one')
        self.assertEqual(result.answer,'Offline local answer.')
        self.assertEqual(calls,[auth])
        self.assertEqual(result.provider_kind,'local_fallback')
        self.assertEqual(sdk.calls,[]);self.assertEqual(self.fixture.calls,[])

    def test_12_router_failure_retains_truthful_prior_effect_indicator(self):
        sdk = SDK(response(calls=[function()]), RuntimeError(PRIVATE))
        with self.assertRaises(cloud_export.CloudExportDenied) as failure:
            self.route(sdk)
        self.assertTrue(failure.exception.possible_prior_tool_effect)
        self.assertIn('may have completed', str(failure.exception))
        self.assertNotIn(PRIVATE, str(failure.exception))
        self.assertEqual(len(sdk.calls), 2)
        self.assertEqual(len(self.fixture.calls), 1)
        self.records.append({'case': 'router_failure', 'sdk': 2, 'public_sink': 1, 'completed_handle': False})

    def test_13_same_id_cannot_bypass_lineage(self):
        # Change only the property under test. The exact selection would
        # otherwise succeed, so the selector cannot mask a lineage failure.
        def invalid_final(field, payload):
            value = select_first(payload)
            if field == 'reused_id':
                value['id'] = 'first-opaque-id'
            elif field == 'missing_message_status':
                del value['output'][0]['status']
            return value

        for field in ('reused_id', 'missing_message_status'):
            with self.subTest(field=field):
                self.fixture.calls.clear()
                sdk = SDK(response(calls=[function()], identity='first-opaque-id'),
                          lambda payload: invalid_final(field, payload))
                with self.assertRaises(cloud_export.CloudExportDenied):
                    self.route(sdk)
                self.assertEqual(len(sdk.calls), 2)
                self.assertEqual(len(self.fixture.calls), 1)
                self.records.append({'case': field, 'sdk': 2, 'public_sink': 1, 'completed_handle': False})


if __name__ == '__main__':
    unittest.main(verbosity=2)
