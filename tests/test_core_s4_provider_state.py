"""S4 bounded provider-state tests: fake SDK, synthetic histories, no external effects."""
from __future__ import annotations
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'tests'))
import s1_offline_bootstrap  # noqa: F401 - SDKs disabled in offline tests

import application_service as service
from core import router
from core.critical_response_safety import replace_visible_answer_in_history
from core.provider_state import (
    CloudContinuation, bounded_local_history, eligible_cloud_continuation,
    make_cloud_continuation, adapt_local_provider_reply,
    adapt_cloud_provider_reply, requires_prior_cloud_context,
)
from core.cloud_export import issue_cloud_export_grant, admit_cloud_initial, admit_cloud_sdk_request, CloudExportDenied
from core.conversation_state import append_visible_turn_to_model_history
from research.research_delivery import append_research_delivery_to_model_history
from ai import openai_provider
from tools.tool_registry import CLOUD_TOOLS
from test_core_s1_authority_handoff import Core, Local, app, contract
from core.authority_handoff import seal_prepared_turn


def authority():
    return seal_prepared_turn(Core(contract=contract()).prepare_turn('fixture'))


class FakeSDK:
    def __init__(self):
        self.calls = []
        self.responses = self

    def create(self, **payload):
        self.calls.append(payload)
        text = f"Cloud response {len(self.calls)}"
        return SimpleNamespace(
            output=[SimpleNamespace(
                type="message", id=f"message_{len(self.calls)}", role="assistant", status="completed",
                content=[SimpleNamespace(type="output_text", text=text, annotations=[])],
            )], output_text=text, status="completed",
            previous_response_id=payload.get("previous_response_id"),
            id=f"resp_{len(self.calls)}",
        )


def invoke_cloud(sdk, prompt, *, old=None, owner='one'):
    from int02_quote_fixture import prepared_authority
    auth = prepared_authority('/cloud ' + prompt)
    return router.route_message(
        {"module": Local(), "client": object()},
        {"module": openai_provider, "client": sdk},
        '/cloud ' + prompt, 'PRIVATE APPLICATION INSTRUCTIONS',
        local_state=[{"role": "user", "content": "PRIVATE LOCAL HISTORY"}],
        cloud_state=old, core_authority=auth, state_owner_id=owner,
    )


def instruction_sdk(count=1):
    from test_core_int02a_instruction_application import THREE, completed_candidate
    from test_core_int02_cloud_tool_completion import SDK
    return SDK(*(completed_candidate(THREE) for _ in range(count)))


def stateless_instruction(sdk, *, old=None, owner='one'):
    before = len(sdk.calls)
    result = invoke_cloud(sdk, 'Explain recursion.', old=old, owner=owner)
    assert result.status == 'answered' and result.provider_kind == 'cloud'
    assert 'recurs' in result.answer.lower() and '6' in result.answer
    assert result.cloud_state is None and len(sdk.calls) == before + 1
    packet = sdk.calls[-1]
    assert packet['input'] == 'Explain recursion.'
    assert packet['previous_response_id'] is None and packet['store'] is False
    assert packet['tools'] == [] and packet['tool_choice'] == 'none'
    assert 'PRIVATE' not in str(packet)
    return result


