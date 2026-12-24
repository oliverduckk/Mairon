from dataclasses import dataclass
from typing import Any

from core.provider_state import (
    bounded_local_history,
    adapt_cloud_provider_reply, adapt_local_provider_reply,
    requires_prior_cloud_context,
)

from core.authority_handoff import PreparedAuthority, CoreAuthorityUnavailable
from tools.tool_admission import provider_turn
from core.workflow_continuity import workflow_turn
from core.history_projection import ActionProjection
from core.action_approval import issue_calendar_ticket
from core.cloud_export import (
    CloudExportDenied, issue_cloud_export_grant, admit_cloud_initial,
)

from core.action_manager import (
    execute_approved_action,
    format_action_result,
    calendar_action_outcome,
)


@dataclass
class RouteResult:
    status: str
    answer: str | None = None
    reason: str | None = None
    pending_prompt: str | None = None
    pending_action: dict | None = None
    approval_ticket: Any = None
    local_state: Any = None
    cloud_state: Any = None
    core_authority: PreparedAuthority | None = None
    provider_kind: str | None = None
    action_outcome: str | None = None
    history_projection: Any = None
    _resolved: Any = None
    quote_fulfilment: Any = None
    instruction_fulfilment: Any = None
    publication_grant: Any = None


def parse_cloud_command(
    user_input
):
    from core.routing_envelope import routing_envelope
    envelope = routing_envelope(user_input)
    return envelope.purpose == "explicit_cloud_request", envelope.task_text


def assess_cloud_complexity(
    user_input
):
    """
    Apply deterministic heuristics to identify requests
    likely to benefit from cloud processing.

    This function never contacts an AI provider.
    """

    text = user_input.lower()

    complexity_score = 0
    reasons = []

    if len(user_input) > 1500:
        complexity_score += 2

        reasons.append(
            "the request contains a large amount of input"
        )

    elif len(user_input) > 700:
        complexity_score += 1

    advanced_phrases = [
        "rigorous",
        "derive",
        "prove",
        "proof",
        "multi-stage",
        "deeply technical",
        "in significant detail",
        "exhaustive",
        "comprehensive analysis",
        "formal verification",
        "analyse this document",
        "analyze this document",
        "research paper",
        "compare and justify",
    ]

    phrase_matches = [
        phrase
        for phrase in advanced_phrases
        if phrase in text
    ]

    if len(phrase_matches) >= 3:
        complexity_score += 3

        reasons.append(
            "the request asks for several forms "
            "of advanced analysis"
        )

    elif len(phrase_matches) >= 1:
        complexity_score += 1

    demanding_domains = [
        "byzantine",
        "distributed system",
        "consensus protocol",
        "cryptography",
        "formal proof",
        "quantum algorithm",
        "compiler design",
        "type system",
        "theorem",
    ]

    domain_matches = [
        term
        for term in demanding_domains
        if term in text
    ]

    if len(domain_matches) >= 2:
        complexity_score += 2

        reasons.append(
            "the request involves a technically "
            "demanding domain"
        )

    if complexity_score >= 4:
        reason = (
            "; ".join(reasons)
            if reasons
            else "the request appears unusually complex"
        )

        return (
            True,
            reason
        )

    return (
        False,
        None
    )




def _local_model_label(
    local_ai,
):
    """Return the active local model name without hard-coding provider branding."""

    module = (
        (local_ai or {}).get(
            "module"
        )
        if isinstance(
            local_ai,
            dict,
        )
        else None
    )

    getter = getattr(
        module,
        "get_local_model_name",
        None,
    )

    if callable(
        getter
    ):
        try:
            value = str(
                getter()
                or ""
            ).strip()

            if value:
                return value

        except Exception:
            pass

    value = getattr(
        module,
        "MODEL",
        None,
    )

    return str(
        value
        or "local model"
    ).strip()


def cloud_authority_supported(core_authority: PreparedAuthority) -> bool:
    try:
        core_authority.require_cloud()
        return True
    except CoreAuthorityUnavailable:
        return False


