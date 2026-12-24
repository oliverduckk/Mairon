from openai import OpenAI
import re

from core.answer_contract_runtime import AnswerContractRuntime
from core.cloud_obligations import INSTRUCTION_VERSION
from core.cloud_export import (
    CloudExportDenied, CloudExportGrant, admit_cloud_initial,
    admit_cloud_tool_followup, admit_cloud_sdk_request,
)

from tools.tool_admission import admitted_tools, provider_tool_scope, current_turn_authority

from tools.tool_registry import (
    CLOUD_TOOLS,
    execute_tool,
    validate_tool_arguments,
)


MODEL = "gpt-5.6-luna"

_MISSING = object()
_RESPONSE_ID = re.compile(r"[A-Za-z0-9_-]{1,160}\Z")
_CALL_ID = re.compile(r"[A-Za-z0-9_-]{1,160}\Z")


def _field(value, name, default=_MISSING):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def _response_parts(response, *, expected_previous=None, answer_only=False):
    """Validate SDK output before any effect or completed response is returned.

    Missing completion status or typed output is not evidence of completion.
    A flat output_text helper may be absent when typed text blocks are present.
    Reasoning items are neither visible answers nor tool execution requests.
    """
    identity = _field(response, 'id')
    if not isinstance(identity, str) or not _RESPONSE_ID.fullmatch(identity):
        raise CloudExportDenied('Cloud response identity was invalid.')
    status = _field(response, 'status')
    if status != 'completed':
        raise CloudExportDenied('Cloud response did not complete.')
    if (_field(response, 'error', None) is not None
            or _field(response, 'incomplete_details', None) is not None):
        raise CloudExportDenied('Cloud response did not complete.')
    previous = _field(response, 'previous_response_id')
    if previous is not _MISSING and previous != expected_previous:
        raise CloudExportDenied('Cloud response lineage did not match the request.')
    # A follow-up must advance response identity, including legacy adapters.
    # A stable fake ID is not an exception to completion lineage validation.
    if identity == expected_previous:
        raise CloudExportDenied('Cloud response did not advance the request.')
    output = _field(response, 'output')
    if not isinstance(output, list):
        raise CloudExportDenied('Cloud response output was malformed.')
    calls, texts = [], []
    for item in output:
        kind = _field(item, 'type')
        if kind == 'function_call':
            if _field(item, 'status') != 'completed':
                raise CloudExportDenied('Cloud function call was unfinished.')
            calls.append(item)
        elif kind == 'message':
            if (_field(item, 'role') != 'assistant'
                    or _field(item, 'status') != 'completed'):
                raise CloudExportDenied('Cloud message was unfinished or invalid.')
            content = _field(item, 'content')
            if not isinstance(content, list) or not content:
                raise CloudExportDenied('Cloud message content was malformed.')
            for block in content:
                if _field(block, 'type') != 'output_text':
                    raise CloudExportDenied('Cloud response did not provide an eligible answer.')
                text = _field(block, 'text')
                if not isinstance(text, str) or not text.strip():
                    raise CloudExportDenied('Cloud response did not provide an eligible answer.')
                texts.append(text)
        elif kind == 'reasoning':
            if _field(item, 'status', None) not in {None, 'completed'}:
                raise CloudExportDenied('Cloud reasoning output was unfinished.')
        else:
            raise CloudExportDenied('Cloud response output type was unsupported.')
    if calls:
        if answer_only or len(calls) != 1 or texts:
            raise CloudExportDenied('Cloud tool budget or response structure was exceeded.')
        item = calls[0]
        name, call_id = _field(item, 'name'), _field(item, 'call_id')
        if (name not in {'get_weather', 'web_search', 'web_read'}
                or not isinstance(call_id, str) or not _CALL_ID.fullmatch(call_id)):
            raise CloudExportDenied('Cloud function call identity was invalid.')
        raw = _field(item, 'arguments')
        if not isinstance(raw, str):
            raise CloudExportDenied('Cloud tool arguments were not an encoded JSON object.')
        _, error = validate_tool_arguments(name, raw, model_origin=True)
        if error is not None:
            raise CloudExportDenied('Cloud function call arguments were invalid.')
        # A mixed text/function response is never an atomic completion.
        flat = _field(response, 'output_text', '')
        if not isinstance(flat, str) or flat.strip():
            raise CloudExportDenied('Cloud response mixed text with a tool request.')
        return identity, item, None
    flat = _field(response, 'output_text')
    if texts:
        if answer_only and len(texts) != 1:
            raise CloudExportDenied('The cloud selector must return one result.')
        answer = ''.join(texts)
        if flat is not _MISSING and flat != answer:
            raise CloudExportDenied('Cloud response text fields disagreed.')
    else:
        raise CloudExportDenied('Cloud response did not provide an eligible answer.')
    if not answer.strip() or not any(character.isalnum() for character in answer):
        raise CloudExportDenied('Cloud response did not provide an eligible answer.')
    return identity, None, answer


def _failed_completion(grant, message, *, tool_attempted=False):
    grant.revoke()
    if tool_attempted:
        message += ' A public tool operation may have completed; no completed cloud answer is available.'
    failure = CloudExportDenied(message)
    failure.possible_prior_tool_effect = tool_attempted
    return failure


def create_client(
    api_key
):
    return OpenAI(
        api_key=api_key, max_retries=0
    )