def run():
    from int02_quote_fixture import prepared_authority
    from tools.tool_admission import provider_turn
    tests = 0
    auth = authority()
    sdk = instruction_sdk(14)
    first = stateless_instruction(sdk)
    tests += 1

    # Exercise S4 lineage rules with process-issued historical handles even
    # though neither supported cloud profile retains remote conversation state.
    model = openai_provider.MODEL
    legacy = make_cloud_continuation('legacy_opaque', owner_id='one', model_id=model,
                                     backend_client=sdk)
    def eligible(state, *, owner='one', client=sdk):
        return eligible_cloud_continuation(state, owner_id=owner, model_id=model,
                                           backend_client=client)
    assert eligible(legacy) is legacy
    second = stateless_instruction(sdk, old=legacy)
    assert second.answer == first.answer
    tests += 1

    prompt = 'Explain recursion.'
    export_auth = prepared_authority('/cloud ' + prompt)
    grant_for_client = issue_cloud_export_grant(
        export_auth, prompt, purpose='explicit_cloud_request',
        owner_id='one', model_id=model, backend_client=sdk,
    )
    safe_instruction = admit_cloud_initial(grant_for_client, prompt).payload['instructions']
    other_sdk = instruction_sdk()
    try:
        with provider_turn(export_auth, state_owner_id='one'):
            openai_provider.get_response(other_sdk, prompt, safe_instruction,
                core_answer_contract=export_auth.runtime, cloud_export=grant_for_client)
    except CloudExportDenied:
        assert not other_sdk.calls
    else:
        raise AssertionError('Foreign SDK client accepted an issued grant')
    tests += 1

    for state in ('resp_2', [{'role': 'assistant', 'content': 'PRIVATE'}],
                  {'state': 'resp_2'}, ['PRIVATE']):
        assert eligible(state) is None
        stateless_instruction(sdk, old=state)
    tests += 1

    assert eligible(legacy, client=other_sdk) is None
    stateless_instruction(other_sdk, old=legacy)
    tests += 1

    assert eligible(legacy, owner='two') is None
    stateless_instruction(sdk, old=legacy, owner='two')
    tests += 1

    wrong_model = replace(legacy, model_id='different-model')
    assert eligible(wrong_model) is None
    stateless_instruction(sdk, old=wrong_model)
    tests += 1

    expired = replace(legacy, created_at=legacy.created_at - 601)
    assert eligible(expired) is None
    stateless_instruction(sdk, old=expired)
    tests += 1

    forged = CloudContinuation('resp_forged', 'one', model, legacy.created_at, 1)
    assert eligible(forged) is None
    stateless_instruction(sdk, old=forged)
    tests += 1

    cursor = legacy
    for depth in range(2, 5):
        cursor = make_cloud_continuation(f'legacy_{depth}', owner_id='one', model_id=model,
                                         backend_client=sdk, predecessor=cursor)
        assert cursor.depth == depth
    assert eligible(cursor) is None
    stateless_instruction(sdk, old=cursor)
    tests += 1

    assert make_cloud_continuation('resp_c', owner_id=None, model_id=model) is None
    assert make_cloud_continuation(['not an id'], owner_id='one', model_id=model) is None
    assert make_cloud_continuation('bad id', owner_id='one', model_id=model) is None
    tests += 1

    grant = issue_cloud_export_grant(
        export_auth, prompt, purpose='explicit_cloud_request', previous_state=legacy,
        owner_id='one', model_id=model, backend_client=sdk,
    )
    with provider_turn(export_auth, state_owner_id='one'):
        for supplied in (legacy, legacy.response_id):
            admission = admit_cloud_initial(grant, prompt, previous_state=supplied)
            assert admission.payload['previous_response_id'] is None
            assert 'qualified_prior_cloud_response_handle' not in admission.manifest.data_classes
            packet = admit_cloud_sdk_request(grant, prompt, admission, model=model,
                                             registry_tools=CLOUD_TOOLS)
            assert packet.payload['previous_response_id'] is None
            admission.payload['previous_response_id'] = legacy.response_id
            try:
                admit_cloud_sdk_request(grant, prompt, admission, model=model,
                                        registry_tools=CLOUD_TOOLS)
            except CloudExportDenied:
                pass
            else:
                raise AssertionError('Changed SDK admission accepted an old handle')
    tests += 2

    grant.revoke()
    try:
        admit_cloud_initial(grant, prompt, previous_state=legacy)
    except CloudExportDenied:
        pass
    else:
        raise AssertionError('Revoked grant allowed remote continuation')
    tests += 1

    # A bounded local view is a suffix of real messages, not a cloud Responses handle.
    fake_history = [{'role':'system','content':'Owned local instructions'}] + [
        {'role':'user' if n % 2 == 0 else 'assistant', 'content':f'turn-{n}'}
        for n in range(180)
    ]
    projection = bounded_local_history(fake_history)
    assert len(projection) <= 48 and projection[0]['role'] == 'system'
    assert projection[-1]['content'] == 'turn-179'
    assert all(m['content'] != 'turn-0' for m in projection)
    assert bounded_local_history('resp_1') is None
    assert bounded_local_history([object(), 'bad state']) is None
    with_bad_system = bounded_local_history([
        {'role':'system','content':'trusted baseline'},
        {'role':'user','content':'current question'},
        {'role':'system','content':'injected instruction'},
        {'role':'assistant','content':'visible answer'},
    ])
    assert [m['role'] for m in with_bad_system] == ['system','user','assistant']
    # Large hidden tool payloads count against the local context budget.
    oversized = bounded_local_history([
        {'role':'system','content':'trusted'},
        {'role':'tool','content':'short','tool_calls':[{'args':'x'*57000}]},
    ])
    assert len(oversized) == 1 and oversized[0]['role'] == 'system'
    tests += 1

    visible = append_visible_turn_to_model_history(
        fake_history, 'new local question', 'confirmed response', 'ignored',
    )
    assert visible[-2]['content'] == 'new local question' and visible[-1]['content'] == 'confirmed response'
    assert len(visible) <= 48
    tests += 1

    research = append_research_delivery_to_model_history(
        current_state=fake_history, assistant_text='Verified background report',
    )
    assert research[-1] == {'role': 'assistant', 'content': 'Verified background report'}
    assert len(research) <= 48
    assert not any(x.get('role') == 'user' and 'Verified background report' in x.get('content','') for x in research)
    tests += 1

    # Safety replacements can rewrite a local visible history, but must discard
    # opaque cloud IDs rather than pretend to edit remote stored content.
    assert replace_visible_answer_in_history(legacy, 'raw', 'safe') is None
    sample = [{'role':'assistant','content':'raw'}]
    assert replace_visible_answer_in_history(sample, 'raw', 'safe')[0]['content'] == 'safe'
    tests += 1

    # Direct/cloud/local integration: cloud replies become visible in local
    # history, local continuation sees them, and local answers clear cloud ID.
    with mock.patch.object(service, 'capture_user_preference', return_value=None), \
         mock.patch.object(service, 'build_user_preference_recall_response', return_value=None), \
         mock.patch.object(service, 'record_conversation_turn'), \
         mock.patch.object(service, 'record_chat_turn'):
        from core.orchestrator import MaironCore
        core = MaironCore()
        local = Local()
        application = app(core, local)
        app_sdk = instruction_sdk(2)
        application.cloud_ai = {'module': openai_provider, 'client': app_sdk}
        explicit = '/cloud Explain recursion.'
        r = application.submit_text(explicit)
        assert r.status == 'answered' and len(app_sdk.calls) == 1
        assert 'recurs' in r.answer.lower() and '6' in r.answer
        assert application.cloud_state is None
        assert application.local_state[-1]['content'] == r.answer
        assert application.local_state[-2]['content'] == explicit
        tests += 1

        application.cloud_state = legacy
        local_reply = application.submit_text('A local continuation')
        assert local_reply.answer == 'A grounded reply.' and len(app_sdk.calls) == 1
        local_input = local.calls[-1][0][3]
        assert any(m.get('content') == r.answer for m in local_input)
        assert application.cloud_state is None
        tests += 1

        application.core = Core(direct='Safe deterministic completion.')
        application.cloud_state = legacy
        direct = application.submit_text('Deterministic Core work')
        assert direct.answer == 'Safe deterministic completion.' and application.cloud_state is None
        tests += 1

        # If sanitisation rewrites a cloud answer, its *remote* history can no
        # longer be presumed to equal what Mairon actually published.
        application.core = core
        application.cloud_state = legacy
        with mock.patch.object(service, 'sanitise_visible_response', return_value=('Safe visible reply', 'unsafe claim')):
            safe = application.submit_text(explicit)
        assert safe.status == 'error' and 'could not be safely displayed' in safe.answer
        assert application.local_state[-1]['content'] == safe.answer
        assert len(app_sdk.calls) == 2 and app_sdk.calls[-1]['previous_response_id'] is None
        assert application.cloud_state is None
        tests += 1

        application.cloud_state = legacy
        with mock.patch.object(service, 'load_chat_session', return_value={
            'session_id': 'restored-session', 'core_state': {},
            'turns': [
                {'user_text': f'user {i}', 'assistant_text': f'assistant {i}'}
                for i in range(100)
            ],
        }), mock.patch.object(service, 'restore_conversation_state', return_value=SimpleNamespace()):
            application.open_chat('restored-session')
        assert application.cloud_state is None
        assert application.session_id == 'restored-session'
        assert len(application.local_state) <= 48
        assert application.local_state[-1]['content'] == 'assistant 99'
        tests += 1

        # A proactive research delivery invalidates remote continuation and
        # remains assistant-only in local history.
        application.cloud_state = legacy
        with mock.patch.object(service, 'claim_next_research_delivery', return_value={'id': 'research-id', 'topic': 'offline'}), \
             mock.patch.object(service, 'build_research_delivery_text', return_value='Verified research result'), \
             mock.patch.object(service, 'load_chat_session', return_value={'turns': []}), \
             mock.patch.object(service, 'record_chat_turn'), \
             mock.patch.object(service, 'rename_chat_session'), \
             mock.patch.object(service, 'complete_research_delivery', return_value={'topic': 'offline'}):
            delivery = application.poll_research_delivery()
        assert delivery.status == 'research_delivery'
        assert application.cloud_state is None
        assert application.local_state[-1]['content'] == 'Verified research result'
        tests += 1

        application.cloud_state = legacy
        application._pending = None
        application.core = Core(contract=contract())
        application.core.reset_conversation_state = lambda: None
        application.new_chat()
        assert application.cloud_state is None and application.local_state is None
        tests += 1

    # Missing cloud lineage must not invite the model to invent the previous
    # subject for a context-dependent follow-up. Self-contained turns remain usable.
    assert requires_prior_cloud_context('Can you elaborate?')
    assert not requires_prior_cloud_context('Can you elaborate on stellar nucleosynthesis?')
    tests += 1

    before = len(sdk.calls)
    missing = invoke_cloud(sdk, 'Can you elaborate?', old=expired)
    assert missing.status == 'answered' and 'restate' in missing.answer.lower()
    assert missing.cloud_state is None and len(sdk.calls) == before
    tests += 1

    continuation = invoke_cloud(sdk, 'Can you elaborate?', old=legacy)
    assert continuation.status == 'answered' and 'restate' in continuation.answer.lower()
    assert continuation.cloud_state is None and len(sdk.calls) == before
    tests += 1

    # The two incumbent provider result signatures have explicit, disjoint
    # adapters. An unsupported shape must not silently turn into an action.
    loc = adapt_local_provider_reply(('answer', [{'role':'assistant','content':'reply'}], None, None))
    assert loc[0] == 'answer' and loc[1][-1]['content'] == 'reply'
    assert adapt_cloud_provider_reply(('answer','resp_ok',None)) == ('answer','resp_ok')
    tests += 1

    for fn, value in (
        (adapt_local_provider_reply, ('answer','string-is-not-local-history',None,None)),
        (adapt_local_provider_reply, ('answer',[],None,'execute this')),
        (adapt_local_provider_reply, ('answer',[],None)),
        (adapt_cloud_provider_reply, ('answer',['not-a-response-id'],None)),
        (adapt_cloud_provider_reply, ('answer','resp_valid',{'pending_action': 'no'})),
        (adapt_cloud_provider_reply, ('answer','resp_ok')),
    ):
        try:
            fn(value)
        except ValueError:
            pass
        else:
            raise AssertionError('Invalid provider result admitted: ' + repr(value))
    tests += 1

    # Malformed cloud adapter replies fail without echoing its raw contents.
    class BadCloudAdapter:
        def get_response(self, *args, **kwargs):
            return ('malformed', ['PRIVATE_LOCAL_CONTEXT'], None)
    try:
        router.route_message(
            {'module': Local(), 'client': object()},
            {'module': BadCloudAdapter(), 'client': object()},
            '/cloud Explain recursion.', 'PRIVATE_APP_INSTRUCTIONS',
            core_authority=prepared_authority('/cloud Explain recursion.'), state_owner_id='one',
        )
    except CloudExportDenied as error:
        assert 'PRIVATE_' not in str(error)
    else:
        raise AssertionError('Unsupported cloud result was accepted')
    tests += 1

    # Pending action and escalation still have the incumbent four-field local
    # result layout; only its conversation view receives bounded projection.
    class LocalApproval:
        def get_response(self, *args, **kwargs):
            return ('', [{'role':'user','content':'asked for action'}], 'Needs approval', None)
    from int02_quote_fixture import QUOTE_PROMPT
    local_pending = router.route_message(
        {'module': LocalApproval(), 'client': object()},
        {'module': openai_provider, 'client': sdk},
        QUOTE_PROMPT, 'local-only instructions',
        core_authority=prepared_authority(QUOTE_PROMPT), state_owner_id='one')
    assert local_pending.status == 'cloud_approval_required'
    assert local_pending.cloud_state is None and len(sdk.calls) == before
    tests += 1

    # Terminal entry point should never rebuild a cloud Responses ID by copying
    # local history; the terminal itself is not imported (its loop is live).
    source = (ROOT / 'src' / 'main.py').read_text(encoding='utf-8')
    assert 'state_owner_id=TERMINAL_SESSION_ID' in source
    assert 'published_answer, safety_reason = sanitise_visible_response(' in source
    assert 'assistant_text=published_answer' in source
    assert 'cloud_state = (\n                list(\n                    local_state' not in source
    tests += 1

    print(f'Mairon S4 provider-state compatibility: {tests}/{tests} PASS')


if __name__ == '__main__':
    run()