def _local_instruction_result(authority, prompt, state, raw_reply, allow_escalation):
    """Discard draft history. Publish only the verified local computation."""
    from core.cloud_obligations import require_compatible
    from core.instructional_answer import finish_instruction
    decision = require_compatible(authority, prompt)
    answer, _, escalation, action = adapt_local_provider_reply(raw_reply)
    if action is not None:
        raise ValueError("An instructional answer cannot propose effects.")
    if escalation:
        if not allow_escalation or answer is not None:
            raise ValueError("Unexpected instructional escalation.")
        return RouteResult(status="cloud_approval_required", pending_prompt=prompt,
                           reason="Additional reasoning was requested for this explanation.",
                           local_state=bounded_local_history(state), core_authority=authority)
    proof = finish_instruction(decision.request, answer, authority)
    return RouteResult(status="answered", answer=proof.answer, provider_kind="local_instruction",
                       local_state=bounded_local_history(state), core_authority=authority,
                       instruction_fulfilment=proof)


def _cloud_model_id(cloud_ai) -> str:
    module = cloud_ai.get("module") if isinstance(cloud_ai, dict) else None
    return str(getattr(module, "MODEL", "gpt-5.6-luna"))


def _request_cloud_restatement(authority, local_state):
    from core.cloud_obligations import claim_provider_continuation
    claim_provider_continuation(authority)
    return RouteResult(
        status="answered",
        answer=(
            "I can't safely resume earlier context in cloud processing. "
            "Please restate the relevant details after /cloud."
        ),
        provider_kind="core_restatement",
        local_state=local_state, cloud_state=None, core_authority=authority,
    )


