"""S3 outbound security for supported stateless cloud tasks. All sinks are recorded."""
import json
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.extend([str(ROOT / "src"), str(ROOT / "tests")])
import test_core_int02_cloud_tool_completion as cloud
from int02_quote_fixture import prepared_authority
from core.cloud_export import (
    CloudExportDenied, CloudExportGrant, issue_cloud_export_grant,
    admit_cloud_initial, admit_cloud_tool_followup,
    admit_cloud_tool_definitions, admit_cloud_sdk_request,
    project_cloud_tool_result,
)
from core import router
from ai import openai_provider
from tools.tool_registry import CLOUD_TOOLS
from tools.tool_admission import provider_turn

PRIVATE = "UNEXPORTED_PRIVATE_CONTEXT_919283"
PROMPT = "Explain recursion."
CANDIDATE = {"definition": "d1", "relation": "r1", "inputs": [3],
             "work": [[3, 2, 1, 0], [1, 1, 2, 6]], "result": [6, 1]}


def rejected(callback):
    try:
        callback()
    except CloudExportDenied as exc:
        assert PRIVATE not in str(exc)
        return
    raise AssertionError("Unadmitted payload reached the cloud boundary")


def issue(auth, sdk, prompt=PROMPT):
    return issue_cloud_export_grant(auth, prompt, purpose="explicit_cloud_request",
                                    backend_client=sdk)


def explicit_auth(prompt=PROMPT):
    return prepared_authority("/cloud " + prompt)


def instruction_sdk():
    return cloud.SDK(cloud.response(json.dumps(CANDIDATE)))


def route(sdk, auth, *, approved, module=openai_provider):
    options = dict(local_state=[{"role": "user", "content": PRIVATE}],
                   cloud_state=[{"role": "assistant", "content": PRIVATE}],
                   core_authority=auth, state_owner_id="s3-fixture-session")
    backend = {"module": module, "client": sdk}
    if approved:
        return router.approve_cloud_escalation(backend, PROMPT, "private " + PRIVATE, **options)
    return router.route_message({"module": object(), "client": object()}, backend,
                                "/cloud " + PROMPT, "private " + PRIVATE, **options)


