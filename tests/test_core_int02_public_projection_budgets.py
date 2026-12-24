"""F11: genuine public receipts, bounded SDK output and zero rejected egress."""
import base64
import copy
import json
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend([str(ROOT / 'src'), str(ROOT / 'tests')])
# This incumbent fixture installs synthetic stores and an unconditional effect
# guard before importing the real Core, registry and final service adapters.
import test_core_sec02_external_data as fixture
from core import cloud_export as export
from core import external_data_admission as admission
from core.public_result_projection import project_web_read, project_web_search, PublicProjectionDenied
from tools import web_tools, tool_registry
from tools.tool_admission import provider_turn
from ai import openai_provider
from test_core_int02_cloud_tool_completion import (public_authority, PROMPT, SDK, response, function, final, select_first, recorded_extract)

URL = 'https://example.com/penguins'
READ = PROMPT
SEARCH = 'Search for penguin habitats.'


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.ExternalDataTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.sdk = []

    def authority(self, prompt):
        auth = public_authority('/cloud ' + prompt if prompt == READ else prompt)
        grant = (export.issue_cloud_export_grant(auth, prompt, purpose='explicit_cloud_request')
                 if prompt == READ else None)
        return auth, grant

    def read(self, content):
        def extracted(**payload):
            self.f.calls.append(('tavily.extract', copy.deepcopy(payload)))
            return {'results': [{'url': URL, 'raw_content': content}]}
        with mock.patch.object(self.f, 'extract', side_effect=extracted):
            return web_tools.web_read(URL)

    def projected_public_result(self, kind, result):
        self.assertTrue(admission.eligible_public_service_result(kind, result))
        encoded = export.project_cloud_tool_result(kind,result)
        self.assertLessEqual(len(encoded.encode('utf-8')),13500)
        self.assertNotIn('headers',encoded)
        return json.loads(encoded)

    def rejected_followup(self, grant, result):
        self.assertFalse(admission.eligible_public_service_result('web_read',result))
        with self.assertRaises(export.CloudExportDenied):
            export.admit_cloud_tool_followup(grant, READ, tool_name='web_read',
                tool_result=result, call_id='call_projection', response_id='resp_projection')

    def test_01_read_boundaries_with_genuine_receipt(self):
        rows = []
        for length in (6999, 7000, 7001, 12000, 15000, 15001, 19000):
            with self.subTest(length=length):
                auth, grant = self.authority(READ)
                with provider_turn(auth):
                    original = self.read('P' * length)
                    self.assertTrue(admission.eligible_public_service_result('web_read', original))
                    out = self.projected_public_result('web_read', original)
                    self.assertEqual(out['content'], 'P' * min(length, 7000))
                    self.assertEqual(out.get('partial', False), length > 7000)
                    if length > 7000:
                        self.assertEqual(out['original_content_characters'], length)
                        self.assertEqual(out['retained_content_characters'], 7000)
                    self.assertEqual(len(original['content']), min(length, 15000))
                    self.assertTrue(admission.eligible_public_service_result('web_read', original))
                    rows.append({'original': length, 'retained': len(out['content']),
                                 'partial': out.get('partial', False)})
        print('INT02_F11_READ ' + json.dumps({'cases': rows, 'sdk_followups': len(self.sdk)}))

    def test_02_search_snippet_title_date_and_query_bounds(self):
        for length in (1599, 1600, 1601, 12000):
            auth, grant = self.authority(SEARCH)
            self.f.search_rows = [{'title': 'T' * 350, 'url': URL,
                'content': 'P' * length, 'score': 0.9, 'published_date': 'D' * 300}]
            with provider_turn(auth):
                original = web_tools.web_search('penguin habitats')
                out = self.projected_public_result('web_search', original)
                self.assertEqual(out['results'][0]['content'], 'P' * min(length, 1600))
                self.assertEqual(out['results'][0]['title'], 'T' * 280)
                self.assertEqual(out['results'][0]['published_date'], 'D' * 280)
                self.assertTrue(out['partial'])
                self.assertEqual(out['omitted_result_count'], 0)
        result = {'success': True, 'query': 'Q' * 700, 'results': self.f.search_rows}
        out = project_web_search(result, public_url=export._public_url)
        self.assertEqual(out['query'], 'Q' * 500)

    def test_03_unicode_escaping_and_deterministic_aggregate_read(self):
        for token in ('😀', 'e\u0301', '"\\\n', '漢'):
            content = token * 7000
            auth, grant = self.authority(READ)
            with provider_turn(auth):
                original = self.read(content)
                first = self.projected_public_result('web_read', original)
                again = export.project_cloud_tool_result('web_read', original)
                self.assertEqual(json.dumps(first, ensure_ascii=False), again)
                self.assertTrue(content.startswith(first['content']))
                self.assertTrue(first['partial'])
                self.assertEqual(first['original_content_characters'], len(content))
                self.assertEqual(first['retained_content_characters'], len(first['content']))
                first['content'].encode('utf-8').decode('utf-8')

    def test_04_search_count_order_and_aggregate_pressure(self):
        auth, grant = self.authority(SEARCH)
        self.f.search_rows = [{'title': 'Source ' + str(i), 'url': URL + '/' + str(i),
                              'content': '😀' * 1600, 'score': i / 10} for i in range(8)]
        with provider_turn(auth):
            original = web_tools.web_search('penguin habitats', max_results=8)
            out = self.projected_public_result('web_search', original)
            count = len(out['results'])
            self.assertGreaterEqual(count, 1)
            self.assertLess(count, 5)
            self.assertEqual([entry['title'] for entry in out['results']],
                             ['Source ' + str(i) for i in range(count)])
            self.assertEqual(out['original_result_count'], 8)
            self.assertEqual(out['retained_result_count'], count)
            self.assertEqual(out['omitted_result_count'], 8 - count)
            self.assertEqual(out, project_web_search(original, public_url=export._public_url))

    def test_05_exact_aggregate_budget_and_one_byte_less(self):
        result = {'success': True, 'url': URL, 'content': '漢' * 500}
        size = len(json.dumps(result, ensure_ascii=False).encode('utf-8'))
        self.assertEqual(project_web_read(result, public_url=export._public_url, max_bytes=size), result)
        out = project_web_read(result, public_url=export._public_url, max_bytes=size - 1)
        self.assertTrue(out['partial'])
        self.assertLessEqual(len(json.dumps(out, ensure_ascii=False).encode('utf-8')), size - 1)
        self.assertTrue(result['content'].startswith(out['content']))

    def test_06_secrets_beyond_adapter_cap_never_receive_public_receipt(self):
        secret = '{"api_key":"SYNTHETIC_SECRET_8841"}'
        variants = (secret, '%7B%22api_key%22%3A%22SYNTHETIC_SECRET_8841%22%7D',
                    r'{"api\u005fkey":"SYNTHETIC_SECRET_8841"}',
                    base64.b64encode(secret.encode()).decode())
        for value in variants:
            auth, _ = self.authority(READ)
            with provider_turn(auth):
                original = self.read('Public words. ' * 1500 + value)
                self.assertFalse(original['success'])
                self.assertFalse(admission.eligible_public_service_result('web_read', original))
        self.assertEqual(self.sdk, [])
        print('INT02_F11_SECRET_SUFFIX ' + json.dumps({'denied': len(variants), 'sdk_followups': 0}))

    def test_07_original_fields_and_omitted_search_rows_are_screened(self):
        for field in ('title', 'content', 'published_date'):
            entry = {'title': 'Public title', 'content': 'Public content', 'url': URL}
            entry[field] = 'P' * 20000 + ' password=SYNTHETIC_SECRET_8841'
            with self.assertRaises(PublicProjectionDenied):
                project_web_search({'success': True, 'results': [entry]}, public_url=export._public_url)
        good = {'title': 'Public title', 'content': 'Public content', 'url': URL}
        bad = dict(good, content='P' * 20000 + ' api_key=SYNTHETIC_SECRET_8841')
        with self.assertRaises(PublicProjectionDenied):
            project_web_search({'success': True, 'results': [good] * 5 + [bad]}, public_url=export._public_url)
        self.assertEqual(self.sdk, [])

    def test_08_private_signed_and_oversized_urls_are_never_shortened(self):
        from test_core_sec02_url_transport import PRIVATE_URLS, ACCESS_URLS
        urls = PRIVATE_URLS + ACCESS_URLS + ('https://user:pass@example.com/', URL + '/' + 'x' * 1800)
        for url in urls:
            for kind, result in (('web_read', {'success': True, 'url': url, 'content': 'P' * 15000}),
                 ('web_search', {'success': True, 'results': [{'title': 'P', 'url': url, 'content': 'P' * 3000}]})):
                with self.subTest(kind=kind, url=url), self.assertRaises(export.CloudExportDenied):
                    export.project_cloud_tool_result(kind, result)
        self.assertEqual(self.sdk, [])

    def test_09_query_fragment_policy_and_unknown_metadata(self):
        result = {'success': True, 'url': URL + '?q=birds#habitat', 'content': 'Public content',
                  'metadata': {'private_context': 'PRIVATE_NOT_EXPORTED_4421'}}
        out = json.loads(export.project_cloud_tool_result('web_read', result))
        self.assertEqual(out['url'], URL)
        self.assertNotIn('PRIVATE_NOT_EXPORTED_4421', json.dumps(out))
        self.assertEqual(set(out), {'success', 'url', 'content'})

    def test_10_forged_cloned_and_tampered_receipts_have_zero_egress(self):
        auth, grant = self.authority(READ)
        with provider_turn(auth):
            original = self.read('Public content ' * 1000)
            candidates = (dict(original), copy.deepcopy(original),
                          admission.PublicServiceResult(dict(original)))
            for value in candidates:
                self.rejected_followup(grant, value)
            original['content'] += ' modified'
            self.rejected_followup(grant, original)
        self.assertEqual(self.sdk, [])

    def test_11_detached_cross_turn_expired_and_revoked_receipts(self):
        auth, grant = self.authority(READ)
        with provider_turn(auth):
            original = self.read('Public content ' * 1000)
        self.rejected_followup(grant, original)
        other, other_grant = self.authority(READ)
        with provider_turn(other):
            self.rejected_followup(other_grant, original)
        for mutation in ('expired', 'revoked'):
            auth, grant = self.authority(READ)
            with provider_turn(auth):
                original = self.read('Public content ' * 1000)
                task = admission.current_external_task()
                if mutation == 'expired':
                    task.created -= 601
                else:
                    task.revoked = True
                self.rejected_followup(grant, original)
        self.assertEqual(self.sdk, [])
        print('INT02_F11_PROVENANCE {"rejected_receipt_followups": 0}')

    def test_12_missing_blank_malformed_and_false_metadata_fail_closed(self):
        invalid = (None, '', '  ', [], {}, '\x00text', '\ud800')
        for value in invalid:
            with self.assertRaises(PublicProjectionDenied):
                project_web_read({'success': True, 'url': URL, 'content': value}, public_url=export._public_url)
            with self.assertRaises(PublicProjectionDenied):
                project_web_search({'success': True, 'results': [{'title': 'Public', 'url': URL, 'content': value}]}, public_url=export._public_url)
        for marker in ({'partial': True}, {'partial': True, 'truncated': True,
                'original_content_characters': True, 'retained_content_characters': 6},
                {'partial': True, 'truncated': True, 'original_content_characters': 5, 'retained_content_characters': 6}):
            with self.assertRaises(PublicProjectionDenied):
                project_web_read({'success': True, 'url': URL, 'content': 'Public', **marker}, public_url=export._public_url)
        for score in (True, float('inf'), float('nan'), '0.9', 10 ** 1000):
            with self.assertRaises(PublicProjectionDenied):
                project_web_search({'success': True, 'results': [{'title': 'Public', 'url': URL, 'content': 'Public', 'score': score}]}, public_url=export._public_url)

    def quote(self, completion):
        from core import router
        text = ('Unrelated material. ' * 450 + '\n\n' +
                'The exact penguin habitat paragraph appears beyond the prefix.' +
                '\n\n' + 'Truncated material. ' * 600)
        sdk = SDK(response(calls=[function()]), completion)
        self.sdk = sdk.calls
        with mock.patch.object(self.f, 'extract', side_effect=recorded_extract(self.f,text)):
            return router.route_message({'module':object(),'client':object()},
                    {'module':openai_provider,'client':sdk},'/cloud '+READ,'PRIVATE_LOCAL_INSTRUCTIONS',
                    core_authority=public_authority('/cloud '+READ),state_owner_id='projection-owner')

    def test_13_real_provider_registry_adapter_and_two_sdk_requests(self):
        result = self.quote(select_first)
        self.assertIn('The exact penguin habitat paragraph appears beyond the prefix.',result.answer)
        self.assertIn('truncated',result.answer.lower())
        self.assertIsNone(result.cloud_state)
        self.assertEqual(len(self.f.calls),1)
        self.assertEqual(len(self.sdk),2)
        catalogue = json.loads(self.sdk[1]['input'][1]['output'])
        self.assertTrue(catalogue['extraction']['source_truncated'])
        self.assertTrue(catalogue['extraction']['partial'])
        self.assertEqual(self.sdk[1]['tools'],[])
        self.assertIsNone(self.sdk[1]['previous_response_id'])
        self.assertFalse(self.sdk[1]['store'])

    def test_14_focus_and_count_partial_markers_and_controlled_errors(self):
        result = {'success': True, 'url': URL, 'content': 'Public content', 'focus': 'F' * 501}
        out = json.loads(export.project_cloud_tool_result('web_read', result))
        self.assertEqual(out['focus'], 'F' * 500)
        self.assertTrue(out['partial'])
        self.assertEqual(out['original_content_characters'], out['retained_content_characters'])
        row = {'title': 'Public title', 'url': URL, 'content': 'Public content'}
        for count in (1, 5, 6, 8):
            out = project_web_search({'success': True, 'results': [row] * count}, public_url=export._public_url)
            self.assertEqual(len(out['results']), min(count, 5))
            self.assertEqual(out.get('partial', False), count > 5)
            if count > 5:
                self.assertEqual(out['omitted_result_count'], count - 5)
        out = json.loads(export.project_cloud_tool_result('web_read', {'success': False,
            'message': 'password=SYNTHETIC_SECRET_8841', 'details': ['PRIVATE_NOT_EXPORTED_4421']}))
        self.assertEqual(out, {'success': False, 'message': 'Public lookup was unavailable.'})

    def test_15_full_original_focus_and_query_secret_check(self):
        for result, project in (({'success': True, 'url': URL, 'content': 'Public content',
                    'focus': 'F' * 1000 + ' api_key=SYNTHETIC_SECRET_8841'}, project_web_read),
                ({'success': True, 'query': 'Q' * 1000 + ' api_key=SYNTHETIC_SECRET_8841',
                    'results': [{'title': 'Public', 'url': URL, 'content': 'Public'}]}, project_web_search)):
            with self.assertRaises(PublicProjectionDenied):
                project(result, public_url=export._public_url)
        self.assertEqual(self.sdk, [])

    def test_16_partial_evidence_rejects_generated_coverage_claim(self):
        with self.assertRaises(export.CloudExportDenied) as failure:
            self.quote(final('I read the entire article.'))
        self.assertEqual(len(self.sdk),2)
        self.assertTrue(failure.exception.possible_prior_tool_effect)
        self.assertNotIn('I read the entire article.',str(failure.exception))

    def test_17_extra_summary_alongside_a_real_selection_never_completes(self):
        def embellished(payload):
            catalogue = json.loads(payload['input'][1]['output'])
            return final(json.dumps({'selection':catalogue['paragraphs'][0]['id'],
                    'summary':'I reviewed every section. The final paragraph concludes that penguins can fly.'}))
        with self.assertRaises(export.CloudExportDenied) as failure:
            self.quote(embellished)
        self.assertEqual(len(self.sdk),2)
        self.assertTrue(failure.exception.possible_prior_tool_effect)
        self.assertNotIn('penguins can fly',str(failure.exception))


if __name__ == '__main__':
    unittest.main()