def route_message(
    local_ai,
    cloud_ai,
    user_input,
    instructions,
    local_state=None,
    cloud_state=None,
    *,
    core_authority: PreparedAuthority,
    state_owner_id: str | None = None,
    workflow_state=None,
):
    if not isinstance(core_authority, PreparedAuthority):
        raise CoreAuthorityUnavailable("Trusted Core authority is unavailable.")
    core_authority.require_local()
    use_cloud, clean_input = (
        parse_cloud_command(
            user_input
        )
    )

    # --------------------------------------------------
    # Explicit cloud request
    # --------------------------------------------------

    if use_cloud:

        # Unsupported valid contracts may fall back; forged, changed or expired
        # preparation must not obtain a second provider path.
        from core.cloud_obligations import require_seal
        try:
            require_seal(core_authority)
            if getattr(core_authority.turn, "raw_text", None) != user_input:
                raise ValueError("Mismatched prepared prompt.")
        except Exception:
            raise CoreAuthorityUnavailable("The prepared cloud turn is no longer valid.") from None

        if not clean_input:
            return RouteResult(
                status="answered",
                answer=(
                    "Put a prompt after /cloud."
                ),
                local_state=local_state,
                cloud_state=cloud_state
            )

        if requires_prior_cloud_context(clean_input):
            return _request_cloud_restatement(core_authority, local_state)

        if not cloud_authority_supported(core_authority):
            print("[Router] Cloud obligations are unsupported; continuing locally with the prepared turn.")
            result = decline_cloud_escalation(local_ai, clean_input, instructions,
                local_state=local_state, cloud_state=None, core_authority=core_authority,
                state_owner_id=state_owner_id, workflow_state=workflow_state)
            result.reason = "Unsupported cloud obligations; continued locally with the same prepared authority."
            result.provider_kind = "local_fallback"
            return result

        if cloud_ai is None:
            return RouteResult(
                status="answered",
                answer="Cloud processing is not configured.",
                local_state=local_state,
                cloud_state=None,
            )

        print(
            "[AI] Using cloud: GPT-5.6 Luna"
        )

        # S3: explicit /cloud grants only this prompt.  Never send the full
        # application instruction bundle, reconstructed chat, or old cloud
        # state as an unclassified history/continuation handle.
        prior = None  # public_exact_quote_v1 has no remote continuation
        grant = issue_cloud_export_grant(
            core_authority, clean_input, purpose="explicit_cloud_request",
            previous_state=prior, owner_id=state_owner_id,
            model_id=_cloud_model_id(cloud_ai),
            backend_client=cloud_ai.get("client"),
        )
        initial = admit_cloud_initial(grant, clean_input, previous_state=prior)
        try:
            with provider_turn(core_authority, state_owner_id=state_owner_id):
                raw_cloud_result = cloud_ai["module"].get_response(
                    cloud_ai["client"],
                    initial.payload["input"],
                    initial.payload["instructions"],
                    prior,
                    core_answer_contract=core_authority.runtime,
                    cloud_export=grant,
                )
                answer, new_cloud_state = adapt_cloud_provider_reply(raw_cloud_result)
                if new_cloud_state is None:
                    raise CloudExportDenied("Cloud completion lacked a response identity.")
                answer = grant.check_completion(answer, clean_input)
        except Exception as exc:
            # SDK exception text can echo user input or upstream payloads.
            grant.revoke()
            failure = CloudExportDenied("Cloud processing failed without an eligible response.")
            if getattr(exc, "possible_prior_tool_effect", False):
                failure = CloudExportDenied(str(failure) + " A public lookup may have completed; its final answer was not completed.")
                failure.possible_prior_tool_effect = True
            raise failure from None

        return RouteResult(
            status="answered",
            answer=answer,
            local_state=local_state,
            cloud_state=None,
            quote_fulfilment=grant._fulfilment,
            publication_grant=grant,
            core_authority=core_authority,
            provider_kind="cloud",
        )

    # --------------------------------------------------
    # Deterministic complexity recommendation
    # --------------------------------------------------

    recommend_cloud, recommendation_reason = (
        assess_cloud_complexity(
            clean_input
        )
    )

    if (
        recommend_cloud
        and cloud_ai is not None
        and cloud_authority_supported(core_authority)
    ):
        return RouteResult(
            status="cloud_approval_required",
            reason=recommendation_reason,
            pending_prompt=clean_input,
            local_state=local_state,
            cloud_state=cloud_state,
            core_authority=core_authority,
        )

    # --------------------------------------------------
    # Normal local processing
    # --------------------------------------------------

    print(
        "[AI] Using local: "
        + _local_model_label(
            local_ai
        )
    )

    with workflow_turn(workflow_state, state_owner_id, core_authority), provider_turn(core_authority, state_owner_id=state_owner_id):
        instructional = core_authority.runtime.epistemic_mode == "bounded_instructional_explanation"
        if instructional:
            from core.cloud_obligations import require_compatible
            require_compatible(core_authority, clean_input)
        raw_local_result = local_ai["module"].get_response(
            local_ai["client"],
            clean_input,
            instructions,
            bounded_local_history(local_state),
            allow_cloud_escalation=cloud_ai is not None,
            core_answer_contract=core_authority.runtime,
        )
        if instructional:
            return _local_instruction_result(core_authority, clean_input, local_state, raw_local_result,
                                             allow_escalation=cloud_ai is not None)
    answer, new_local_state, escalation_reason, pending_action = (
        adapt_local_provider_reply(raw_local_result)
    )

    if pending_action:
        ticket = issue_calendar_ticket(pending_action, core_authority)
        if ticket is None:
            return RouteResult(
                status="answered",
                answer="I couldn't safely prepare that calendar approval.",
                local_state=bounded_local_history(new_local_state),
                cloud_state=None,
                core_authority=core_authority,
            )
        return RouteResult(
            history_projection=ActionProjection(bounded_local_history(local_state), clean_input),
            approval_ticket=ticket,
            status="action_approval_required",
            pending_prompt=clean_input,
            pending_action=pending_action,
            local_state=bounded_local_history(new_local_state),
            cloud_state=None,
            core_authority=core_authority,
        )

    if escalation_reason and not cloud_authority_supported(core_authority):
        return RouteResult(
            status="answered",
            answer=(answer or "The cloud provider cannot satisfy this turn's required Core obligations."),
            local_state=bounded_local_history(new_local_state),
            cloud_state=None,
            core_authority=core_authority,
        )

    if escalation_reason:
        return RouteResult(
            status="cloud_approval_required",
            reason=escalation_reason,
            pending_prompt=clean_input,
            local_state=bounded_local_history(new_local_state),
            cloud_state=None,
            core_authority=core_authority,
        )

    return RouteResult(
        status="answered",
        answer=answer,
        local_state=bounded_local_history(new_local_state),
        cloud_state=None,
        core_authority=core_authority,
    )