def run():
    checks = 0
    auth = explicit_auth()
    client = instruction_sdk()
    grant = issue(auth, client)
    admitted = admit_cloud_initial(grant, PROMPT)
    assert admitted.payload["input"] == PROMPT
    assert admitted.payload["previous_response_id"] is None
    assert admitted.manifest.data_classes == ("user_current_prompt", "reviewed_cloud_instructions")
    assert admitted.manifest.total_bytes > 0
    assert PRIVATE not in json.dumps(admitted.payload)
    checks += 1

    for approved in (False, True):
        sdk = instruction_sdk()
        routed_auth = prepared_authority(PROMPT) if approved else explicit_auth()
        result = route(sdk, routed_auth, approved=approved)
        assert result.status == "answered" and result.provider_kind == "cloud"
        assert result.core_authority is routed_auth
        assert result.answer == result.quote_fulfilment.answer and "6" in result.answer
        assert result.cloud_state is None and len(sdk.calls) == 1
        request = sdk.calls[0]
        assert request["input"] == PROMPT and request["previous_response_id"] is None
        assert PRIVATE not in json.dumps(request) and "CORE ANSWER CONTRACT" not in json.dumps(request)
        assert request["store"] is False and request["tool_choice"] == "none" and request["tools"] == []
        assert result.publication_grant.purpose == ("approved_cloud_escalation" if approved else "explicit_cloud_request")
        checks += 1

    # Valid Core authority alone cannot export. Rejection of substituted personal
    # instructions must revoke the same live grant before the first SDK call.
    with provider_turn(auth):
        rejected(lambda: openai_provider.get_response(client, PROMPT, admitted.payload["instructions"],
                                                      core_answer_contract=auth.runtime))
        rejected(lambda: openai_provider.get_response(client, PROMPT, "private " + PRIVATE,
                    core_answer_contract=auth.runtime, cloud_export=grant))
    assert client.calls == []
    rejected(lambda: admit_cloud_initial(grant, PROMPT))
    checks += 1

    auth = explicit_auth()
    client = instruction_sdk()
    grant = issue(auth, client)
    safe = admit_cloud_initial(grant, PROMPT).payload["instructions"]
    with provider_turn(auth):
        answer, identity, escalation = openai_provider.get_response(client, PROMPT, safe,
            previous_response_id=[{"role": "user", "content": PRIVATE}],
            core_answer_contract=auth.runtime, cloud_export=grant)
        assert answer == grant._fulfilment.answer and "6" in answer and escalation is None
        assert identity == "resp_initial"
        rejected(lambda: openai_provider.get_response(client, PROMPT, safe,
            core_answer_contract=auth.runtime, cloud_export=grant))
    assert len(client.calls) == 1 and client.calls[0]["previous_response_id"] is None
    assert PRIVATE not in json.dumps(client.calls) and client.calls[0]["tools"] == []
    checks += 1

    auth = explicit_auth()
    grant = issue(auth, client)
    rejected(lambda: issue_cloud_export_grant(auth, PROMPT, purpose="other"))
    private = "Summarise my private email."
    rejected(lambda: issue(explicit_auth(private), client, private))
    rejected(lambda: admit_cloud_initial(grant, PROMPT + " changed"))
    forged = CloudExportGrant("explicit_cloud_request", grant.prompt_digest, object(), grant._created)
    rejected(lambda: admit_cloud_initial(forged, PROMPT))
    with mock.patch("core.cloud_export.time.monotonic", return_value=grant._created + 601):
        rejected(lambda: admit_cloud_initial(grant, PROMPT))
    grant.revoke()
    rejected(lambda: admit_cloud_initial(grant, PROMPT))
    checks += 1

    # A fresh valid authority reaches prompt admission on each attempt. Test
    # the prompt filter itself as well, independently of the exact-task match.
    from core.cloud_export import _safe_text, _MAX_PROMPT
    for secret in ("api_key=TOPSECRET12345", "Bearer verylongBearerSecret",
                   "-----BEGIN PRIVATE KEY-----", "password: long12345"):
        text = "Please analyse " + secret
        rejected(lambda: _safe_text(text, maximum=_MAX_PROMPT))
        rejected(lambda: issue(explicit_auth(), client, text))
    oversized = "x" * 12001
    rejected(lambda: _safe_text(oversized, maximum=_MAX_PROMPT))
    rejected(lambda: issue(explicit_auth(), client, oversized))
    checks += 1

    # Public result is a FIELD-LEVEL projection; no nested unknown metadata or
    # private tool payload can slip through via json.dumps(tool_result).
    weather = {"success": True, "location": {"name": "Sydney", "country": "Australia",
               "auth_token": PRIVATE}, "current": {"temperature_c": 24,
               "conditions": "Sunny", "private_account": PRIVATE},
               "metadata": {"credentials": PRIVATE}}
    projected = project_cloud_tool_result("get_weather", weather)
    assert '"temperature_c": 24' in projected and PRIVATE not in projected
    assert "auth_token" not in projected and "private_account" not in projected
    checks += 1

    public_search = {"success": True, "query": "public science", "metadata": PRIVATE,
                     "results": [{"title": "Science", "url": "https://example.org/solar",
                                  "content": "A public page", "score": 0.9,
                                  "headers": {"authorization": PRIVATE}}]}
    search_json = project_cloud_tool_result("web_search", public_search)
    assert "A public page" in search_json and PRIVATE not in search_json
    assert "headers" not in search_json
    checks += 1

    good_page = project_cloud_tool_result("web_read", {"success": True,
        "url": "https://example.com/docs", "content": "Public reference text.",
        "cookies": PRIVATE})
    assert "Public reference text" in good_page and PRIVATE not in good_page
    checks += 1

    # Denied private tool, raw error or exception response is not echoed.
    for name in ("list_memories", "read_email", "launch_application"):
        value = project_cloud_tool_result(name, {"success": True, "memory": PRIVATE})
        assert json.loads(value)["success"] is False and PRIVATE not in value
    failed = project_cloud_tool_result("web_search", {
        "success": False, "message": PRIVATE, "credentials": {"key": PRIVATE},
    })
    assert not json.loads(failed)["success"] and PRIVATE not in failed
    checks += 1

    # Invalid or credential-bearing public fields cause a *denial*, not a
    # fallback to full serialization or printing rejected input.
    for bad_result in (
        {"success": True, "results": [{"title": "safe", "content": "api_key=secret1234"}]},
        {"success": True, "results": [{"url": "https://example.org/p?token=secret1234"}]},
        {"success": True, "results": "non-list"},
    ):
        rejected(lambda bad_result=bad_result: project_cloud_tool_result(
            "web_search", bad_result))
    rejected(lambda: project_cloud_tool_result("web_read", [PRIVATE]))
    checks += 1

    # A genuine eligible source read supplies the receipt and call ID. The
    # follow-up receives only its reviewed catalogue, statelessly and without tools.
    recorded = cloud.fixture.ExternalDataTests()
    recorded.setUp()
    try:
        def extract(**payload):
            result = cloud.recorded_extract(recorded)(**payload)
            result["private_account"] = PRIVATE
            result["results"][0]["private_account"] = PRIVATE
            return result

        for revoke in (False, True):
            sdk = cloud.SDK(cloud.response(calls=[cloud.function()]), cloud.select_first)
            auth = explicit_auth(cloud.PROMPT)
            grant = issue(auth, sdk, cloud.PROMPT)
            safe = admit_cloud_initial(grant, cloud.PROMPT).payload["instructions"]
            def read(**payload):
                result = extract(**payload)
                if revoke:
                    grant.revoke()
                return result
            with mock.patch.object(recorded, "extract", side_effect=read), provider_turn(auth):
                def invoke():
                    return openai_provider.get_response(sdk, cloud.PROMPT, safe,
                        cloud_export=grant, core_answer_contract=auth.runtime)
                if revoke:
                    rejected(invoke)
                else:
                    answer, identity, escalation = invoke()
                    assert identity == "resp_final" and escalation is None
                    assert "The phrase penguin habitat appears in this complete paragraph." in answer
            assert [name for name, _ in recorded.calls] == ["tavily.extract"]
            assert len(sdk.calls) == (1 if revoke else 2)
            assert PRIVATE not in json.dumps(sdk.calls) and "private_account" not in json.dumps(sdk.calls)
            if not revoke:
                first, second = sdk.calls
                assert [tool["name"] for tool in first["tools"]] == ["web_read"]
                assert "Oliver" not in json.dumps(first["tools"])
                assert [item["type"] for item in second["input"]] == ["function_call", "function_call_output"]
                call, output = second["input"]
                assert call["call_id"] == output["call_id"] == "call_public"
                assert json.loads(output["output"])["source_url"] == cloud.URL
                assert second["previous_response_id"] is None and second["store"] is False
                assert second["tool_choice"] == "none" and second["tools"] == []
            recorded.calls.clear()
            checks += 1
    finally:
        recorded.doCleanups()

    reviewed = admit_cloud_tool_definitions(CLOUD_TOOLS)
    assert {x["name"] for x in reviewed} == {"web_search", "web_read", "get_weather"}
    assert all("Oliver" not in json.dumps(x) for x in reviewed)
    rejected(lambda: admit_cloud_tool_definitions(CLOUD_TOOLS + [
        {"name": "read_email", "description": PRIVATE}
    ]))
    checks += 1

    auth = explicit_auth(cloud.PROMPT)
    sdk = cloud.SDK()
    grant = issue(auth, sdk, cloud.PROMPT)
    with provider_turn(auth):
        initial = admit_cloud_initial(grant, cloud.PROMPT)
        final = admit_cloud_sdk_request(grant, cloud.PROMPT, initial,
            model=openai_provider.MODEL, registry_tools=CLOUD_TOOLS)
        assert set(final.payload) == {"model", "tools", "parallel_tool_calls", "input",
                                     "instructions", "previous_response_id", "store"}
        assert set(final.manifest.field_names) == set(final.payload)
        assert "reviewed_public_tool_schemas" in final.manifest.data_classes
        assert final.payload["parallel_tool_calls"] is False and final.payload["store"] is False
        assert PRIVATE not in json.dumps(final.payload)
        initial.payload["input"] = PRIVATE
        rejected(lambda: admit_cloud_sdk_request(grant, cloud.PROMPT, initial,
            model=openai_provider.MODEL, registry_tools=CLOUD_TOOLS))
    assert sdk.calls == []
    checks += 1

    # Validate identifiers on a real completed public read immediately before its
    # genuine follow-up. Positive control proves that the same receipt is live.
    recorded = cloud.fixture.ExternalDataTests()
    recorded.setUp()
    try:
        invalid_ids = []
        def inspect_followup(grant, prompt, **args):
            for key, value in (("call_id", "bad id " + PRIVATE), ("response_id", [PRIVATE])):
                rejected(lambda: admit_cloud_tool_followup(grant, prompt, **dict(args, **{key: value})))
                invalid_ids.append(key)
            return admit_cloud_tool_followup(grant, prompt, **args)
        sdk = cloud.SDK(cloud.response(calls=[cloud.function()]), cloud.select_first)
        auth = explicit_auth(cloud.PROMPT)
        grant = issue(auth, sdk, cloud.PROMPT)
        with (
            mock.patch.object(recorded, "extract", side_effect=cloud.recorded_extract(recorded)),
            mock.patch.object(openai_provider, "admit_cloud_tool_followup", side_effect=inspect_followup),
            provider_turn(auth),
        ):
            safe = admit_cloud_initial(grant, cloud.PROMPT).payload["instructions"]
            answer, _, _ = openai_provider.get_response(sdk, cloud.PROMPT, safe,
                cloud_export=grant, core_answer_contract=auth.runtime)
        assert invalid_ids == ["call_id", "response_id"] and answer == grant._fulfilment.answer
        assert len(sdk.calls) == 2 and len(recorded.calls) == 1 and PRIVATE not in json.dumps(sdk.calls)
        checks += 1
    finally:
        recorded.doCleanups()

    try:
        issue(explicit_auth(), sdk, "password: SECRET999")
        raise AssertionError("expected denial")
    except CloudExportDenied as err:
        assert "SECRET999" not in str(err)
    checks += 1

    class LeakyCloud:
        def __init__(self):
            self.attempts = 0
        def get_response(self, *args, **kwargs):
            self.attempts += 1
            raise RuntimeError("Provider payload echoed: " + PRIVATE)

    for approved in (False, True):
        leaky = LeakyCloud()
        auth = prepared_authority(PROMPT) if approved else explicit_auth()
        sdk = cloud.SDK()
        rejected(lambda: route(sdk, auth, approved=approved, module=leaky))
        assert leaky.attempts == 1 and sdk.calls == []
        checks += 1

    auth = explicit_auth()
    sdk = cloud.SDK(RuntimeError("SDK sent secret " + PRIVATE))
    grant = issue(auth, sdk)
    safe = admit_cloud_initial(grant, PROMPT).payload["instructions"]
    with provider_turn(auth):
        rejected(lambda: openai_provider.get_response(sdk, PROMPT, safe,
            cloud_export=grant, core_answer_contract=auth.runtime))
    assert len(sdk.calls) == 1 and PRIVATE not in json.dumps(sdk.calls)
    checks += 1

    print(f"Mairon S3 cloud export admission: {checks}/{checks} groups PASS")


if __name__ == "__main__":
    run()