def get_response(
    client,
    user_input,
    instructions,
    previous_response_id=None,
    allow_cloud_escalation=False,
    core_answer_contract=None,
    cloud_export=None,
):
    # This provider does not run the local grounded-public, spoiler or
    # conversational acceptance validators. Enforce narrow contract capability
    # at the router as well; provider ingress cannot silently claim parity.
    if core_answer_contract is not None:
        if not isinstance(core_answer_contract, AnswerContractRuntime) or core_answer_contract.source != "structured":
            raise ValueError("Cloud provider requires structured Core authority.")
        if (
            core_answer_contract.required_claims
            or core_answer_contract.verified_evidence_claims
            or core_answer_contract.metadata
            or core_answer_contract.epistemic_mode not in {
                "conversation", "classify_then_verify", "subjective", "public_source_verified",
                "bounded_instructional_explanation",
            }
        ):
            raise ValueError("Cloud provider cannot satisfy these mandatory Core obligations.")

    # S3 is independent from S2 execution admission.  No grant means no SDK
    # request, even if the caller supplied plausible-looking instructions.
    if not isinstance(cloud_export, CloudExportGrant):
        raise CloudExportDenied("Cloud export requires a trusted, approved grant.")
    if core_answer_contract is not getattr(cloud_export._source_authority, 'runtime', None):
        raise CloudExportDenied('Cloud contract did not match the prepared grant.')
    if client is None or cloud_export._backend_client is not client:
        raise CloudExportDenied("Cloud export grant does not match the provider client.")
    tool_attempted = False
    try:
        if getattr(client, "max_retries", 0) != 0:
            raise CloudExportDenied("Cloud SDK automatic retries must be disabled.")
        initial = admit_cloud_initial(
            cloud_export, user_input, previous_state=previous_response_id,
        )
        if instructions != initial.payload["instructions"]:
            raise CloudExportDenied("Unadmitted cloud instructions were supplied.")
        initial_request = admit_cloud_sdk_request(
            cloud_export, user_input, initial, model=MODEL, registry_tools=CLOUD_TOOLS,
        )
        cloud_export.consume("initial", user_input)
        try:
            response = client.responses.create(**initial_request.payload)
        except Exception:
            raise CloudExportDenied("Cloud provider request failed.") from None
        cloud_export.require(user_input)
        if cloud_export._decision.profile == INSTRUCTION_VERSION:
            identity, _, proposal = _response_parts(
                response, expected_previous=None, answer_only=True)
            return cloud_export.check_completion(proposal, user_input), identity, None
        identity, item, answer = _response_parts(response,
            expected_previous=initial.payload['previous_response_id'])
        if item is None:
            raise CloudExportDenied('A verified public quotation requires the authorised read.')
        name = _field(item, 'name')
        arguments, error = validate_tool_arguments(name, _field(item, 'arguments'), model_origin=True)
        expected = {"url": cloud_export._decision.request.url, "focus": ""}
        if error or name != 'web_read' or arguments != expected:
            raise CloudExportDenied('Cloud tool did not match the prepared quotation request.')
        print("[Tool] Cloud requested a bounded tool operation.")
        # Raw arguments are checked by the final registry boundary.
        # Malformed JSON/list payloads cannot silently become {}.
        scope = provider_tool_scope(
            "cloud", current_turn_authority(),
            [tool["name"] for tool in CLOUD_TOOLS],
        )
        if not scope.permits(_field(item, 'name')):
            raise CloudExportDenied('Cloud tool was not admitted for this turn.')
        try:
            from tools.tool_admission import cloud_effect_grant
            with admitted_tools(scope), cloud_effect_grant(cloud_export, user_input):
                tool_attempted = True
                tool_result = execute_tool(
                    _field(item, 'name'), _field(item, 'arguments') if _field(item, 'arguments') is not None else "{}"
                )
        except Exception:
            raise CloudExportDenied("Cloud tool execution failed.") from None
        if not isinstance(tool_result, dict) or tool_result.get('success') is not True:
            raise CloudExportDenied('Cloud tool did not complete successfully.')
        # The follow-up is a separate egress decision.  Do not emit the
        # executor's raw result or arbitrary exception/metadata fields.
        followup = admit_cloud_tool_followup(
            cloud_export, user_input, tool_name=_field(item, 'name'),
            tool_result=tool_result, call_id=_field(item, 'call_id'),
            response_id=identity,
        )
        followup_request = admit_cloud_sdk_request(
            cloud_export, user_input, followup, model=MODEL,
            registry_tools=CLOUD_TOOLS, answer_only=True,
        )
        cloud_export.consume("followup", user_input)
        try:
            final_response = client.responses.create(**followup_request.payload)
        except Exception:
            raise CloudExportDenied("Cloud provider follow-up failed.") from None
        cloud_export.require(user_input)
        first_identity = identity
        identity, _, answer = _response_parts(final_response,
            expected_previous=None, answer_only=True)
        if identity == first_identity:
            raise CloudExportDenied('Cloud response did not advance the request.')
        answer = cloud_export.check_completion(answer, user_input)
        return answer, identity, None
    except CloudExportDenied:
        # Never relay raw model output, rejected tool data or SDK exceptions.
        raise _failed_completion(cloud_export, 'Cloud processing did not produce a completed answer.',
            tool_attempted=tool_attempted) from None
    except Exception:
        raise _failed_completion(cloud_export, 'Cloud response could not be safely completed.',
            tool_attempted=tool_attempted) from None