def approve_cloud_escalation(
    cloud_ai,
    prompt,
    instructions,
    local_state=None,
    cloud_state=None,
    *,
    core_authority: PreparedAuthority,
    state_owner_id: str | None = None,
    workflow_state=None,
    local_ai=None,
):
    if not isinstance(core_authority, PreparedAuthority):
        raise CoreAuthorityUnavailable("Trusted Core authority is unavailable.")
    from core.cloud_obligations import require_seal
    try:
        require_seal(core_authority)
        raw = getattr(core_authority.turn, "raw_text", None)
        if not isinstance(raw, str) or parse_cloud_command(raw)[1] != prompt:
            raise ValueError("Mismatched prepared prompt.")
    except Exception:
        raise CoreAuthorityUnavailable("The prepared cloud turn is no longer valid.") from None
    # Approval ends the local pending workflow even if the approved cloud
    # contract subsequently fails compatibility or the SDK fails.
    from core.workflow_continuity import WorkflowState
    if isinstance(workflow_state, WorkflowState) and workflow_state.valid(state_owner_id):
        workflow_state.clear()
    if requires_prior_cloud_context(prompt):
        return _request_cloud_restatement(core_authority, local_state)
    if not cloud_authority_supported(core_authority) and local_ai is not None:
        result = decline_cloud_escalation(local_ai, prompt, instructions,
            local_state=local_state, cloud_state=None, core_authority=core_authority,
            state_owner_id=state_owner_id, workflow_state=workflow_state)
        result.reason = "Unsupported cloud obligations; continued locally with the same prepared authority."
        result.provider_kind = "local_fallback"
        return result
    core_authority.require_cloud()
    if cloud_ai is None:
        return RouteResult(
            status="answered",
            answer=(
                "Cloud processing is not configured."
            ),
            local_state=local_state,
            cloud_state=cloud_state,
            core_authority=core_authority,
        )

    print(
        "[Router] Cloud processing approved."
    )

    print(
        "[AI] Using cloud: GPT-5.6 Luna"
    )

    # Approval grants export of the pending prompt only, not its surrounding
    # private instructions, historical context, local state or saved handle.
    prior = None  # public_exact_quote_v1 has no remote continuation
    grant = issue_cloud_export_grant(
        core_authority, prompt, purpose="approved_cloud_escalation",
        previous_state=prior, owner_id=state_owner_id,
        model_id=_cloud_model_id(cloud_ai),
        backend_client=cloud_ai.get("client"),
    )
    initial = admit_cloud_initial(grant, prompt, previous_state=prior)
    try:
        with provider_turn(core_authority, state_owner_id=state_owner_id):
            raw_cloud_result = cloud_ai["module"].get_response(
                cloud_ai["client"],
                initial.payload["input"],
                initial.payload["instructions"],
                prior,
                core_answer_contract=core_authority.runtime,
                cloud_export=grant,
            )
            answer, new_cloud_state = adapt_cloud_provider_reply(raw_cloud_result)
            if new_cloud_state is None:
                raise CloudExportDenied("Cloud completion lacked a response identity.")
            answer = grant.check_completion(answer, prompt)
    except Exception as exc:
        # The cloud SDK/adapter may otherwise return sensitive request text in
        # a raw exception, subsequently shown in the application diagnostics.
        grant.revoke()
        failure = CloudExportDenied("Cloud processing failed without an eligible response.")
        if getattr(exc, "possible_prior_tool_effect", False):
            failure = CloudExportDenied(str(failure) + " A public lookup may have completed; its final answer was not completed.")
            failure.possible_prior_tool_effect = True
        raise failure from None

    return RouteResult(
        status="answered",
        answer=answer,
        local_state=local_state,
        cloud_state=None,
        quote_fulfilment=grant._fulfilment,
        publication_grant=grant,
        core_authority=core_authority,
        provider_kind="cloud",
    )


