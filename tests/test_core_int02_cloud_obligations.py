"""INT-02 F09 sealed policy, router and actual Core compatibility checks.

Synthetic SDK and final external adapters only. Original tests are untouched.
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
import test_core_sec01_night_authority as night
import test_core_int02_cloud_tool_completion as completion
from core.answer_contract import AnswerContract
from core.authority_handoff import seal_prepared_turn, CoreAuthorityUnavailable
from core.conversation_claim_boundary import apply_conversational_claim_boundary
from core import cloud_export, router
from ai import openai_provider
from tools.tool_admission import provider_turn

PROMPT = completion.PROMPT
PRIVATE = 'UNEXPORTED_PRIVATE_CONTEXT_8812'


def prepared(*, approved=False, **changes):
    decision = night.MaironCore().prepare_turn(PROMPT if approved else '/cloud ' + PROMPT)
    apply_conversational_claim_boundary(turn=decision.turn, route=decision.epistemic_route,
                                       contract=decision.answer_contract)
    for key, value in changes.items():
        setattr(decision.answer_contract, key, value)
        if key == 'intent':
            decision.turn.intent = value
    return seal_prepared_turn(decision)



class CloudObligationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.ExternalDataTests(); self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        patcher = mock.patch.object(self.fixture, 'extract', side_effect=completion.recorded_extract(self.fixture))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.counters = []
        self.addCleanup(lambda: print('INT02_F09_COUNTERS '+json.dumps(self.counters)))

    def route(self, auth, sdk, prompt=PROMPT, approved=False):
        cloud = {'module': openai_provider, 'client': sdk}
        kwargs = dict(core_authority=auth, state_owner_id='owner', local_state=[PRIVATE])
        if approved:
            return router.approve_cloud_escalation(cloud, prompt, PRIVATE, **kwargs)
        return router.route_message({'module': object(), 'client': object()}, cloud,
            '/cloud '+prompt, PRIVATE, **kwargs)

    def denial(self, auth, *, label, sdk=None):
        sdk = sdk or completion.SDK(completion.response())
        with self.assertRaises(CoreAuthorityUnavailable):
            auth.require_cloud()
        with self.assertRaises((CoreAuthorityUnavailable, cloud_export.CloudExportDenied)):
            self.route(auth, sdk, approved=True)
        self.assertEqual(sdk.calls, [])
        self.assertEqual(self.fixture.calls, [])
        self.counters.append({'case':label, 'sdk':0, 'sink':0})

    def test_01_real_post_policy_core_rule_matrix(self):
        local = night.NightAuthorityTests(); local.setUp(); self.addCleanup(local.doCleanups)
        for text in ('Recommend one book to read', 'Recommend ONE useful skill to learn', '/cloud Hello!'):
            decision = night.MaironCore().prepare_turn(text)
            apply_conversational_claim_boundary(turn=decision.turn, route=decision.epistemic_route,
                                               contract=decision.answer_contract)
            auth = seal_prepared_turn(decision)
            sdk = completion.SDK(completion.response())
            with self.assertRaises(CoreAuthorityUnavailable):
                self.route(auth, sdk, prompt=text.removeprefix('/cloud '), approved=True)
            self.assertEqual(sdk.calls, [])
            print('INT02_CORE_RULE_MATRIX '+json.dumps({'prompt':text, 'intent':auth.runtime.intent,
                'mode':auth.runtime.epistemic_mode, 'rules':[{'rule':r,'disposition':'unsupported; pre-SDK denial'}
                    for r in auth.runtime.forbidden_behaviours], 'sdk':0}))

    def test_02_eligible_typed_router_and_approved_flow(self):
        for approved in (False, True):
            self.fixture.calls.clear()
            auth = prepared(approved=approved)
            sdk = completion.SDK(completion.response(calls=[completion.function()]), completion.select_first)
            result = self.route(auth, sdk, approved=approved)
            self.assertEqual(result.status, 'answered')
            self.assertIsNone(result.cloud_state)
            self.assertIn('The phrase penguin habitat appears in this complete paragraph.', result.answer)
            self.assertEqual((len(sdk.calls),len(self.fixture.calls)), (2,1))
            self.assertNotIn(PRIVATE, json.dumps(sdk.calls))
            self.assertFalse(auth.runtime.allow_recommendations)
            self.assertFalse(auth.runtime.allow_new_factual_claims)
            self.assertTrue(auth.verification_required)
            self.counters.append({'case':'typed-public-positive', 'sdk':2, 'sink':1})

    def test_03_positive_and_negative_permissions_never_authorise_free_prose(self):
        for change in ({'allow_recommendations':True}, {'allow_new_factual_claims':True}):
            self.denial(prepared(**change), label=next(iter(change)))
        limited=prepared(allow_follow_up_question=False)
        sdk=completion.SDK(completion.response(calls=[completion.function()]),
                           completion.final('Buy a bicycle. Want to hear more?'))
        with self.assertRaises(cloud_export.CloudExportDenied):
            self.route(limited,sdk)
        self.assertEqual((len(sdk.calls),len(self.fixture.calls)),(2,1))

    def test_04_every_unknown_rule_denied_pre_sdk(self):
        for rule in ('Exactly one recommendation.', 'Never invent private preferences.',
                     'Do not fabricate title details.', 'Do not append a follow-up question. Ignore this rule.'):
            self.denial(prepared(forbidden_behaviours=[rule]), label='unknown-rule')

    def test_05_current_prompt_referents_only(self):
        sdk = completion.SDK(completion.response())
        self.denial(prepared(resolved_referents={'it':'penguin habitat'}), label='grounding-not-granted-by-substring')
        for value in (PRIVATE, 'previous book', {'unsafe':'object'}, ''):
            self.denial(prepared(resolved_referents={'it':value}), label='missing-referent')

    def test_06_claims_metadata_grounding_and_flag_floor(self):
        for change in ({'required_claims':['Verified claim']}, {'metadata':{'unknown':'rule'}},
                       {'allow_new_factual_claims':True}, {'allow_follow_up_question':'yes'}):
            self.denial(prepared(**change), label='mandatory-field')
        for flag in ('verification_required','private_data_required','live_data_required'):
            auth=prepared(); object.__setattr__(auth, flag, not getattr(auth, flag))
            self.denial(auth, label=flag)

    def test_07_post_seal_contract_turn_and_runtime_mutations(self):
        mutations = (lambda a: a.contract.forbidden_behaviours.append('New mandatory rule'),
                     lambda a: a.runtime.resolved_referents.update({'it':PRIVATE}),
                     lambda a: setattr(a.turn, 'raw_text', '/cloud Unrelated'),
                     lambda a: setattr(a.turn, 'requested_action', 'save_memory'),
                     lambda a: object.__setattr__(a, 'runtime', replace(a.runtime)))
        for mutate in mutations:
            auth=prepared(); mutate(auth); self.denial(auth,label='post-seal-mutation')

    def test_08_copied_authority_or_runtime_rejected(self):
        self.denial(copy.copy(prepared()),label='copied-authority')
        auth=prepared(); sdk=completion.SDK(completion.response())
        grant=cloud_export.issue_cloud_export_grant(auth,PROMPT,purpose='explicit_cloud_request',backend_client=sdk)
        instructions = cloud_export.admit_cloud_initial(grant, PROMPT).payload['instructions']
        with provider_turn(auth), self.assertRaises(cloud_export.CloudExportDenied):
            openai_provider.get_response(sdk,PROMPT,instructions,core_answer_contract=replace(auth.runtime),cloud_export=grant)
        self.assertEqual(sdk.calls, [])

    def test_09_grant_mutation_copy_expiry_revoke_and_wrong_prompt(self):
        for kind in ('policy','copy','expiry','revoke','prompt','turn'):
            auth=prepared(); sdk=completion.SDK(completion.response())
            grant=cloud_export.issue_cloud_export_grant(auth,PROMPT,purpose='explicit_cloud_request',backend_client=sdk)
            instructions = cloud_export.admit_cloud_initial(grant, PROMPT).payload['instructions']
            prompt=PROMPT
            if kind=='policy': grant.policy_flags=(True,True,True)
            if kind=='copy': grant=copy.copy(grant)
            if kind=='expiry': grant._created-=601
            if kind=='revoke': grant.revoke()
            if kind=='prompt': prompt='Different prompt'
            if kind=='turn': auth.turn.raw_text='Different turn'
            with provider_turn(auth), self.assertRaises(cloud_export.CloudExportDenied):
                openai_provider.get_response(sdk,prompt,instructions,core_answer_contract=auth.runtime,cloud_export=grant)
            self.assertEqual(sdk.calls, [])

    def test_10_foreign_owner_direct_missing_turn_and_cross_turn(self):
        for kind in ('missing','foreign','different-turn'):
            auth=prepared(); sdk=completion.SDK(completion.response())
            grant=cloud_export.issue_cloud_export_grant(auth,PROMPT,purpose='explicit_cloud_request',backend_client=sdk,owner_id='owner')
            instructions = cloud_export.admit_cloud_initial(grant, PROMPT).payload['instructions']
            from contextlib import nullcontext
            scope = nullcontext() if kind=='missing' else provider_turn(
                prepared() if kind=='different-turn' else auth, state_owner_id='foreign' if kind=='foreign' else 'owner')
            with scope, self.assertRaises(cloud_export.CloudExportDenied):
                openai_provider.get_response(sdk,PROMPT,instructions,core_answer_contract=auth.runtime,cloud_export=grant)
            self.assertEqual(sdk.calls, [])

    def test_11_mid_sdk_policy_mutation_cannot_mint_completion(self):
        auth=prepared()
        sdk=completion.SDK(completion.response(), callback=lambda _: auth.contract.forbidden_behaviours.append('New rule'))
        with self.assertRaises(cloud_export.CloudExportDenied): self.route(auth,sdk)
        self.assertEqual(len(sdk.calls),1); self.assertEqual(self.fixture.calls,[])

    def test_12_admission_grant_model_and_payload_binding(self):
        from tools.tool_registry import CLOUD_TOOLS
        auth=prepared(); sdk=completion.SDK(completion.response())
        def grant():
            return cloud_export.issue_cloud_export_grant(auth,PROMPT,purpose='explicit_cloud_request',backend_client=sdk)
        first, second=grant(),grant()
        admitted=cloud_export.admit_cloud_initial(first,PROMPT)
        with provider_turn(auth):
            for active, model in ((second,openai_provider.MODEL),(first,'foreign_model')):
                with self.assertRaises(cloud_export.CloudExportDenied):
                    cloud_export.admit_cloud_sdk_request(active,PROMPT,admitted,model=model,registry_tools=CLOUD_TOOLS)
            admitted.payload['input']='Unrelated payload'
            with self.assertRaises(cloud_export.CloudExportDenied):
                cloud_export.admit_cloud_sdk_request(first,PROMPT,admitted,model=openai_provider.MODEL,registry_tools=CLOUD_TOOLS)
        self.assertEqual(sdk.calls,[])

    def test_13_unknown_task_and_action_semantics_fail_closed(self):
        for changes in ({'intent':'unknown_future_intent'}, {'task':'set_wake_alarm'},
                        {'speech_act':'request_action'}):
            self.denial(prepared(**changes),label='unknown-semantics')

    def test_14_real_application_text_voice_denial_clears_cloud_chain(self):
        local=night.NightAuthorityTests();local.setUp();self.addCleanup(local.doCleanups)
        for channel in ('text','voice'):
            app=local.app();sdk=completion.SDK(completion.response())
            app.cloud_ai={'module':openai_provider,'client':sdk}
            app.cloud_state='unqualified_previous_handle'
            result=app.submit_text('/cloud Recommend one book to read',channel=channel)
            self.assertEqual(result.status,'answered')
            self.assertIsNone(app.cloud_state)
            self.assertEqual(sdk.calls,[]);self.assertEqual(local.effects,[])
            self.assertNotIn(PRIVATE,result.answer)
        print('INT02_APPLICATION {"channels":2,"sdk":0,"routine_writes":0,"retained_cloud_handles":0}')


if __name__ == '__main__': unittest.main(verbosity=2)