def decline_cloud_escalation(
    local_ai,
    prompt,
    instructions,
    local_state=None,
    cloud_state=None,
    *,
    core_authority: PreparedAuthority,
    state_owner_id: str | None = None,
    workflow_state=None,
):
    if not isinstance(core_authority, PreparedAuthority):
        raise CoreAuthorityUnavailable("Trusted Core authority is unavailable.")
    core_authority.require_local()
    from core.cloud_obligations import claim_provider_continuation
    try:
        raw = core_authority.turn.raw_text
        if prompt != parse_cloud_command(raw)[1]:
            raise ValueError("Different pending task.")
        marker = getattr(core_authority.turn, "_workflow_followup", None)
        if marker is not None and (marker[0] is not workflow_state or not workflow_state.valid(state_owner_id)):
            raise ValueError("Different pending workflow owner.")
        claim_provider_continuation(core_authority)
    except Exception:
        raise CoreAuthorityUnavailable("The prepared local continuation is no longer valid.") from None
    print(
        "[Router] Cloud processing declined. "
        "Continuing locally."
    )

    print(
        "[AI] Using local: "
        + _local_model_label(
            local_ai
        )
    )

    with workflow_turn(workflow_state, state_owner_id, core_authority), provider_turn(core_authority, state_owner_id=state_owner_id):
        instructional = core_authority.runtime.epistemic_mode == "bounded_instructional_explanation"
        if instructional:
            from core.cloud_obligations import require_compatible
            require_compatible(core_authority, prompt)
        # Keep routing syntax inert in specialised local handlers when the
        # stripped operand has no reviewed bounded answer plan.
        local_prompt = raw if parse_cloud_command(raw)[0] and not instructional else prompt
        raw_local_result = local_ai["module"].get_response(
            local_ai["client"],
            local_prompt,
            instructions,
            bounded_local_history(local_state),
            allow_cloud_escalation=False,
            core_answer_contract=core_authority.runtime,
        )
        if instructional:
            return _local_instruction_result(core_authority, prompt, local_state, raw_local_result,
                                             allow_escalation=False)
    answer, new_local_state, _, pending_action = adapt_local_provider_reply(raw_local_result)

    if pending_action:
        ticket = issue_calendar_ticket(pending_action, core_authority)
        if ticket is None:
            return RouteResult(
                status="answered",
                answer="I couldn't safely prepare that calendar approval.",
                local_state=bounded_local_history(new_local_state),
                cloud_state=None,
                core_authority=core_authority,
            )
        return RouteResult(
            history_projection=ActionProjection(bounded_local_history(local_state), prompt),
            approval_ticket=ticket,
            status="action_approval_required",
            pending_prompt=prompt,
            pending_action=pending_action,
            local_state=bounded_local_history(new_local_state),
            cloud_state=None,
            core_authority=core_authority,
        )

    return RouteResult(
        status="answered",
        answer=answer,
        local_state=bounded_local_history(new_local_state),
        cloud_state=None,
        core_authority=core_authority,
    )


def approve_pending_action(
    result
):
    """
    Execute an action only after explicit user approval.
    """

    if result._resolved is not None:
        return result._resolved
    action = result.pending_action

    action_result = (
        execute_approved_action(
            action, approval_ticket=result.approval_ticket,
        )
    )

    answer = format_action_result(
        action,
        action_result
    )

    projection = result.history_projection or ActionProjection(result.local_state, result.pending_prompt or getattr(getattr(result.core_authority, 'turn', None), 'raw_text', ''))
    result._resolved = RouteResult(
        status="answered", answer=answer, local_state=result.local_state,
        cloud_state=None, action_outcome=calendar_action_outcome(action_result),
        history_projection=projection,
    )
    return result._resolved


def decline_pending_action(
    result
):
    """
    Reject the pending action without changing anything.
    """

    if result._resolved is not None:
        return result._resolved
    if result.approval_ticket is not None:
        result.approval_ticket.revoke()

    action = (
        result.pending_action
        or {}
    )

    action_type = action.get(
        "type"
    )

    if action_type == "create_calendar_event":
        answer = (
            "Calendar event creation cancelled. "
            "Nothing was changed."
        )

    else:
        answer = (
            "Action cancelled. Nothing was changed."
        )

    projection = result.history_projection or ActionProjection(result.local_state, result.pending_prompt or getattr(getattr(result.core_authority, 'turn', None), 'raw_text', ''))
    result._resolved = RouteResult(
        status="answered", answer=answer, local_state=result.local_state,
        cloud_state=None, action_outcome="not_attempted", history_projection=projection,
    )
    return result._resolved
