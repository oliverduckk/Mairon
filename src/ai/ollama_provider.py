import json
import os
import re
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ollama import Client


def _strip_internal_reasoning_markup(text):
    """Remove accidental model reasoning tags from user-visible content.

    Qwen normally returns hidden thinking separately, but malformed completions
    can occasionally emit <think>/</think> markers into message.content. If a
    closing marker appears with useful text after it, keep the post-marker
    answer and discard the preceding reasoning-looking prefix. Otherwise strip
    the tags/blocks without inventing replacement content.
    """
    value = str(text or "")
    if not value:
        return ""

    # Proper paired reasoning blocks.
    value = re.sub(
        r"<think\b[^>]*>.*?</think\s*>",
        "",
        value,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # A dangling closing tag commonly separates leaked reasoning from the
    # actual answer. Prefer the content after the final marker when present.
    if re.search(r"</think\s*>", value, flags=re.IGNORECASE):
        parts = re.split(r"</think\s*>", value, flags=re.IGNORECASE)
        tail = str(parts[-1] or "").strip()
        if tail:
            value = tail
        else:
            value = " ".join(parts[:-1])

    value = re.sub(
        r"</?think\b[^>]*>",
        "",
        value,
        flags=re.IGNORECASE,
    )
    return value.strip()

from tools.tool_registry import TOOLS, execute_tool, validate_tool_arguments
from core.external_data_admission import allow_weather_default
from core.local_endpoint_policy import local_http_endpoint
from core.night_routine_authority import (
    is_affirmative_night_request, affirmative_work_location,
    issue_night_authority, issue_night_completion, attach_night_pending,
    pending_night_authority,
)
from tools.tool_admission import (
    admitted_tools, provider_tool_scope, current_turn_authority, internal_scope,
)

from personality.personality_engine import (
    build_retry_instruction,
    build_runtime_personality_instruction,
    find_personality_violations,
    should_use_direct_conversation,
)

from personality.relationship_state import (
    find_repetition_violations,
    prepare_relationship_turn,
    record_accepted_relationship_response,
)

from continuity.context_manager import (
    build_relevant_past_context,
)

from personality.conversation_policy import (
    build_conversation_policy_text,
    build_recent_self_correction_text,
    classify_conversation_policy,
    find_conversation_policy_violations,
)

from personality.spoiler_guard import (
    build_core_spoiler_control_response,
    build_spoiler_safe_discussion_fallback,
    build_spoiler_guard_text,
    find_spoiler_guard_violations,
    prepare_spoiler_context,
)

from research.media_research import (
    build_internal_research_packet,
    gather_media_research,
    should_research_media_turn,
)

from research.media_grounding import (
    build_failed_grounding_fallback,
    build_grounding_retry_instruction,
    verify_media_draft,
)

from research.public_factual_research import (
    actual_read_url,
    build_internal_public_factual_packet,
    build_public_factual_authority_context,
    gather_public_factual_research,
)

from research.research_jobs import (
    create_research_job,
    find_active_research_job,
)

from research.research_worker import (
    begin_interactive_turn,
    end_interactive_turn,
    ensure_background_research_worker_started,
)

from research.public_factual_grounding import (
    build_failed_public_advice_fallback,
    build_failed_public_factual_fallback,
    build_failed_public_opinion_fallback,
    build_supported_current_lookup_fallback,
    find_grounded_opinion_response_violations,
    build_public_factual_retry_instruction,
    build_public_factual_generation_instruction,
    requires_public_factual_salvage_completion as should_verify_public_factual_salvage_completion,
    verify_public_factual_draft,
    verify_public_factual_salvage_completion,
)

from core.intent_router import (
    is_source_provenance_followup,
    reconstruct_bounded_factual_followup,
    source_provenance_research_query,
)

from core.conversational_research import (
    build_background_research_offer_text,
    build_background_research_queued_text,
    build_contextual_opinion_research_query,
    build_pairwise_background_research_opportunity,
    classify_research_permission_reply,
    extract_explicit_background_research_request,
)
from core.debate_state import (
    build_pairwise_opinion_fallback,
    build_pairwise_semantic_instruction,
    find_pairwise_opinion_integrity_violations,
    looks_like_debate_continuation,
)
from core.social_acknowledgement import build_empty_social_acknowledgement
from core.stance_ownership import (
    is_user_stance_acknowledgement, build_stance_ownership_frame,
    render_stance_ownership_instruction, find_stance_ownership_violations,
    find_user_stance_echo_violations,
)
from research.public_source_completion import (
    complete_public_source_request, public_source_output_required,
)
from core.reasoning_trust import (
    build_reasoning_trust_frame,
    render_reasoning_trust_instruction,
)
from core.seriousness import (
    assess_consequential_advice,
    build_consequential_advice_instruction,
    build_consequential_research_query,
    find_consequential_role_violations,
    find_consequential_tone_violations,
)

from personality.opinion_ledger import (
    build_opinion_context_text,
    classify_opinion_subject,
    get_or_recover_opinion_entry,
    record_opinion_if_needed,
)

from core.claim_grounding import (
    build_core_grounding_fallback,
    build_recommendation_request_fallback,
    build_insufficient_user_context_fallback,
    build_user_context_reasoning_fallback,
    build_stable_model_knowledge_fallback,
    build_diagnostic_reasoning_fallback,
    build_debate_continuation_fallback,
    build_verification_declined_fallback,
    build_core_grounding_retry_instruction,
    build_mairon_agency_modality_instruction,
    build_recent_user_grounding_context,
    find_mairon_agency_modality_violations,
    find_mairon_self_authority_violations,
    find_incidental_public_attribution_violations,
    find_user_diagnostic_overclaim_violations,
    find_pairwise_comparison_drift_violations,
    find_recommendation_forecast_violations,
    find_recommendation_topic_drift_violations,
    find_recommendation_completion_violations,
    find_explicit_example_request_violations,
    find_session_cookie_security_violations,
    find_python_mutable_default_semantics_violations,
    find_scaler_leakage_contradiction_violations,
    find_tcp_udp_semantics_violations,
    find_ai_job_market_answer_violations,
    find_insufficient_context_overreach_violations,
    find_explicit_user_constraint_violations,
    find_source_provenance_honesty_violations,
    find_self_evaluation_overreach_violations,
    find_factual_personal_observation_violations,
    find_question_echo_violations,
    find_unknown_media_opinion_overreach_violations,
    find_acknowledgement_direction_violations,
    should_verify_acknowledgement_grounding,
    should_verify_core_grounding,
    should_verify_factual_focus_fidelity,
    verify_core_grounded_draft,
    verify_factual_focus_fidelity,
)
from core.calendar_proposal_guard import (
    CalendarProposalError,
    build_calendar_approval_from_user_request,
    validate_calendar_proposal,
)
from core.temporal_context import (
    build_relative_date_context,
    find_relative_date_weekday_violations,
)
from core.email_intent import (
    is_inbox_attention_request,
)
from core.epistemic_calibration import (
    extract_lexical_query_term,
    repair_unjustified_lexical_denial,
)

from core.critical_response_safety import (
    explicit_calendar_write_request,
    replace_visible_answer_in_history,
    sanitise_visible_response,
    should_expose_model_cloud,
)

from core.source_lock import (
    build_source_lock_instruction,
    build_source_lock_retry_instruction,
    find_factual_answer_integrity_violations,
    find_factual_personal_history_violations,
    find_factual_process_commentary_violations,
    repair_factual_personal_history_tail,
    recommended_source_lock_prior_window,
)
from core.answer_contract_runtime import (
    AnswerContractRuntime,
    coerce_answer_contract_runtime,
    contract_field_value,
    render_answer_contract,
)
from core.acceptance_publication import publish_limitation_response
from core.acceptance_shadow import observe_public_factual_response
from core.answer_candidate import CandidateOrigin

from routine.night_routine import (
    complete_night_routine_work_location,
    prepare_night_routine,
    get_tomorrow_date,
)

from routine.morning_routine import (
    prepare_morning_routine,
)


DEFAULT_LOCAL_MODEL = "qwen3.5:9b"

# Backward-compatible constant for older imports/tests. Runtime generation
# uses get_local_model_name() so MAIRON_LOCAL_MODEL can be changed without
# editing source code.
MODEL = DEFAULT_LOCAL_MODEL


def get_local_model_name():
    """
    Resolve the active Ollama generator at call time.

    Reading the environment dynamically matters because main.py loads .env
    after importing the provider module. It also makes temporary PowerShell
    A/B tests possible without touching source or persistent configuration.
    """

    configured = str(
        os.getenv(
            "MAIRON_LOCAL_MODEL",
            DEFAULT_LOCAL_MODEL,
        )
        or ""
    ).strip()

    return (
        configured
        or DEFAULT_LOCAL_MODEL
    )


def generation_debug_enabled():
    value = str(
        os.getenv(
            "MAIRON_DEBUG_GENERATION",
            "",
        )
        or ""
    ).strip().lower()

    return value in {
        "1",
        "true",
        "yes",
        "on",
    }

MAX_TOOL_ROUNDS = 12
MAX_INBOX_READS = 3


MAIRON_TIMEZONE = os.getenv(
    "MAIRON_TIMEZONE",
    "Australia/Sydney"
)

LOCAL_TIMEZONE = ZoneInfo(
    MAIRON_TIMEZONE
)


MAIRON_WEATHER_LOCATION = os.getenv(
    "MAIRON_WEATHER_LOCATION",
    "Sydney, Australia"
)


# --------------------------------------------------
# Client
# --------------------------------------------------

def create_client():
    return Client(
        host=local_http_endpoint("http://localhost:11434"),
        follow_redirects=False, trust_env=False,
    )


def convert_tools_for_ollama():
    ollama_tools = []

    for tool in TOOLS:
        ollama_tools.append({
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["parameters"]
            }
        })

    return ollama_tools


OLLAMA_ACTION_TOOLS = convert_tools_for_ollama()


def get_ollama_tool(tool_name):
    """
    Return one Ollama-formatted tool definition by name.
    """

    for tool in OLLAMA_ACTION_TOOLS:
        if (
            tool.get("function", {}).get("name")
            == tool_name
        ):
            return tool

    return None


READ_EMAIL_ONLY_TOOL = get_ollama_tool(
    "read_email"
)


ROUTE_ONLY_TOOL = get_ollama_tool(
    "get_route"
)


WEATHER_ONLY_TOOL = get_ollama_tool(
    "get_weather"
)


# --------------------------------------------------
# Permission-request tools
# --------------------------------------------------

CLOUD_ESCALATION_TOOL = {
    "type": "function",
    "function": {
        "name": "request_cloud_escalation",
        "description": (
            "Request permission to use a more capable cloud AI model. "
            "Use this only when the user's request is genuinely beyond what you can "
            "confidently handle locally and cloud processing would materially improve "
            "the answer. Do not use this for ordinary factual questions, casual "
            "conversation, normal explanations, routine coding help, memory operations, "
            "device-control tasks, private email, private calendar data, or ordinary "
            "web research. Calling this tool does NOT access the cloud. "
            "It only asks Mairon Core to request permission from Oliver."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {
                    "type": "string",
                    "description": (
                        "A short explanation of why cloud processing would materially "
                        "improve this particular request."
                    )
                }
            },
            "required": ["reason"],
            "additionalProperties": False
        }
    }
}


CALENDAR_EVENT_REQUEST_TOOL = {
    "type": "function",
    "function": {
        "name": "request_calendar_event_creation",
        "description": (
            "Request permission from Oliver to create a Google Calendar event. "
            "Calling this function DOES NOT create or modify anything. "
            "Mairon Core will show Oliver the exact proposed event and require "
            "explicit approval before performing the write. "
            "Use this when Oliver explicitly asks to add, create, schedule, or put "
            "an event on his calendar. "
            "Use ISO 8601 local date/time values. "
            "The current local date and time are supplied in your runtime context. "
            "If Oliver gives a start time but no duration, propose a 60-minute event."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "description": "Short calendar event title."
                },
                "start_time": {
                    "type": "string",
                    "description": (
                        "Proposed event start as ISO 8601 local date/time."
                    )
                },
                "end_time": {
                    "type": "string",
                    "description": (
                        "Proposed event end as ISO 8601 local date/time."
                    )
                },
                "location": {
                    "type": "string",
                    "description": (
                        "Event location if Oliver supplied one. "
                        "Otherwise use an empty string."
                    )
                },
                "description": {
                    "type": "string",
                    "description": (
                        "Event description if Oliver supplied one. "
                        "Otherwise use an empty string."
                    )
                }
            },
            "required": [
                "summary",
                "start_time",
                "end_time"
            ],
            "additionalProperties": False
        }
    }
}


# --------------------------------------------------
# Runtime context
# --------------------------------------------------

def get_runtime_context():
    """
    Give Qwen reliable local date/time information.
    """

    now = datetime.now(
        LOCAL_TIMEZONE
    )

    return (
        "Mairon runtime context: "
        f"The current local date and time is {now.isoformat()} "
        f"({now.strftime('%A')}) in timezone {MAIRON_TIMEZONE}. "
        "Use this when resolving relative dates and times."
    )


# --------------------------------------------------
# Core date resolution / isolated finalisation
# --------------------------------------------------

DATE_SCOPED_TOOLS = {
    "get_routine_context",
    "set_work_location",
    "get_wake_alarm",
    "set_wake_alarm",
    "disable_wake_alarm",
}


def get_core_resolved_relative_date(
    user_input
):
    """
    Resolve simple relative day references in Core.

    Qwen may suggest tool arguments, but it is not authoritative
    for today's date. Core is. This prevents stale model knowledge
    from producing dates such as 2023 when the runtime is in 2026.
    """

    text = user_input.lower()

    today = datetime.now(
        LOCAL_TIMEZONE
    ).date()

    if "day after tomorrow" in text:
        return (
            today
            + timedelta(days=2)
        ).isoformat()

    if "tomorrow" in text:
        return (
            today
            + timedelta(days=1)
        ).isoformat()

    if (
        "today" in text
        or "tonight" in text
    ):
        return today.isoformat()

    return None


def enforce_core_date_for_tool(
    tool_name,
    arguments,
    user_input
):
    """
    Override model-supplied dates for simple today/tomorrow requests.

    Explicit absolute dates are left alone when the user did not use a
    supported relative-day phrase.
    """

    fixed_arguments = dict(
        arguments or {}
    )

    if tool_name not in DATE_SCOPED_TOOLS:
        return fixed_arguments

    resolved_date = (
        get_core_resolved_relative_date(
            user_input
        )
    )

    if not resolved_date:
        return fixed_arguments

    supplied_date = fixed_arguments.get(
        "date"
    )

    fixed_arguments[
        "date"
    ] = resolved_date

    if supplied_date != resolved_date:
        print(
            "[Core] Corrected relative date for "
            f"{tool_name}: {resolved_date}"
        )

    return fixed_arguments


def get_isolated_system_context(
    conversation
):
    """
    Keep Mairon's main personality/system instructions while excluding
    stale prior turns from deterministic workflow finalisation.

    This lets Core pass fresh authoritative data to Qwen without old
    assistant guesses competing with the current tool results.
    """

    if not conversation:
        return []

    for message in conversation:
        if isinstance(message, dict):
            role = message.get(
                "role"
            )
        else:
            role = getattr(
                message,
                "role",
                None
            )

        if role == "system":
            return [message]

    return []


def should_use_restricted_generation_context(
    core_intent,
    user_input=None,
):
    """
    Decide whether a direct-conversation turn should use an isolated working
    context rather than raw canonical conversation history.

    Social/recall lanes retain the Phase 6.7 rule. Phase 6.8.11 additionally
    isolates STANDALONE factual questions. A fresh question such as
    "what's the capital of Canada?" does not need yesterday's desk/XM6 banter
    in the generation prompt, and exposing it merely creates callback bait.

    Backward-pointing factual follow-ups still retain live context so Core can
    resolve wording such as "what about its population?" later.
    """

    if core_intent in {
        "share_context",
        "acknowledge",
        "casual_conversation",
        "self_correction",
        "conversation_recall",
    }:
        return True

    if core_intent == "factual_question":
        return not _current_turn_needs_recent_user_context(
            user_input=user_input,
            intent=core_intent,
        )

    return False


def build_restricted_generation_context(
    conversation,
):
    """
    Generation context for Core-restricted social/recall turns.

    Canonical conversation history remains untouched. This function creates a
    temporary WORKING context containing only the stable system/personality
    seed. Prior assistant prose is deliberately excluded so an old joke,
    hallucination, or colourful phrase cannot become the next generation's
    strongest attractor.

    Any prior USER context that is actually needed is supplied separately in a
    compact Core grounding packet.
    """

    return get_isolated_system_context(
        conversation
    )


def _current_turn_needs_recent_user_context(
    user_input,
    intent,
):
    """
    Decide whether a tiny social turn genuinely depends on an earlier USER turn.

    This is discourse-level routing, not topic matching. We keep at most one
    previous user message for references such as:
        "Give it two days..."
        "At least my iPad..."
        "And that one?"

    Standalone banter such as:
        "Don't get smug. You're still the assistant I debug every night."
    gets no unrelated prior-user payload.
    """

    text = str(
        user_input
        or ""
    ).strip().lower()

    if not text:
        return False

    if intent == "conversation_recall":
        return False

    deictic_pattern = re.compile(
        r"\b(?:it|its|that|this|they|them|their|those|these|he|his|she|him|her)\b",
        flags=re.IGNORECASE,
    )

    if deictic_pattern.search(
        text
    ):
        return True

    connective_patterns = (
        r"^\s*at\s+least\b",
        r"^\s*also\b",
        r"^\s*and\b",
        r"^\s*but\b",
        r"^\s*same\b",
    )

    return any(
        re.search(
            pattern,
            text,
            flags=re.IGNORECASE,
        )
        for pattern in connective_patterns
    )


def build_micro_act_prior_user_context(
    user_input,
    intent,
    conversation,
):
    """
    Return the MINIMUM user-authored context needed for a social micro-act.

    Zero messages is the normal case. One prior USER message is allowed only
    when the current wording genuinely points backward.
    """

    if not _current_turn_needs_recent_user_context(
        user_input=user_input,
        intent=intent,
    ):
        return None

    return build_recent_user_grounding_context(
        conversation,
        max_user_messages=1,
    )


def _current_turn_needs_recent_assistant_dialogue_context(
    user_input,
    intent,
):
    """
    Detect a narrow class of turns that explicitly respond to Mairon's
    immediately previous reply.

    This is NOT a grounding decision. It only decides whether generation needs
    a compact copy of the previous accepted assistant utterance so phrases such
    as "that's a banger top 3", "your thoughts", or "nah that's wrong" remain
    conversationally coherent.
    """

    if intent not in {
        "share_context",
        "acknowledge",
        "casual_conversation",
        "share_opinion",
    }:
        return False

    text = str(
        user_input
        or ""
    ).strip().lower()

    if not text:
        return False

    assistant_reference_patterns = (
        r"\b(?:you|your|yours)\b.{0,48}\b(?:said|say|answer|answered|reply|response|thoughts?|opinion|opinions|pick|picks|picked|list|listed|rank|ranking|think|thinking|chose|choice|recommend|recommendation)\b",
        r"\b(?:said|say|answer|answered|reply|response|thoughts?|opinion|opinions|pick|picks|picked|list|listed|rank|ranking|think|thinking|chose|choice|recommend|recommendation)\b.{0,48}\b(?:you|your|yours)\b",
        r"\b(?:can't|cannot|couldn't)\s+(?:even\s+)?argue\s+with\s+that\b",
        r"\b(?:agree|agreed)\s+with\s+you\b",
        r"\b(?:you're|you\s+are)\s+(?:right|wrong)\b",
        r"\b(?:that|this)(?:\s+is|'s)\s+(?:right|wrong)\b",
        r"^\s*(?:that'?s|that\s+was)\s+(?:a\s+)?(?:good|great|solid|banger|fair|wild|crazy|interesting|valid|reasonable)\b",
        r"\bdefend\s+(?:your|that|the)\s+(?:take|opinion|pick|choice|stance|ranking)\b",
        r"\b(?:back|justify)\s+(?:that|your\s+(?:take|opinion|stance))\s+up\b",
        r"\bmake\s+your\s+case\b",
        r"\bconvince\s+me\b",
    )

    return any(
        re.search(
            pattern,
            text,
            flags=re.IGNORECASE,
        )
        for pattern in assistant_reference_patterns
    )


def _get_latest_assistant_text(
    conversation,
):
    for message in reversed(
        list(
            conversation
            or []
        )
    ):
        if isinstance(
            message,
            dict,
        ):
            role = message.get(
                "role"
            )
            content = message.get(
                "content"
            )

        else:
            role = getattr(
                message,
                "role",
                None,
            )
            content = getattr(
                message,
                "content",
                None,
            )

        if role != "assistant":
            continue

        text = str(
            content
            or ""
        ).strip()

        if text:
            return text

    return None


def build_recent_assistant_dialogue_context(
    user_input,
    intent,
    conversation,
):
    """
    Provide the immediately previous accepted Mairon reply as NON-EVIDENCE
    dialogue context when Oliver explicitly refers back to it.

    Critical boundary:
      - generation may use this packet to understand conversational references;
      - grounding/verification still receives canonical conversation separately
        and MUST NOT treat prior assistant prose as factual evidence.
    """

    if not _current_turn_needs_recent_assistant_dialogue_context(
        user_input=user_input,
        intent=intent,
    ):
        return None

    previous_text = _get_latest_assistant_text(
        conversation
    )

    if not previous_text:
        return None

    max_chars = 1200

    if len(
        previous_text
    ) > max_chars:
        previous_text = (
            previous_text[
                :max_chars
            ].rstrip()
            + "…"
        )

    return (
        "CORE DIALOGUE CONTINUITY (NOT FACTUAL EVIDENCE):\n"
        "Oliver's current message explicitly refers to Mairon's immediately "
        "previous accepted reply. Use the quoted reply ONLY to understand that "
        "reference, maintain conversational continuity, and avoid claiming you "
        "have not said something you just said.\n"
        "Do NOT treat any factual claim inside the prior reply as evidence. Do "
        "NOT copy unsupported facts from it into the new answer. Core/user "
        "grounding remains authoritative.\n"
        "Previous accepted Mairon reply:\n"
        + previous_text
    )


FACTUAL_EXPLANATION_REQUEST_PATTERN = re.compile(
    r"\b(?:why|explain|elaborate|describe|compare|comparison|"
    r"difference\s+between|differences?\s+between|what\s+happened|"
    r"tell\s+me\s+about|walk\s+me\s+through|in\s+detail|details?|"
    r"reasons?|pros?\s+and\s+cons?)\b"
    r"|^\s*how\s+(?!(?:many|much|old|far|long|tall|big|fast|often)\b)",
    flags=re.IGNORECASE,
)


def _factual_question_requests_explanation(
    user_input,
):
    text = str(
        user_input
        or ""
    ).strip()

    if not text:
        return False

    return bool(
        FACTUAL_EXPLANATION_REQUEST_PATTERN.search(
            text
        )
    )


def build_factual_focus_instruction(
    core_answer_contract,
    user_input=None,
):
    """
    Keep ordinary factual questions inside the scope Oliver actually asked for.

    This is deliberately NOT a hard output-token limit. Qwen may use as many
    tokens as the requested factual explanation needs. The distinction is:
    - simple fact lookup -> answer the requested fact and stop;
    - explicit explanation/comparison/detail request -> explain fully.

    That prevents unnecessary factual tails from becoming new hallucination
    opportunities without crippling long legitimate answers.
    """

    intent = _core_contract_value(
        core_answer_contract,
        "Intent",
    )

    if intent != "factual_question":
        return None

    explanation_requested = (
        _factual_question_requests_explanation(
            user_input
        )
    )

    lines = [
        "CORE FACTUAL-FOCUS MODE:",
        "- Answer Oliver's CURRENT factual question directly and truthfully FIRST.",
        "- Never give a disposable joke/fake answer and then retract it with "
        "'just kidding', 'sike', or similar wording.",
        "- Stay inside the factual scope Oliver actually requested. Do not add "
        "extra public-world facts, statistics, geography, history, comparisons, "
        "examples, or claims about what 'most people' think merely to make a "
        "short answer sound fuller.",
        "- A personality line may follow only if it adds NO new factual claim "
        "about the world, Oliver, Mairon history, or Mairon's supposed past "
        "experience/capability.",
        "- Do not append a callback, joke, or comment about an unrelated prior topic.",
        "- Do not revive prior products, devices, travel topics, jokes, or assistant "
        "phrasing merely because they are present in conversation history.",
        "- Do not discuss internal answer-generation process, model memory, training "
        "data, whether a fact is hard-coded, whether it was worth checking, or "
        "whether you are 'sticking with the correct answer'.",
        "- When asked for the meaning of an unfamiliar or unverified term, do "
        "not assert it categorically does not exist. State uncertainty plainly "
        "and avoid inventing a definition.",
    ]

    if explanation_requested:
        lines.extend([
            "- Oliver explicitly requested explanation/detail/comparison. Provide "
            "enough factual detail to satisfy that request completely; the scope "
            "rule above means relevant detail is allowed.",
        ])
    else:
        lines.extend([
            "- This appears to be a simple factual lookup. Once the requested fact "
            "has been answered, STOP rather than volunteering additional factual "
            "claims Oliver did not ask for.",
        ])

    return "\\n".join(
        lines
    )


def repair_factual_follow_up_tail(
    draft,
):
    """
    Remove unsolicited question sentences that appear AFTER a factual answer.

    Clarification is still possible: if the response is only a question, leave
    it untouched. This guard acts only once Mairon has already supplied at least
    one declarative answer sentence. It prevents a correct standalone answer
    from wandering back into stale conversation with tails such as:

        "Ottawa. So, did you charge those XM6s?"
    """

    text = str(
        draft
        or ""
    ).strip()

    if not text:
        return (
            text,
            [],
        )

    sentences = [
        sentence.strip()
        for sentence in re.split(
            r"(?<=[.!?])\s+",
            text,
        )
        if sentence.strip()
    ]

    if len(sentences) <= 1:
        return (
            text,
            [],
        )

    kept = []
    removed = []
    answer_seen = False

    for sentence in sentences:
        is_question = "?" in sentence

        if answer_seen and is_question:
            removed.append(
                sentence
            )
            continue

        kept.append(
            sentence
        )

        if not is_question and re.search(
            r"[A-Za-z0-9]",
            sentence,
        ):
            answer_seen = True

    repaired = " ".join(
        kept
    ).strip()

    return (
        repaired
        or text,
        removed,
    )


def repair_factual_process_tail(
    draft,
):
    """
    Remove sentence-separated model/process commentary AFTER a factual answer.

    Example:
        "The capital is Ottawa. I know this one without checking a map."
            -> "The capital is Ottawa."

    A process claim embedded in the first answer sentence is not silently
    edited; the deterministic integrity validator handles that case instead.
    """

    text = str(
        draft
        or ""
    ).strip()

    if not text:
        return (
            text,
            [],
        )

    sentences = [
        sentence.strip()
        for sentence in re.split(
            r"(?<=[.!?])\s+",
            text,
        )
        if sentence.strip()
    ]

    if len(
        sentences
    ) <= 1:
        return (
            text,
            [],
        )

    kept = []
    removed = []

    for index, sentence in enumerate(
        sentences
    ):
        process_violation = bool(
            find_factual_process_commentary_violations(
                sentence
            )
        )

        if (
            index > 0
            and kept
            and process_violation
        ):
            removed.append(
                sentence
            )
            continue

        kept.append(
            sentence
        )

    repaired = " ".join(
        kept
    ).strip()

    return (
        repaired
        or text,
        removed,
    )


def repair_live_recall_tail(
    draft,
):
    """
    Preserve the answer prefix of an explicit live-conversation recall turn.

    Recall accuracy outranks stylistic novelty. Once a substantive declarative
    answer has been produced, later sentence-separated banter/callbacks are
    unnecessary and create avoidable grounding risk. A short lead-in such as
    "Yep." may remain before the substantive answer.

    This is deliberately answer-preserving rather than a retry trigger: if the
    first answer sentence is wrong, ordinary grounding still rejects it.
    """

    text = str(
        draft
        or ""
    ).strip()

    if not text:
        return (
            text,
            [],
        )

    sentences = [
        sentence.strip()
        for sentence in re.split(
            r"(?<=[.!?])\s+",
            text,
        )
        if sentence.strip()
    ]

    if len(
        sentences
    ) <= 1:
        return (
            text,
            [],
        )

    keep_through = None

    for index, sentence in enumerate(
        sentences
    ):
        if "?" in sentence:
            if index == 0:
                return (
                    text,
                    [],
                )

            continue

        tokens = re.findall(
            r"[A-Za-z0-9']+",
            sentence,
        )

        if len(
            tokens
        ) >= 5:
            keep_through = index
            break

    if keep_through is None:
        return (
            text,
            [],
        )

    if keep_through >= len(
        sentences
    ) - 1:
        return (
            text,
            [],
        )

    kept = sentences[
        :keep_through + 1
    ]
    removed = sentences[
        keep_through + 1:
    ]

    return (
        " ".join(
            kept
        ).strip(),
        removed,
    )


MIN_DIRECT_OUTPUT_BUDGET = 1024
MAX_DIRECT_OUTPUT_BUDGET = 4096
GENERATION_TRUNCATION_VIOLATION = (
    "generation hit the output limit before completion"
)


def generation_stopped_for_length(
    done_reason,
):
    return (
        str(
            done_reason
            or ""
        ).strip().lower()
        == "length"
    )


def build_runtime_output_budget(
    generation_options=None,
    truncation_retry_count=0,
):
    """
    Return a generic output safety ceiling for a direct-conversation attempt.

    This is deliberately independent of topic, requested item count, or intent.
    num_predict is only a maximum; a one-word answer still stops naturally at
    EOS. If Ollama actually hits the ceiling, the next attempt gets more room.
    """

    options = dict(
        generation_options
        or {}
    )

    try:
        configured_budget = int(
            options.get(
                "num_predict",
                0,
            )
            or 0
        )
    except (
        TypeError,
        ValueError,
    ):
        configured_budget = 0

    base_budget = max(
        configured_budget,
        MIN_DIRECT_OUTPUT_BUDGET,
    )

    try:
        retry_count = max(
            0,
            int(
                truncation_retry_count
                or 0
            ),
        )
    except (
        TypeError,
        ValueError,
    ):
        retry_count = 0

    return min(
        base_budget
        * (
            2 ** retry_count
        ),
        MAX_DIRECT_OUTPUT_BUDGET,
    )


def build_runtime_context_window(
    base_context_window,
    output_budget,
):
    """
    Expand active context only when a genuinely long retry needs it.

    Normal turns stay at the established 8192-token context for speed/memory.
    A response that already exhausted smaller output ceilings may use a larger
    window rather than being truncated by the combined prompt + answer size.
    """

    try:
        base_window = int(
            base_context_window
            or 0
        )
    except (
        TypeError,
        ValueError,
    ):
        base_window = 0

    try:
        budget = int(
            output_budget
            or 0
        )
    except (
        TypeError,
        ValueError,
    ):
        budget = 0

    if budget >= 4096:
        return max(
            base_window,
            16384,
        )

    return base_window


def build_direct_generation_options(
    core_intent,
):
    """
    Restrict tiny social acts to short, lower-variance generations.

    This is both a quality and latency control. General conversation retains
    the model's normal settings.
    """

    if core_intent in {
        "share_context",
        "acknowledge",
        "casual_conversation",
        "self_correction",
    }:
        return {
            "temperature": 0.35,
            "num_predict": 160,
        }

    if core_intent == "conversation_recall":
        return {
            "temperature": 0.1,
            "num_predict": 128,
        }

    if core_intent == "factual_question":
        return {
            "temperature": 0.2,
            "num_predict": 96,
        }

    if core_intent == "share_opinion":
        return {
            "temperature": 0.35,
            "num_predict": 112,
        }

    return None


def build_direct_context_window(
    core_intent,
):
    """
    Allocate enough Ollama runtime context for every direct-conversation turn.

    Mairon's stable system/personality prompt is already close to 4096 tokens.
    Leaving any direct lane on Ollama's smaller active context can therefore
    consume the entire window before the model has room to answer.

    The Desk benchmark proved this twice:
    - social: prompt_eval_count=4083 + eval_count=13 = 4096
    - factual: prompt_eval_count=4092 + eval_count=4 = 4096

    8192 is deliberately conservative: enough headroom for the current prompt
    and a useful answer without unnecessarily inflating KV-cache usage.
    """

    return 8192


def build_direct_think_setting(
    core_intent,
    model_name=None,
):
    """
    Configure hidden reasoning only where the active model supports it.

    Tiny social acts, literal live recall, and straightforward factual answers
    do not benefit from long hidden reasoning. For Qwen-family thinking models,
    disable it. GPT-OSS does not accept boolean false, so request low effort
    instead. Non-thinking/unknown models receive no explicit think argument.

    Recommendation/opinion/other reasoning lanes retain each model's default
    behaviour.
    """

    if core_intent not in {
        "share_context",
        "acknowledge",
        "casual_conversation",
        "self_correction",
        "conversation_recall",
        "factual_question",
        "share_opinion",
        "consequential_advice",
    }:
        return None

    active_model = str(
        model_name
        or get_local_model_name()
        or ""
    ).strip().lower()

    if active_model.startswith(
        "gpt-oss"
    ):
        return "low"

    if (
        active_model.startswith(
            "qwen3"
        )
        or active_model.startswith(
            "deepseek"
        )
    ):
        return False

    return None


# --------------------------------------------------
# Requirement detection
# --------------------------------------------------

def explicitly_requires_web_read(
    user_input
):
    text = user_input.lower()

    read_phrases = [
        "read the source",
        "read the most relevant",
        "read an official",
        "read the official",
        "read the page",
        "read the webpage",
        "read the website",
        "open the source",
        "open the page",
        "open the webpage",
        "check the source",
        "check the official source",
        "check the page itself",
    ]

    return any(
        phrase in text
        for phrase in read_phrases
    )


def explicitly_requires_email_read(
    user_input
):
    text = user_input.lower()

    detail_phrases = [
        "tell me what",
        "what did the email",
        "what does the email",
        "what did it say",
        "what does it say",
        "what delivery method",
        "what shipping",
        "what did i order",
        "what size",
        "how much did",
        "how much was",
        "read the email",
        "read that email",
        "read the message",
        "full email",
        "full message",
        "email contents",
        "in the email",
        "from the email",
        "according to the email",
    ]

    return any(
        phrase in text
        for phrase in detail_phrases
    )


def get_inbox_review_days(
    user_input
):
    """
    Resolve the requested inbox review window.

    Default is seven days.
    """

    text = user_input.lower()

    match = re.search(
        r"(?:last|past|previous)\s+(\d+)\s+days?",
        text
    )

    if match:
        return max(
            1,
            min(
                int(match.group(1)),
                90
            )
        )

    if "today" in text:
        return 1

    if (
        "last week" in text
        or "past week" in text
        or "this week" in text
    ):
        return 7

    if (
        "last month" in text
        or "past month" in text
    ):
        return 30

    return 7



# --------------------------------------------------
# Deterministic Gmail summary retrieval
# --------------------------------------------------

EMAIL_SUMMARY_NOUN_PATTERN = re.compile(
    r"\b(?:emails?|inbox|messages?)\b",
    flags=re.IGNORECASE,
)


EMAIL_SUMMARY_WRITE_ACTION_PATTERN = re.compile(
    r"\b(?:send|email|reply|respond|forward|delete|trash|archive|"
    r"mark\s+as|move|label)\b",
    flags=re.IGNORECASE,
)


EMAIL_SUMMARY_TARGETED_SEARCH_PATTERN = re.compile(
    r"\b(?:from|about|regarding|concerning)\s+"
    r"(?!(?:today|yesterday|this|last|past|previous|recent)\b)\S+",
    flags=re.IGNORECASE,
)


EMAIL_SUMMARY_REQUEST_PATTERN = re.compile(
    r"\b(?:"
    r"what|which|show|list|"
    r"any|"
    r"do\s+i\s+have|have\s+i|"
    r"received|arrived|came\s+in|"
    r"recent|recently|unread"
    r")\b",
    flags=re.IGNORECASE,
)


EMAIL_SUMMARY_TIME_PATTERN = re.compile(
    r"\b(?:today|yesterday|recent|recently|unread|"
    r"this\s+week|last\s+week|past\s+week|"
    r"this\s+month|last\s+month|past\s+month|"
    r"(?:last|past|previous)\s+\d+\s+days?)\b",
    flags=re.IGNORECASE,
)


def is_recent_email_summary_request(
    user_input
):
    """
    Detect straightforward private-inbox SUMMARY retrieval.

    This is intentionally separate from:
    - targeted search ("email from Qantas", "email about my order");
    - body/detail reads ("what did that email say?");
    - inbox triage ("what needs my attention?");
    - write actions ("reply", "send", "delete").

    Simple retrieval is Core-owned because Gmail summaries already contain
    the authoritative sender/subject/time/read-state facts. There is no reason
    to ask Qwen to decide whether Gmail should be used.
    """

    text = re.sub(
        r"\s+",
        " ",
        str(
            user_input
            or ""
        ).strip(),
    )

    if not text:
        return False

    if not EMAIL_SUMMARY_NOUN_PATTERN.search(
        text
    ):
        return False

    if EMAIL_SUMMARY_WRITE_ACTION_PATTERN.search(
        text
    ):
        return False

    if is_inbox_attention_request(
        text
    ):
        return False

    if explicitly_requires_email_read(
        text
    ):
        return False

    # Targeted entity/topic searches belong to find_emails' normal constrained
    # search workflow rather than the broad inbox-list workflow.
    if EMAIL_SUMMARY_TARGETED_SEARCH_PATTERN.search(
        text
    ):
        return False

    # Normal request language.
    if EMAIL_SUMMARY_REQUEST_PATTERN.search(
        text
    ):
        return True

    # Terse natural requests such as "emails today" / "unread inbox".
    return bool(
        EMAIL_SUMMARY_TIME_PATTERN.search(
            text
        )
    )


def _local_midnight(
    date_value
):
    return datetime(
        date_value.year,
        date_value.month,
        date_value.day,
        tzinfo=LOCAL_TIMEZONE,
    )


def resolve_email_summary_window(
    user_input,
    now=None,
):
    """
    Resolve a private-inbox summary window in Core.

    Exact calendar windows use local midnight epoch bounds and find_emails().
    Rolling windows use get_recent_emails().

    Qwen never decides what "today" or "yesterday" means.
    """

    current = (
        now
        if now is not None
        else datetime.now(
            LOCAL_TIMEZONE
        )
    )

    if current.tzinfo is None:
        current = current.replace(
            tzinfo=LOCAL_TIMEZONE
        )

    current = current.astimezone(
        LOCAL_TIMEZONE
    )

    text = re.sub(
        r"\s+",
        " ",
        str(
            user_input
            or ""
        ).lower().strip(),
    )

    today = current.date()

    unread_only = bool(
        re.search(
            r"\bunread\b",
            text,
        )
    )

    def exact_window(
        start_date,
        end_date,
        label,
    ):
        start = _local_midnight(
            start_date
        )

        end = _local_midnight(
            end_date
        )

        return {
            "mode": "exact",
            "label": label,
            "after_epoch": int(
                start.timestamp()
            ),
            "before_epoch": int(
                end.timestamp()
            ),
            "unread_only": unread_only,
        }

    if re.search(
        r"\byesterday\b",
        text,
    ):
        target = (
            today
            - timedelta(
                days=1
            )
        )

        return exact_window(
            target,
            today,
            "yesterday",
        )

    if re.search(
        r"\btoday\b",
        text,
    ):
        return exact_window(
            today,
            today
            + timedelta(
                days=1
            ),
            "today",
        )

    if re.search(
        r"\bthis\s+week\b",
        text,
    ):
        start = (
            today
            - timedelta(
                days=today.weekday()
            )
        )

        return exact_window(
            start,
            today
            + timedelta(
                days=1
            ),
            "this week",
        )

    if re.search(
        r"\b(?:last|past)\s+week\b",
        text,
    ):
        this_week_start = (
            today
            - timedelta(
                days=today.weekday()
            )
        )

        last_week_start = (
            this_week_start
            - timedelta(
                days=7
            )
        )

        return exact_window(
            last_week_start,
            this_week_start,
            "last week",
        )

    match = re.search(
        r"\b(?:last|past|previous)\s+(\d+)\s+days?\b",
        text,
    )

    if match:
        days = max(
            1,
            min(
                int(
                    match.group(1)
                ),
                90,
            ),
        )

        return {
            "mode": "rolling",
            "label": (
                f"the last {days} day"
                + (
                    ""
                    if days == 1
                    else "s"
                )
            ),
            "days": days,
            "unread_only": unread_only,
        }

    if re.search(
        r"\b(?:last|past)\s+month\b",
        text,
    ):
        return {
            "mode": "rolling",
            "label": "the last 30 days",
            "days": 30,
            "unread_only": unread_only,
        }

    # "recent", "recently", bare "unread emails", or a bare request such as
    # "what emails have I received?" use a conservative seven-day window.
    return {
        "mode": "rolling",
        "label": "the last 7 days",
        "days": 7,
        "unread_only": unread_only,
    }


def _format_email_summary_time(
    email,
):
    raw_ms = email.get(
        "internal_date_ms"
    )

    try:
        value = int(
            raw_ms
        )

    except (
        TypeError,
        ValueError,
    ):
        return None

    local_time = datetime.fromtimestamp(
        value / 1000,
        tz=LOCAL_TIMEZONE,
    )

    return local_time.strftime(
        "%-I:%M %p"
        if os.name != "nt"
        else "%I:%M %p"
    ).lstrip(
        "0"
    )


def format_recent_email_summary(
    result,
    window,
):
    """
    Deterministically render Gmail metadata.

    No model rewriting is required for a straightforward inbox listing.
    """

    if not result.get(
        "success"
    ):
        return (
            "I couldn't read your Gmail summaries because Gmail returned an error: "
            + str(
                result.get(
                    "message",
                    "unknown Gmail error",
                )
            )
        )

    emails = list(
        result.get(
            "emails",
            []
        )
        or []
    )

    label = str(
        window.get(
            "label",
            "recently",
        )
    )

    unread_only = bool(
        window.get(
            "unread_only"
        )
    )

    if not emails:
        if unread_only:
            return (
                f"You don't have any unread emails {label}."
            )

        return (
            f"You haven't received any emails {label}."
        )

    emails.sort(
        key=lambda email: (
            int(
                email.get(
                    "internal_date_ms",
                    0,
                )
                or 0
            )
        ),
        reverse=True,
    )

    count = len(
        emails
    )

    noun = (
        "email"
        if count == 1
        else "emails"
    )

    if count >= 20:
        heading = (
            f"Here are the {count} most recent {noun} I found {label}:"
        )

    else:
        heading = (
            f"You received {count} {noun} {label}:"
        )

    lines = [
        heading
    ]

    for email in emails:
        sender = str(
            email.get(
                "from"
            )
            or "Unknown sender"
        ).strip()

        subject = str(
            email.get(
                "subject"
            )
            or "(No subject)"
        ).strip()

        time_label = (
            _format_email_summary_time(
                email
            )
        )

        unread_marker = (
            " [unread]"
            if email.get(
                "unread"
            )
            else ""
        )

        if time_label:
            lines.append(
                f"- {time_label} — {sender} — {subject}{unread_marker}"
            )

        else:
            lines.append(
                f"- {sender} — {subject}{unread_marker}"
            )

    return "\n".join(
        lines
    )


def handle_recent_email_summary_request(
    user_input,
    conversation,
):
    """
    Deterministic read-only Gmail summary workflow.

    Core decides the private data source and exact time window. Qwen is not
    involved because the requested output is already present in structured
    Gmail metadata.
    """

    window = resolve_email_summary_window(
        user_input
    )

    if window[
        "mode"
    ] == "exact":
        print(
            "[Core] Gmail summary: exact local calendar window."
        )

        print(
            "[Tool] Mairon Core required: find_emails"
        )

        result = execute_tool(
            "find_emails",
            {
                "search_text": "",
                "days": 1,
                "unread_only": window[
                    "unread_only"
                ],
                "max_results": 20,
                "after_epoch": window[
                    "after_epoch"
                ],
                "before_epoch": window[
                    "before_epoch"
                ],
                "expand_search": False,
            },
        )

    else:
        print(
            "[Core] Gmail summary: rolling recent-email window."
        )

        print(
            "[Tool] Mairon Core required: get_recent_emails"
        )

        result = execute_tool(
            "get_recent_emails",
            {
                "days": window[
                    "days"
                ],
                "max_results": 20,
                "unread_only": window[
                    "unread_only"
                ],
            },
        )

    answer = format_recent_email_summary(
        result=result,
        window=window,
    )

    working_conversation = list(
        conversation
    )

    working_conversation.append({
        "role": "user",
        "content": user_input,
    })

    working_conversation.append({
        "role": "assistant",
        "content": answer,
    })

    return (
        answer,
        working_conversation,
        None,
        None,
    )


# --------------------------------------------------
# Weather detection / constrained workflow
# --------------------------------------------------

def is_direct_weather_request(
    user_input
):
    """
    Detect an ACTUAL current/forecast weather request.

    Important:
    - use word boundaries so "trains" does not contain a magical forecast;
    - mentions/complaints about weather are not automatically requests;
    - source challenges such as "where are you getting the weather from?"
      are conversational corrections, not weather lookups;
    - research/climate questions stay on the normal web path.
    """

    text = re.sub(
        r"\s+",
        " ",
        str(
            user_input
            or ""
        ).lower().strip()
    )

    if not text:
        return False

    # --------------------------------------------------
    # Meta / correction language.
    # --------------------------------------------------

    meta_weather_patterns = [
        r"\b(?:i|we)\s+(?:never|didn'?t|did not)\b.{0,40}\bask(?:ed)?\b.{0,30}\bweather\b",
        r"\b(?:i|we)\s+(?:wasn'?t|were not|weren'?t|am not|are not|aren'?t)\b.{0,40}\bask(?:ing)?\b.{0,30}\bweather\b",
        r"\bwhere\s+(?:are|were|did)\s+you\s+(?:get|get(?:ting)?|getting)\b.{0,40}\bweather\b",
        r"\bwhy\s+(?:are|were|did)\s+you\b.{0,40}\b(?:check|checking|give|giving|tell|telling|mention|mentioning)\b.{0,40}\bweather\b",
        r"\bwhat\s+weather\s+(?:are|were)\s+you\s+talking\s+about\b",
        r"\bstop\b.{0,30}\b(?:weather|forecast)\b",
        r"\bnot\s+(?:asking|talking)\s+about\b.{0,20}\b(?:weather|forecast)\b",
    ]

    if any(
        re.search(
            pattern,
            text,
        )
        for pattern in meta_weather_patterns
    ):
        return False

    # --------------------------------------------------
    # Research / analysis language.
    # --------------------------------------------------

    research_phrases = [
        "why has",
        "why is",
        "why was",
        "news",
        "article",
        "articles",
        "search the web",
        "web search",
        "look up",
        "research",
        "climate",
        "historical",
        "history of",
        "record",
    ]

    if any(
        phrase in text
        for phrase in research_phrases
    ):
        return False

    # --------------------------------------------------
    # Full-word weather vocabulary.
    # --------------------------------------------------

    weather_word_pattern = re.compile(
        r"\b(?:weather|temperature|forecast|rain|raining|rainy|wind|windy|degrees)\b"
    )

    if not weather_word_pattern.search(
        text
    ):
        return False

    # --------------------------------------------------
    # Explicit weather request shapes.
    #
    # Examples:
    # - "what's the weather tomorrow?"
    # - "will it rain?"
    # - "forecast for Sydney"
    # - "weather Sydney"
    # - "is it windy today?"
    # --------------------------------------------------

    request_patterns = [
        r"^\s*(?:what(?:'s| is)|how(?:'s| is))\s+(?:the\s+)?(?:weather|temperature|forecast)\b",
        r"^\s*(?:weather|forecast|temperature)\b",
        r"\b(?:weather|forecast|temperature)\s+(?:in|for|at|around|tomorrow|today|tonight)\b",
        r"\b(?:will|would|is|are|was|were|does|do|did|should|could|can)\b.{0,50}\b(?:rain|raining|rainy|wind|windy|degrees|temperature|weather)\b",
        r"\b(?:how hot|how cold|how windy)\b",
    ]

    if any(
        re.search(
            pattern,
            text,
        )
        for pattern in request_patterns
    ):
        return True

    # A question mark plus an actual full-word weather term is also enough,
    # unless one of the meta/research guards above already rejected it.
    if (
        "?" in text
        and weather_word_pattern.search(
            text
        )
    ):
        return True

    return False


def finalise_weather_request(
    client,
    user_input,
    conversation,
    weather_result,
    requested_location
):
    """
    Produce a short, tool-free answer grounded only in the dedicated
    weather result.
    """

    final_messages = get_isolated_system_context(
        conversation
    )

    final_messages.append({
        "role": "system",
        "content": get_runtime_context()
    })

    final_messages.append({
        "role": "user",
        "content": user_input
    })

    final_messages.append({
        "role": "system",
        "content": (
            "Mairon Core classified this as an ordinary weather request and used "
            "the dedicated weather source. Use ONLY the authoritative weather data "
            "below for factual weather claims. Do not search the web and do not "
            "mention tools, JSON, or implementation details. Answer naturally and "
            "briefly, normally one to three sentences unless Oliver asked for more "
            "detail. If the result is unavailable or failed, say so plainly rather "
            "than inventing conditions. The requested/default location was "
            f"{requested_location!r}.\n\n"
            "AUTHORITATIVE WEATHER RESULT:\n"
            f"{json.dumps(weather_result, ensure_ascii=False)}"
        )
    })

    response = client.chat(
        model=get_local_model_name(),
        messages=final_messages
    )

    working_conversation = list(
        conversation
    )

    working_conversation.append({
        "role": "system",
        "content": get_runtime_context()
    })

    working_conversation.append({
        "role": "user",
        "content": user_input
    })

    working_conversation.append(
        response.message
    )

    return (
        response.message.content,
        working_conversation,
        None,
        None
    )


def handle_weather_request(
    client,
    user_input,
    conversation
):
    """
    Resolve an ordinary weather request through get_weather only.

    Qwen may extract an explicitly requested location, but it cannot
    choose web_search or any unrelated tool inside this workflow.
    If no location is supplied, Core uses MAIRON_WEATHER_LOCATION.
    """

    location = MAIRON_WEATHER_LOCATION
    allow_weather_default(MAIRON_WEATHER_LOCATION)

    if WEATHER_ONLY_TOOL:
        extraction_messages = get_isolated_system_context(
            conversation
        )

        extraction_messages.append({
            "role": "system",
            "content": get_runtime_context()
        })

        extraction_messages.append({
            "role": "user",
            "content": user_input
        })

        extraction_messages.append({
            "role": "system",
            "content": (
                "Mairon Core has classified this as an ordinary current/forecast "
                "weather request. The ONLY available capability is get_weather. "
                f"If Oliver explicitly named a location, call get_weather with that "
                f"location. If he did not name a location, call get_weather with the "
                f"default location exactly as follows: {MAIRON_WEATHER_LOCATION!r}. "
                "Do not answer from memory. Do not search the web."
            )
        })

        response = client.chat(
            model=get_local_model_name(),
            messages=extraction_messages,
            tools=[
                WEATHER_ONLY_TOOL
            ]
        )

        tool_calls = (
            response.message.tool_calls
            or []
        )

        for tool_call in tool_calls:
            if (
                tool_call.function.name
                != "get_weather"
            ):
                continue

            arguments = normalise_tool_arguments(
                tool_call.function.arguments
            )

            candidate_location = arguments.get(
                "location"
            )

            if (
                isinstance(candidate_location, str)
                and candidate_location.strip()
            ):
                location = candidate_location.strip()

            break

    print(
        "[Core] Weather workflow: dedicated weather source."
    )

    print(
        "[Tool] Mairon Core required: get_weather"
    )

    weather_result = execute_tool(
        "get_weather",
        {
            "location": location
        }
    )

    return finalise_weather_request(
        client=client,
        user_input=user_input,
        conversation=conversation,
        weather_result=weather_result,
        requested_location=location
    )


# --------------------------------------------------
# Night-routine detection / workflow
# --------------------------------------------------

PENDING_NIGHT_ROUTINE_PREFIX = (
    "MAIRON_PENDING_NIGHT_ROUTINE:"
)

RESOLVED_NIGHT_ROUTINE_PREFIX = (
    "MAIRON_RESOLVED_NIGHT_ROUTINE:"
)


def get_message_role(
    message
):
    """
    Read a chat message role from either a normal dict or
    an Ollama message object.
    """

    if isinstance(
        message,
        dict
    ):
        return message.get(
            "role"
        )

    return getattr(
        message,
        "role",
        None
    )


def get_message_content(
    message
):
    """
    Read message content from either a dict or an Ollama
    message object.
    """

    if isinstance(
        message,
        dict
    ):
        return message.get(
            "content"
        ) or ""

    return getattr(
        message,
        "content",
        ""
    ) or ""


def is_night_routine_request(
    user_input
):
    """
    Detect phrases that explicitly mean Oliver is going
    to bed / sleep now.

    Keep this intentionally narrower than generic words
    such as "tired" so Core does not start bedtime logic
    from casual conversation.
    """

    text = re.sub(
        r"\s+",
        " ",
        user_input.lower().strip()
    )

    bedtime_phrases = [
        "i'm going to bed",
        "im going to bed",
        "i am going to bed",
        "i'm heading to bed",
        "im heading to bed",
        "i am heading to bed",
        "i'm off to bed",
        "im off to bed",
        "i am off to bed",
        "i'm going to sleep",
        "im going to sleep",
        "i am going to sleep",
        "i'm heading to sleep",
        "im heading to sleep",
        "i am heading to sleep",
        "time for bed",
        "bedtime",
        "goodnight mairon",
        "good night mairon",
        "night mairon",
    ]

    return is_affirmative_night_request(user_input)


def parse_work_location_reply(
    user_input
):
    """
    Interpret a short answer to the night routine's
    office-vs-home question.

    Returns "office", "home", or None.
    """

    text = re.sub(
        r"[^a-z0-9]+",
        " ",
        user_input.lower()
    ).strip()

    office_phrases = [
        "office",
        "the office",
        "in the office",
        "going to the office",
        "going into the office",
        "work",
        "going to work",
    ]

    home_phrases = [
        "home",
        "wfh",
        "work from home",
        "working from home",
        "at home",
    ]

    return affirmative_work_location(user_input)


def get_pending_night_routine(
    conversation
):
    """
    Find the newest unresolved night-routine marker in
    local conversation state.

    The marker contains only the target date. Routine and
    alarm facts are re-read from SQLite when Oliver answers
    rather than trusting stale conversational state.
    """

    from core.workflow_continuity import managed, pending_night
    if managed():
        return pending_night()
    # Historical/model-authored system prose cannot recreate permission.
    return pending_night_authority(conversation)


def get_calendar_for_night_routine(
    target_date
):
    """
    Fetch tomorrow's calendar only when the night routine's
    target date is still Core's current tomorrow.

    This avoids accidentally querying the wrong day if a
    pending office/home question were somehow answered after
    midnight.
    """

    tomorrow = (
        datetime.now(
            LOCAL_TIMEZONE
        ).date()
        + timedelta(days=1)
    ).isoformat()

    if target_date != tomorrow:
        return {
            "success": True,
            "available": False,
            "reason": (
                "Target date is no longer the current local tomorrow, "
                "so no relative Calendar query was performed."
            )
        }

    print(
        "[Tool] Mairon Core required: get_calendar_events"
    )

    return execute_tool(
        "get_calendar_events",
        {
            "period": "tomorrow"
        }
    )


def finalise_night_routine(
    client,
    user_input,
    conversation,
    night_result,
    resolved_marker=False
):
    """
    Produce a short tool-free bedtime response grounded in
    authoritative routine, alarm, and Calendar state.
    """

    target_date = night_result.get(
        "date"
    )

    calendar_result = (
        get_calendar_for_night_routine(
            target_date
        )
    )

    final_messages = get_isolated_system_context(
        conversation
    )

    final_messages.append({
        "role": "system",
        "content": get_runtime_context()
    })

    final_messages.append({
        "role": "user",
        "content": user_input
    })

    final_messages.append({
        "role": "system",
        "content": (
            "Mairon Core has completed Night Routine v1 using private local state. "
            "Use ONLY the authoritative data below for factual claims.\n\n"

            f"TARGET DATE: {target_date}\n\n"

            "NIGHT ROUTINE RESULT:\n"
            f"{json.dumps(night_result, ensure_ascii=False)}\n\n"

            "GOOGLE CALENDAR FOR TOMORROW:\n"
            f"{json.dumps(calendar_result, ensure_ascii=False)}\n\n"

            "Give Oliver a brief natural goodnight response, normally one to three "
            "sentences. Mention tomorrow's work location/day type when useful and any "
            "specific Calendar event worth knowing. Use the ACTUAL alarm state, not merely "
            "recommended_wake_time. If an enabled manual alarm differs from the routine "
            "recommendation, make clear the manual alarm was preserved. If the alarm is "
            "disabled, do not claim an active wake alarm exists. If there is no actual "
            "alarm, do not pretend one was set. "

            "The bedtime event has been recorded in recent local context when the result "
            "contains bedtime_context. Do not mention databases or implementation details. "

            "Do NOT claim lights, PC, PS5, speakers, or any other devices were checked or "
            "changed: Night Routine v1 does not control them yet. The current alarm system "
            "stores alarm state but does not yet have audible Pi/OS playback attached, so "
            "do not promise a physical alarm will ring. "

            "Dry contextual teasing is welcome, but every joke must be grounded in the "
            "provided facts. Do not invent circumstances. Do not offer unrelated follow-up "
            "tasks and do not mention tools, JSON, or internal workflow mechanics."
        )
    })

    response = client.chat(
        model=get_local_model_name(),
        messages=final_messages
    )

    # Preserve the normal local conversation state, including
    # the original user turn, then mark any pending workflow as
    # resolved so an old question cannot be revived later.
    working_conversation = list(
        conversation
    )

    working_conversation.append({
        "role": "system",
        "content": get_runtime_context()
    })

    working_conversation.append({
        "role": "user",
        "content": user_input
    })

    if resolved_marker:
        working_conversation.append({
            "role": "system",
            "content": (
                RESOLVED_NIGHT_ROUTINE_PREFIX
                + json.dumps({
                    "date": target_date
                })
            )
        })

    working_conversation.append(
        response.message
    )

    return (
        response.message.content,
        working_conversation,
        None,
        None
    )


def handle_night_routine_request(
    client,
    user_input,
    conversation
):
    """
    Begin Night Routine v1.

    If tomorrow is a variable-location workday and Oliver
    has not said office vs home yet, return a deterministic
    clarification and store a local conversation marker.
    Otherwise complete the routine immediately.
    """

    print(
        "[Core] Night routine: preparing tomorrow."
    )

    authority = issue_night_authority(user_input, get_tomorrow_date())
    result = prepare_night_routine(
        record_bedtime=True,
        authority=authority,
    )

    if not result.get(
        "success"
    ):
        answer = (
            "I couldn't prepare tomorrow's routine: "
            + result.get(
                "message",
                "unknown routine error"
            )
        )

        working_conversation = list(
            conversation
        )

        working_conversation.append({
            "role": "user",
            "content": user_input
        })

        working_conversation.append({
            "role": "assistant",
            "content": answer
        })

        return (
            answer,
            working_conversation,
            None,
            None
        )

    if result.get(
        "status"
    ) == "needs_input":
        target_date = result.get(
            "date"
        )

        answer = (
            result.get(
                "question"
            )
            or "Office or home tomorrow?"
        )

        working_conversation = list(
            conversation
        )

        working_conversation.append({
            "role": "system",
            "content": get_runtime_context()
        })

        working_conversation.append({
            "role": "user",
            "content": user_input
        })

        working_conversation.append({
            "role": "system",
            "content": (
                PENDING_NIGHT_ROUTINE_PREFIX
                + json.dumps({
                    "date": target_date,
                    "missing": "work_location"
                })
            )
        })

        working_conversation.append(attach_night_pending({
            "role": "assistant",
            "content": answer
        }, authority))

        return (
            answer,
            working_conversation,
            None,
            None
        )

    return finalise_night_routine(
        client=client,
        user_input=user_input,
        conversation=conversation,
        night_result=result,
        resolved_marker=False
    )


def handle_pending_night_routine_reply(
    client,
    user_input,
    conversation,
    pending
):
    """
    Complete an unresolved Night Routine v1 office/home
    question when Oliver supplies the missing location.
    """

    location = parse_work_location_reply(
        user_input
    )

    if not location:
        return None

    authority = issue_night_completion(user_input, pending, get_tomorrow_date())
    if authority is None:
        return None
    target_date = authority.target_date
    from core.workflow_continuity import active
    if active() is not None:
        active().clear('night')

    print(
        "[Core] Night routine: completing work-location context "
        f"for {target_date}."
    )

    result = complete_night_routine_work_location(
        date=target_date,
        location=location,
        record_bedtime=True,
        authority=authority,
    )

    if not result.get(
        "success"
    ):
        answer = (
            "I couldn't finish tomorrow's routine: "
            + result.get(
                "message",
                "unknown routine error"
            )
        )

        working_conversation = list(
            conversation
        )

        working_conversation.append({
            "role": "user",
            "content": user_input
        })

        working_conversation.append({
            "role": "assistant",
            "content": answer
        })

        return (
            answer,
            working_conversation,
            None,
            None
        )

    return finalise_night_routine(
        client=client,
        user_input=user_input,
        conversation=conversation,
        night_result=result,
        resolved_marker=True
    )


# --------------------------------------------------
# Morning-routine detection / workflow
# --------------------------------------------------

def is_morning_routine_request(
    user_input
):
    """
    Detect explicit wake-first morning greetings.

    Terminal behaviour mirrors the eventual voice architecture:
    Mairon's name comes first, then the command. Trailing
    punctuation is ignored.
    """

    text = user_input.lower().strip()

    text = re.sub(
        r"[.!?]+$",
        "",
        text
    )

    text = re.sub(
        r"\s+",
        " ",
        text
    )

    morning_phrases = [
        "mairon morning",
        "mairon, morning",
        "mairon good morning",
        "mairon, good morning",
    ]

    return text in morning_phrases

def morning_response_has_grounding_violation(
    text
):
    """
    Reject morning-brief wording that claims Mairon can observe
    Oliver's physical state or falls back into generic assistant
    service language.

    Prompting alone is not treated as a sufficient boundary:
    Core validates the generated wording before it is returned.
    """

    normalised = (
        text
        or ""
    ).lower()

    forbidden_phrases = [
        "still horizontal",
        "stay horizontal",
        "lying in bed",
        "laying in bed",
        "still in bed",
        "you're in bed",
        "you are in bed",
        "leave their bed",
        "leave your bed",
        "theoretical rest",
        "holding coffee",
        "holding a coffee",
        "looking tired",
        "you look tired",
        "you're awake",
        "you are awake",
        "you're asleep",
        "you are asleep",
        "already dressed",
        "still dressed",
        "want me to",
        "would you like me to",
        "shall i assume",
        "how can i assist",
        "how may i help",
    ]

    return [
        phrase
        for phrase in forbidden_phrases
        if phrase in normalised
    ]


def build_safe_morning_fallback(
    morning_result,
    calendar_result
):
    """
    Build a deterministic fact-only fallback if Qwen repeatedly
    violates the morning grounding boundary.

    This intentionally favours correctness over personality.
    """

    parts = []

    weekday = morning_result.get(
        "weekday"
    )

    day_type = morning_result.get(
        "day_type"
    )

    work_location = morning_result.get(
        "work_location"
    )

    routine_context = (
        morning_result.get(
            "routine_context"
        )
        or {}
    )

    routine_rules = (
        routine_context.get(
            "routine"
        )
        or []
    )

    if day_type == "work":

        work_text = (
            f"Today is a {weekday or ''} workday"
        ).strip()

        if work_location == "office":
            work_text += " in the office"

        elif work_location == "home":
            work_text += " from home"

        if routine_rules:
            rule = routine_rules[0]
            start_time = rule.get(
                "start_time"
            )
            end_time = rule.get(
                "end_time"
            )

            if start_time and end_time:
                work_text += (
                    f", with the normal routine running "
                    f"{start_time}–{end_time}"
                )

        parts.append(
            work_text + "."
        )

    elif day_type == "university":
        parts.append(
            f"Today is a {weekday or ''} university day.".replace(
                "  ",
                " "
            )
        )

    else:
        if weekday:
            parts.append(
                f"Today is {weekday}, with no repeating work or university routine."
            )
        else:
            parts.append(
                "There is no repeating work or university routine for today."
            )

    alarm = (
        morning_result.get(
            "alarm"
        )
        or {}
    )

    if alarm.get(
        "exists"
    ):
        if alarm.get(
            "enabled"
        ):
            alarm_time = alarm.get(
                "time"
            )

            if alarm_time:
                parts.append(
                    f"The stored wake alarm is {alarm_time}."
                )
        else:
            parts.append(
                "Today's stored wake alarm is disabled."
            )

    sleep = (
        morning_result.get(
            "sleep_opportunity"
        )
        or {}
    )

    if sleep.get(
        "available"
    ) and sleep.get(
        "display"
    ):
        parts.append(
            "The recorded bedtime-to-alarm sleep opportunity was "
            f"{sleep['display']}."
        )

    events = []

    if isinstance(
        calendar_result,
        dict
    ):
        candidate_events = calendar_result.get(
            "events",
            []
        )

        if isinstance(
            candidate_events,
            list
        ):
            events = candidate_events

    event_summaries = []

    for event in events[:3]:
        if not isinstance(
            event,
            dict
        ):
            continue

        summary = (
            event.get("summary")
            or event.get("title")
            or "Calendar event"
        )

        start_value = (
            event.get("start")
            or event.get("start_time")
            or event.get("start_datetime")
        )

        if isinstance(
            start_value,
            dict
        ):
            start_value = (
                start_value.get("dateTime")
                or start_value.get("date")
            )

        if start_value:
            event_summaries.append(
                f"{summary} ({start_value})"
            )
        else:
            event_summaries.append(
                str(summary)
            )

    if event_summaries:
        parts.append(
            "Calendar: "
            + "; ".join(
                event_summaries
            )
            + "."
        )

    return " ".join(
        parts
    )


def generate_grounded_morning_brief(
    client,
    working_conversation,
    morning_result,
    calendar_result,
    inbox_brief=None
):
    """
    Generate the final morning brief and validate its wording.

    Rejected drafts are NOT kept in the retry context. This is
    important with deterministic local models: feeding the bad
    wording back to Qwen can cause it to reproduce the exact same
    phrase on every correction pass.
    """

    base_conversation = list(
        working_conversation
    )

    all_violations = []

    for attempt in range(3):

        attempt_conversation = list(
            base_conversation
        )

        if attempt == 1:
            attempt_conversation.append({
                "role": "system",
                "content": (
                    "The previous draft was rejected before being shown to Oliver. "
                    "Write a completely fresh brief from the supplied Core facts. "
                    "Do not refer to Oliver's body, posture, location in the room, "
                    "consciousness, current activity, coffee, clothing, or intentions. "
                    "Do not ask a question and do not offer further help. "
                    "Only discuss date/day type, routine, stored alarm state, recorded "
                    "bedtime/sleep opportunity, Calendar, supplied weather, and the "
                    "pre-classified inbox attention brief."
                )
            })

        elif attempt == 2:
            forbidden = (
                ", ".join(
                    sorted(
                        set(
                            all_violations
                        )
                    )
                )
                or "unsupported physical-state wording"
            )

            attempt_conversation.append({
                "role": "system",
                "content": (
                    "Produce a fact-only morning brief now. The earlier drafts were "
                    f"rejected for: {forbidden}. Do not reuse those ideas or wording. "
                    "Every sentence must be directly supported by the supplied Core, "
                    "Calendar, weather, or inbox-attention data. No questions. No offers. No imagined "
                    "physical state. A short dry remark is allowed only when it follows "
                    "directly from a supplied fact."
                )
            })

        response = client.chat(
            model=get_local_model_name(),
            messages=attempt_conversation
        )

        content = (
            response.message.content
            or ""
        )

        violations = (
            morning_response_has_grounding_violation(
                content
            )
        )

        if not violations:
            working_conversation.append(
                response.message
            )

            return (
                content,
                working_conversation,
                None,
                None
            )

        all_violations.extend(
            violations
        )

        print(
            "[Core] Morning brief grounding check rejected "
            f"model wording: {', '.join(violations)}"
        )

    fallback = build_safe_morning_fallback(
        morning_result=morning_result,
        calendar_result=calendar_result
    )

    print(
        "[Core] Morning brief: using deterministic grounded fallback."
    )

    working_conversation.append({
        "role": "assistant",
        "content": fallback
    })

    return (
        fallback,
        working_conversation,
        None,
        None
    )

def get_morning_inbox_attention_brief(
    client,
    conversation
):
    """
    Reuse Mairon's existing constrained Gmail attention workflow
    for the morning brief.

    The morning brief intentionally reviews only the last day and
    asks for genuine attention items. Ordinary promotions, sales,
    newsletters, and marketing should remain out of the final brief.

    This helper returns user-facing grounded prose rather than raw
    email bodies. The final Morning Routine receives only that
    pre-classified result.
    """

    morning_inbox_request = (
        "Review my emails from the last 1 day and identify only the "
        "messages that genuinely need my attention this morning. "
        "Ignore ordinary marketing, newsletters, sales, limited-time "
        "offers, product announcements, surveys, and routine promotional "
        "noise. Surface useful FYI messages only when they are genuinely "
        "worth knowing today. For security notifications, tell me to verify "
        "whether the activity was mine rather than assuming compromise."
    )

    try:
        inbox_answer, _, _, _ = handle_inbox_attention_request(
            client=client,
            user_input=morning_inbox_request,
            conversation=get_isolated_system_context(
                conversation
            )
        )

        return {
            "success": True,
            "brief": inbox_answer
        }

    except Exception as error:
        return {
            "success": False,
            "brief": None,
            "message": (
                "Morning inbox review was unavailable: "
                f"{error}"
            )
        }


def handle_morning_routine_request(
    client,
    user_input,
    conversation
):
    """
    Build Morning Routine v1 from authoritative local state.

    Core owns the facts. Qwen only turns the resulting bundle
    into a concise, contextual morning brief.

    v1.2 combines:
        - today's routine / one-day context
        - today's actual wake-alarm record
        - last night's matching bedtime record
        - Core-calculated sleep opportunity
        - today's Google Calendar events
        - current local weather / short forecast
        - constrained Gmail attention triage from the last day

    Commute stays on-demand rather than running automatically.
    Garmin health metrics can be layered onto this bundle later.
    """

    target_date = datetime.now(
        LOCAL_TIMEZONE
    ).date().isoformat()

    print(
        "[Core] Morning routine: building today's context "
        f"for {target_date}."
    )

    morning_result = prepare_morning_routine(
        date=target_date
    )

    if not morning_result.get(
        "success"
    ):
        answer = (
            "I couldn't build this morning's routine context: "
            + morning_result.get(
                "message",
                "unknown morning-routine error"
            )
        )

        working_conversation = list(
            conversation
        )

        working_conversation.append({
            "role": "user",
            "content": user_input
        })

        working_conversation.append({
            "role": "assistant",
            "content": answer
        })

        return (
            answer,
            working_conversation,
            None,
            None
        )

    print(
        "[Tool] Mairon Core required: get_calendar_events"
    )

    calendar_result = execute_tool(
        "get_calendar_events",
        {
            "period": "today"
        }
    )

    print(
        "[Tool] Mairon Core required: get_weather"
    )

    weather_result = execute_tool(
        "get_weather",
        {
            "location": MAIRON_WEATHER_LOCATION
        }
    )

    print(
        "[Core] Morning routine: reviewing inbox attention."
    )

    inbox_result = get_morning_inbox_attention_brief(
        client=client,
        conversation=conversation
    )

    # Use an isolated context so stale prior turns cannot
    # override today's authoritative routine/bedtime/alarm data.
    working_conversation = get_isolated_system_context(
        conversation
    )

    working_conversation.append({
        "role": "system",
        "content": get_runtime_context()
    })

    working_conversation.append({
        "role": "user",
        "content": user_input
    })

    working_conversation.append({
        "role": "system",
        "content": (
            "You are producing Oliver's private local Morning Routine v1 brief. "
            f"The authoritative local date is {target_date}.\n\n"

            "MORNING CORE STATE:\n"
            f"{json.dumps(morning_result, ensure_ascii=False)}\n\n"

            "TODAY'S GOOGLE CALENDAR:\n"
            f"{json.dumps(calendar_result, ensure_ascii=False)}\n\n"

            "CURRENT LOCAL WEATHER / SHORT FORECAST:\n"
            f"{json.dumps(weather_result, ensure_ascii=False)}\n\n"

            "MORNING INBOX ATTENTION BRIEF:\n"
            f"{json.dumps(inbox_result, ensure_ascii=False)}\n\n"

            "Use only the supplied facts for claims about Oliver's morning, "
            "routine, alarm, bedtime, and Calendar. Do not invent missing state. "

            "The field sleep_opportunity is NOT measured sleep. It is only the "
            "time between Oliver's recorded 'going to bed' timestamp and an enabled "
            "scheduled wake alarm. Never say Oliver actually slept that amount. "
            "Phrases such as 'you gave yourself about X between bed and the alarm' "
            "or 'your sleep opportunity was X' are accurate. "

            "The alarm is currently a persistent Mairon alarm record only. Audible "
            "speaker/OS/Pi playback has not been attached yet, so do not claim the "
            "alarm physically rang or woke Oliver. "

            "Mention today's work/university/free-day context when useful. If it is "
            "a workday and location is known, mention office versus home. Mention "
            "important Calendar events without implying they came from routine data. "

            "If the sleep opportunity is unusually short, dry teasing is appropriate. "
            "If it is generous, do not invent sleep deprivation merely for a joke. "
            "Keep personality grounded in the supplied facts. "

            "Never claim to observe Oliver's current physical state or surroundings unless "
            "that state is explicitly supplied. Do not say he is still horizontal, in bed, "
            "holding coffee, looking tired, awake, asleep, dressed, or physically doing "
            "anything merely because this is a morning brief. "

            "If there is no matching bedtime or alarm record, report that fact only when "
            "useful; do not infer chaos, laziness, oversleeping, or any other behaviour. "

            "Use the weather result when useful, but do not invent conditions that are not "
            "present in the weather data. "

            "The inbox section is already a constrained attention review. Mention genuine "
            "ACTION NEEDED items and useful FYI items concisely. Do not resurrect marketing, "
            "sales, newsletters, or ignored promotional noise. Do not treat a promotional "
            "deadline such as 'sale ends tonight' as an urgent personal action. For security "
            "alerts, phrase the action as verifying whether the activity was Oliver's unless "
            "the supplied inbox brief proves something stronger. If inbox review was unavailable, "
            "do not make up email state. "

            "Do not end with a generic service offer or question such as 'Want me to...', "
            "'Would you like me to...', or 'How can I assist you?'. Finish the brief naturally. "

            "If the runtime clock clearly says it is not morning, do not pretend it is morning. "
            "Treat the command as a test of today's brief and keep the response natural. "

            "Keep the brief conversational and fairly concise. Do not mention JSON, "
            "tools, function calls, implementation details, or internal workflow names."
        )
    })

    return generate_grounded_morning_brief(
        client=client,
        working_conversation=working_conversation,
        morning_result=morning_result,
        calendar_result=calendar_result,
        inbox_brief=inbox_result
    )


# --------------------------------------------------
# Day-overview detection / workflow
# --------------------------------------------------

def is_day_overview_request(
    user_input
):
    """
    Detect questions asking what a day looks like overall.

    These requests should combine routine context with
    Calendar rather than relying on either source alone.
    """

    text = user_input.lower().strip()

    overview_phrases = [
        "what am i doing today",
        "what am i doing tomorrow",
        "what do i have today",
        "what do i have tomorrow",
        "what's happening today",
        "what's happening tomorrow",
        "what is happening today",
        "what is happening tomorrow",
        "what does today look like",
        "what does tomorrow look like",
        "what's my day today",
        "what's my day tomorrow",
        "what is my day today",
        "what is my day tomorrow",
        "what am i up to today",
        "what am i up to tomorrow",
    ]

    return any(
        phrase in text
        for phrase in overview_phrases
    )


def resolve_overview_date(
    user_input
):
    """
    Resolve today/tomorrow overview requests using
    Mairon's configured local timezone.
    """

    text = user_input.lower()

    today = datetime.now(
        LOCAL_TIMEZONE
    ).date()

    if "tomorrow" in text:
        target_date = (
            today
            + timedelta(
                days=1
            )
        )

        return {
            "date": target_date.isoformat(),
            "relative_name": "tomorrow",
            "calendar_period": "tomorrow",
        }

    return {
        "date": today.isoformat(),
        "relative_name": "today",
        "calendar_period": "today",
    }


def _normalise_space(
    value,
):
    return re.sub(
        r"\s+",
        " ",
        str(
            value
            or ""
        ).strip(),
    )


def build_safe_day_overview_fallback(
    *,
    relative_name,
    date_string,
    routine_result,
    calendar_result,
    alarm_result,
):
    """
    Deterministic Core fallback for a day-overview request.

    A structured private-data workflow must never return an empty answer merely
    because the local language model produced blank content. This formatter is
    deliberately conservative and only uses fields present in the retrieved
    routine, calendar, and alarm payloads.
    """

    parts = []

    routine = (
        routine_result
        if isinstance(
            routine_result,
            dict,
        )
        else {}
    )

    weekday = _normalise_space(
        routine.get(
            "weekday"
        )
    )

    day_type = _normalise_space(
        routine.get(
            "day_type"
        )
    ).lower()

    work_location = _normalise_space(
        routine.get(
            "work_location"
        )
    ).lower()

    if day_type == "work":
        sentence = (
            relative_name.capitalize()
            + " is"
        )

        if weekday:
            sentence += (
                " "
                + weekday
            )

        sentence += " and is a workday"

        if work_location == "home":
            sentence += " from home"

        elif work_location == "office":
            sentence += " in the office"

        sentence += "."

        parts.append(
            sentence
        )

    elif day_type == "university":
        sentence = (
            relative_name.capitalize()
            + " is"
        )

        if weekday:
            sentence += (
                " "
                + weekday
            )

        sentence += " and is a university day."

        parts.append(
            sentence
        )

    elif weekday:
        parts.append(
            relative_name.capitalize()
            + " is "
            + weekday
            + "."
        )

    routine_context = (
        routine.get(
            "routine_context"
        )
        or {}
    )

    routine_rules = (
        routine_context.get(
            "routine"
        )
        if isinstance(
            routine_context,
            dict,
        )
        else []
    )

    if isinstance(
        routine_rules,
        list,
    ) and routine_rules:
        first_rule = (
            routine_rules[
                0
            ]
            if isinstance(
                routine_rules[
                    0
                ],
                dict,
            )
            else {}
        )

        start_time = _normalise_space(
            first_rule.get(
                "start_time"
            )
        )

        end_time = _normalise_space(
            first_rule.get(
                "end_time"
            )
        )

        if (
            start_time
            and end_time
        ):
            parts.append(
                "The routine runs "
                + start_time
                + "–"
                + end_time
                + "."
            )

    alarm = (
        alarm_result
        if isinstance(
            alarm_result,
            dict,
        )
        else {}
    )

    alarm_record = (
        alarm.get(
            "alarm"
        )
        if isinstance(
            alarm.get(
                "alarm"
            ),
            dict,
        )
        else alarm
    )

    if bool(
        alarm_record.get(
            "exists"
        )
    ):
        if bool(
            alarm_record.get(
                "enabled"
            )
        ):
            alarm_time = _normalise_space(
                alarm_record.get(
                    "time"
                )
                or alarm_record.get(
                    "wake_time"
                )
            )

            if alarm_time:
                parts.append(
                    "Your stored wake alarm is "
                    + alarm_time
                    + "."
                )

        else:
            parts.append(
                "There is no active wake alarm."
            )

    events = []

    if isinstance(
        calendar_result,
        dict,
    ):
        candidate_events = calendar_result.get(
            "events"
        )

        if isinstance(
            candidate_events,
            list,
        ):
            events = candidate_events

    event_parts = []

    for event in events[
        :5
    ]:
        if not isinstance(
            event,
            dict,
        ):
            continue

        summary = _normalise_space(
            event.get(
                "summary"
            )
            or event.get(
                "title"
            )
            or "Calendar event"
        )

        start_value = (
            event.get(
                "start"
            )
            or event.get(
                "start_time"
            )
            or event.get(
                "start_datetime"
            )
        )

        if isinstance(
            start_value,
            dict,
        ):
            start_value = (
                start_value.get(
                    "dateTime"
                )
                or start_value.get(
                    "date"
                )
            )

        start_text = _normalise_space(
            start_value
        )

        if start_text:
            event_parts.append(
                summary
                + " ("
                + start_text
                + ")"
            )
        elif summary:
            event_parts.append(
                summary
            )

    if event_parts:
        parts.append(
            "Calendar: "
            + "; ".join(
                event_parts
            )
            + "."
        )
    else:
        parts.append(
            "There are no specific Calendar events returned for "
            + relative_name
            + "."
        )

    if not parts:
        return (
            "I retrieved the day context for "
            + date_string
            + ", but the structured sources did not contain enough detail "
            "to build a useful overview."
        )

    return " ".join(
        parts
    )


def handle_day_overview_request(
    client,
    user_input,
    conversation
):
    """
    Build a deterministic view of today/tomorrow using
    both routine context and Google Calendar.

    Neither source is allowed to silently substitute
    for the other.
    """

    target = resolve_overview_date(
        user_input
    )

    date_string = target[
        "date"
    ]

    relative_name = target[
        "relative_name"
    ]

    calendar_period = target[
        "calendar_period"
    ]

    print(
        "[Core] Day overview: combining routine, calendar, "
        f"and alarm state for {date_string}."
    )

    print(
        "[Tool] Mairon Core required: get_routine_context"
    )

    routine_result = execute_tool(
        "get_routine_context",
        {
            "date": date_string
        }
    )

    print(
        "[Tool] Mairon Core required: get_calendar_events"
    )

    calendar_result = execute_tool(
        "get_calendar_events",
        {
            "period": calendar_period
        }
    )

    print(
        "[Tool] Mairon Core required: get_wake_alarm"
    )

    alarm_result = execute_tool(
        "get_wake_alarm",
        {
            "date": date_string
        }
    )

    # Generate this deterministic overview from a clean system context.
    # Prior assistant guesses must not compete with fresh Core data.
    working_conversation = get_isolated_system_context(
        conversation
    )

    working_conversation.append({
        "role": "system",
        "content": get_runtime_context()
    })

    working_conversation.append({
        "role": "user",
        "content": user_input
    })

    working_conversation.append({
        "role": "system",
        "content": (
            f"Oliver asked for an overall view of {relative_name}. "
            f"The resolved calendar date is {date_string}.\n\n"

            "Mairon Core has already retrieved the private sources required "
            "for this answer:\n\n"

            "ROUTINE / DAILY CONTEXT:\n"
            f"{json.dumps(routine_result, ensure_ascii=False)}\n\n"

            "GOOGLE CALENDAR:\n"
            f"{json.dumps(calendar_result, ensure_ascii=False)}\n\n"

            "WAKE ALARM STATE:\n"
            f"{json.dumps(alarm_result, ensure_ascii=False)}\n\n"

            "Answer Oliver's original question by combining these sources. "
            "Routine describes what he normally does and any one-day overrides. "
            "Calendar describes specific scheduled events. The alarm state describes "
            "the actual wake-alarm record, which is distinct from a routine's "
            "recommended wake time. Do not claim one source came from another. "

            f"AUTHORITATIVE DATE LOCK: {relative_name} is {date_string}. "
            "Do not output, infer, or reuse any different date from prior dialogue. "
            f"Refer to {date_string} as '{relative_name}' when appropriate. "
            "Do not incorrectly call tomorrow 'today'. "

            "If routine says it is a workday, mention whether he is working "
            "from home or in the office when that information is known. "
            "If work location is missing, say that briefly rather than guessing. "

            "If an enabled wake alarm exists, you may state its actual stored time. "
            "If the alarm exists but is disabled, say there is no active wake alarm. "
            "If no alarm exists, do NOT say one is set merely because routine context "
            "contains a recommended wake time. You may describe that time only as a "
            "recommendation. The current development build stores alarm records but "
            "does not yet have audible speaker/OS playback attached, so never promise "
            "that an alarm will physically ring yet. "

            "Specific Calendar events should supplement the routine, not replace it. "
            "Keep the answer conversational and concise. "
            "Do not mention tools, JSON, function calls, or implementation details."
        )
    })

    response = client.chat(
        model=get_local_model_name(),
        messages=working_conversation,
        think=False,
    )

    content = _normalise_space(
        getattr(
            response.message,
            "content",
            "",
        )
    )

    if not content:
        print(
            "[Core] Day overview model returned blank; "
            "using deterministic Core fallback."
        )

        content = build_safe_day_overview_fallback(
            relative_name=relative_name,
            date_string=date_string,
            routine_result=routine_result,
            calendar_result=calendar_result,
            alarm_result=alarm_result,
        )

        working_conversation.append({
            "role": "assistant",
            "content": content,
        })

    else:
        working_conversation.append(
            response.message
        )

    return (
        content,
        working_conversation,
        None,
        None
    )


# --------------------------------------------------
# Deterministic conversational routing
# --------------------------------------------------

ROUTE_CONTEXT_PREFIX = (
    "MAIRON_ROUTE_CONTEXT:"
)


def normalise_route_text(
    user_input
):
    """
    Normalise a route utterance for intent detection while
    preserving the original text for model/tool arguments.
    """

    return re.sub(
        r"\s+",
        " ",
        (user_input or "").lower().strip()
    )


def get_latest_route_context(
    conversation
):
    """
    Return the newest successful route context stored in the
    local conversation.

    Route context lets follow-ups such as:

        "What if I go through Castle Hill instead?"

    reuse the previous origin, destination, and travel mode
    without asking Qwen to reconstruct them from scratch.
    """

    from core.workflow_continuity import managed, route_context
    if managed():
        return route_context()
    if not conversation:
        return None

    for message in reversed(
        conversation
    ):
        if get_message_role(
            message
        ) != "system":
            continue

        content = get_message_content(
            message
        )

        if not content.startswith(
            ROUTE_CONTEXT_PREFIX
        ):
            continue

        payload_text = content[
            len(
                ROUTE_CONTEXT_PREFIX
            ):
        ].strip()

        try:
            payload = json.loads(
                payload_text
            )
        except Exception:
            return None

        if isinstance(
            payload,
            dict
        ):
            return payload

        return None

    return None


def is_route_request(
    user_input
):
    """
    Detect explicit travel-time / route questions.

    This intentionally focuses on language that clearly asks
    about getting from one place to another, rather than the
    mere presence of words such as "work".
    """

    text = normalise_route_text(
        user_input
    )

    if not text:
        return False

    strong_phrases = [
        "travel time",
        "drive time",
        "driving time",
        "route time",
        "commute time",
        "how far is",
        "how far to",
        "what's the eta",
        "what is the eta",
        "directions to",
        "route to",
        "route from",
    ]

    if any(
        phrase in text
        for phrase in strong_phrases
    ):
        return True

    if "how long" in text:
        travel_clues = [
            "get to",
            "get from",
            "drive to",
            "driving to",
            "travel to",
            "travel from",
            "commute",
            "route",
            " to work",
            " to the office",
            " to home",
            " to uni",
            " to university",
        ]

        if any(
            clue in text
            for clue in travel_clues
        ):
            return True

        if re.match(
            r"^how long (?:to|from)\b",
            text
        ):
            return True

    if (
        ("drive" in text or "driving" in text)
        and (
            "how long" in text
            or "how much time" in text
            or "eta" in text
        )
    ):
        return True

    return False


def get_direct_known_route_arguments(
    user_input
):
    """
    Resolve only the very obvious private home/work commute
    cases in Core.

    The important rule is:

        "How long will it take me to get to work?"

    is a route request from home to work. It is NOT a request
    to inspect today's work-location routine.

    More general destinations are extracted by Qwen in a
    route-only constrained model turn.
    """

    text = normalise_route_text(
        user_input
    )

    transit_clues = [
        "public transport",
        "train",
        "bus",
        "transit",
    ]

    if any(
        clue in text
        for clue in transit_clues
    ):
        return None

    # Work -> home
    if (
        "work" in text
        and (
            "get home" in text
            or "to home" in text
            or "from work to home" in text
            or "work to home" in text
        )
    ):
        return {
            "origin": "work",
            "destination": "home",
            "mode": "drive"
        }

    # Home -> work
    work_destination_phrases = [
        "get to work",
        "drive to work",
        "driving to work",
        "to work",
        "get to the office",
        "drive to the office",
        "to the office",
        "home to work",
        "home to the office",
    ]

    if any(
        phrase in text
        for phrase in work_destination_phrases
    ):
        return {
            "origin": "home",
            "destination": "work",
            "mode": "drive"
        }

    return None


def is_normal_route_followup(
    user_input
):
    """
    Detect a request to remove a custom via route and return
    to the previously configured/default route.
    """

    text = normalise_route_text(
        user_input
    )

    normal_route_phrases = [
        "my normal route",
        "normal route again",
        "usual route",
        "usual way",
        "normal way",
        "preferred route",
        "preferred way",
        "regular route",
        "regular way",
    ]

    return any(
        phrase in text
        for phrase in normal_route_phrases
    )


def extract_via_followup(
    user_input
):
    """
    Extract one conversational intermediate place from a
    route follow-up.

    Examples:

        What if I go through Castle Hill instead?
            -> Castle Hill

        What about via Parramatta?
            -> Parramatta

        Go through Ryde instead.
            -> Ryde

    The underlying route tool already supports multiple via
    values. This conversational v1 intentionally resolves one
    newly named place at a time.
    """

    text = (
        user_input
        or ""
    ).strip()

    patterns = [
        r"(?i)^what if (?:i|we) (?:go|went) (?:through|via)\s+(.+?)\s*(?:instead)?[?.!]*$",
        r"(?i)^what about (?:going )?(?:through|via)\s+(.+?)\s*(?:instead)?[?.!]*$",
        r"(?i)^(?:go|route|drive) (?:through|via)\s+(.+?)\s*(?:instead)?[?.!]*$",
        r"(?i)^via\s+(.+?)\s*(?:instead)?[?.!]*$",
    ]

    for pattern in patterns:
        match = re.match(
            pattern,
            text
        )

        if not match:
            continue

        via_value = match.group(
            1
        ).strip()

        via_value = re.sub(
            r"\s+instead\s*$",
            "",
            via_value,
            flags=re.IGNORECASE
        ).strip()

        via_value = via_value.rstrip(
            "?.!"
        ).strip()

        if via_value:
            return via_value

    return None


def normalise_route_arguments(
    arguments
):
    """
    Apply small safe defaults/alias cleanup to a get_route
    request after Qwen has extracted the locations.

    Core does not invent a missing destination.
    """

    fixed = dict(
        arguments
        or {}
    )

    origin = (
        fixed.get("origin")
        or "home"
    )

    destination = fixed.get(
        "destination"
    )

    mode = (
        fixed.get("mode")
        or "drive"
    )

    alias_map = {
        "my home": "home",
        "my house": "home",
        "the house": "home",
        "house": "home",
        "my work": "work",
        "my workplace": "work",
        "workplace": "work",
        "the office": "work",
        "office": "work",
    }

    if isinstance(
        origin,
        str
    ):
        origin = alias_map.get(
            origin.lower().strip(),
            origin
        )

    if isinstance(
        destination,
        str
    ):
        destination = alias_map.get(
            destination.lower().strip(),
            destination
        )

    if isinstance(
        mode,
        str
    ):
        mode = mode.lower().strip()

    via = fixed.get(
        "via"
    )

    if isinstance(
        via,
        str
    ):
        via = [
            via
        ]

    if isinstance(
        via,
        list
    ):
        via = [
            str(value).strip()
            for value in via
            if str(value).strip()
        ]
    else:
        via = []

    return {
        "origin": origin,
        "destination": destination,
        "mode": mode,
        "via": via
    }


def build_route_context_marker(
    arguments,
    route_result
):
    """
    Build the small local context object used by subsequent
    conversational route follow-ups.

    No private preferred-work waypoint coordinates are stored
    here; those remain inside route_tools/.env.
    """

    return {
        "origin": arguments.get(
            "origin"
        ),
        "destination": arguments.get(
            "destination"
        ),
        "mode": arguments.get(
            "mode"
        ),
        "via": arguments.get(
            "via"
        ) or [],
        "result": route_result
    }


def finalise_route_request(
    client,
    user_input,
    conversation,
    arguments,
    route_result,
    previous_context=None
):
    """
    Produce a deterministic grounded route answer.

    Route results are simple enough that Core can format the
    factual answer itself. This prevents Qwen from inventing
    landmarks, incidents, road conditions, or unsupported
    comparisons while still preserving conversational route state.
    """

    current_duration = None

    if isinstance(
        route_result,
        dict
    ):
        current_duration = (
            route_result.get(
                "duration_minutes"
            )
            or route_result.get(
                "total_duration_minutes"
            )
        )

    previous_result = {}

    if isinstance(
        previous_context,
        dict
    ):
        previous_result = (
            previous_context.get(
                "result"
            )
            or {}
        )

    previous_duration = (
        previous_result.get(
            "duration_minutes"
        )
        or previous_result.get(
            "total_duration_minutes"
        )
    )

    comparison_minutes = None

    if (
        isinstance(
            current_duration,
            (int, float)
        )
        and isinstance(
            previous_duration,
            (int, float)
        )
    ):
        comparison_minutes = (
            current_duration
            - previous_duration
        )

    working_conversation = list(
        conversation
    )

    working_conversation.append({
        "role": "system",
        "content": get_runtime_context()
    })

    working_conversation.append({
        "role": "user",
        "content": user_input
    })

    # --------------------------------------------------
    # Failed route
    # --------------------------------------------------

    if not (
        isinstance(
            route_result,
            dict
        )
        and route_result.get(
            "success"
        )
    ):
        via_values = arguments.get(
            "via"
        ) or []

        if isinstance(
            via_values,
            str
        ):
            via_values = [
                via_values
            ]

        if via_values:
            via_text = ", ".join(
                str(value)
                for value in via_values
            )

            answer = (
                "Google couldn't calculate a reliable driving route "
                f"through {via_text} for that trip, so I can't give "
                "you a trustworthy estimate for that variation."
            )
        else:
            answer = (
                "Google couldn't calculate a reliable route for that trip."
            )

        if isinstance(
            previous_duration,
            (int, float)
        ):
            answer += (
                f" The previous route is still about "
                f"{round(previous_duration)} minutes."
            )

        working_conversation.append({
            "role": "assistant",
            "content": answer
        })

        return (
            answer,
            working_conversation,
            None,
            None
        )

    # --------------------------------------------------
    # Successful route
    # --------------------------------------------------

    route_profile = route_result.get(
        "route_profile"
    )

    distance_km = route_result.get(
        "distance_km"
    )

    via_values = route_result.get(
        "via"
    ) or arguments.get(
        "via"
    ) or []

    if isinstance(
        via_values,
        str
    ):
        via_values = [
            via_values
        ]

    if route_profile == "preferred_work_route":
        answer = (
            "Your normal backroad work route is about "
            f"{round(current_duration)} minutes"
        )

    elif (
        route_profile == "custom_via"
        and via_values
    ):
        via_text = ", ".join(
            str(value)
            for value in via_values
        )

        answer = (
            f"Via {via_text}, it's about "
            f"{round(current_duration)} minutes"
        )

    else:
        answer = (
            f"It's about {round(current_duration)} minutes"
        )

    if isinstance(
        distance_km,
        (int, float)
    ):
        answer += (
            f" over {distance_km:g} km"
        )

    answer += "."

    # --------------------------------------------------
    # Compare only with the immediately previous route
    # calculation when both durations are known.
    # --------------------------------------------------

    if isinstance(
        comparison_minutes,
        (int, float)
    ):
        rounded_difference = round(
            comparison_minutes
        )

        if rounded_difference > 0:
            answer += (
                f" That's {rounded_difference} minute"
                + (
                    "s"
                    if rounded_difference != 1
                    else ""
                )
                + " slower than the previous route."
            )

        elif rounded_difference < 0:
            faster_by = abs(
                rounded_difference
            )

            answer += (
                f" That's {faster_by} minute"
                + (
                    "s"
                    if faster_by != 1
                    else ""
                )
                + " faster than the previous route."
            )

        else:
            answer += (
                " That's effectively the same time as the previous route."
            )

    # --------------------------------------------------
    # Traffic-aware vs static baseline.
    #
    # staticDuration is not treated as "usual for this time of day".
    # It is simply the no-current-traffic baseline supplied by Google.
    # --------------------------------------------------

    traffic_difference = (
        route_result.get(
            "traffic_difference_minutes"
        )
    )

    if traffic_difference is None:
        traffic_difference = (
            route_result.get(
                "traffic_delay_minutes"
            )
        )

    if isinstance(
        traffic_difference,
        (int, float)
    ):
        rounded_traffic = round(
            traffic_difference
        )

        if rounded_traffic >= 3:
            answer += (
                f" The live estimate is about {rounded_traffic} minutes "
                "slower than Google's static no-traffic baseline."
            )

        elif rounded_traffic <= -3:
            faster_by = abs(
                rounded_traffic
            )

            answer += (
                f" The live estimate is about {faster_by} minutes "
                "faster than Google's static no-traffic baseline."
            )

    # --------------------------------------------------
    # Preserve the successful route for conversational
    # follow-ups such as "what if I go through X instead?"
    # --------------------------------------------------

    from core.workflow_continuity import publish_route
    publish_route(arguments, route_result)
    route_context = (
        build_route_context_marker(
            arguments=arguments,
            route_result=route_result
        )
    )

    working_conversation.append({
        "role": "system",
        "content": (
            ROUTE_CONTEXT_PREFIX
            + json.dumps(
                route_context,
                ensure_ascii=False
            )
        )
    })

    working_conversation.append({
        "role": "assistant",
        "content": answer
    })

    return (
        answer,
        working_conversation,
        None,
        None
    )

def execute_core_route(
    client,
    user_input,
    conversation,
    arguments,
    previous_context=None,
    reason="route request"
):
    """
    Execute one authoritative get_route call and finalise it
    without exposing unrelated tools to Qwen.
    """

    arguments = normalise_route_arguments(
        arguments
    )

    if not arguments.get(
        "destination"
    ):
        return None

    print(
        f"[Core] Route workflow: {reason}."
    )

    print(
        "[Tool] Mairon Core required: get_route"
    )

    route_result = execute_tool(
        "get_route",
        arguments
    )

    return finalise_route_request(
        client=client,
        user_input=user_input,
        conversation=conversation,
        arguments=arguments,
        route_result=route_result,
        previous_context=previous_context
    )


def handle_route_followup_request(
    client,
    user_input,
    conversation,
    previous_context
):
    """
    Handle deterministic follow-ups to the most recent
    successful route calculation.
    """

    if not previous_context:
        return None

    origin = previous_context.get(
        "origin"
    )

    destination = previous_context.get(
        "destination"
    )

    mode = previous_context.get(
        "mode"
    ) or "drive"

    if not origin or not destination:
        return None

    from core.workflow_continuity import current_entry, _route_reply
    trusted_reply = _route_reply(user_input) if current_entry('route') is not None else None
    if trusted_reply == [] or is_normal_route_followup(
        user_input
    ):
        return execute_core_route(
            client=client,
            user_input=user_input,
            conversation=conversation,
            arguments={
                "origin": origin,
                "destination": destination,
                "mode": mode,
                "via": []
            },
            previous_context=previous_context,
            reason=(
                "returning to the previous normal route"
            )
        )

    via_value = extract_via_followup(
        user_input
    )

    if not via_value:
        return None

    if mode != "drive":
        # Via routing is currently a driving feature. Let the
        # normal conversation handle a genuinely different
        # public-transport request instead of silently changing
        # its meaning.
        return None

    return execute_core_route(
        client=client,
        user_input=user_input,
        conversation=conversation,
        arguments={
            "origin": origin,
            "destination": destination,
            "mode": mode,
            "via": [
                via_value
            ]
        },
        previous_context=previous_context,
        reason=(
            "recalculating the previous drive through "
            "a requested intermediate place"
        )
    )


def handle_route_request(
    client,
    user_input,
    conversation
):
    """
    Handle a new route question in a constrained workflow.

    Obvious home<->work driving questions are resolved fully
    in Core. More general destinations use Qwen only to extract
    get_route arguments, with every unrelated tool removed.
    """

    direct_arguments = (
        get_direct_known_route_arguments(
            user_input
        )
    )

    if direct_arguments:
        return execute_core_route(
            client=client,
            user_input=user_input,
            conversation=conversation,
            arguments=direct_arguments,
            previous_context=None,
            reason=(
                "recognised a direct home/work travel-time question"
            )
        )

    if not ROUTE_ONLY_TOOL:
        return None

    route_messages = list(
        conversation
    )

    route_messages.append({
        "role": "system",
        "content": get_runtime_context()
    })

    route_messages.append({
        "role": "user",
        "content": user_input
    })

    route_messages.append({
        "role": "system",
        "content": (
            "This turn has been classified by Mairon Core as a route/travel-time request. "
            "Stay strictly on routing. The ONLY available capability is get_route. "
            "Do not inspect routine, Calendar, Gmail, weather, memory, or the web. "

            "If Oliver supplied enough information, call get_route instead of answering "
            "from memory. If no origin was supplied, default origin to 'home'. Use private "
            "aliases 'home', 'work', 'uni', and 'train_station' when those meanings are clear. "
            "Use mode='drive' for driving/car requests. For public transport beginning from "
            "home, use mode='park_and_ride' because Oliver does not begin public transport "
            "directly from his house. Preserve a destination established clearly in recent "
            "conversation when Oliver refers to it naturally. "

            "If the request genuinely lacks a destination or essential travel mode and it "
            "cannot be safely inferred, ask one short clarification instead of inventing it."
        )
    })

    response = client.chat(
        model=get_local_model_name(),
        messages=route_messages,
        tools=[
            ROUTE_ONLY_TOOL
        ]
    )

    tool_calls = (
        response.message.tool_calls
        or []
    )

    if not tool_calls:
        working_conversation = list(
            conversation
        )

        working_conversation.append({
            "role": "system",
            "content": get_runtime_context()
        })

        working_conversation.append({
            "role": "user",
            "content": user_input
        })

        working_conversation.append(
            response.message
        )

        return (
            response.message.content,
            working_conversation,
            None,
            None
        )

    route_call = None

    for tool_call in tool_calls:
        if (
            tool_call.function.name
            == "get_route"
        ):
            route_call = tool_call
            break

    if route_call is None:
        return None

    # SEC-03: model proposals retain model-origin schema requirements even
    # inside the specialised workflow. Validate before defaults/coercion.
    arguments, argument_error = validate_tool_arguments(
        "get_route", route_call.function.arguments, model_origin=True,
    )
    authority = current_turn_authority()
    model_scope = provider_tool_scope("local", authority, ["get_route"])
    if (argument_error is not None or len(tool_calls) != 1
            or not model_scope.permits("get_route")
            or getattr(getattr(authority, "turn", None), "raw_text", None) != user_input.strip()):
        return finalise_route_request(
            client=client, user_input=user_input, conversation=conversation,
            arguments={}, previous_context=None,
            route_result={"success": False, "status": "invalid_model_route",
                "message": "I need a valid origin, destination and travel mode before calculating that route."},
        )

    arguments = normalise_route_arguments(
        arguments
    )

    if not arguments.get(
        "destination"
    ):
        answer = (
            "I need the destination before I can calculate that route."
        )

        working_conversation = list(
            conversation
        )

        working_conversation.append({
            "role": "user",
            "content": user_input
        })

        working_conversation.append({
            "role": "assistant",
            "content": answer
        })

        return (
            answer,
            working_conversation,
            None,
            None
        )

    print(
        "[Core] Route workflow: constrained route extraction."
    )

    print(
        "[Tool] Mairon requested: get_route"
    )

    route_result = execute_tool(
        "get_route",
        arguments
    )

    return finalise_route_request(
        client=client,
        user_input=user_input,
        conversation=conversation,
        arguments=arguments,
        route_result=route_result,
        previous_context=None
    )


# --------------------------------------------------
# Result helpers
# --------------------------------------------------

def get_best_search_url(
    search_result
):
    if not search_result:
        return None

    if not search_result.get(
        "success"
    ):
        return None

    results = search_result.get(
        "results",
        []
    )

    for result in results:
        url = result.get(
            "url"
        )

        if (
            isinstance(url, str)
            and (
                url.startswith("https://")
                or url.startswith("http://")
            )
        ):
            return url

    return None


def get_email_message_ids(
    search_result
):
    if not search_result:
        return []

    if not search_result.get(
        "success"
    ):
        return []

    emails = search_result.get(
        "emails",
        []
    )

    message_ids = []

    for email in emails:
        message_id = email.get(
            "message_id"
        )

        if message_id:
            message_ids.append(
                message_id
            )

    return message_ids


def normalise_tool_arguments(
    arguments
):
    """
    Ollama normally returns a dict, but tolerate JSON text
    defensively at the tool boundary.
    """

    if isinstance(
        arguments,
        dict
    ):
        return dict(
            arguments
        )

    if isinstance(
        arguments,
        str
    ):
        try:
            parsed = json.loads(
                arguments
            )

            if isinstance(
                parsed,
                dict
            ):
                return parsed

        except Exception:
            pass

    return {}


# --------------------------------------------------
# Inbox-review finalisation
# --------------------------------------------------

def finalise_inbox_review(
    client,
    working_conversation
):
    """
    Finish inbox triage with tools completely removed.

    Empty model output is invalid here just as it is in the general tool loop.
    A blank specialised-workflow response is retried rather than surfaced.
    """

    base_messages = list(
        working_conversation
    )

    base_messages.append({
        "role": "system",
        "content": (
            "Produce the final inbox-attention brief now. "
            "Do not call or request any more tools. "
            "Do not mention tools, function calls, internal limits, "
            "budgets, implementation details, JSON, Unicode, or the "
            "inbox-review process itself. "
            "Do not say that anything needs to reset. "

            "Answer only the user's actual question. "

            "Prioritise messages as follows:\n"
            "- ACTION NEEDED: Oliver genuinely needs to do something.\n"
            "- FYI: worth knowing, but no action is currently required.\n"
            "- Ignore ordinary marketing and promotional noise.\n\n"

            "You do not need to list ignored marketing emails unless "
            "doing so is useful. Keep the answer concise and practical. "
            "If an important message is ambiguous, say briefly what is "
            "known from the available evidence rather than discussing "
            "why more information was not retrieved."
        )
    })

    messages = list(
        base_messages
    )

    for attempt in range(
        3
    ):
        final_response = client.chat(
            model=get_local_model_name(),
            messages=messages,
        )

        content = str(
            final_response.message.content
            or ""
        ).strip()

        if content:
            working_conversation.extend(
                messages[
                    len(
                        working_conversation
                    ):
                ]
            )

            working_conversation.append(
                final_response.message
            )

            return (
                content,
                working_conversation,
                None,
                None,
            )

        if attempt < 2:
            print(
                "[Core] Empty inbox-review response rejected; retrying."
            )

            messages.append(
                final_response.message
            )

            messages.append({
                "role": "system",
                "content": (
                    "Your previous inbox-review response was empty. "
                    "That is invalid. Produce a concise non-empty final "
                    "brief using the supplied Gmail evidence."
                ),
            })

    fallback = (
        "I checked the inbox review data, but the local model repeatedly "
        "returned an empty brief. I rejected the empty responses rather "
        "than pretending the review was complete."
    )

    working_conversation.append({
        "role": "assistant",
        "content": fallback,
    })

    return (
        fallback,
        working_conversation,
        None,
        None,
    )


# --------------------------------------------------
# Deterministic inbox-attention workflow
# --------------------------------------------------

def _build_inbox_triage_items(
    emails,
):
    """
    Build the minimum evidence required for attention classification.

    Arrival timestamps/dates are intentionally omitted because they are not
    relevant to the judgement and letting the model paraphrase them created
    false claims such as "early this morning" and "last night".
    """

    items = []

    for index, email in enumerate(
        list(
            emails
            or []
        ),
        start=1,
    ):
        items.append({
            "index": index,
            "sender": str(
                email.get(
                    "from"
                )
                or "Unknown sender"
            ).strip(),
            "subject": str(
                email.get(
                    "subject"
                )
                or "(No subject)"
            ).strip(),
            "snippet": str(
                email.get(
                    "snippet"
                )
                or ""
            ).strip(),
            "unread": bool(
                email.get(
                    "unread"
                )
            ),
        })

    return items


def _parse_inbox_triage_classification(
    content,
    expected_count,
):
    """
    Parse the model's bounded judgement output.

    Qwen may choose categories. Core owns message identity, sender/subject
    rendering, counts, and final answer structure.
    """

    text = str(
        content
        or ""
    ).strip()

    if not text:
        return None

    # Accept a fenced JSON object without accepting arbitrary prose around it.
    if text.startswith("```"):
        text = re.sub(
            r"^```(?:json)?\s*",
            "",
            text,
            flags=re.IGNORECASE,
        )

        text = re.sub(
            r"\s*```$",
            "",
            text,
        ).strip()

    try:
        payload = json.loads(
            text
        )

    except Exception:
        return None

    if not isinstance(
        payload,
        dict,
    ):
        return None

    raw_items = payload.get(
        "items"
    )

    if not isinstance(
        raw_items,
        list,
    ):
        return None

    categories = {}
    allowed = {
        "ACTION",
        "FYI",
        "IGNORE",
    }

    for item in raw_items:
        if not isinstance(
            item,
            dict,
        ):
            return None

        try:
            index = int(
                item.get(
                    "index"
                )
            )

        except (
            TypeError,
            ValueError,
        ):
            return None

        category = str(
            item.get(
                "category"
            )
            or ""
        ).strip().upper()

        aliases = {
            "ACTION NEEDED": "ACTION",
            "ACTION_NEEDED": "ACTION",
            "INFORMATIONAL": "FYI",
            "INFO": "FYI",
            "NOISE": "IGNORE",
        }

        category = aliases.get(
            category,
            category,
        )

        if (
            index < 1
            or index > expected_count
            or category not in allowed
            or index in categories
        ):
            return None

        categories[
            index
        ] = category

    if set(
        categories
    ) != set(
        range(
            1,
            expected_count + 1,
        )
    ):
        return None

    return categories


def _format_inbox_triage_answer(
    items,
    categories,
    window_label,
):
    """
    Deterministically render the classification.

    The model cannot rename emails, alter senders, invent arrival times,
    miscount ACTION items, or change section semantics.
    """

    groups = {
        "ACTION": [],
        "FYI": [],
        "IGNORE": [],
    }

    for item in items:
        category = categories[
            item[
                "index"
            ]
        ]

        groups[
            category
        ].append(
            item
        )

    lines = []

    action_count = len(
        groups[
            "ACTION"
        ]
    )

    if action_count == 0:
        lines.append(
            "Nothing in your inbox "
            + str(
                window_label
            )
            + " appears to require action based on the sender, subject and snippet."
        )

    else:
        noun = (
            "email"
            if action_count == 1
            else "emails"
        )

        lines.append(
            f"{action_count} {noun} "
            + (
                "looks"
                if action_count == 1
                else "look"
            )
            + " actionable based on the sender, subject and snippet."
        )

    def append_group(
        heading,
        group,
    ):
        if not group:
            return

        if lines:
            lines.append(
                ""
            )

        lines.append(
            f"{heading}:"
        )

        for item in group:
            lines.append(
                "- "
                + item[
                    "subject"
                ]
                + " — "
                + item[
                    "sender"
                ]
            )

    append_group(
        "ACTION NEEDED",
        groups[
            "ACTION"
        ],
    )

    append_group(
        "FYI",
        groups[
            "FYI"
        ],
    )

    append_group(
        "IGNORE",
        groups[
            "IGNORE"
        ],
    )

    return "\n".join(
        lines
    )


def handle_inbox_attention_request(
    client,
    user_input,
    conversation
):
    """
    One-pass bounded inbox triage.

    Core owns Gmail retrieval and all factual rendering. Qwen receives only a
    numbered minimal evidence packet and returns category labels in JSON.
    """

    window = resolve_email_summary_window(
        user_input
    )

    if window[
        "mode"
    ] == "exact":
        print(
            "[Core] Inbox review: exact local calendar window."
        )

        print(
            "[Tool] Mairon Core required: find_emails"
        )

        inbox_result = execute_tool(
            "find_emails",
            {
                "search_text": "",
                "days": 1,
                "max_results": 20,
                "unread_only": False,
                "after_epoch": window[
                    "after_epoch"
                ],
                "before_epoch": window[
                    "before_epoch"
                ],
                "expand_search": False,
            },
        )

    else:
        print(
            "[Core] Inbox review: rolling recent-email window."
        )

        print(
            "[Tool] Mairon Core required: get_recent_emails"
        )

        inbox_result = execute_tool(
            "get_recent_emails",
            {
                "days": window[
                    "days"
                ],
                "max_results": 20,
                "unread_only": False,
            },
        )

    working_conversation = list(
        conversation
    )

    working_conversation.append({
        "role": "system",
        "content": get_runtime_context(),
    })

    working_conversation.append({
        "role": "user",
        "content": user_input,
    })

    if not inbox_result.get(
        "success"
    ):
        error_message = inbox_result.get(
            "message",
            "Unknown Gmail error."
        )

        answer = (
            "I couldn't complete the inbox review because "
            f"Gmail returned an error: {error_message}"
        )

        working_conversation.append({
            "role": "assistant",
            "content": answer,
        })

        return (
            answer,
            working_conversation,
            None,
            None,
        )

    emails = list(
        inbox_result.get(
            "emails",
            [],
        )
        or []
    )

    if not emails:
        answer = (
            "You don't have any emails "
            + str(
                window.get(
                    "label",
                    "in that review window",
                )
            )
            + "."
        )

        working_conversation.append({
            "role": "assistant",
            "content": answer,
        })

        return (
            answer,
            working_conversation,
            None,
            None,
        )

    items = _build_inbox_triage_items(
        emails
    )

    review_messages = (
        get_isolated_system_context(
            conversation
        )
    )

    review_messages.append({
        "role": "system",
        "content": get_runtime_context(),
    })

    review_messages.append({
        "role": "system",
        "content": (
            "You are performing ONE bounded inbox-attention classification. "
            "The JSON data below is authoritative Gmail summary evidence.\n\n"

            "Categories:\n"
            "ACTION = the summary shows Oliver genuinely needs to reply, pay, "
            "submit, fix, confirm, attend, investigate, verify, or make a decision.\n"
            "FYI = useful information worth knowing, but no action is apparent.\n"
            "IGNORE = ordinary marketing, promotions, newsletters, surveys, "
            "recommendation blasts, sales, or low-priority noise.\n\n"

            "Unread status is not importance. A security/account event may be "
            "ACTION when the summary indicates Oliver should verify it.\n\n"

            "Use ONLY sender, subject and snippet. Do not infer body contents. "
            "Do not reason about arrival date/time; timestamps are intentionally "
            "not supplied because they are irrelevant to this classification.\n\n"

            "Return ONLY valid JSON in this exact shape:\n"
            '{"items":[{"index":1,"category":"ACTION"}]}\n'
            "Include every supplied index exactly once. Category must be exactly "
            "ACTION, FYI, or IGNORE. No prose, markdown, reasons, or extra keys.\n\n"

            "CORE-VERIFIED ITEMS:\n"
            + json.dumps(
                items,
                ensure_ascii=False,
            )
        ),
    })

    categories = None

    for attempt in range(
        2
    ):
        response = client.chat(
            model=get_local_model_name(),
            messages=review_messages,
            think=False,
        )

        content = str(
            response.message.content
            or ""
        ).strip()

        categories = (
            _parse_inbox_triage_classification(
                content=content,
                expected_count=len(
                    items
                ),
            )
        )

        if categories is not None:
            break

        if attempt == 0:
            print(
                "[Core] Invalid inbox classification rejected; retrying once."
            )

            review_messages.append({
                "role": "system",
                "content": (
                    "Your previous output was invalid. Return ONLY the required "
                    "JSON classification object. Include every item exactly once."
                ),
            })

    if categories is None:
        answer = (
            "I retrieved the inbox summaries, but the local model failed to "
            "return a valid classification twice. I rejected the malformed output."
        )

    else:
        answer = (
            _format_inbox_triage_answer(
                items=items,
                categories=categories,
                window_label=str(
                    window.get(
                        "label",
                        "in that review window",
                    )
                ),
            )
        )

    working_conversation.append({
        "role": "assistant",
        "content": answer,
    })

    return (
        answer,
        working_conversation,
        None,
        None,
    )


# --------------------------------------------------
# Media evidence synthesis
# --------------------------------------------------

def build_spoiler_safe_media_evidence(
    client,
    user_input,
    spoiler_context,
):
    """
    Perform bounded public research and return Core's direct source packet.

    Phase 10.7.2 removes the old LLM evidence-synthesis hop. Core already
    possesses query-focused webpage extracts with provenance, so asking Qwen
    to rewrite those sources before answer generation can only lose or alter
    information. The answer model and verifier now receive the same compact
    source packet.

    `client` remains in the signature for compatibility with the existing
    provider call site; this function deliberately does not call it.
    """

    research_result = gather_media_research(
        user_input=user_input,
        spoiler_context=spoiler_context,
        max_reads=2,
    )

    print(
        "[Research] Search results: "
        + str(
            research_result.get(
                "search_result_count",
                0,
            )
        )
        + "; readable sources: "
        + str(
            research_result.get(
                "readable_source_count",
                0,
            )
        )
        + "."
    )

    read_attempt_count = int(
        research_result.get(
            "read_attempt_count",
            0,
        )
        or 0
    )

    readable_source_count = int(
        research_result.get(
            "readable_source_count",
            0,
        )
        or 0
    )

    if read_attempt_count > readable_source_count:
        print(
            "[Research] Page reads attempted: "
            + str(
                read_attempt_count
            )
            + " to obtain "
            + str(
                readable_source_count
            )
            + " readable source(s)."
        )

    skipped_spoiler_heavy = (
        research_result.get(
            "skipped_spoiler_heavy_sources",
            [],
        )
        or []
    )

    requested_medium = research_result.get(
        "requested_medium"
    )

    if requested_medium:
        print(
            "[Research] Requested media boundary: "
            + str(
                requested_medium
            ).replace(
                "_",
                " ",
            )
            + "."
        )

    skipped_medium_mismatch = (
        research_result.get(
            "skipped_medium_mismatch_sources",
            [],
        )
        or []
    )

    if skipped_medium_mismatch:
        print(
            "[Research] Skipped medium-mismatched search results: "
            + str(
                len(
                    skipped_medium_mismatch
                )
            )
            + "."
        )

        for item in skipped_medium_mismatch[
            :3
        ]:
            print(
                "[Research] Skipped medium mismatch: "
                + str(
                    item.get(
                        "title"
                    )
                    or item.get(
                        "url"
                    )
                    or "untitled source"
                )
            )

    if skipped_spoiler_heavy:
        print(
            "[Research] Skipped spoiler-heavy search results: "
            + str(
                len(
                    skipped_spoiler_heavy
                )
            )
            + "."
        )

        for item in skipped_spoiler_heavy[
            :3
        ]:
            print(
                "[Research] Skipped source: "
                + str(
                    item.get(
                        "title"
                    )
                    or item.get(
                        "url"
                    )
                    or "untitled source"
                )
            )

    readable_sources = [
        source
        for source in research_result.get(
            "sources",
            []
        )
        if source.get(
            "read_success"
        )
    ]

    for index, source in enumerate(
        readable_sources,
        start=1,
    ):
        print(
            "[Research] Evidence source S"
            + str(
                index
            )
            + ": "
            + str(
                source.get(
                    "title"
                )
                or source.get(
                    "url"
                )
                or "untitled source"
            )
        )

    if not research_result.get(
        "success"
    ):
        failure_reason = str(
            research_result.get(
                "failure_reason",
                "Public-source retrieval did not produce readable evidence.",
            )
            or "Public-source retrieval did not produce readable evidence."
        ).strip()

        print(
            "[Research] Evidence retrieval insufficient: "
            + failure_reason
        )

        return (
            "CORE MEDIA RESEARCH STATUS:\n"
            "Mairon attempted public-source verification but did not "
            "retrieve enough readable evidence. Do not compensate by "
            "inventing specific lore. If the answer depends on details "
            "you cannot support, say that verification was insufficient.\n"
            "Internal retrieval status: "
            + failure_reason
        )

    return build_internal_research_packet(
        research_result
    )


# --------------------------------------------------
# Ephemeral Core Answer Contracts
# --------------------------------------------------

CORE_ANSWER_CONTRACT_MARKER = "CORE ANSWER CONTRACT:"


def split_static_and_turn_instructions(
    instructions,
):
    """
    main.py passes Mairon's normal static instructions plus an optional
    per-turn Core Answer Contract.

    Provider conversation state persists across turns, so the static
    instructions belong in history while the Answer Contract is ephemeral
    and must be re-applied ONLY to the current turn.
    """

    value = str(
        instructions or ""
    )

    marker_index = value.find(
        CORE_ANSWER_CONTRACT_MARKER
    )

    if marker_index == -1:
        return (
            value.strip(),
            None,
        )

    static_text = value[
        :marker_index
    ].rstrip()

    contract_text = value[
        marker_index:
    ].strip()

    return (
        static_text,
        contract_text,
    )


def strip_ephemeral_core_contracts(
    conversation,
):
    """
    Remove old per-turn contracts before the next generation.

    General tool workflows may temporarily carry a contract in the returned
    provider history. It must never silently become a future-turn rule.
    """

    cleaned = []

    for message in list(
        conversation or []
    ):
        if isinstance(
            message,
            dict,
        ):
            role = message.get(
                "role"
            )

            content = str(
                message.get(
                    "content"
                )
                or ""
            )
        else:
            role = getattr(
                message,
                "role",
                None,
            )

            content = str(
                getattr(
                    message,
                    "content",
                    "",
                )
                or ""
            )

        if (
            role == "system"
            and content.lstrip().startswith(
                CORE_ANSWER_CONTRACT_MARKER
            )
        ):
            continue

        cleaned.append(
            message
        )

    return cleaned



def _core_contract_value(
    core_answer_contract,
    field_name,
):
    """
    Compatibility accessor for older provider helpers.

    Phase 6: field lookup is delegated to the shared structured
    AnswerContractRuntime. This function never parses rendered prose.
    """

    return contract_field_value(
        core_answer_contract,
        field_name,
    )


def _explicit_long_term_recall_request(
    user_input,
):
    """
    Long-term Conversation Journal retrieval is opt-in by wording.

    A time phrase by itself is NOT enough. "I bought this last month" is an
    ordinary statement. Oliver must actually indicate that he wants prior
    conversation recovered.
    """

    text = str(
        user_input
        or ""
    ).lower()

    direct_old_recall_phrases = (
        "previous conversation",
        "previous chat",
        "an older conversation",
        "an old conversation",
        "last time we",
        "we talked about before",
        "we spoke about before",
        "you told me before",
        "you said before",
    )

    explicit_discussion_recall_phrases = (
        "remember when we talked about",
        "remember when we spoke about",
        "remember our conversation about",
        "remember our chat about",
        "remember that conversation about",
        "remember that chat about",
    )

    if any(
        phrase in text
        for phrase in (
            direct_old_recall_phrases
            + explicit_discussion_recall_phrases
        )
    ):
        return True

    recall_language = (
        "do you remember",
        "remember when",
        "what did i say",
        "what did you say",
        "what did i tell you",
        "what did you tell me",
    )

    older_time_anchor = (
        "months ago",
        "weeks ago",
        "last month",
        "last year",
        "earlier this year",
        "a while ago",
    )

    return (
        any(
            marker in text
            for marker in recall_language
        )
        and any(
            marker in text
            for marker in older_time_anchor
        )
    )


def should_retrieve_past_context_for_turn(
    user_input,
    core_answer_contract,
):
    """
    Phase 6.5 retrieval policy:

    The live model history is already available for ordinary continuity.
    The long-term semantic Conversation Journal is therefore used only when
    Oliver explicitly asks to revive older history.

    This prevents unrelated historical material from contaminating:
    - personal updates;
    - banter;
    - corrections;
    - ordinary factual questions;
    - immediate "what did I say?" recall.
    """

    intent = _core_contract_value(
        core_answer_contract,
        "Intent",
    )

    if intent == "conversation_recall":
        return False

    return _explicit_long_term_recall_request(
        user_input
    )


def build_live_conversation_recall_context(
    conversation,
    max_user_messages=12,
):
    """
    Build an authoritative USER-ONLY record for immediate conversation recall.

    Prior assistant messages are deliberately excluded. They prove what Mairon
    said, not what Oliver actually said or what is true.

    User messages remain chronological so later explicit corrections can
    supersede earlier wording.
    """

    collected = []

    for message in reversed(
        list(
            conversation
            or []
        )
    ):
        role = get_message_role(
            message
        )

        if role != "user":
            continue

        content = get_message_content(
            message
        ).strip()

        if not content:
            continue

        collected.append(
            content
        )

        if len(
            collected
        ) >= max_user_messages:
            break

    collected.reverse()

    if not collected:
        return (
            "CORE LIVE CONVERSATION RECALL:\n"
            "- No prior user-authored messages are available in this live session.\n"
            "- If Oliver asks what he said, state that the live record does not contain it."
        )

    lines = [
        "CORE LIVE CONVERSATION RECALL:",
        "- The entries below are the authoritative recent things Oliver himself said.",
        "- Prior Mairon/assistant text is intentionally excluded and is not evidence.",
        "- Answer recall questions from this record only.",
        "- If a later Oliver message explicitly corrects an earlier Oliver message, "
        "the later correction supersedes the earlier detail.",
        "- Do not use web research, media research, model memory, or unrelated journal history.",
        "",
        "OLIVER'S LIVE USER MESSAGES (oldest to newest):",
    ]

    for index, content in enumerate(
        collected,
        start=1,
    ):
        lines.append(
            f"{index}. {content}"
        )

    return "\n".join(
        lines
    )


def _count_cjk_characters(
    text,
):
    """
    Count Chinese/Japanese/Korean-script characters conservatively.
    """

    count = 0

    for char in str(
        text or ""
    ):
        code = ord(
            char
        )

        if (
            0x3400 <= code <= 0x4DBF
            or 0x4E00 <= code <= 0x9FFF
            or 0x3040 <= code <= 0x30FF
            or 0xAC00 <= code <= 0xD7AF
        ):
            count += 1

    return count


def build_core_micro_act_instruction(
    core_answer_contract,
    conversation=None,
    retry=False,
    user_input=None,
):
    """
    Build a generation-time instruction for tiny conversational acts such as
    share_context and acknowledge.

    The grounding verifier remains authoritative. This helper exists to stop
    Qwen from needlessly generating plausible external facts that Core then
    has to reject.

    Retry wording deliberately does NOT echo the rejected factual claims.
    Repeating a bad premise inside the retry prompt can anchor the model on it
    and cause a paraphrased version of the same hallucination.
    """

    intent = _core_contract_value(
        core_answer_contract,
        "Intent",
    )

    if intent not in {
        "share_context",
        "acknowledge",
        "casual_conversation",
        "self_correction",
    }:
        return None

    prior_user_context = (
        build_micro_act_prior_user_context(
            user_input=user_input,
            intent=intent,
            conversation=conversation,
        )
        if user_input is not None
        else build_recent_user_grounding_context(
            conversation
        )
    )

    lines = [
        "CORE SOCIAL MICRO-ACT MODE:",
        "- Respond as Mairon in one or two short natural sentences.",
        "- React to Oliver's current message and then stop.",
        "- Do not ask a question.",
        "- Do not offer another task or use service-assistant language.",
        "- For any LITERAL statement about reality, use only a direct paraphrase "
        "or trivial implication of Oliver's current message or the USER-provided "
        "context below.",
        "- SOURCE-LOCK concrete details. Do not introduce a plausible physical object, "
        "possession, habit, substance, surrounding, activity, bodily state, or observed "
        "scene detail unless Oliver supplied it. If Oliver mentioned a desk, you may joke "
        "about THE DESK; you may not spawn coffee cups, sandwiches, receipts, clutter, "
        "caffeine, or other realistic scene details merely to decorate the joke.",
        "- An absurd action does not erase a plausible premise. For example, 'the coffee "
        "cups are plotting a rebellion' still assumes coffee cups exist; that premise "
        "requires Oliver to have mentioned coffee cups.",
        "- Never claim you personally saw, heard, watched, or physically observed Oliver "
        "or his surroundings unless Core supplied actual sensor/image evidence for this "
        "turn. Ordinary text conversation does not grant visual or audio perception.",
        "- Previous assistant/Mairon statements are conversational context only; "
        "they are NOT factual evidence.",
        "- Do not add plausible external details about products, geography, travel "
        "routes, climate/weather, traffic, clothing, markets/shopping, tourist "
        "activities, manufacturing, specifications, performance, history, media "
        "canon, or what supposedly happened off-screen.",
        "- For travel updates specifically: mentioning a destination/month does NOT "
        "license you to invent traffic, weather, clothing, transport, attractions, "
        "markets, bargaining, food, or itinerary details.",
        "- If you want personality, prefer obviously non-literal humour attached to "
        "something Oliver actually mentioned. Example shapes: the shoes escaping "
        "parcel purgatory, the destination being warned, or the shoes developing an "
        "ego. Do NOT copy these examples mechanically.",
        "- Sarcasm, teasing, absurd hyperbole, anthropomorphism, and obviously "
        "non-literal jokes are welcome. A joke does not need to be literally true "
        "when a normal reader would clearly recognise it as a joke.",
        "- If the only way to sound interesting is to invent a plausible fact, "
        "do not invent it. Use personality instead.",
    ]

    if intent == "casual_conversation" and re.fullmatch(r"[^\W\d_]{1,32}[.!]*", str(user_input or "").strip()):
        lines.append(
            "- This is a single-token social address, not a new task. Give a brief companion "
            "acknowledgement within 24 words; do not invent an activity, observation, history or monologue."
        )

    if intent == "self_correction":
        lines.extend([
            "- Oliver is correcting his OWN earlier wording, not accusing Mairon of an error.",
            "- Briefly accept the revised detail. The latest Oliver correction supersedes "
            "the earlier conflicting Oliver detail.",
            "- Do not argue, fact-check him, or describe this as a verification dispute.",
        ])

    if intent == "casual_conversation":
        lines.extend([
            "- This is ordinary live banter. You may tease or joke, but keep factual "
            "premises anchored to what Oliver actually said in the live conversation.",
            "- Do not treat an earlier Mairon joke/invention as a real fact merely because "
            "it appears in the visible chat history.",
        ])

    if retry:
        lines.extend([
            "- Produce an alternate fresh reply to Oliver's CURRENT message.",
            "- Stay completely in-character. Do not discuss instructions, rules, "
            "drafts, rejection, validation, truthfulness, lying, factuality, or "
            "why a prior response was unsuitable.",
            "- Do not negate or argue with an imaginary accusation from Oliver.",
            "- Prefer a dry/sarcastic reaction or clearly absurd joke over factual "
            "embellishment.",
            "- Keep concrete nouns/details source-locked on retry too. Do not replace one "
            "rejected invention with a new prop, habit, substance, bodily state, scene "
            "detail, travel detail, or other plausible premise.",
        ])

    if prior_user_context:
        lines.extend([
            "",
            prior_user_context,
        ])

    return "\n".join(
        lines
    )


def repair_core_restricted_draft(
    response_text,
    core_answer_contract,
):
    """
    Deterministically remove forbidden conversational tails from
    Core-restricted micro-acts before rejecting the entire draft.

    This is intentionally conservative:
    - only acts when Core explicitly forbids follow-up questions;
    - removes whole question/service-offer sentences;
    - never invents replacement wording;
    - if nothing useful remains, the normal retry path handles it.
    """

    if not core_answer_contract:
        return str(
            response_text or ""
        ).strip()

    text = str(
        response_text or ""
    ).strip()

    if not text:
        return text

    follow_up_allowed = _core_contract_value(
        core_answer_contract,
        "Follow-up question allowed",
    )

    if (
        str(
            follow_up_allowed or ""
        ).strip().lower()
        != "false"
    ):
        return text

    generic_offer_markers = (
        "let me know if",
        "if you need anything",
        "if you need help",
        "i'll be here",
        "i will be here",
        "want me to",
        "would you like me to",
        "should i ",
        "shall i ",
    )

    # Split conservatively on normal sentence boundaries. If a sentence
    # contains a question mark or a generic service offer, drop that whole
    # sentence rather than trying to rewrite its meaning.
    sentences = re.split(
        r"(?<=[.!?])\s+",
        text,
    )

    kept = []

    for sentence in sentences:
        candidate = sentence.strip()

        if not candidate:
            continue

        lowered = candidate.lower()

        if "?" in candidate:
            continue

        if any(
            marker in lowered
            for marker in generic_offer_markers
        ):
            continue

        kept.append(
            candidate
        )

    repaired = " ".join(
        kept
    ).strip()

    return repaired


def build_substantive_opinion_fallback(
    user_input,
    spoiler_context,
    media_domain_active,
    conversation=None,
):
    """Return a useful bounded opinion when every generated draft was rejected.

    Initial opinion requests must never collapse to the generic social fallback
    ("Got it."). When an explicit media spoiler ceiling is active, reuse the
    existing craft-level spoiler-safe fallback; otherwise keep the take modest
    and avoid inventing factual support.
    """
    if media_domain_active:
        media_fallback = build_spoiler_safe_discussion_fallback(
            user_input,
            spoiler_context,
        )
        if media_fallback:
            return media_fallback

    value = re.sub(r"\s+", " ", str(user_input or "").strip())

    # Contextual self-evaluation is allowed to reason over development changes
    # Oliver explicitly supplied in the live conversation. Do not collapse a
    # question like "reckon you're finally becoming useful?" into generic
    # epistemic refusal when the immediately preceding user context names a
    # concrete capability improvement.
    if re.search(
        r"\b(?:reckon|think)\b[^?]{0,45}\b(?:you(?:'re| are)|you)\b"
        r"[^?]{0,55}\b(?:useful|better|improving|improved|competent|ready|solid)\b",
        value,
        flags=re.IGNORECASE,
    ):
        recent_user_context = str(
            build_recent_user_grounding_context(
                conversation,
                max_user_messages=4,
            )
            or ""
        )
        if re.search(
            r"\b(?:added|built|implemented|fixed|improved|introduced|enabled)\b"
            r"[^.\n]{0,120}\b(?:diagnostics?|routing|metadata|visibility|logging|trace|"
            r"tooling|feature|capability)\b|"
            r"\bdeveloper\s+diagnostics?\b|"
            r"\brouting\s+and\s+model\s+metadata\b",
            recent_user_context,
            flags=re.IGNORECASE,
        ):
            return (
                "Yeah, more useful in the concrete sense you just gave me: the new diagnostics "
                "give you visibility into my routing and model metadata instead of making you guess. "
                "That doesn't prove every answer is good, but it is a real capability improvement."
            )

    # Abstract user-authored comparisons are safe to engage directly. The
    # fallback should not pretend it needs external evidence for a proposition
    # that is itself subjective reasoning supplied by Oliver.
    comparative = re.search(
        r"^\s*(?:i\s+think|imo|in\s+my\s+opinion)\s+"
        r"(?P<a>.+?)\s+can\s+be\s+better\s+than\s+(?P<b>.+?)\s+if\s+(?P<c>.+?)(?:[?.!]|$)",
        value,
        flags=re.IGNORECASE,
    )
    if comparative:
        left = re.sub(r"\s+", " ", comparative.group("a").strip())
        right = re.sub(r"\s+", " ", comparative.group("b").strip())
        condition = re.sub(r"\s+", " ", comparative.group("c").strip())
        return (
            "Yeah, that distinction makes sense to me. "
            + left.capitalize()
            + " isn't automatically worse than "
            + right
            + "; the important part is whether "
            + condition
            + ". If that condition is doing real work, the slower or less immediate option can absolutely be the better one."
        )

    explicit_unknown_subject = re.search(
        r"\bwhat\s+do\s+you\s+(?:actually\s+)?think\s+(?:of|about)\s+(?P<subject>.+?)(?:[?.!]|$)",
        value,
        flags=re.IGNORECASE,
    )
    if explicit_unknown_subject:
        subject = str(explicit_unknown_subject.group("subject") or "").strip()
        subject = re.sub(r"\s*(?:dont|don't|do not)\s+just\s+agree\s+with\s+me.*$", "", subject, flags=re.IGNORECASE).strip()
        if subject:
            return (
                "I don't know enough about " + subject +
                " to give you a real take without making details up, and I won't pretend I've read it."
            )

    return (
        "I don't have enough grounded detail to give you a confident take on that without inventing support. "
        "I'd rather be explicit about that than fake certainty."
    )


def find_core_micro_act_relevance_violations(
    response_text,
    user_input,
    core_answer_contract,
):
    """
    High-confidence deterministic relevance guard for tiny social turns.

    Semantic relevance is NOT a lexical-overlap problem. A grounded paraphrase
    such as "disaster zone" may be a perfectly natural response to Oliver
    saying his desk was "getting ridiculous" even though no meaningful token is
    shared.

    This cheap guard therefore catches only obvious validator/meta leakage.
    The existing semantic Core verifier performs the real relevance judgment
    in the same model call it already uses for grounding.
    """

    intent = _core_contract_value(
        core_answer_contract,
        "Intent",
    )

    if intent not in {
        "share_context",
        "acknowledge",
        "casual_conversation",
        "self_correction",
        "share_opinion",
    }:
        return []

    response = str(
        response_text
        or ""
    ).strip()

    user_text = str(
        user_input
        or ""
    ).strip()

    if not response:
        return [
            "Core social micro-act produced an empty response"
        ]

    lowered = response.lower()
    user_lowered = user_text.lower()

    violations = []

    if (
        intent == "share_opinion"
        and re.search(
            r"\b(?:thoughts?|what\s+do\s+you\s+think|what(?:'s|\s+is)\s+your\s+(?:take|view|opinion)|"
            r"agree\s+or\s+disagree|do\s+you\s+agree)\b",
            user_lowered,
            flags=re.IGNORECASE,
        )
    ):
        compact = re.sub(r"[^a-z0-9]+", " ", lowered).strip()
        generic_acknowledgements = {
            "got it",
            "noted",
            "understood",
            "okay",
            "ok",
            "right got you",
            "fair",
            "fair enough",
        }
        if compact in generic_acknowledgements or len(response) < 25:
            violations.append(
                "explicit opinion/thoughts request received only a bare acknowledgement instead of a substantive response"
            )


    meta_defensive_markers = (
        "i'm not denying",
        "i am not denying",
        "if you're implying",
        "if you are implying",
        "if you're accusing",
        "if you are accusing",
        "i'm lying",
        "i am lying",
        "supposedly said",
        "what exactly i said",
        "what exactly i supposedly",
        "being factual",
        "i was being factual",
        "i'm being factual",
        "i am being factual",
        "i never said",
        "i didn't say",
        "i did not say",
        "that's not what i said",
        "that is not what i said",
        "my previous response",
        "previous draft",
        "rejected draft",
        "response guardrail",
        "answer contract",
        "validation",
    )

    user_is_actually_correcting = any(
        marker in user_lowered
        for marker in (
            "you're wrong",
            "you are wrong",
            "that's wrong",
            "that is wrong",
            "you said",
            "you just said",
            "i never asked",
            "i didn't ask",
            "i did not ask",
            "where are you getting",
            "where did you get",
        )
    )

    if (
        not user_is_actually_correcting
        and any(
            marker in lowered
            for marker in meta_defensive_markers
        )
    ):
        violations.append(
            (
                "Core social micro-act responded to an imaginary "
                "accusation/validator instead of Oliver's current message"
            )
        )

    if (
        re.search(r"\bjust\s+wanted\s+to\s+(?:tell|share)\b", user_lowered)
        and re.fullmatch(
            r"(?:noted|got\s+it|understood|okay|ok|right|fair)(?:,?\s+oliver)?[.!]*",
            lowered,
            flags=re.IGNORECASE,
        )
    ):
        violations.append(
            "Core social micro-act collapsed an explicit sharing moment into a generic acknowledgement"
        )

    return violations



def _sentence_contains_unattributed_direct_recommendation(
    sentence,
):
    """
    Detect direct advice from Mairon while avoiding source-attributed advice.

    When Core forbids recommendations, Mairon may still REPORT that an
    authoritative source told Oliver to do something:

        "The email says you should verify your account."

    That is source content, not Mairon's own recommendation.

    By contrast:

        "You should probably click the link."
        "It's not urgent, but you should check it anyway."

    are Mairon recommendations and violate the structured Answer Contract.
    """

    text = re.sub(
        r"\s+",
        " ",
        str(
            sentence
            or ""
        ).strip(),
    )

    if not text:
        return False

    # Markdown emphasis must not be able to bypass the policy check:
    #   "you *should* check" == "you should check"
    text = re.sub(
        r"[*_~`]+",
        "",
        text,
    )

    lowered = text.lower()

    recommendation_patterns = (
        r"(?:^|[,;:]\s*|\bbut\s+|\bso\s+|\bthough\s+|\balthough\s+|\bhowever\s+)"
        r"you\s+(?:really\s+|probably\s+|definitely\s+)?should\b",

        r"(?:^|[,;:]\s*|\bbut\s+|\bso\s+)"
        r"you(?:'d|\s+would)\s+be\s+better\s+off\b",

        r"(?:^|[,;:]\s*)"
        r"(?:i\s+recommend|i(?:'d|\s+would)\s+recommend|"
        r"i\s+suggest|i(?:'d|\s+would)\s+suggest)\b",

        r"^\s*(?:probably\s+)?(?:best|better)\s+to\b",

        r"^\s*(?:you\s+may\s+want\s+to|you\s+might\s+want\s+to)\b",

        r"^\s*(?:consider|make\s+sure|go\s+ahead\s+and)\b",

        # Bare imperative advice. These are general assistant-action verbs,
        # not Gmail/domain-specific terms. They catch constructions such as:
        #   "Read the policy page or ignore it."
        #   "Check the settings before Sunday."
        #
        # The prefix allowance covers a sentence fragment after a dash/colon
        # while source-attribution checks below still permit:
        #   "The email says: review the changes."
        r"(?:^|[-–—:;]\s*)"
        r"(?:read|check|review|click|open|ignore|reply|respond|send|pay|"
        r"submit|confirm|verify|change|update|contact|call|wait|keep|"
        r"delete|archive|save|download|visit|follow|use)\b",
    )

    match = None

    for pattern in recommendation_patterns:
        match = re.search(
            pattern,
            lowered,
            flags=re.IGNORECASE,
        )

        if match:
            break

    if not match:
        return False

    prefix = lowered[
        :match.start()
    ]

    # Reported source instructions are allowed. The recommendation belongs to
    # the source, not to Mairon.
    source_attribution_markers = (
        "the email says",
        "the email said",
        "the message says",
        "the message said",
        "it says",
        "it said",
        "paypal says",
        "paypal said",
        "they say",
        "they said",
        "the sender says",
        "the sender said",
        "asks you to",
        "asked you to",
        "tells you to",
        "told you to",
        "requires you to",
        "required you to",
        "instructs you to",
        "instructed you to",
        "the email:",
        "the message:",
        "the sender:",
    )

    if any(
        marker in prefix
        for marker in source_attribution_markers
    ):
        return False

    return True


def find_forbidden_recommendation_violations(
    response_text,
    core_answer_contract,
):
    """
    Enforce the structured `Recommendations allowed` permission.

    This is intentionally domain-independent. A Core contract that says
    recommendations are forbidden must not rely on the model merely noticing
    prose instructions inside the rendered contract.
    """

    if not core_answer_contract:
        return []

    allowed = _core_contract_value(
        core_answer_contract,
        "Recommendations allowed",
    )

    if (
        str(
            allowed
            or ""
        ).strip().lower()
        != "false"
    ):
        return []

    text = str(
        response_text
        or ""
    ).strip()

    if not text:
        return []

    # Split on normal sentence boundaries and also treat list bullets/newlines
    # as independent advice units.
    units = []

    for line in text.splitlines():
        cleaned = re.sub(
            r"^\s*(?:[-*•]|\d+[.)])\s*",
            "",
            line,
        ).strip()

        if not cleaned:
            continue

        units.extend(
            re.split(
                r"(?<=[.!?])\s+",
                cleaned,
            )
        )

    for unit in units:
        if _sentence_contains_unattributed_direct_recommendation(
            unit
        ):
            return [
                "current Core contract forbids unsolicited recommendations"
            ]

    return []


def _email_read_verified_evidence_text(
    core_answer_contract,
):
    runtime = coerce_answer_contract_runtime(
        core_answer_contract
    )

    if runtime is None:
        return ""

    return "\n".join(
        str(
            claim
            or ""
        )
        for claim in (
            runtime.verified_evidence_claims
            or ()
        )
        if str(
            claim
            or ""
        ).strip()
    ).strip()


def find_email_read_contract_violations(
    response_text,
    core_answer_contract,
):
    """
    Extra fail-closed checks for verified Gmail body reads.

    General recommendation detection intentionally stays conservative across
    all domains. Email reads are narrower: unless Core explicitly authorised
    an action assessment, Mairon is reporting source content, not coaching
    Oliver on what he personally should do next.
    """

    if not core_answer_contract:
        return []

    if (
        str(
            _core_contract_value(
                core_answer_contract,
                "Intent",
            )
            or ""
        ).strip().lower()
        != "email_read"
    ):
        return []

    recommendations_allowed = (
        str(
            _core_contract_value(
                core_answer_contract,
                "Recommendations allowed",
            )
            or ""
        ).strip().lower()
        == "true"
    )

    if recommendations_allowed:
        return []

    text = re.sub(
        r"\s+",
        " ",
        str(
            response_text
            or ""
        ).strip(),
    )

    if not text:
        return []

    lowered = text.lower()

    # These constructions are common ways a model smuggles advice into an
    # otherwise factual email summary. Source-attributed wording remains okay.
    advisory_patterns = (
        r"\bdon['’]t\s+forget\b",
        r"\bgo\s+ahead\b",
        r"\byou\s+could\b",
        r"\byou\s+can\b",
        r"\byou\s+might\b",
        r"\byou\s+may\s+want\s+to\b",
        r"\bif\s+you\s+want\s+to\b",
        r"\bwait\s+for\b",
        r"\binstead\s+of\b",
        r"\bbetter\s+off\b",
        r"\bno\s+need\s+to\b",
        r"\btry\s+to\b",
    )

    source_markers = (
        "the email says",
        "the email said",
        "the message says",
        "the message said",
        "it says",
        "it said",
        "the sender says",
        "the sender said",
        "asks you to",
        "asked you to",
        "tells you to",
        "told you to",
        "requires you to",
        "required you to",
        "instructs you to",
        "instructed you to",
    )

    for pattern in advisory_patterns:
        for match in re.finditer(
            pattern,
            lowered,
            flags=re.IGNORECASE,
        ):
            prefix = lowered[
                max(
                    0,
                    match.start()
                    - 90,
                ):
                match.start()
            ]

            if not any(
                marker in prefix
                for marker in source_markers
            ):
                return [
                    "email_read contract forbids Mairon-authored advice"
                ]

    # Unsupported editorial characterisations of a sender are not factual
    # summaries. Permit them only if the exact wording actually exists in the
    # verified message evidence.
    evidence = (
        _email_read_verified_evidence_text(
            core_answer_contract
        ).lower()
    )

    editorial_terms = (
        "spamming",
        "spammed",
        "nagging",
        "nagged",
        "pestering",
        "pestered",
        "bothering",
        "bothered",
    )

    for term in editorial_terms:
        if (
            term in lowered
            and term not in evidence
        ):
            return [
                "email_read contract forbids unsupported sender editorialising"
            ]

    return []


def should_skip_email_read_generation(
    core_answer_contract,
):
    """
    Skip personality generation for clearly long/template-heavy email reads.

    The goal is not to classify the email semantically. Core simply detects
    when the verified evidence is large or structurally newsletter-like enough
    that a deterministic extractive rendering is preferable to waiting on the
    local model.
    """

    if not core_answer_contract:
        return False

    if (
        str(
            _core_contract_value(
                core_answer_contract,
                "Intent",
            )
            or ""
        ).strip().lower()
        != "email_read"
    ):
        return False

    evidence = _email_read_verified_evidence_text(
        core_answer_contract
    )

    if not evidence:
        return False

    lowered = evidence.lower()

    # Large verified bodies are poor candidates for conversational generation
    # on the local 9B model.
    if len(
        evidence
    ) >= 2200:
        return True

    newsletter_markers = (
        "unsubscribe",
        "view in browser",
        "applications close",
        "job recommendations",
        "these employers are hiring",
        "utm_",
        "graduate jobs",
        "salary",
        "/ year",
    )

    marker_hits = sum(
        1
        for marker in newsletter_markers
        if marker in lowered
    )

    return marker_hits >= 2



def build_email_read_verified_fallback(
    core_answer_contract,
):
    """
    Deterministic last-resort rendering of the exact verified Gmail message.

    The fallback is extractive, compact, and source-faithful. It strips
    transport noise such as tracking URLs and decorative separator lines but
    never invents or interprets content.
    """

    evidence = _email_read_verified_evidence_text(
        core_answer_contract
    )

    if not evidence:
        return (
            "I read the selected email, but I couldn't produce a safe summary "
            "from the verified contents."
        )

    marker = "Verified Gmail message contents:"

    cleaned = re.sub(
        r"\s+\[gmail;\s*verified\]\s*$",
        "",
        evidence,
        flags=re.IGNORECASE,
    ).strip()

    if marker.lower() in cleaned.lower():
        marker_index = cleaned.lower().find(
            marker.lower()
        )

        cleaned = cleaned[
            marker_index
            + len(
                marker
            ):
        ].lstrip()

    lines = cleaned.splitlines()

    header_lines = []
    body_lines = []
    in_body = False

    for raw_line in lines:
        line = str(
            raw_line
            or ""
        ).strip()

        if not in_body:
            if line.lower() == "body:":
                in_body = True
                continue

            if (
                line.lower().startswith(
                    "from:"
                )
                or line.lower().startswith(
                    "subject:"
                )
                or line.lower().startswith(
                    "date:"
                )
            ):
                header_lines.append(
                    line
                )

            continue

        if not line:
            continue

        # Drop standalone URLs and parenthesised tracking URLs.
        if re.fullmatch(
            r"\(?\s*https?://\S+\s*\)?",
            line,
            flags=re.IGNORECASE,
        ):
            continue

        # Drop decorative marketing separators.
        if re.fullmatch(
            r"[*=_#~\-.]{5,}",
            line,
        ):
            continue

        # Remove inline parenthesised URLs while preserving visible text.
        line = re.sub(
            r"\s*\(\s*https?://[^)]+\)",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip()

        # Remove bare inline URLs.
        line = re.sub(
            r"https?://\S+",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip()

        if not line:
            continue

        # Collapse repeated whitespace introduced by URL removal.
        line = re.sub(
            r"\s+",
            " ",
            line,
        ).strip()

        if (
            body_lines
            and line == body_lines[
                -1
            ]
        ):
            continue

        body_lines.append(
            line
        )

    # Preserve useful source content while avoiding multi-thousand-character
    # dumps from newsletters/marketing emails.
    body_preview = []
    char_budget = 1600
    used = 0

    for line in body_lines:
        addition = len(
            line
        ) + (
            1
            if body_preview
            else 0
        )

        if (
            body_preview
            and used + addition > char_budget
        ):
            break

        body_preview.append(
            line
        )

        used += addition

        if len(
            body_preview
        ) >= 18:
            break

    rendered_parts = []

    if header_lines:
        rendered_parts.append(
            "\n".join(
                header_lines
            )
        )

    if body_preview:
        rendered_parts.append(
            "Body:\n"
            + "\n".join(
                body_preview
            )
        )

    rendered = "\n\n".join(
        rendered_parts
    ).strip()

    if not rendered:
        return (
            "I read the selected email, but Gmail didn't provide usable "
            "message text for a safe fallback."
        )

    if len(
        body_preview
    ) < len(
        body_lines
    ):
        rendered += (
            "\n\n[Email body preview truncated.]"
        )

    return rendered



def find_core_answer_contract_violations(
    response_text,
    core_answer_contract,
    user_input=None,
):
    """
    Deterministic validation for the parts of the Core contract that can be
    checked cheaply and reliably.

    This is deliberately narrow. Core should not pretend a heuristic can
    prove every semantic property of a response.
    """

    if not core_answer_contract:
        return []

    text = str(
        response_text or ""
    ).strip()

    lowered = text.lower()

    violations = []

    intent = _core_contract_value(
        core_answer_contract,
        "Intent",
    )

    # English remains the default. A tiny foreign-language joke is fine;
    # a sentence/paragraph language switch is not.
    if _count_cjk_characters(
        text
    ) > 12:
        violations.append(
            "switched too much of the response out of English"
        )

    follow_up_allowed = _core_contract_value(
        core_answer_contract,
        "Follow-up question allowed",
    )

    if (
        str(
            follow_up_allowed or ""
        ).strip().lower()
        == "false"
        and "?" in text
    ):
        violations.append(
            "current Core contract forbids a follow-up question"
        )

    generic_offer_markers = (
        "let me know if",
        "if you need anything",
        "if you need help",
        "i'll be here",
        "i will be here",
        "want me to",
        "would you like me to",
        "should i ",
        "shall i ",
    )

    if (
        str(
            follow_up_allowed or ""
        ).strip().lower()
        == "false"
        and any(
            marker in lowered
            for marker in generic_offer_markers
        )
    ):
        violations.append(
            "current Core contract forbids generic follow-up/service language"
        )

    if intent == "casual_conversation" and re.fullmatch(r"[^\W\d_]{1,32}[.!]*", str(user_input or "").strip()):
        if len(text.split()) > 24:
            violations.append("single-token social address became an unrequested monologue")

    if intent == "acknowledge":
        word_count = len(
            text.split()
        )

        if word_count > 24:
            violations.append(
                "simple acknowledgement became too long"
            )

        if "?" in text:
            violations.append(
                "simple acknowledgement added a follow-up question"
            )

        if any(
            marker in lowered
            for marker in generic_offer_markers
        ):
            violations.append(
                "simple acknowledgement added an offer of further help"
            )

        # A thanks response should not suddenly become a mini-report.
        if (
            ":" in text
            and word_count > 12
        ):
            violations.append(
                "simple acknowledgement drifted into unrelated content"
            )

    if intent == "casual_conversation" and len(text.split()) <= 1:
        violations.append(
            "casual conversation response became an empty/one-word acknowledgement"
        )

    runtime = coerce_answer_contract_runtime(core_answer_contract)
    debate_continuation = bool(
        (
            runtime
            and str((runtime.metadata or {}).get("debate_continuation") or "").strip().lower()
            in {"1", "true", "yes"}
        )
        or (
            intent == "share_opinion"
            and looks_like_debate_continuation(user_input)
        )
    )

    if intent == "share_opinion" and debate_continuation:
        acknowledgement_only = lowered.strip(" .!?,") in {
            "got it", "fair", "fair enough", "yeah", "yep", "okay", "ok", "sure"
        }
        if acknowledgement_only or len(text.split()) < 12:
            violations.append(
                "explicit counterargument/debate request was answered with a bare acknowledgement"
            )

    if intent == "share_context":
        if len(
            text.split()
        ) > 90:
            violations.append(
                "declarative-share response became an unsolicited long-form answer"
            )

        recommendation_markers = (
            "you should ",
            "i recommend ",
            "i'd recommend ",
            "i would recommend ",
            "here are ",
            "consider buying",
            "you could buy",
            "best options",
            "budget-friendly",
        )

        if any(
            marker in lowered
            for marker in recommendation_markers
        ):
            violations.append(
                "declarative share was turned into unsolicited recommendations"
            )

    return violations


def _latest_user_authored_message(
    conversation,
):
    """
    Return the most recent prior USER message from provider history.

    At direct-conversation entry the current user message has not yet been
    appended, so this is the immediate antecedent needed for contextual
    research query construction.
    """

    for message in reversed(
        list(
            conversation
            or []
        )
    ):
        if isinstance(
            message,
            dict,
        ):
            role = message.get(
                "role"
            )
            content = message.get(
                "content"
            )
        else:
            role = getattr(
                message,
                "role",
                None,
            )
            content = getattr(
                message,
                "content",
                None,
            )

        if role != "user":
            continue

        value = re.sub(
            r"\s+",
            " ",
            str(
                content
                or ""
            ).strip(),
        )

        if value:
            return value

    return None


def _build_grounded_opinion_instruction():
    return (
        "CORE GROUNDED CONVERSATIONAL OPINION MODE:\n"
        "- Oliver asked for Mairon's judgement about an external/public subject.\n"
        "- Core retrieved public evidence because the live conversation alone did "
        "not establish enough factual substrate for a detailed take.\n"
        "- Use the evidence to understand what actually happened, then answer the "
        "ORIGINAL conversational question naturally.\n"
        "- Do not merely dump a source summary. Form a clear opinion when the "
        "evidence supports one.\n"
        "- Oliver's reaction is evidence of Oliver's reaction only; it does not "
        "prove external events or motives.\n"
        "- Every literal external-world premise must be supported by Core's public "
        "evidence packet. Subjective judgement, humour, and disagreement are allowed "
        "when they add no unsupported factual premise.\n"
        "- If the evidence is too thin, say you do not know enough to give a proper "
        "take rather than bluffing.\n"
        "- Do not mention internal routing, verification, evidence packets, or model "
        "memory unless Oliver explicitly asks."
    )


# --------------------------------------------------
# Background research permission / queue markers
# --------------------------------------------------

PENDING_RESEARCH_PROPOSAL_PREFIX = (
    "MAIRON_PENDING_RESEARCH_PROPOSAL:"
)

RESOLVED_RESEARCH_PROPOSAL_PREFIX = (
    "MAIRON_RESOLVED_RESEARCH_PROPOSAL:"
)


def _research_marker_payload(
    content,
    prefix,
):
    value = str(
        content
        or ""
    )

    if not value.startswith(
        prefix
    ):
        return None

    payload_text = value[
        len(
            prefix
        ):
    ].strip()

    try:
        payload = json.loads(
            payload_text
        )
    except Exception:
        return None

    if not isinstance(
        payload,
        dict,
    ):
        return None

    return payload


def get_pending_research_proposal(
    conversation,
):
    """
    Return the newest unresolved research proposal in THIS conversation.

    Pending permission is deliberately conversation-scoped so a stale proposal
    in another chat cannot make a short "yeah" launch research unexpectedly.
    """

    from core.workflow_continuity import managed, research_proposal
    if managed():
        return research_proposal()
    resolved_ids = set()

    for message in reversed(
        list(
            conversation
            or []
        )
    ):
        if get_message_role(
            message
        ) != "system":
            continue

        content = get_message_content(
            message
        )

        resolved = _research_marker_payload(
            content,
            RESOLVED_RESEARCH_PROPOSAL_PREFIX,
        )

        if resolved:
            resolved_id = str(
                resolved.get(
                    "proposal_id"
                )
                or ""
            ).strip()

            if resolved_id:
                resolved_ids.add(
                    resolved_id
                )

            continue

        pending = _research_marker_payload(
            content,
            PENDING_RESEARCH_PROPOSAL_PREFIX,
        )

        if not pending:
            continue

        proposal_id = str(
            pending.get(
                "proposal_id"
            )
            or ""
        ).strip()

        if (
            proposal_id
            and proposal_id not in resolved_ids
        ):
            return pending

    return None


def _build_research_marker_result(
    *,
    conversation,
    user_input,
    answer,
    marker_prefix=None,
    marker_payload=None,
):
    from core.workflow_continuity import publish_research
    if marker_prefix == PENDING_RESEARCH_PROPOSAL_PREFIX:
        publish_research(marker_payload)
    working_conversation = list(
        conversation
    )

    working_conversation.append({
        "role": "system",
        "content": get_runtime_context(),
    })

    working_conversation.append({
        "role": "user",
        "content": user_input,
    })

    if (
        marker_prefix
        and marker_payload
    ):
        working_conversation.append({
            "role": "system",
            "content": (
                marker_prefix
                + json.dumps(
                    marker_payload,
                    ensure_ascii=False,
                )
            ),
        })

    working_conversation.append({
        "role": "assistant",
        "content": answer,
    })

    return (
        answer,
        working_conversation,
        None,
        None,
    )


def handle_pending_research_permission_reply(
    *,
    user_input,
    conversation,
    pending,
):
    decision = classify_research_permission_reply(
        user_input
    )

    if decision is None:
        return None

    from core.workflow_continuity import consume_research
    workflow_authority = consume_research(pending, decision)
    if workflow_authority is None:
        return _build_research_marker_result(conversation=conversation, user_input=user_input,
            answer="Please restate the public research topic so I can ask for fresh permission.")

    proposal_id = str(
        pending.get(
            "proposal_id"
        )
        or ""
    ).strip()

    if decision == "decline":
        answer = (
            "No worries. I won't queue that research."
        )

        return _build_research_marker_result(
            conversation=conversation,
            user_input=user_input,
            answer=answer,
            marker_prefix=(
                RESOLVED_RESEARCH_PROPOSAL_PREFIX
            ),
            marker_payload={
                "proposal_id": proposal_id,
                "resolution": "declined",
            },
        )

    job = create_research_job(
        workflow_authority=workflow_authority,
        topic=pending.get(
            "topic"
        ),
        goal=pending.get(
            "goal"
        ),
        original_request=pending.get(
            "original_request"
        ),
        source="approved_offer",
        priority=pending.get(
            "priority"
        )
        or "background",
        depth=pending.get(
            "depth"
        )
        or "deep",
        metadata=pending.get(
            "metadata"
        )
        or {},
    )

    ensure_background_research_worker_started()

    answer = (
        build_background_research_queued_text(
            job
        )
    )

    return _build_research_marker_result(
        conversation=conversation,
        user_input=user_input,
        answer=answer,
        marker_prefix=(
            RESOLVED_RESEARCH_PROPOSAL_PREFIX
        ),
        marker_payload={
            "proposal_id": proposal_id,
            "resolution": "approved",
            "research_job_id": job.get(
                "id"
            ),
        },
    )


def handle_explicit_background_research_request(
    *,
    user_input,
    conversation,
):
    request = (
        extract_explicit_background_research_request(
            user_input
        )
    )

    if not request:
        return None

    job = create_research_job(
        topic=request.get(
            "topic"
        ),
        goal=request.get(
            "goal"
        ),
        original_request=request.get(
            "original_request"
        ),
        source=request.get(
            "source"
        )
        or "explicit_request",
        priority=request.get(
            "priority"
        )
        or "background",
        depth=request.get(
            "depth"
        )
        or "deep",
        metadata=request.get(
            "metadata"
        )
        or {},
    )

    ensure_background_research_worker_started()

    answer = (
        build_background_research_queued_text(
            job
        )
    )

    return _build_research_marker_result(
        conversation=conversation,
        user_input=user_input,
        answer=answer,
    )


# --------------------------------------------------
# Personality / direct-conversation workflow
# --------------------------------------------------

MAX_PERSONALITY_DRAFTS = 3


def handle_direct_conversation(
    client,
    user_input,
    conversation,
    allow_cloud_escalation=False,
    core_answer_contract=None,
):
    """
    Tool-free normal conversation with a compact runtime personality
    layer and Core validation.

    Ordinary chat should not expose Gmail, Calendar, routine, web,
    weather, route, alarm, memory, or desktop tools merely because
    Qwen happens to notice a word such as "today".

    The optional cloud-escalation request tool can remain available
    because asking Oliver for permission is not itself external data
    access.
    """

    core_intent = _core_contract_value(
        core_answer_contract,
        "Intent",
    )

    core_epistemic_mode = _core_contract_value(
        core_answer_contract,
        "Epistemic mode",
    )

    core_is_grounded_opinion = (
        core_intent == "share_opinion"
        and core_epistemic_mode
        == "public_source_verified_opinion"
    )

    core_is_consequential_advice = (
        core_intent == "consequential_advice"
        and core_epistemic_mode
        == "public_source_verified_advice"
    )

    consequential_assessment = (
        assess_consequential_advice(
            user_input
        )
        if core_is_consequential_advice
        else None
    )

    consequential_domain = (
        consequential_assessment.domain
        if consequential_assessment
        else None
    )

    core_is_micro_act = (
        core_intent
        in {
            "share_context",
            "acknowledge",
            "casual_conversation",
            "self_correction",
        }
    )

    core_is_live_recall = (
        core_intent
        == "conversation_recall"
    )

    previous_user_for_factual_followup = _latest_user_authored_message(conversation)

    resolved_factual_followup_query = (
        reconstruct_bounded_factual_followup(
            user_input, previous_user_for_factual_followup
        )
        if core_intent == "factual_question"
        else None
    )

    source_provenance_query = (
        source_provenance_research_query(
            user_input, previous_user_for_factual_followup
        )
        if core_intent == "factual_question"
        else None
    )

    core_is_source_provenance_followup = bool(
        resolved_factual_followup_query
        and source_provenance_query
        and is_source_provenance_followup(user_input)
    )

    core_uses_restricted_generation_context = (
        should_use_restricted_generation_context(
            core_intent,
            user_input=user_input,
        )
        # Source restriction is a property of the epistemic route, not
        # the surface wording. Deictic task follow-ups still need isolation
        # from prior assistant text while receiving bounded USER evidence.
        or core_epistemic_mode in {"user_context_reasoning", "private_user_evidence"}
        or core_epistemic_mode in {"insufficient_user_context", "verification_declined"}
        or core_is_grounded_opinion
        or core_is_consequential_advice
    )

    if core_is_consequential_advice:
        # Core owns the seriousness gate. Relationship reciprocity, grievances,
        # callbacks and banter state do not participate in this turn.
        relationship_context = None
        conversation_policy = {}

        print(
            "[Core] Consequential-advice seriousness gate active."
        )

    else:
        relationship_context = (
            prepare_relationship_turn(
                user_input
            )
        )

        conversation_policy = (
            classify_conversation_policy(
                user_input
            )
        )

    spoiler_context = (
        prepare_spoiler_context(
            user_input=user_input,
            conversation=conversation,
        )
    )

    media_domain_active = bool(
        spoiler_context.get(
            "domain_active"
        )
    )

    core_spoiler_response = (
        build_core_spoiler_control_response(
            spoiler_context
        )
        if media_domain_active
        else None
    )

    if core_spoiler_response is not None:
        if spoiler_context.get(
            "progress_updated"
        ):
            profile = spoiler_context.get(
                "profile"
            ) or {}

            title = (
                profile.get(
                    "title"
                )
                or spoiler_context.get(
                    "title"
                )
                or "media"
            )

            print(
                "[Spoilers] Updated local progress profile: "
                + str(
                    title
                )
                + "."
            )

        if spoiler_context.get(
            "must_ask_progress"
        ):
            print(
                "[Spoilers] Progress unknown; Core progress check."
            )

        elif spoiler_context.get(
            "must_complete_progress"
        ):
            print(
                "[Spoilers] Medium known; Core requires exact progress."
            )

        elif spoiler_context.get(
            "must_confirm_latest"
        ):
            print(
                "[Spoilers] Core requires latest-release confirmation."
            )

        elif spoiler_context.get(
            "progress_only_update"
        ):
            print(
                "[Spoilers] Profile update acknowledged by Core."
            )

        working_conversation = list(
            conversation
        )

        working_conversation.append({
            "role": "system",
            "content": get_runtime_context()
        })

        working_conversation.append({
            "role": "user",
            "content": user_input
        })

        working_conversation.append({
            "role": "assistant",
            "content": core_spoiler_response
        })

        if not core_is_consequential_advice:
            record_accepted_relationship_response(
                response_text=core_spoiler_response,
                relationship_context=relationship_context,
            )

        return (
            core_spoiler_response,
            working_conversation,
            None,
            None
        )

    # verification_declined is already a complete Core epistemic decision:
    # Oliver explicitly prohibited the lookup needed to establish an exact or
    # current public fact. Do not spend a model/tool loop trying to improvise
    # wording and then risk an empty-response fallback bypassing that decision.
    if (
        core_intent == "factual_question"
        and core_epistemic_mode == "verification_declined"
    ):
        try:
            final_response_text = build_verification_declined_fallback()
        except Exception:
            final_response_text = None

        publication = publish_limitation_response(
            text=final_response_text,
            contract=core_answer_contract,
            user_input=user_input,
            conversation=conversation,
            path="direct_verification_declined",
        )
        final_response_text = publication.text

        working_conversation = list(conversation)
        working_conversation.append({
            "role": "system",
            "content": get_runtime_context(),
        })
        working_conversation.append({
            "role": "user",
            "content": user_input,
        })
        working_conversation.append({
            "role": "assistant",
            "content": final_response_text,
        })

        if not core_is_consequential_advice:
            record_accepted_relationship_response(
                response_text=final_response_text,
                relationship_context=relationship_context,
            )

        print(
            "[Epistemic] Verification declined by Oliver; Core returned the "
            "deterministic no-browse fallback without model/tool generation."
        )

        return (
            final_response_text,
            working_conversation,
            None,
            None,
        )

    self_correction_context = (
        build_recent_self_correction_text(
            user_input=user_input,
            conversation=conversation,
        )
        if core_intent
        == "self_correction"
        else None
    )

    core_subject_hint = str(
        _core_contract_value(
            core_answer_contract,
            "Subject",
        )
        or ""
    ).strip()

    if (
        not core_subject_hint
        or core_subject_hint.lower()
        == "none"
    ):
        core_subject_hint = None

    # Opinion Ledger subjects are structured dictionaries produced by
    # classify_opinion_subject(). Core may supply a compact pairwise subject
    # label ("A vs B") on a later debate-continuation turn. That label is
    # conversation/persona state only; it does not make prior assistant facts
    # authoritative.
    opinion_subject = (
        classify_opinion_subject(
            user_input=user_input,
            media_title=spoiler_context.get(
                "title"
            ),
            subject_hint=(
                core_subject_hint
                if core_intent == "share_opinion"
                else None
            ),
        )
        if not core_is_consequential_advice
        else None
    )

    # Keep the Core-resolved conversational subject (plain string) separate
    # from Opinion Ledger subjects (structured dictionaries). This explicit
    # initialization preserves the Phase 11.2.3 type-boundary invariant while
    # still allowing Phase 11.4 debate continuation to reuse Core's subject.
    grounded_opinion_subject = None

    if core_is_grounded_opinion:
        grounded_opinion_subject = (
            core_subject_hint
        )

    opinion_entry = (
        get_or_recover_opinion_entry(
            user_input=user_input,
            subject=opinion_subject,
        )
        if opinion_subject
        else None
    )

    opinion_context = (
        build_opinion_context_text(
            opinion_entry
        )
        if opinion_entry
        else None
    )

    contract_runtime = coerce_answer_contract_runtime(core_answer_contract)
    # A USER stance acknowledgement does not establish Mairon's own opinion.
    stance_ownership_frame = build_stance_ownership_frame(
        user_input, core_answer_contract, accepted_opinion_entry=opinion_entry,
    )
    stance_ownership_instruction = render_stance_ownership_instruction(stance_ownership_frame)
    contract_debate_continuation = bool(
        contract_runtime
        and str((contract_runtime.metadata or {}).get("debate_continuation") or "").strip().lower()
        in {"1", "true", "yes"}
    )
    core_is_debate_continuation = bool(
        core_intent == "share_opinion"
        and (
            contract_debate_continuation
            or looks_like_debate_continuation(user_input)
        )
    )

    pairwise_position = (
        str(
            opinion_entry.get(
                "position"
            )
            or "unclear"
        ).strip().lower()
        if opinion_entry
        else None
    )

    background_research_opportunity = (
        build_pairwise_background_research_opportunity(
            opinion_subject=opinion_subject,
            opinion_entry=opinion_entry,
            user_input=user_input,
            intent=core_intent,
        )
        if stance_ownership_frame is None else None
    )

    if background_research_opportunity:
        active_research_job = (
            find_active_research_job(
                background_research_opportunity.get(
                    "topic"
                )
            )
        )

        pending_research_proposal = (
            get_pending_research_proposal(
                conversation
            )
        )

        if (
            active_research_job is None
            and pending_research_proposal is None
        ):
            proposal = {
                **background_research_opportunity,
                "proposal_id": str(
                    uuid.uuid4()
                ),
            }

            answer = (
                build_background_research_offer_text(
                    proposal
                )
            )

            print(
                "[Research] Mairon lacks an established pairwise stance; "
                "requesting permission for background research."
            )

            return _build_research_marker_result(
                conversation=conversation,
                user_input=user_input,
                answer=answer,
                marker_prefix=(
                    PENDING_RESEARCH_PROPOSAL_PREFIX
                ),
                marker_payload=proposal,
            )

    # Dialogue state describes a prior stance only. It does not promote the
    # factual content of a prior assistant answer into evidence.
    reasoning_trust_frame = build_reasoning_trust_frame(
        user_input=user_input,
        conversation=conversation,
        core_answer_contract=core_answer_contract,
        opinion_subject=opinion_subject,
        opinion_entry=opinion_entry,
    )
    reasoning_trust_instruction = render_reasoning_trust_instruction(reasoning_trust_frame)

    pairwise_opinion_instruction = (
        build_pairwise_semantic_instruction(
            opinion_subject,
            debate_continuation=(
                core_is_debate_continuation
            ),
            position=pairwise_position,
            established_stance_state=getattr(reasoning_trust_frame, "stance_state", None),
            stance_basis_added=bool(getattr(reasoning_trust_frame, "stance_basis_added", False)),
        )
        if opinion_subject and stance_ownership_frame is None
        else None
    )

    if opinion_entry:
        print(
            "[Opinion] Established Mairon stance loaded: "
            + str(
                opinion_entry.get(
                    "label"
                )
            )
            + "."
        )

    if pairwise_opinion_instruction:
        if core_is_debate_continuation:
            print(
                "[Opinion] Active pairwise debate continuation loaded."
            )

        else:
            print(
                "[Opinion] Pairwise comparison semantics resolved by Core."
            )

    research_evidence = None

    factual_epistemic_mode = (
        core_epistemic_mode
    )

    if (
        core_intent == "factual_question"
        and factual_epistemic_mode == "stable_model_knowledge"
    ):
        print(
            "[Epistemic] Stable general knowledge; local model knowledge permitted."
        )

    if (
        media_domain_active
        and should_research_media_turn(
            user_input=user_input,
            conversation_policy=conversation_policy,
            spoiler_context=spoiler_context,
        )
    ):
        title = (
            spoiler_context.get(
                "title"
            )
            or "media topic"
        )

        print(
            "[Research] Verifying media claims for "
            + str(
                title
            )
            + "."
        )

        research_evidence = (
            build_spoiler_safe_media_evidence(
                client=client,
                user_input=user_input,
                spoiler_context=spoiler_context,
            )
        )

    public_factual_evidence = None
    public_factual_research_success = False
    public_readable_sources = []

    public_research_requested = (
        (
            core_intent == "factual_question"
            and factual_epistemic_mode
            == "public_source_verified"
        )
        or core_is_grounded_opinion
        or core_is_consequential_advice
    )

    if (
        public_research_requested
        and not research_evidence
    ):
        if core_is_consequential_advice:
            print(
                "[Research] Grounding consequential advice from public sources."
            )

            public_research_input = (
                build_consequential_research_query(
                    user_input
                )
            )

        elif core_is_grounded_opinion:
            print(
                "[Research] Grounding conversational opinion from public sources."
            )

            public_research_input = (
                build_contextual_opinion_research_query(
                    user_input=user_input,
                    previous_user_text=(
                        _latest_user_authored_message(
                            conversation
                        )
                    ),
                    subject=grounded_opinion_subject,
                )
            )

        else:
            print(
                "[Research] Core requires public verification for this factual question."
            )

            public_research_input = (
                source_provenance_query
                or resolved_factual_followup_query
                or user_input
            )

        public_research_result = (
            gather_public_factual_research(
                user_input=public_research_input,
                max_reads=(
                    3
                    if core_is_consequential_advice
                    else 2
                ),
                # Foreground answers must preserve hard referents in Oliver's
                # actual query. A readable page about the same broad topic is
                # not enough when it fails to resolve an explicit date or
                # similarly deterministic query constraint.
                require_query_resolution=True,
                require_quality_evidence=True,
            )
        )

        print(
            "[Research] Query: "
            + repr(
                public_research_result.get(
                    "query",
                    "",
                )
            )
        )

        print(
            "[Research] Search results: "
            + str(
                public_research_result.get(
                    "search_result_count",
                    0,
                )
            )
            + "; readable sources: "
            + str(
                public_research_result.get(
                    "readable_source_count",
                    0,
                )
            )
            + "."
        )

        public_read_attempts = int(
            public_research_result.get(
                "read_attempt_count",
                0,
            )
            or 0
        )

        public_readable_count = int(
            public_research_result.get(
                "readable_source_count",
                0,
            )
            or 0
        )

        if public_read_attempts > public_readable_count:
            print(
                "[Research] Page reads attempted: "
                + str(public_read_attempts)
                + " to obtain "
                + str(public_readable_count)
                + " readable source(s)."
            )

        public_readable_sources = [
            source
            for source in public_research_result.get(
                "sources",
                []
            )
            if (
                source.get("read_success")
                and source.get("accepted_as_evidence") is not False
                and source.get("relevance_status") != "rejected"
            )
        ]

        for index, source in enumerate(
            public_readable_sources,
            start=1,
        ):
            print(
                "[Research] Evidence source S"
                + str(index)
                + ": "
                + str(
                    source.get("title")
                    or source.get("url")
                    or "untitled source"
                )
            )

        public_factual_research_success = bool(
            public_research_result.get("success")
        )

        if not public_factual_research_success:
            print(
                "[Research] Evidence retrieval insufficient: "
                + str(
                    public_research_result.get(
                        "failure_reason",
                        "Public-source retrieval did not produce readable evidence.",
                    )
                    or "Public-source retrieval did not produce readable evidence."
                )
            )

        public_factual_evidence = (
            build_internal_public_factual_packet(
                public_research_result,
                include_read_provenance=(
                    core_intent == "factual_question"
                    and factual_epistemic_mode == "public_source_verified"
                    and _core_contract_value(core_answer_contract, "Factual authority") == "public_web"
                    and not research_evidence
                    and not media_domain_active
                    and not core_is_grounded_opinion
                    and not core_is_consequential_advice
                ),
            )
        )

        # Exact identification is safer and more useful when accepted source
        # metadata already resolves the requested identity unambiguously.
        # In that case Core owns the narrow extractive answer instead of asking
        # Qwen to reinterpret a title/date and potentially invent exclusions or
        # a different episode number.
        supported_exact_lookup = None
        if (
            public_factual_research_success
            and core_intent == "factual_question"
            and not core_is_source_provenance_followup
        ):
            # Prefer Core's still-structured research result. The rendered
            # evidence packet is intentionally a text envelope for model
            # isolation, and deterministic identity extraction should not
            # depend on reparsing that transport representation.
            supported_exact_lookup = (
                build_supported_current_lookup_fallback(
                    public_research_result,
                    user_input,
                )
                or build_supported_current_lookup_fallback(
                    public_factual_evidence,
                    user_input,
                )
            )
        if supported_exact_lookup is not None:
            final_response_text = supported_exact_lookup
            working_conversation = list(conversation)
            working_conversation.append({
                "role": "system",
                "content": get_runtime_context(),
            })
            working_conversation.append({
                "role": "user",
                "content": user_input,
            })
            working_conversation.append({
                "role": "assistant",
                "content": final_response_text,
            })
            print(
                "[Research] Accepted evidence uniquely resolved the requested "
                "media identity; Core returned an extractive answer without model generation."
            )
            return (
                final_response_text,
                working_conversation,
                None,
                None,
            )

        # Required public-source lanes may not fall back to model memory when
        # Core retrieved zero accepted evidence. Returning a deterministic
        # calibrated response here prevents an empty evidence packet from being
        # followed by confident current-world claims.
        if not public_factual_research_success:
            if core_is_consequential_advice:
                final_response_text = build_failed_public_advice_fallback(
                    domain=consequential_domain,
                    user_input=user_input,
                )
            elif core_is_grounded_opinion:
                final_response_text = build_failed_public_opinion_fallback()
            else:
                stable_public_fallback = build_stable_model_knowledge_fallback(
                    user_input=user_input,
                    conversation=conversation,
                )
                if stable_public_fallback is None:
                    try:
                        final_response_text = build_failed_public_factual_fallback()
                    except Exception:
                        final_response_text = None
                    publication = publish_limitation_response(
                        text=final_response_text,
                        contract=core_answer_contract,
                        user_input=user_input,
                        conversation=conversation,
                        path="direct_public_evidence_unavailable",
                        failure_reason=public_research_result.get("failure_reason"),
                        research_result=public_research_result,
                    )
                    final_response_text = publication.text
                else:
                    final_response_text = stable_public_fallback

            working_conversation = list(conversation)
            working_conversation.append({
                "role": "system",
                "content": get_runtime_context(),
            })
            working_conversation.append({
                "role": "user",
                "content": user_input,
            })
            working_conversation.append({
                "role": "assistant",
                "content": final_response_text,
            })

            if not core_is_consequential_advice:
                record_accepted_relationship_response(
                    response_text=final_response_text,
                    relationship_context=relationship_context,
                )

            print(
                "[Research] Required public evidence unavailable; Core returned "
                "a deterministic fail-closed response without model generation."
            )

            return (
                final_response_text,
                working_conversation,
                None,
                None,
            )

    grounded_research_evidence = (
        research_evidence
        or public_factual_evidence
    )

    # This producer context is built from retained Core research, independently
    # of the common shadow evaluator and its semantic annotation capability.
    public_authority_context = (
        build_public_factual_authority_context(public_research_result, user_input)
        if (
            public_factual_research_success
            and core_intent == "factual_question"
            and factual_epistemic_mode == "public_source_verified"
            and _core_contract_value(core_answer_contract, "Factual authority") == "public_web"
            and not research_evidence
            and not media_domain_active
            and not core_is_grounded_opinion
            and not core_is_consequential_advice
        )
        else None
    )

    # Spoiler-progress turns already have the current conversation plus
    # dedicated spoiler state. Do not retrieve unrelated historical
    # conversation while Oliver is merely setting/confirming his
    # spoiler ceiling.
    #
    # Core also suppresses long-term retrieval for trivial acknowledgements
    # and ordinary declarative shares. Those turns should use the immediate
    # live conversation instead of reviving unrelated old topics.
    if (
        spoiler_context.get(
            "progress_updated"
        )
        or spoiler_context.get(
            "must_ask_progress"
        )
        or spoiler_context.get(
            "must_complete_progress"
        )
        or spoiler_context.get(
            "must_confirm_latest"
        )
        or grounded_research_evidence
        or not should_retrieve_past_context_for_turn(
            user_input=user_input,
            core_answer_contract=core_answer_contract,
        )
    ):
        past_context = None

    else:
        past_context = (
            build_relevant_past_context(
                user_input
            )
        )

    if core_uses_restricted_generation_context:
        base_messages = (
            build_restricted_generation_context(
                conversation
            )
        )

        if core_intent == "factual_question":
            print(
                "[Context] Standalone factual context isolated from prior conversation."
            )

        elif core_is_consequential_advice:
            print(
                "[Context] Consequential advice isolated from prior assistant/social context."
            )

        else:
            print(
                "[Context] Restricted generation context isolated from prior assistant turns."
            )

    else:
        base_messages = list(
            conversation
        )

    base_messages.append({
        "role": "system",
        "content": get_runtime_context()
    })

    relative_date_context = (
        build_relative_date_context(
            user_input
        )
    )

    if relative_date_context:
        base_messages.append({
            "role": "system",
            "content": relative_date_context,
        })

    if past_context:
        print(
            "[Context] Retrieved relevant prior conversation."
        )

        base_messages.append({
            "role": "system",
            "content": past_context
        })

    assistant_dialogue_context = (
        build_recent_assistant_dialogue_context(
            user_input=user_input,
            intent=core_intent,
            conversation=conversation,
        )
        if (
            core_uses_restricted_generation_context
            and not core_is_consequential_advice
        )
        else None
    )

    if assistant_dialogue_context:
        print(
            "[Context] Immediate prior Mairon reply supplied as non-evidence dialogue context."
        )

        base_messages.append({
            "role": "system",
            "content": assistant_dialogue_context,
        })

    if conversation_policy.get(
        "knowledge_honesty"
    ):
        print(
            "[Conversation] Knowledge-honesty guard active."
        )

    if conversation_policy.get(
        "reciprocity"
    ) in (
        "high",
        "medium",
    ):
        print(
            "[Conversation] Reciprocity opportunity: "
            + conversation_policy[
                "reciprocity"
            ]
            + "."
        )

    if (
        media_domain_active
        and spoiler_context.get(
            "progress_updated"
        )
    ):
        profile = spoiler_context.get(
            "profile"
        ) or {}

        title = (
            profile.get(
                "title"
            )
            or spoiler_context.get(
                "title"
            )
            or "media"
        )

        print(
            "[Spoilers] Updated local progress profile: "
            + str(
                title
            )
            + "."
        )

    if spoiler_context.get(
        "must_ask_progress"
    ):
        print(
            "[Spoilers] Progress unknown; safe progress check required."
        )

    elif spoiler_context.get(
        "must_complete_progress"
    ):
        print(
            "[Spoilers] Medium known; exact spoiler ceiling still required."
        )

    elif spoiler_context.get(
        "must_confirm_latest"
    ):
        print(
            "[Spoilers] Latest-release confirmation required."
        )

    elif spoiler_context.get(
        "profile"
    ):
        title = (
            spoiler_context.get(
                "title"
            )
            or spoiler_context[
                "profile"
            ].get(
                "title"
            )
            or "media"
        )

        print(
            "[Spoilers] Using stored spoiler ceiling for "
            + str(
                title
            )
            + "."
        )

    if self_correction_context:
        print(
            "[Conversation] Immediate self-correction grounding active."
        )

        base_messages.append({
            "role": "system",
            "content": self_correction_context
        })

    if stance_ownership_instruction:
        base_messages.append({"role": "system", "content": stance_ownership_instruction})

    if opinion_context:
        base_messages.append({
            "role": "system",
            "content": opinion_context
        })

    if pairwise_opinion_instruction:
        base_messages.append({
            "role": "system",
            "content": pairwise_opinion_instruction,
        })

    if reasoning_trust_instruction and not core_is_consequential_advice:
        base_messages.append({
            "role": "system",
            "content": reasoning_trust_instruction,
        })

    if research_evidence:
        base_messages.append({
            "role": "system",
            "content": research_evidence
        })

    if public_factual_evidence:
        base_messages.append({
            "role": "system",
            "content": public_factual_evidence
        })

        public_authority_instruction = build_public_factual_generation_instruction(public_authority_context)
        if public_authority_instruction:
            base_messages.append({
                "role": "system",
                "content": public_authority_instruction,
            })

        if core_is_grounded_opinion:
            base_messages.append({
                "role": "system",
                "content": (
                    _build_grounded_opinion_instruction()
                ),
            })

        if core_is_consequential_advice:
            base_messages.append({
                "role": "system",
                "content": (
                    build_consequential_advice_instruction(
                        domain=consequential_domain,
                        user_input=user_input,
                    )
                ),
            })

    if media_domain_active:
        base_messages.append({
            "role": "system",
            "content": build_spoiler_guard_text(
                spoiler_context
            )
        })

    if not core_is_consequential_advice:
        base_messages.append({
            "role": "system",
            "content": build_conversation_policy_text(
                conversation_policy
            )
        })

        base_messages.append({
            "role": "system",
            "content": build_runtime_personality_instruction(
                relationship_context=relationship_context
            )
        })

    # Mairon's identity/capability boundary applies to ALL direct-conversation
    # lanes, not only social micro-acts or media-specific prompts.
    base_messages.append({
        "role": "system",
        "content": build_mairon_agency_modality_instruction(
            user_input=user_input,
            conversation=conversation,
        ),
    })

    if core_answer_contract:
        print(
            "[Core] Applying per-turn Answer Contract."
        )

        base_messages.append({
            "role": "system",
            "content": render_answer_contract(core_answer_contract)
        })

        core_micro_act_instruction = (
            build_core_micro_act_instruction(
                core_answer_contract=core_answer_contract,
                conversation=conversation,
                retry=False,
                user_input=user_input,
            )
        )

        if core_micro_act_instruction:
            print(
                "[Core] Social micro-act generation mode active."
            )

            base_messages.append({
                "role": "system",
                "content": core_micro_act_instruction
            })

    if core_intent == "share_opinion" and stance_ownership_frame is None:
        opinion_lane_lines = [
            "OPINION-LANE RESPONSE MODE:",
            "- Give the subjective opinion Oliver actually asked for.",
            "- Be concise when the request is simple, but use whatever length is "
            "needed to finish the requested answer cleanly.",
            "- Do not turn a resolved opinion question into recommendation intake "
            "or append a generic follow-up question unless clarification is needed.",
            "- Do not invent concrete public-world credits, creator names, "
            "authorship, direction, production roles, or named creative-era/history "
            "labels. If such a factual detail is not supplied by Oliver/Core and is "
            "not necessary to answer the opinion request, omit it.",
            "- Personality is welcome; fabricated credits are not.",
        ]

        if core_is_debate_continuation:
            if (
                getattr(reasoning_trust_frame, "stance_state", None) in {"none", "withheld"}
                and not getattr(reasoning_trust_frame, "stance_basis_added", False)
            ):
                opinion_lane_lines.extend([
                    "- The defence request presupposes a take, but Core records that no "
                    "informed side was established. Preserve that conversational fact.",
                    "- Briefly explain the existing limitation. Do not recast Oliver's "
                    "preference as your own take or invent a position to defend.",
                ])
            else:
                opinion_lane_lines.extend([
                    "- Oliver explicitly asked Mairon to defend/explain its own active take.",
                    "- Give actual reasons for the position. Do not answer only with 'Fair', "
                    "'yeah', a generic concession, or an argument about Oliver's tone.",
                    "- If the prior stance cannot be defended honestly, revise or withdraw it "
                    "explicitly instead of inventing evidence.",
                ])

        base_messages.append({
            "role": "system",
            "content": "\n".join(
                opinion_lane_lines
            ),
        })

    factual_focus_instruction = (
        build_factual_focus_instruction(
            core_answer_contract,
            user_input=user_input,
        )
    )

    if factual_focus_instruction:
        base_messages.append({
            "role": "system",
            "content": factual_focus_instruction,
        })

    if core_intent == "factual_question" and core_epistemic_mode == "insufficient_user_context":
        base_messages.append({
            "role": "system",
            "content": (
                "CORE MISSING-INPUT BOUNDARY: Oliver explicitly identified task-specific "
                "information he has not supplied. Do not browse for a substitute, do not "
                "guess the omitted detail, and do not invent attachments or policies. "
                "Answer the question conditionally or state what is missing, using only "
                "the missing details Oliver actually named."
            ),
        })

    if core_intent == "factual_question" and core_epistemic_mode == "verification_declined":
        base_messages.append({
            "role": "system",
            "content": (
                "CORE NO-BROWSE BOUNDARY: Oliver explicitly prohibited external lookup. "
                "Do not search, browse, or claim that verification happened. If the request "
                "asks for an exact/current public fact that cannot be established without "
                "live verification, say so plainly and do not guess from memory."
            ),
        })

    if core_intent == "factual_question" and core_epistemic_mode == "private_state_uncertain":
        base_messages.append({
            "role": "system",
            "content": (
                "CORE PRIVATE-STATE UNCERTAINTY: Public web searches and model "
                "memory cannot establish Oliver's unobserved current appearance, "
                "concealed objects, thoughts, or unreported recent activities. "
                "Use the user-authored live conversation only if it directly "
                "supplies the requested fact. Otherwise state plainly that "
                "you cannot see it or do not know. Do not guess unless Oliver "
                "explicitly invites a labelled guess; do not claim camera access."
            ),
        })

    if core_intent == "factual_question" and core_epistemic_mode in {
        "user_context_reasoning", "private_user_evidence",
    }:
        # Route and generation must agree: no web research for user-supplied
        # constraints or facts. The conversation packet may contain only
        # user-authored evidence, never an earlier Mairon answer as authority.
        bounded_user_context = build_recent_user_grounding_context(
            conversation, max_user_messages=4,
        )
        base_messages.append({
            "role": "system",
            "content": (
                "CORE USER-SOURCED CONTINUITY: Answer the current actual "
                "question using the current user turn and relevant prior "
                "USER statements. Interpret corrections as superseding "
                "earlier user versions. For task reasoning, stable technical "
                "knowledge is allowed; no invented measurements, personal "
                "facts or external-source assertions. Never search the web "
                "solely to verify Oliver's own premises. State exactly what "
                "is missing if the supplied evidence is insufficient.\n"
                + (bounded_user_context or "No previous user evidence supplied.")
            ),
        })

    if core_intent == "factual_question" and extract_lexical_query_term(user_input):
        base_messages.append({
            "role": "system",
            "content": (
                "CORE LEXICAL UNCERTAINTY: Not recognising a term does NOT "
                "establish that it is fake, nonsense, or nonexistent. Give a "
                "definition only when confident. If uncertain, say you do not "
                "recognise it and do not invent a meaning or accuse Oliver "
                "of trying to trick you."
            ),
        })

    if resolved_factual_followup_query:
        if core_is_source_provenance_followup:
            base_messages.append({
                "role": "system",
                "content": (
                    "CORE SOURCE-PROVENANCE FOLLOW-UP: Oliver's CURRENT turn is asking "
                    "which source/link was actually used. Core re-ran the nearest previous "
                    "USER-authored factual request to retrieve fresh evidence. Answer the "
                    "CURRENT provenance question, not the old question. Give the exact URL "
                    "only when it appears in Core's newly retrieved readable evidence. If no "
                    "requested official/primary page was actually readable in this turn, say "
                    "that plainly. Do not trust or repeat a URL merely because a prior "
                    "assistant message contained it. Research target: "
                    + (source_provenance_query or resolved_factual_followup_query)
                ),
            })
        else:
            base_messages.append({
                "role": "system",
                "content": (
                    "CORE FACTUAL FOLLOW-UP: The current fragment inherits the "
                    "question structure (not the answer) of Oliver's nearest "
                    "previous user-authored question. Answer this resolved query "
                    "and nothing else: " + resolved_factual_followup_query
                ),
            })

    if core_intent == "conversation_recall":
        live_recall_context = (
            build_live_conversation_recall_context(
                conversation=conversation,
                max_user_messages=12,
            )
        )

        print(
            "[Conversation] Live user-authored recall grounding active."
        )

        base_messages.append({
            "role": "system",
            "content": live_recall_context,
        })

    source_lock_prior_window = (
        recommended_source_lock_prior_window(
            user_input=user_input,
            intent=core_intent,
        )
    )

    source_lock_instruction = build_source_lock_instruction(
        user_input=user_input,
        conversation=conversation,
        intent=core_intent,
        max_prior_user_messages=source_lock_prior_window,
    )

    if source_lock_instruction:
        print(
            "[Grounding] Source-lock anchors active."
        )

        base_messages.append({
            "role": "system",
            "content": source_lock_instruction,
        })

    base_messages.append({
        "role": "user",
        "content": user_input
    })

    conversation_tools = []

    # Once Core has classified a turn into the bounded media-research lane,
    # local evidence authority owns completion. Do not let Qwen escape a
    # rejected grounded draft by asking for cloud processing. Ordinary public
    # web research is explicitly not a cloud-escalation reason; Core should
    # either answer from its retrieved evidence or fail closed.
    if (
        allow_cloud_escalation
        and not grounded_research_evidence
        and not core_is_consequential_advice
    ):
        conversation_tools.append(
            CLOUD_ESCALATION_TOOL
        )

    response = None
    violations = []
    retry_violations = []
    accepted_draft_text = None
    accepted_public_factual_verification = None
    accepted_public_factual_origin = CandidateOrigin.GENERATED
    truncation_retry_count = 0

    core_grounding_required = (
        should_verify_core_grounding(
            core_answer_contract
        )
    )

    factual_focus_fidelity_required = (
        should_verify_factual_focus_fidelity(
            core_answer_contract
        )
    )

    if core_grounding_required:
        print(
            "[Grounding] Core claim verification active."
        )

    if factual_focus_fidelity_required:
        print(
            "[Grounding] Factual-focus source fidelity active."
        )

    active_local_model = (
        get_local_model_name()
    )

    print(
        f"[AI] Active Ollama model: {active_local_model}"
    )

    if (
        core_intent == "email_read"
        and should_skip_email_read_generation(
            core_answer_contract
        )
    ):
        final_response_text = (
            build_email_read_verified_fallback(
                core_answer_contract
            )
        )

        print(
            "[Gmail] Skipped local personality generation for a "
            "long/template-heavy email; Core used the verified "
            "extractive rendering."
        )

        # The adaptive path exits before the ordinary accepted-response
        # commit block below, so it must perform that same state transition
        # explicitly. Otherwise the provider would either return an
        # uninitialised working_conversation or silently lose this turn from
        # live conversation continuity.
        working_conversation = list(
            conversation
        )

        working_conversation.append({
            "role": "system",
            "content": get_runtime_context()
        })

        working_conversation.append({
            "role": "user",
            "content": user_input
        })

        working_conversation.append({
            "role": "assistant",
            "content": final_response_text
        })

        if not core_is_consequential_advice:
            record_accepted_relationship_response(
                response_text=final_response_text,
                relationship_context=relationship_context,
            )

        return (
            final_response_text,
            working_conversation,
            None,
            None,
        )

    if grounded_research_evidence:
        # Public-source factual turns get one normal draft plus at most one
        # evidence-grounded repair. The old three-draft loop multiplied
        # expensive verifier calls without improving authority.
        personality_draft_limit = 2

    elif core_intent == "email_read":
        personality_draft_limit = 1

    else:
        personality_draft_limit = MAX_PERSONALITY_DRAFTS

    def _validate_salvaged_research_draft(
        candidate_text,
    ):
        """
        Re-run deterministic acceptance guards after sentence-level media
        salvage without paying for another semantic verifier call. Public
        factual subsets with a retained current-state or explicit required-
        claim obligation also receive the separate completion check below.

        The public-source verifier already approved each retained sentence as
        both supported and within scope. These checks make sure mechanical
        deletion did not leave a response that violates Mairon's ordinary
        personality, conversation, spoiler, contract, or personal-history
        boundaries.
        """

        candidate_violations = []

        candidate_violations.extend(
            find_personality_violations(
                candidate_text
            )
        )

        candidate_violations.extend(
            find_conversation_policy_violations(
                candidate_text
            )
        )

        candidate_violations.extend(
            find_question_echo_violations(
                user_input=user_input,
                draft=candidate_text,
            )
        )

        if core_is_grounded_opinion:
            candidate_violations.extend(
                find_grounded_opinion_response_violations(
                    user_input=user_input,
                    draft=candidate_text,
                )
            )

        if core_is_consequential_advice:
            candidate_violations.extend(
                find_consequential_tone_violations(
                    candidate_text
                )
            )
            candidate_violations.extend(
                find_consequential_role_violations(
                    user_input=user_input,
                    draft=candidate_text,
                    domain=consequential_domain,
                )
            )

        candidate_violations.extend(
            find_mairon_agency_modality_violations(
                user_input=user_input,
                draft=candidate_text,
                conversation=conversation,
            )
        )

        candidate_violations.extend(find_mairon_self_authority_violations(
            user_input=user_input, draft=candidate_text,
            core_answer_contract=core_answer_contract, conversation=conversation,
        ))
        candidate_violations.extend(find_user_stance_echo_violations(
            candidate_text, user_input, core_answer_contract, accepted_opinion_entry=opinion_entry,
        ))
        candidate_violations.extend(find_explicit_user_constraint_violations(
            user_input=user_input, draft=candidate_text, conversation=conversation,
        ))

        candidate_violations.extend(
            find_relative_date_weekday_violations(
                user_input=user_input,
                draft=candidate_text,
            )
        )

        if media_domain_active:
            candidate_violations.extend(
                find_spoiler_guard_violations(
                    response_text=candidate_text,
                    spoiler_context=spoiler_context,
                )
            )

        if not core_is_live_recall:
            candidate_violations.extend(
                find_repetition_violations(
                    response_text=candidate_text,
                    conversation=conversation,
                    allow_stable_repeat=bool(
                        opinion_entry
                    ),
                )
            )

        candidate_violations.extend(
            find_core_answer_contract_violations(
                response_text=candidate_text,
                core_answer_contract=core_answer_contract,
                user_input=user_input,
            )
        )

        candidate_violations.extend(
            find_forbidden_recommendation_violations(
                response_text=candidate_text,
                core_answer_contract=core_answer_contract,
            )
        )

        candidate_violations.extend(
            find_email_read_contract_violations(
                response_text=candidate_text,
                core_answer_contract=core_answer_contract,
            )
        )

        candidate_violations.extend(
            find_core_micro_act_relevance_violations(
                response_text=candidate_text,
                user_input=user_input,
                core_answer_contract=core_answer_contract,
            )
        )

        candidate_violations.extend(
            find_incidental_public_attribution_violations(
                user_input=user_input,
                draft=candidate_text,
                core_answer_contract=core_answer_contract,
                conversation=conversation,
            )
        )

        if factual_focus_fidelity_required:
            candidate_violations.extend(
                find_factual_answer_integrity_violations(
                    draft=candidate_text,
                )
            )

            candidate_violations.extend(
                find_factual_process_commentary_violations(
                    draft=candidate_text,
                )
            )

            candidate_violations.extend(
                find_factual_personal_history_violations(
                    user_input=user_input,
                    draft=candidate_text,
                    conversation=conversation,
                    max_prior_user_messages=4,
                )
            )

        return list(
            dict.fromkeys(
                candidate_violations
            )
        )

    ordinary_core_grounding_required = core_grounding_required
    all_direct_attempts_no_visible = True
    for attempt in range(
        1,
        personality_draft_limit + 1
    ):
        attempt_messages = list(
            base_messages
        )

        if attempt > 1:
            effective_retry_violations = (
                retry_violations
                or violations
            )

            if core_is_live_recall:
                attempt_messages.append({
                    "role": "system",
                    "content": (
                        "CORE LIVE-RECALL RETRY: Answer Oliver's current recall "
                        "question only from the supplied USER-authored live conversation "
                        "record. Prefer later explicit Oliver corrections over earlier "
                        "conflicting Oliver wording. Do not discuss guardrails, research, "
                        "sources, media, spoilers, or validation. If the answer is absent "
                        "from the live record, say that plainly."
                    )
                })

            elif core_is_micro_act:
                micro_retry_instruction = (
                    build_core_micro_act_instruction(
                        core_answer_contract=core_answer_contract,
                        conversation=conversation,
                        retry=True,
                        user_input=user_input,
                    )
                )

                if micro_retry_instruction:
                    attempt_messages.append({
                        "role": "system",
                        "content": micro_retry_instruction
                    })

            elif not core_is_live_recall:
                attempt_messages.append({
                    "role": "system",
                    "content": build_retry_instruction(
                        violations=effective_retry_violations,
                        attempt_number=attempt
                    )
                })

            source_lock_retry = build_source_lock_retry_instruction(
                user_input=user_input,
                violations=effective_retry_violations,
                conversation=conversation,
                intent=core_intent,
                max_prior_user_messages=source_lock_prior_window,
            )

            if source_lock_retry:
                attempt_messages.append({
                    "role": "system",
                    "content": source_lock_retry,
                })

            # Core-grounding repair must also reach social micro-act retries.
            # Phase 6.8.9 kept these retries on a separate personality-only
            # branch, which meant Qwen saw the source-lock anchors again but
            # was never told which concrete structural violation it had just
            # committed.
            if core_is_micro_act:
                core_grounding_retry = (
                    build_core_grounding_retry_instruction(
                        effective_retry_violations
                    )
                )

                if core_grounding_retry:
                    attempt_messages.append({
                        "role": "system",
                        "content": core_grounding_retry,
                    })

            if any(
                (
                    "unsupported autonomous"
                    in str(violation)
                    or "media modality drift"
                    in str(violation)
                )
                for violation in effective_retry_violations
            ):
                attempt_messages.append({
                    "role": "system",
                    "content": (
                        "AGENCY/MODALITY RETRY: Keep Mairon's capabilities honest. "
                        "Do not invent concrete activity before/between turns and do not "
                        "claim Mairon will independently perform an action later. Keep "
                        "off-turn activity hypothetical/personified rather than factual. "
                        "Preserve the medium established by the conversation unless Oliver "
                        "explicitly changed it."
                    ),
                })

            if any(
                "relative-date weekday mismatch"
                in str(violation)
                for violation in effective_retry_violations
            ):
                relative_retry_context = (
                    build_relative_date_context(
                        user_input
                    )
                )

                if relative_retry_context:
                    attempt_messages.append({
                        "role": "system",
                        "content": (
                            "TEMPORAL RETRY: The previous draft contradicted Core's "
                            "resolved calendar relation. Use the exact date/weekday below "
                            "if a calendar reference is necessary; otherwise omit the "
                            "unrequested weekday entirely.\n"
                            + relative_retry_context
                        ),
                    })

            if (
                conversation_policy.get(
                    "knowledge_honesty"
                )
                and not core_is_micro_act
                and not core_is_live_recall
            ):
                attempt_messages.append({
                    "role": "system",
                    "content": (
                        "KNOWLEDGE-HONESTY RETRY: Do not repair the rejected "
                        "answer by inventing more specific lore. If you are not "
                        "confident in a factual detail, remove it. A shorter "
                        "truthful answer is better than an impressive-sounding "
                        "fabrication."
                    )
                })

            if research_evidence:
                attempt_messages.append({
                    "role": "system",
                    "content": (
                        "SOURCE-GROUNDING RETRY: Actual public-source research "
                        "was performed for this turn. Use only the supplied "
                        "CORE PUBLIC-SOURCE EVIDENCE PACKET for specific "
                        "canon/current factual claims. Do not embellish beyond "
                        "what those source excerpts support."
                    )
                })

                grounding_retry = (
                    build_grounding_retry_instruction(
                        effective_retry_violations
                    )
                )

                if grounding_retry:
                    attempt_messages.append({
                        "role": "system",
                        "content": grounding_retry
                    })

            if public_factual_evidence:
                attempt_messages.append({
                    "role": "system",
                    "content": (
                        "PUBLIC FACTUAL SOURCE RETRY: Core retrieved public evidence "
                        "for this turn. Use ONLY the supplied CORE PUBLIC FACTUAL "
                        "EVIDENCE PACKET for specific external-world claims. Remove "
                        "unsupported details rather than replacing them with guesses."
                    )
                })

                public_grounding_retry = (
                    build_public_factual_retry_instruction(
                        effective_retry_violations
                    )
                )

                if public_grounding_retry:
                    attempt_messages.append({
                        "role": "system",
                        "content": public_grounding_retry
                    })

            if (
                core_answer_contract
                and not core_is_micro_act
                and not core_is_live_recall
            ):
                attempt_messages.append({
                    "role": "system",
                    "content": (
                        "CORE-CONTRACT RETRY: The previous draft violated the "
                        "current turn's Core Answer Contract. Obey that contract "
                        "literally. Stay on the current user message and immediate "
                        "conversation only. Do not revive unrelated older topics. "
                        "English is the default language."
                    )
                })

                core_grounding_retry = (
                    build_core_grounding_retry_instruction(
                        effective_retry_violations
                    )
                )

                if core_grounding_retry:
                    attempt_messages.append({
                        "role": "system",
                        "content": core_grounding_retry
                    })

            if any(
                GENERATION_TRUNCATION_VIOLATION
                in str(
                    violation
                )
                for violation in effective_retry_violations
            ):
                attempt_messages.append({
                    "role": "system",
                    "content": (
                        "COMPLETION RETRY: The previous draft was cut off by the "
                        "model's output limit. Answer the ORIGINAL request again and "
                        "finish it completely. Be concise where possible, but do not "
                        "omit requested sections, items, steps, explanations, or the "
                        "natural ending merely to fit a short response. End normally; "
                        "do not mention token limits or this retry."
                    ),
                })

            if (
                spoiler_context.get(
                    "must_ask_progress"
                )
                or spoiler_context.get(
                    "must_complete_progress"
                )
                or spoiler_context.get(
                    "must_confirm_latest"
                )
            ):
                attempt_messages.append({
                    "role": "system",
                    "content": (
                        "SPOILER-SAFETY RETRY: Core requires a progress check "
                        "before any substantive answer. Ask one short natural "
                        "question establishing Oliver's current progress. Do not "
                        "answer the original spoiler-bearing question yet, and "
                        "do not include hints about later material."
                    )
                })

        chat_kwargs = {
            "model": active_local_model,
            "messages": attempt_messages,
        }

        generation_options = (
            build_direct_generation_options(
                core_intent
            )
        )

        if generation_options:
            chat_kwargs[
                "options"
            ] = dict(
                generation_options
            )

        if (
            grounded_research_evidence
            and core_intent == "factual_question"
        ):
            # Grounded public answers need more room than the tiny 96-token
            # factual-answer lane. Media synopsis remains compact; an explicit
            # general explanation may use a larger bounded ceiling.
            grounded_num_predict = 240

            if (
                public_factual_evidence
                and _factual_question_requests_explanation(
                    user_input
                )
            ):
                grounded_num_predict = 384

            elif public_factual_evidence:
                grounded_num_predict = 192

            chat_kwargs.setdefault(
                "options",
                {},
            ).update({
                "temperature": 0.15,
                "num_predict": grounded_num_predict,
            })

        # Output budgets are safety ceilings, not desired response lengths.
        # Short answers still stop immediately at EOS; only an actual length
        # stop expands the ceiling on the next attempt.
        chat_kwargs.setdefault(
            "options",
            {},
        )[
            "num_predict"
        ] = build_runtime_output_budget(
            generation_options=chat_kwargs.get(
                "options",
                {}
            ),
            truncation_retry_count=truncation_retry_count,
        )

        context_window = (
            build_direct_context_window(
                core_intent
            )
        )

        if context_window is not None:
            if grounded_research_evidence:
                context_window = max(
                    context_window,
                    12288,
                )

            context_window = build_runtime_context_window(
                base_context_window=context_window,
                output_budget=chat_kwargs.get(
                    "options",
                    {},
                ).get(
                    "num_predict"
                ),
            )

            chat_kwargs.setdefault(
                "options",
                {},
            )[
                "num_ctx"
            ] = context_window

        think_setting = (
            build_direct_think_setting(
                core_intent,
                model_name=active_local_model,
            )
        )

        if think_setting is not None:
            chat_kwargs[
                "think"
            ] = think_setting

        if conversation_tools:
            chat_kwargs[
                "tools"
            ] = conversation_tools

        response = client.chat(
            **chat_kwargs
        )

        tool_calls = (
            response.message.tool_calls
            or []
        )

        for tool_call in tool_calls:
            if (
                tool_call.function.name
                == "request_cloud_escalation"
                and allow_cloud_escalation
            ):
                arguments = normalise_tool_arguments(
                    tool_call.function.arguments
                )

                reason = arguments.get(
                    "reason",
                    (
                        "The local model believes this request "
                        "would materially benefit from cloud processing."
                    )
                )

                return (
                    None,
                    list(conversation),
                    reason,
                    None
                )

        # No external action tools exist in this mode. If Qwen somehow
        # produces an unusable tool-only response, retry as plain chat.
        if tool_calls:
            all_direct_attempts_no_visible = False
            violations = [
                "attempted a tool call during direct conversation"
            ]
            continue

        original_draft_text = str(
            response.message.content
            or ""
        )

        done_reason = getattr(
            response,
            "done_reason",
            None,
        )

        if generation_debug_enabled():
            raw_thinking = str(
                getattr(
                    response.message,
                    "thinking",
                    "",
                )
                or ""
            )

            eval_count = getattr(
                response,
                "eval_count",
                None,
            )

            prompt_eval_count = getattr(
                response,
                "prompt_eval_count",
                None,
            )

            print(
                f"[Debug] Raw model content attempt {attempt}: "
                + repr(
                    original_draft_text
                )
            )

            print(
                f"[Debug] Model completion attempt {attempt}: "
                f"done_reason={done_reason!r}, "
                f"eval_count={eval_count!r}, "
                f"prompt_eval_count={prompt_eval_count!r}, "
                f"thinking_chars={len(raw_thinking)}"
            )

            if raw_thinking:
                print(
                    f"[Debug] Raw model thinking attempt {attempt}: "
                    + repr(
                        raw_thinking
                    )
                )

        sanitized_draft_text = _strip_internal_reasoning_markup(
            original_draft_text
        )
        if sanitized_draft_text.strip():
            all_direct_attempts_no_visible = False

        if sanitized_draft_text != original_draft_text.strip():
            print(
                "[Grounding] Removed leaked internal reasoning markup from draft."
            )

        draft_text = repair_core_restricted_draft(
            response_text=sanitized_draft_text,
            core_answer_contract=core_answer_contract,
        )

        if (
            draft_text
            != original_draft_text.strip()
        ):
            print(
                "[Core] Removed forbidden follow-up/service tail from draft."
            )

        if core_is_live_recall:
            repaired_recall_draft, removed_recall_tail = (
                repair_live_recall_tail(
                    draft_text
                )
            )

            if removed_recall_tail:
                draft_text = repaired_recall_draft

                print(
                    "[Grounding] Preserved live-recall answer prefix; removed trailing decoration."
                )

                if generation_debug_enabled():
                    print(
                        "[Debug] Removed live-recall tail: "
                        + repr(
                            removed_recall_tail
                        )
                    )

        if factual_focus_fidelity_required:
            repaired_factual_draft, removed_history_tail = (
                repair_factual_personal_history_tail(
                    user_input=user_input,
                    draft=draft_text,
                    conversation=conversation,
                    max_prior_user_messages=4,
                )
            )

            if removed_history_tail:
                draft_text = repaired_factual_draft

                print(
                    "[Grounding] Removed unsupported factual personality/history tail."
                )

                if generation_debug_enabled():
                    print(
                        "[Debug] Removed factual tail: "
                        + repr(
                            removed_history_tail
                        )
                    )

            repaired_factual_draft, removed_process_tail = (
                repair_factual_process_tail(
                    draft_text
                )
            )

            if removed_process_tail:
                draft_text = repaired_factual_draft

                print(
                    "[Grounding] Removed factual answer-generation/process tail."
                )

                if generation_debug_enabled():
                    print(
                        "[Debug] Removed factual process tail: "
                        + repr(
                            removed_process_tail
                        )
                    )

            repaired_factual_draft, removed_follow_up_tail = (
                repair_factual_follow_up_tail(
                    draft_text
                )
            )

            if removed_follow_up_tail:
                draft_text = repaired_factual_draft

                print(
                    "[Grounding] Removed unsolicited factual follow-up tail."
                )

                if generation_debug_enabled():
                    print(
                        "[Debug] Removed factual follow-up tail: "
                        + repr(
                            removed_follow_up_tail
                        )
                    )

        # A categorical claim that an unfamiliar word "isn't real" is
        # epistemically unsupported. Apply this narrow lexical repair on every
        # route, including researched factual turns: failure to find a standard
        # term is not proof that no niche/private term can exist.
        draft_text, lexical_calibration_applied = (
            repair_unjustified_lexical_denial(
                user_input=user_input,
                draft=draft_text,
                epistemic_mode=core_epistemic_mode,
            )
        )
        if lexical_calibration_applied:
            print(
                "[Epistemic] Replaced an unsupported categorical "
                "lexical denial with calibrated uncertainty."
            )

        # Complete an explicit provenance output request from the actual Core
        # page-read snapshot, before the existing draft verifier and digests.
        if public_authority_context and public_source_output_required(user_input):
            draft_text = complete_public_source_request(
                draft_text, user_input=user_input,
                authority_context=public_authority_context, contract=core_answer_contract,
            )

        if generation_debug_enabled():
            print(
                f"[Debug] Draft attempt {attempt}: "
                + repr(
                    draft_text
                )
            )

        violations = []
        violations.extend(find_stance_ownership_violations(
            draft_text, frame=stance_ownership_frame,
        ))
        violations.extend(find_user_stance_echo_violations(
            draft_text, user_input, core_answer_contract, accepted_opinion_entry=opinion_entry,
        ))

        if not draft_text:
            if original_draft_text.strip():
                violations.append(
                    "Core repair removed the entire restricted response"
                )
            else:
                thinking_text = str(
                    getattr(
                        response.message,
                        "thinking",
                        "",
                    )
                    or ""
                ).strip()

                if thinking_text:
                    violations.append(
                        "local model produced thinking but no visible response"
                    )
                else:
                    violations.append(
                        "local model produced no visible response"
                    )

            print(
                "[Personality] Rejected draft: "
                + ", ".join(
                    violations
                )
            )

            # Nothing exists to validate. In particular, do NOT spend another
            # model call semantically grounding an empty string.
            continue

        if generation_stopped_for_length(
            done_reason
        ):
            violations = [
                GENERATION_TRUNCATION_VIOLATION
            ]

            print(
                "[Generation] Draft hit the output limit; retrying with more headroom."
            )

            retry_violations.extend(
                violations
            )

            retry_violations = list(
                dict.fromkeys(
                    retry_violations
                )
            )

            truncation_retry_count += 1

            # A length-stopped draft is incomplete by definition. Do not waste
            # grounding/verifier calls on content Core already knows cannot be the
            # final answer.
            continue

        violations.extend(
            find_personality_violations(
                draft_text
            )
        )

        violations.extend(
            find_conversation_policy_violations(
                draft_text
            )
        )

        violations.extend(
            find_question_echo_violations(
                user_input=user_input,
                draft=draft_text,
            )
        )

        if core_intent == "share_opinion":
            violations.extend(
                find_unknown_media_opinion_overreach_violations(
                    user_input=user_input,
                    draft=draft_text,
                    conversation=conversation,
                    research_evidence=(research_evidence, public_factual_evidence),
                    opinion_entry=opinion_entry,
                    opinion_subject=opinion_subject,
                )
            )

        if opinion_subject and stance_ownership_frame is None:
            violations.extend(
                find_pairwise_opinion_integrity_violations(
                    opinion_subject,
                    user_input=user_input,
                    response_text=draft_text,
                    debate_continuation=(
                        core_is_debate_continuation
                    ),
                    established_position=(
                        pairwise_position
                    ),
                    established_stance_state=getattr(reasoning_trust_frame, "stance_state", None),
                    stance_basis_added=bool(getattr(reasoning_trust_frame, "stance_basis_added", False)),
                )
            )

        if core_is_consequential_advice:
            violations.extend(
                find_consequential_tone_violations(
                    draft_text
                )
            )
            violations.extend(
                find_consequential_role_violations(
                    user_input=user_input,
                    draft=draft_text,
                    domain=consequential_domain,
                )
            )

        # Core owns what Mairon can/do/will do. This validator is deliberately
        # domain-independent and runs on every direct-conversation draft.
        violations.extend(find_mairon_self_authority_violations(
            user_input=user_input, draft=draft_text,
            core_answer_contract=core_answer_contract, conversation=conversation,
        ))
        violations.extend(
            find_mairon_agency_modality_violations(
                user_input=user_input,
                draft=draft_text,
                conversation=conversation,
            )
        )

        violations.extend(
            find_relative_date_weekday_violations(
                user_input=user_input,
                draft=draft_text,
            )
        )

        if media_domain_active:
            violations.extend(
                find_spoiler_guard_violations(
                    response_text=draft_text,
                    spoiler_context=spoiler_context,
                )
            )

        # Accuracy outranks stylistic novelty for explicit live recall.
        # A correct recall answer may legitimately resemble the earlier user
        # correction or a previous concise answer.
        if not core_is_live_recall:
            violations.extend(
                find_repetition_violations(
                    response_text=draft_text,
                    conversation=conversation,
                    allow_stable_repeat=bool(
                        opinion_entry
                    ),
                )
            )

        violations.extend(
            find_core_answer_contract_violations(
                response_text=draft_text,
                core_answer_contract=core_answer_contract,
                user_input=user_input,
            )
        )

        violations.extend(
            find_pairwise_comparison_drift_violations(
                draft=draft_text,
                core_answer_contract=core_answer_contract,
            )
        )

        violations.extend(
            find_recommendation_forecast_violations(
                draft=draft_text,
                core_answer_contract=core_answer_contract,
            )
        )

        violations.extend(
            find_recommendation_topic_drift_violations(
                user_input=user_input,
                draft=draft_text,
                conversation=conversation,
            )
        )

        violations.extend(
            find_recommendation_completion_violations(
                user_input=user_input,
                draft=draft_text,
                core_answer_contract=core_answer_contract,
            )
        )

        violations.extend(
            find_explicit_example_request_violations(
                user_input=user_input,
                draft=draft_text,
            )
        )

        violations.extend(
            find_session_cookie_security_violations(
                user_input=user_input,
                draft=draft_text,
            )
        )

        violations.extend(
            find_python_mutable_default_semantics_violations(
                user_input=user_input,
                draft=draft_text,
                conversation=conversation,
            )
        )

        violations.extend(
            find_scaler_leakage_contradiction_violations(
                user_input=user_input,
                draft=draft_text,
                conversation=conversation,
            )
        )

        violations.extend(
            find_tcp_udp_semantics_violations(
                user_input=user_input,
                draft=draft_text,
            )
        )

        violations.extend(
            find_ai_job_market_answer_violations(
                user_input=user_input,
                draft=draft_text,
            )
        )

        violations.extend(
            find_insufficient_context_overreach_violations(
                draft=draft_text,
                core_answer_contract=core_answer_contract,
            )
        )

        violations.extend(
            find_explicit_user_constraint_violations(
                user_input=user_input,
                draft=draft_text,
                conversation=conversation,
            )
        )

        violations.extend(
            find_source_provenance_honesty_violations(
                user_input=user_input,
                draft=draft_text,
            )
        )

        violations.extend(
            find_self_evaluation_overreach_violations(
                user_input=user_input,
                draft=draft_text,
            )
        )

        violations.extend(
            find_factual_personal_observation_violations(
                user_input=user_input,
                draft=draft_text,
                core_answer_contract=core_answer_contract,
            )
        )

        # Diagnostic calibration is a direct-answer acceptance invariant, not
        # merely a factual-focus add-on. Run it for every factual diagnostic
        # route so stable-model-knowledge drafts cannot bypass the same checks
        # that user-context/public-source follow-ups receive.
        violations.extend(
            find_user_diagnostic_overclaim_violations(
                user_input=user_input,
                draft=draft_text,
                core_answer_contract=core_answer_contract,
                conversation=conversation,
            )
        )

        violations.extend(
            find_forbidden_recommendation_violations(
                response_text=draft_text,
                core_answer_contract=core_answer_contract,
            )
        )

        violations.extend(
            find_email_read_contract_violations(
                response_text=draft_text,
                core_answer_contract=core_answer_contract,
            )
        )

        violations.extend(
            find_core_micro_act_relevance_violations(
                response_text=draft_text,
                user_input=user_input,
                core_answer_contract=core_answer_contract,
            )
        )

        violations.extend(
            find_acknowledgement_direction_violations(
                user_input=user_input,
                draft=draft_text,
                core_answer_contract=core_answer_contract,
            )
        )

        # Acceptance-stage invariant: subjective/opinion lanes may introduce
        # their own picks, but concrete real-world creator/credit attributions
        # are not free personality detail. Unless Oliver explicitly asked for
        # the attribution, a named author/director/creator must be present in
        # user/Core grounding.
        violations.extend(
            find_incidental_public_attribution_violations(
                user_input=user_input,
                draft=draft_text,
                core_answer_contract=core_answer_contract,
                conversation=conversation,
            )
        )

        core_grounding_required = (
            ordinary_core_grounding_required
            or should_verify_acknowledgement_grounding(core_answer_contract, draft_text)
        )
        if core_grounding_required:
            violations.extend(
                verify_core_grounded_draft(
                    client=client,
                    model=active_local_model,
                    user_input=user_input,
                    draft=draft_text,
                    core_answer_contract=core_answer_contract,
                    conversation=conversation,
                    trust_context=reasoning_trust_instruction,
                )
            )

        if factual_focus_fidelity_required:
            violations.extend(
                find_factual_answer_integrity_violations(
                    draft=draft_text,
                )
            )

            violations.extend(
                find_factual_process_commentary_violations(
                    draft=draft_text,
                )
            )

            factual_history_violations = (
                find_factual_personal_history_violations(
                    user_input=user_input,
                    draft=draft_text,
                    conversation=conversation,
                    max_prior_user_messages=4,
                )
            )

            if factual_history_violations:
                violations.extend(
                    factual_history_violations
                )

            elif not grounded_research_evidence:
                # Researched factual turns already receive a stricter semantic
                # verifier against the actual public-source packet below. Avoid
                # paying for a second LLM verifier whose only job is personal
                # history fidelity after the deterministic checks passed.
                violations.extend(
                    verify_factual_focus_fidelity(
                        client=client,
                        model=active_local_model,
                        user_input=user_input,
                        draft=draft_text,
                        core_answer_contract=core_answer_contract,
                        conversation=conversation,
                        trust_context=reasoning_trust_instruction,
                    )
                )

        media_verification = None
        public_factual_verification = None

        if research_evidence:
            media_verification = verify_media_draft(
                client=client,
                model=get_local_model_name(),
                user_input=(
                    spoiler_context.get(
                        "pending_question"
                    )
                    or user_input
                ),
                draft=draft_text,
                research_evidence=research_evidence,
                self_correction_context=self_correction_context,
                opinion_context=opinion_context,
            )

            violations.extend(
                media_verification
            )

        if public_factual_evidence:
            public_factual_verification = (
                verify_public_factual_draft(
                    client=client,
                    model=get_local_model_name(),
                    user_input=user_input,
                    draft=draft_text,
                    research_evidence=public_factual_evidence,
                    authority_context=public_authority_context,
                    consequential_domain=(consequential_domain if core_is_consequential_advice else None),
                    user_conversation=(conversation if core_is_consequential_advice else None),
                    core_answer_contract=core_answer_contract,
                )
            )

            violations.extend(
                public_factual_verification
            )

            if core_is_grounded_opinion:
                violations.extend(
                    find_grounded_opinion_response_violations(
                        user_input=user_input,
                        draft=draft_text,
                    )
                )

        violations = list(
            dict.fromkeys(
                violations
            )
        )

        if not violations:
            accepted_draft_text = (
                draft_text
            )
            # Retain only full-draft verification from the existing successful
            # generated factual lane. Salvage/extractive selection never sets
            # this marker, and origin supplies no evidence authority.
            if (
                core_intent == "factual_question"
                and factual_epistemic_mode == "public_source_verified"
                and _core_contract_value(core_answer_contract, "Factual authority") == "public_web"
                and public_factual_research_success
                and public_factual_evidence
                and public_factual_verification is not None
                and not research_evidence
                and not media_domain_active
                and not core_is_grounded_opinion
                and not core_is_consequential_advice
            ):
                accepted_public_factual_verification = public_factual_verification
                accepted_public_factual_origin = (
                    CandidateOrigin.GENERATED if attempt == 1 else CandidateOrigin.RETRY
                )
            break

        # Phase 10.7.8 — deterministic sentence salvage.
        #
        # The media verifier has already judged every sentence against the
        # actual public-source packet and Core's answer-scope ceiling. If the
        # draft contains a good synopsis plus one bad tail/detail, preserve
        # the approved original sentences instead of discarding the entire
        # answer and asking Qwen to improvise a fresh one.
        active_research_verification = (
            media_verification
            or public_factual_verification
        )

        if (
            grounded_research_evidence
            and active_research_verification is not None
            and not core_is_consequential_advice
        ):
            approved_sentences = list(
                getattr(
                    active_research_verification,
                    "accepted_sentences",
                    [],
                )
                or []
            )

            if approved_sentences:
                salvage_sentence_limit = (
                    3
                    if research_evidence
                    else len(approved_sentences)
                )

                salvaged_draft = " ".join(
                    approved_sentences[
                        :salvage_sentence_limit
                    ]
                ).strip()

                if (
                    salvaged_draft
                    and salvaged_draft != draft_text.strip()
                ):
                    # Sentence deletion cannot erase an explicit requested
                    # source identity. The attachment is a Core read result,
                    # not text recovered from the rejected draft.
                    if public_authority_context and public_source_output_required(user_input):
                        salvaged_draft = complete_public_source_request(
                            salvaged_draft, user_input=user_input,
                            authority_context=public_authority_context, contract=core_answer_contract,
                        )
                    salvage_violations = list(
                        _validate_salvaged_research_draft(
                            salvaged_draft
                        )
                    )
                    salvage_violations.extend(
                        find_ai_job_market_answer_violations(
                            user_input=user_input,
                            draft=salvaged_draft,
                        )
                    )
                    salvage_violations.extend(
                        find_user_diagnostic_overclaim_violations(
                            user_input=user_input,
                            draft=salvaged_draft,
                            core_answer_contract=core_answer_contract,
                            conversation=conversation,
                        )
                    )
                    salvage_violations.extend(
                        find_explicit_user_constraint_violations(
                            user_input=user_input,
                            draft=salvaged_draft,
                            conversation=conversation,
                        )
                    )
                    salvage_violations.extend(
                        find_source_provenance_honesty_violations(
                            user_input=user_input,
                            draft=salvaged_draft,
                        )
                    )
                    salvage_violations.extend(
                        find_pairwise_comparison_drift_violations(
                            draft=salvaged_draft,
                            core_answer_contract=core_answer_contract,
                        )
                    )
                    salvage_violations.extend(
                        find_recommendation_completion_violations(
                            user_input=user_input,
                            draft=salvaged_draft,
                            core_answer_contract=core_answer_contract,
                        )
                    )
                    salvage_violations.extend(
                        find_factual_personal_observation_violations(
                            user_input=user_input,
                            draft=salvaged_draft,
                            core_answer_contract=core_answer_contract,
                        )
                    )
                    # Supported individual sentences do not imply that deleting
                    # the unsupported ones preserved the requested answer.
                    # This is a legacy producer check, never a common shadow
                    # decision. Eligibility comes from Core contract/research
                    # state; candidate origin supplies no authority.
                    if (
                        not salvage_violations
                        and public_factual_verification is not None
                        and public_factual_evidence
                        and public_factual_research_success
                        and core_intent == "factual_question"
                        and factual_epistemic_mode == "public_source_verified"
                        and _core_contract_value(core_answer_contract, "Factual authority") == "public_web"
                        and not research_evidence
                        and not media_domain_active
                        and not core_is_grounded_opinion
                        and not core_is_consequential_advice
                    ):
                        completion_violations = []
                        try:
                            completion_required = should_verify_public_factual_salvage_completion(
                                core_answer_contract=core_answer_contract,
                                research_evidence=public_factual_evidence,
                                authority_context=public_authority_context,
                                identity_date_obligations=(getattr(public_factual_verification, "verification_state", {}) or {}).get("identity_date_obligations", ()),
                                user_input=user_input,
                            )
                            if type(completion_required) is not bool:
                                completion_violations = [
                                    "public factual sentence salvage completion could not be established"
                                ]
                            elif completion_required:
                                completion_violations = verify_public_factual_salvage_completion(
                                    client=client,
                                    model=active_local_model,
                                    user_input=user_input,
                                    draft=salvaged_draft,
                                    core_answer_contract=core_answer_contract,
                                    research_evidence=public_factual_evidence,
                                    authority_context=public_authority_context,
                                    identity_date_obligations=(getattr(public_factual_verification, "verification_state", {}) or {}).get("identity_date_obligations", ()),
                                )
                                if (
                                    not isinstance(completion_violations, list)
                                    or any(not isinstance(value, str) or not value.strip()
                                           for value in completion_violations)
                                ):
                                    completion_violations = [
                                        "public factual sentence salvage completion could not be established"
                                    ]
                        except Exception:
                            completion_violations = [
                                "public factual sentence salvage completion could not be established"
                            ]
                        if completion_violations:
                            salvage_violations.extend(completion_violations)
                            violations.extend(completion_violations)
                            print("[Grounding] Supported public sentence subset did not fulfill the required answer.")
                    salvage_violations = list(dict.fromkeys(salvage_violations))

                    if not salvage_violations:
                        accepted_draft_text = (
                            salvaged_draft
                        )
                        violations = []

                        print(
                            "[Grounding] Salvaged verifier-approved sentences "
                            "from the draft; no creative rewrite required."
                        )
                        break

        print(
            "[Personality] Rejected draft: "
            + ", ".join(
                violations
            )
        )

        retry_violations.extend(
            violations
        )

        retry_violations = list(
            dict.fromkeys(
                retry_violations
            )
        )

    if response is None:
        raise RuntimeError(
            "Direct-conversation generation returned no response."
        )

    if violations:
        core_intent = _core_contract_value(
            core_answer_contract,
            "Intent",
        )
        diagnostic_fallback = (
            build_diagnostic_reasoning_fallback(
                user_input=user_input,
                conversation=conversation,
            )
            if core_intent == "factual_question"
            else None
        )

        core_grounding_failed = any(
            (
                "unsupported Core-grounded claim"
                in violation
                or "claim-grounding verifier"
                in violation
                or "Core-restricted response contained unsupported"
                in violation
            )
            for violation in violations
        )

        # Empty generation cannot turn a known non-action micro-act into an
        # implementation-error response. This adds neither authority nor action.
        empty_social_ack = (
            build_empty_social_acknowledgement(
                user_input=user_input, contract=core_answer_contract,
            )
            if all_direct_attempts_no_visible else None
        )
        if stance_ownership_frame is not None:
            final_response_text = "Got it."
            print("[Core] USER stance acknowledgement: ownership preserved.")

        elif empty_social_ack is not None:
            final_response_text = empty_social_ack
            print("[Core] Empty social generation: bounded acknowledgement.")

        elif diagnostic_fallback is not None:
            final_response_text = diagnostic_fallback
            print(
                "[Grounding] Diagnostic drafts remained invalid; Core used a calibrated bounded diagnostic fallback."
            )

        elif research_evidence:
            final_response_text = (
                build_failed_grounding_fallback(
                    opinion_entry=opinion_entry
                )
            )

            print(
                "[Research] Drafts remained insufficiently grounded; "
                "Core used a fail-closed response."
            )

        elif public_factual_evidence:
            if core_is_source_provenance_followup and public_readable_sources:
                used_source = public_readable_sources[0]
                used_url = actual_read_url(used_source)
                if used_url:
                    final_response_text = (
                        "I did retrieve and read a public source for this turn. "
                        "The URL I actually loaded is " + used_url + "."
                    )
                else:
                    final_response_text = (
                        "I did retrieve a readable public source for this turn, but Core "
                        "did not retain a usable URL for it, so I won't invent one."
                    )
                print(
                    "[Research] Provenance drafts remained invalid; Core used the "
                    "actual retrieved-source URL fallback."
                )

            elif core_is_consequential_advice:
                final_response_text = (
                    build_failed_public_advice_fallback(
                        domain=consequential_domain,
                        user_input=user_input,
                    )
                )

            elif core_is_grounded_opinion:
                final_response_text = (
                    build_failed_public_opinion_fallback()
                )

            else:
                final_response_text = (
                    build_supported_current_lookup_fallback(
                        public_research_result,
                        user_input,
                    )
                    or build_supported_current_lookup_fallback(
                        public_factual_evidence,
                        user_input,
                    )
                    or build_failed_public_factual_fallback()
                )

            print(
                "[Research] Public-source drafts remained insufficiently grounded; "
                "Core used a fail-closed response."
            )

        else:
            if (
                core_intent == "share_opinion"
                and core_is_debate_continuation
                and not (opinion_subject and opinion_subject.get("kind") == "pairwise_comparison")
            ):
                final_response_text = build_debate_continuation_fallback(
                    user_input=user_input,
                    conversation=conversation,
                )
                print(
                    "[Opinion] Debate drafts remained invalid; Core used a substantive counterargument fallback."
                )

            elif (
                opinion_subject
                and opinion_subject.get(
                    "kind"
                )
                == "pairwise_comparison"
            ):
                final_response_text = (
                    build_pairwise_opinion_fallback(
                        opinion_subject,
                        position=pairwise_position,
                        debate_continuation=(
                            core_is_debate_continuation
                        ),
                        established_stance_state=getattr(reasoning_trust_frame, "stance_state", None),
                    )
                )

                print(
                    "[Opinion] Pairwise drafts remained invalid; Core used a "
                    "persona-safe debate fallback."
                )

            elif core_intent == "share_opinion":
                final_response_text = build_substantive_opinion_fallback(
                    user_input=user_input,
                    spoiler_context=spoiler_context,
                    media_domain_active=media_domain_active,
                    conversation=conversation,
                )
                print(
                    "[Opinion] Opinion drafts remained invalid; Core used a substantive bounded fallback."
                )

            elif (
                core_grounding_failed
                or core_intent
                in {
                    "share_context",
                    "acknowledge",
                    "casual_conversation",
                    "self_correction",
                    "conversation_recall",
                }
            ):
                final_response_text = (
                    build_core_grounding_fallback(
                        core_answer_contract,
                        user_input=user_input,
                    )
                )

                print(
                    "[Grounding] Restricted drafts remained invalid; "
                    "Core used a fail-closed response."
                )

            elif core_intent == "email_read":
                final_response_text = (
                    build_email_read_verified_fallback(
                        core_answer_contract
                    )
                )

                print(
                    "[Gmail] Email-read drafts remained invalid; Core used "
                    "the verified extractive fallback."
                )

            elif (
                media_domain_active
                and build_spoiler_safe_discussion_fallback(user_input, spoiler_context) is not None
            ):
                final_response_text = build_spoiler_safe_discussion_fallback(
                    user_input, spoiler_context
                )
                print(
                    "[Spoiler] Drafts remained invalid; Core used a spoiler-safe craft-level fallback."
                )

            elif core_epistemic_mode == "user_context_reasoning":
                final_response_text = build_user_context_reasoning_fallback(
                    user_input=user_input,
                    conversation=conversation,
                )
                print(
                    "[Grounding] User-task drafts remained invalid; Core used a "
                    "bounded USER-only fallback instead of exposing guardrail internals."
                )

            elif core_epistemic_mode == "stable_model_knowledge":
                stable_fallback = build_stable_model_knowledge_fallback(
                    user_input=user_input,
                    conversation=conversation,
                )
                if stable_fallback is not None:
                    final_response_text = stable_fallback
                    print(
                        "[Grounding] Stable-knowledge drafts remained invalid; Core used a "
                        "narrow deterministic concept fallback."
                    )
                else:
                    final_response_text = (
                        "I couldn't produce a reliable answer to that without crossing "
                        "the evidence limits for this turn."
                    )
                    print(
                        "[Personality] Stable-knowledge drafts remained invalid and no "
                        "deterministic concept fallback was available."
                    )

            elif core_epistemic_mode == "insufficient_user_context":
                try:
                    final_response_text = build_insufficient_user_context_fallback(user_input)
                except Exception:
                    final_response_text = None
                publication = publish_limitation_response(
                    text=final_response_text,
                    contract=core_answer_contract,
                    user_input=user_input,
                    conversation=conversation,
                    path="direct_missing_input_fallback",
                )
                final_response_text = publication.text
                print("[Epistemic] Missing-input fallback used; no lookup or guess performed.")

            elif core_epistemic_mode == "verification_declined":
                try:
                    final_response_text = build_verification_declined_fallback()
                except Exception:
                    final_response_text = None
                publication = publish_limitation_response(
                    text=final_response_text,
                    contract=core_answer_contract,
                    user_input=user_input,
                    conversation=conversation,
                    path="direct_verification_declined_fallback",
                )
                final_response_text = publication.text
                print("[Epistemic] No-browse fallback used; exact/current fact left unverified.")

            elif core_intent == "recommendation_request":
                final_response_text = build_recommendation_request_fallback(
                    user_input=user_input,
                    conversation=conversation,
                )
                print(
                    "[Grounding] Recommendation drafts remained invalid; Core used a "
                    "bounded useful recommendation fallback."
                )

            else:
                final_response_text = (
                    "I couldn't produce a reliable answer to that without crossing "
                    "the evidence limits for this turn."
                )

                print(
                    "[Personality] Drafts remained invalid; Core refused "
                    "to accept the last rejected draft."
                )

    else:
        final_response_text = (
            accepted_draft_text
            if accepted_draft_text is not None
            else str(
                response.message.content
                or ""
            ).strip()
        )

    if accepted_public_factual_verification is not None:
        try:
            # Observational only: ignore the record and preserve legacy text,
            # history, retries and publication for every verdict or failure.
            observe_public_factual_response(
                text=final_response_text, contract=core_answer_contract,
                research_result=public_research_result,
                evidence_packet=public_factual_evidence,
                verification_result=accepted_public_factual_verification,
                origin=accepted_public_factual_origin,
                user_input=user_input, client=client, model=active_local_model,
            )
        except Exception:
            pass

    # Store only the accepted/final turn. Rejected drafts and runtime
    # personality repair prompts do not pollute the conversation history.
    working_conversation = list(
        conversation
    )

    working_conversation.append({
        "role": "system",
        "content": get_runtime_context()
    })

    working_conversation.append({
        "role": "user",
        "content": user_input
    })

    working_conversation.append({
        "role": "assistant",
        "content": final_response_text
    })

    if not core_is_consequential_advice:
        record_accepted_relationship_response(
            response_text=final_response_text,
            relationship_context=relationship_context,
        )

    if opinion_subject and stance_ownership_frame is None:
        record_opinion_if_needed(
            subject=opinion_subject,
            response_text=final_response_text,
            existing_entry=opinion_entry,
            user_input=user_input,
            research_used=bool(
                grounded_research_evidence
            ),
        )

    return (
        final_response_text,
        working_conversation,
        None,
        None
    )


# --------------------------------------------------
# Main local provider
# --------------------------------------------------

def _get_response_impl(
    client,
    user_input,
    instructions,
    conversation=None,
    allow_cloud_escalation=False,
    core_answer_contract=None,
):
    # The trusted router passes a structured Core contract separately from
    # the model-facing instruction text. Never parse a second, weaker copy
    # when typed authority is available.
    if core_answer_contract is not None:
        if not (
            isinstance(core_answer_contract, AnswerContractRuntime)
            and core_answer_contract.source == "structured"
            and core_answer_contract.authority not in ("", "unknown")
        ):
            raise ValueError("Local provider requires valid structured Core authority.")

    # Start the lightweight daemon even when this turn is not creating a new
    # job. That lets durable paused/expired work from an earlier Mairon process
    # resume after Oliver's first interaction, without making the desktop a
    # prerequisite for keeping the job state alive.
    ensure_background_research_worker_started()

    (
        static_instructions,
        core_answer_contract_text,
    ) = split_static_and_turn_instructions(
        instructions
    )

    # The production router supplies Core's typed runtime explicitly.
    # Parsing a rendered contract remains only for legacy direct-provider
    # callers and tests; it never upgrades that text into router authority.
    if core_answer_contract is None:
        # Legacy direct provider caller, not an authorised router handoff.
        core_answer_contract = coerce_answer_contract_runtime(
            core_answer_contract_text
        )

    core_intent = _core_contract_value(
        core_answer_contract, "Intent"
    )
    core_epistemic_mode = _core_contract_value(
        core_answer_contract, "Epistemic mode"
    )

    # 11.6.6A: permission availability is not permission to request cloud
    # on Oliver's behalf. Only explicitly requested cloud turns expose it.
    # The calendar permission tool likewise requires an affirmative user ask.
    calendar_write_explicit = explicit_calendar_write_request(user_input)
    if calendar_write_explicit and core_intent in {
        None, "", "factual_question", "action_request",
    }:
        # Conservative fallback if a legacy Core contract failed to label an
        # explicit calendar-write request. This still only PROPOSES approval.
        core_intent = "calendar_event_creation_request"

    allow_cloud_escalation = should_expose_model_cloud(
        requested=allow_cloud_escalation,
        user_text=user_input,
        core_intent=core_intent,
    )


    from core.provider_state import bounded_local_history
    conversation = bounded_local_history(conversation)
    if conversation is None:
        conversation = [
            {
                "role": "system",
                "content": static_instructions
            }
        ]

    else:
        # Old Answer Contracts are turn-scoped and must never leak into a
        # future turn.
        conversation = strip_ephemeral_core_contracts(
            conversation
        )

    from core.local_write_authority import handle_prepared_local_write
    local_write_result = handle_prepared_local_write(user_input, conversation)
    if local_write_result is not None:
        return local_write_result

    # verification_declined is a provider-ingress invariant, not merely a
    # direct-conversation behaviour. Some no-browse prompts do not satisfy the
    # conversational fast-path heuristic, so handling this only inside
    # handle_direct_conversation lets the general tool/model loop bypass Core's
    # epistemic decision. Return the deterministic truthful answer here before
    # ANY specialised workflow, tool pool, or model generation can run.
    if (
        core_intent == "factual_question"
        and core_epistemic_mode == "verification_declined"
    ):
        try:
            final_response_text = build_verification_declined_fallback()
        except Exception:
            final_response_text = None
        publication = publish_limitation_response(
            text=final_response_text,
            contract=core_answer_contract,
            user_input=user_input,
            conversation=conversation,
            path="provider_ingress_verification_declined",
        )
        final_response_text = publication.text
        working_conversation = list(conversation)
        working_conversation.append({
            "role": "system",
            "content": get_runtime_context(),
        })
        working_conversation.append({
            "role": "user",
            "content": user_input,
        })
        working_conversation.append({
            "role": "assistant",
            "content": final_response_text,
        })
        print(
            "[Epistemic] Verification declined by Oliver at provider ingress; "
            "Core returned the deterministic no-browse fallback without model/tool generation."
        )
        return final_response_text, working_conversation, None, None

    # --------------------------------------------------
    # Continue a pending Night Routine v1 clarification.
    # --------------------------------------------------

    pending_night_routine = (
        get_pending_night_routine(
            conversation
        )
    )

    if pending_night_routine:
        pending_result = (
            handle_pending_night_routine_reply(
                client=client,
                user_input=user_input,
                conversation=conversation,
                pending=pending_night_routine
            )
        )

        if pending_result is not None:
            return pending_result

    # --------------------------------------------------
    # Resolve an explicit reply to Mairon's background-research permission
    # question before ordinary conversation. Unrelated turns do not consume the
    # proposal and continue normally.
    # --------------------------------------------------

    pending_research_proposal = (
        get_pending_research_proposal(
            conversation
        )
    )

    from core.workflow_continuity import active
    workflow = active()
    if (pending_research_proposal is None and workflow is not None
            and workflow.research_restatement_required
            and classify_research_permission_reply(user_input)):
        return _build_research_marker_result(conversation=conversation, user_input=user_input,
            answer="Please restate the public research topic so I can ask for fresh permission.")

    if pending_research_proposal:
        research_permission_result = (
            handle_pending_research_permission_reply(
                user_input=user_input,
                conversation=conversation,
                pending=pending_research_proposal,
            )
        )

        if research_permission_result is not None:
            return research_permission_result

    # --------------------------------------------------
    # Oliver may also create a background research job directly. An explicit
    # instruction is already permission, so no extra confirmation is required.
    # --------------------------------------------------

    explicit_research_result = (
        handle_explicit_background_research_request(
            user_input=user_input,
            conversation=conversation,
        )
    )

    if explicit_research_result is not None:
        return explicit_research_result

    # --------------------------------------------------
    # Ordinary weather questions use the dedicated weather
    # workflow before Qwen sees the general web tool pool.
    # --------------------------------------------------

    if is_direct_weather_request(
        user_input
    ):
        return handle_weather_request(
            client=client,
            user_input=user_input,
            conversation=conversation
        )

    # --------------------------------------------------
    # Conversational route follow-ups reuse the most recent
    # successful route state before the general model sees
    # the turn.
    # --------------------------------------------------

    previous_route_context = (
        get_latest_route_context(
            conversation
        )
    )

    from core.workflow_continuity import active, _route_reply
    if active() is not None and _route_reply(user_input) is not None and not previous_route_context:
        return _build_research_marker_result(conversation=conversation, user_input=user_input,
            answer="Please restate the route's origin, destination and travel mode so I can calculate that safely.")

    if previous_route_context:
        route_followup_result = (
            handle_route_followup_request(
                client=client,
                user_input=user_input,
                conversation=conversation,
                previous_context=(
                    previous_route_context
                )
            )
        )

        if route_followup_result is not None:
            return route_followup_result

        from core.workflow_continuity import current_entry
        if current_entry('route') is not None:
            return _build_research_marker_result(conversation=conversation, user_input=user_input,
                answer="Via stops are supported for driving. Please restate the origin, destination and travel mode for a different trip.")

    # --------------------------------------------------
    # New route/travel-time questions use a constrained
    # route-only workflow. This prevents words such as
    # "work" from accidentally sending Qwen into routine.
    # --------------------------------------------------

    if is_route_request(
        user_input
    ):
        route_result = handle_route_request(
            client=client,
            user_input=user_input,
            conversation=conversation
        )

        if route_result is not None:
            return route_result

    # --------------------------------------------------
    # Explicit morning greeting starts Morning Routine v1.
    # --------------------------------------------------

    if is_morning_routine_request(
        user_input
    ):
        return handle_morning_routine_request(
            client=client,
            user_input=user_input,
            conversation=conversation
        )

    # --------------------------------------------------
    # Explicit bedtime phrases start Night Routine v1.
    # --------------------------------------------------

    if is_night_routine_request(
        user_input
    ):
        return handle_night_routine_request(
            client=client,
            user_input=user_input,
            conversation=conversation
        )

    # --------------------------------------------------
    # Inbox-attention requests use their own constrained
    # private workflow.
    # --------------------------------------------------

    if is_inbox_attention_request(
        user_input
    ):
        return handle_inbox_attention_request(
            client,
            user_input,
            conversation
        )

    # --------------------------------------------------
    # Straightforward Gmail summary retrieval is Core-owned.
    # Do not ask Qwen whether it should use private Gmail.
    # --------------------------------------------------

    if is_recent_email_summary_request(
        user_input
    ):
        return handle_recent_email_summary_request(
            user_input=user_input,
            conversation=conversation,
        )

    # --------------------------------------------------
    # Overall day questions combine routine + Calendar.
    # --------------------------------------------------

    if is_day_overview_request(
        user_input
    ):
        return handle_day_overview_request(
            client,
            user_input,
            conversation
        )

    # --------------------------------------------------
    # Core-verified Gmail body reads are tool-free at the language layer.
    #
    # Core has already selected and read the exact message and placed the
    # verified body inside the Answer Contract. Qwen's only job here is to
    # summarise/explain that supplied evidence; it must not search Gmail again.
    # --------------------------------------------------

    if (
        _core_contract_value(
            core_answer_contract,
            "Intent",
        )
        == "email_read"
    ):
        return handle_direct_conversation(
            client=client,
            user_input=user_input,
            conversation=conversation,
            allow_cloud_escalation=allow_cloud_escalation,
            core_answer_contract=core_answer_contract,
        )

    # --------------------------------------------------
    # Ordinary conversation / explanation / banter uses a
    # tool-free personality path.
    #
    # Dedicated workflows above still take priority. Messages
    # that genuinely require external/private/current data keep
    # the normal general tool loop below.
    # --------------------------------------------------

    if (
        core_intent == "reason_from_supplied_premises"
        or is_user_stance_acknowledgement(user_input, core_answer_contract)
        or (
            core_intent != "calendar_event_creation_request"
            and should_use_direct_conversation(user_input)
        )
    ):
        return handle_direct_conversation(
            client=client,
            user_input=user_input,
            conversation=conversation,
            allow_cloud_escalation=allow_cloud_escalation,
            core_answer_contract=core_answer_contract,
        )

    base_conversation = list(
        conversation
    )

    working_conversation = list(
        conversation
    )

    if core_answer_contract:
        print(
            "[Core] Applying per-turn Answer Contract."
        )

        working_conversation.append({
            "role": "system",
            "content": render_answer_contract(core_answer_contract)
        })

    working_conversation.append({
        "role": "system",
        "content": get_runtime_context()
    })

    working_conversation.append({
        "role": "user",
        "content": user_input
    })

    if core_intent == "calendar_event_creation_request" and not calendar_write_explicit:
        answer = "I haven't created an event. Tell me explicitly if you'd like me to add it."
        safe_history = list(conversation)
        safe_history.append({"role": "user", "content": user_input})
        safe_history.append({"role": "assistant", "content": answer})
        return answer, safe_history, None, None

    if core_intent == "calendar_event_creation_request":
        # For a fully explicit user-authored title/date/time, Core can prepare
        # the approval deterministically. Do this before asking the model to
        # propose the same structured data: a missed tool call must never turn
        # a clear request into a fake "please restate" failure. This still
        # only returns a pending action; execution remains approval-gated.
        try:
            core_calendar = build_calendar_approval_from_user_request(
                user_input=user_input,
                timezone_name=os.getenv(
                    "MAIRON_TIMEZONE",
                    "Australia/Sydney",
                ),
            )
        except CalendarProposalError as exc:
            clarification = str(exc).strip() or (
                "Please provide an unambiguous calendar date and time."
            )
            safe_history = list(base_conversation)
            safe_history.append({"role": "user", "content": user_input})
            safe_history.append({"role": "assistant", "content": clarification})
            print("[Calendar] Core rejected an ambiguous/invalid user-authored proposal before approval.")
            return clarification, safe_history, None, None

        if core_calendar is not None:
            print("[Calendar] Core prepared a deterministic approval proposal from explicit user-authored details.")
            return None, base_conversation, None, core_calendar.action

        # Core already established explicit write intent. If a trustworthy
        # title could not be extracted, expose only a permission-request tool,
        # never an actual Calendar write tool.
        tools = [CALENDAR_EVENT_REQUEST_TOOL]
        working_conversation.append({
            "role": "system",
            "content": (
                "CORE CALENDAR ACTION: Oliver explicitly asked you to put an "
                "event on his calendar. You DO have a permission-request tool. "
                "Do not claim calendar creation is unavailable or that the "
                "event is already created. Resolve the requested title and "
                "local start/end dates using the supplied runtime clock; "
                "call request_calendar_event_creation to propose an approval "
                "preview. If essential timing is genuinely missing, ask only "
                "for the missing detail. Never execute a write yourself."
            ),
        })
    else:
        tools = list(OLLAMA_ACTION_TOOLS)
        if calendar_write_explicit:
            tools.append(CALENDAR_EVENT_REQUEST_TOOL)
        if allow_cloud_escalation:
            tools.append(CLOUD_ESCALATION_TOOL)

    require_web_read = (
        explicitly_requires_web_read(
            user_input
        )
    )

    require_email_read = (
        explicitly_requires_email_read(
            user_input
        )
    )

    tools_used = []
    any_tool_call_seen = False

    last_web_search_result = None
    last_email_search_result = None

    web_read_reminder_sent = False
    core_web_read_performed = False

    email_read_reminder_sent = False
    core_email_read_performed = False

    # A tool-capable model turn is never allowed to silently finish with an
    # empty user-visible answer. Empty output gets a focused retry; repeated
    # emptiness fails closed with a real message instead of printing nothing.
    empty_final_retries = 0
    max_empty_final_retries = 2
    calendar_action_retry_done = False

    tool_rounds = 0

    while True:
        tool_rounds += 1

        if tool_rounds > MAX_TOOL_ROUNDS:
            return (
                (
                    "I hit Mairon's maximum tool-processing "
                    "limit before completing the request."
                ),
                working_conversation,
                None,
                None
            )

        response = client.chat(
            model=get_local_model_name(),
            messages=working_conversation,
            tools=tools
        )

        tool_calls = (
            response.message.tool_calls
            or []
        )
        any_tool_call_seen = any_tool_call_seen or bool(tool_calls)

        # --------------------------------------------------
        # Calendar write permission request
        # --------------------------------------------------

        for tool_call in tool_calls:
            if (
                tool_call.function.name
                == "request_calendar_event_creation"
                and calendar_write_explicit
            ):
                arguments = normalise_tool_arguments(
                    tool_call.function.arguments
                )

                required_fields = [
                    "summary",
                    "start_time",
                    "end_time",
                ]

                missing_fields = [
                    field
                    for field in required_fields
                    if not arguments.get(field)
                ]

                if missing_fields:
                    working_conversation.append(
                        response.message
                    )

                    working_conversation.append({
                        "role": "tool",
                        "tool_name": (
                            "request_calendar_event_creation"
                        ),
                        "content": json.dumps({
                            "success": False,
                            "message": (
                                "Calendar creation request is "
                                "missing required fields: "
                                + ", ".join(
                                    missing_fields
                                )
                            )
                        })
                    })

                    break

                try:
                    validated_calendar = validate_calendar_proposal(
                        user_input=user_input,
                        model_arguments=arguments,
                        timezone_name=os.getenv(
                            "MAIRON_TIMEZONE",
                            "Australia/Sydney",
                        ),
                    )
                except CalendarProposalError as exc:
                    clarification = str(exc).strip() or (
                        "Please provide an unambiguous calendar date and time."
                    )
                    safe_history = list(base_conversation)
                    safe_history.append({"role": "user", "content": user_input})
                    safe_history.append({"role": "assistant", "content": clarification})
                    print("[Calendar] Core rejected an ambiguous/invalid proposal before approval.")
                    return clarification, safe_history, None, None

                pending_action = validated_calendar.action
                if validated_calendar.corrected:
                    print("[Calendar] Core canonicalised model timestamps from the user's explicit date/time.")

                return (
                    None,
                    base_conversation,
                    None,
                    pending_action
                )

        # --------------------------------------------------
        # Cloud permission request
        # --------------------------------------------------

        for tool_call in tool_calls:
            if (
                tool_call.function.name
                == "request_cloud_escalation"
                and allow_cloud_escalation
            ):
                arguments = normalise_tool_arguments(
                    tool_call.function.arguments
                )

                reason = arguments.get(
                    "reason",
                    (
                        "The local model believes this request "
                        "would benefit from cloud processing."
                    )
                )

                return (
                    None,
                    base_conversation,
                    reason,
                    None
                )

        # --------------------------------------------------
        # Qwen wants to provide final answer
        # --------------------------------------------------

        if not tool_calls:

            if core_intent == "calendar_event_creation_request":
                if not calendar_action_retry_done:
                    calendar_action_retry_done = True
                    working_conversation.append({
                        "role": "system",
                        "content": (
                            "Core has classified this as an EXPLICIT calendar "
                            "write request. Do not give a generic tool-access "
                            "disclaimer or falsely claim completion. The only "
                            "available tool requests Oliver's approval. Call "
                            "request_calendar_event_creation with the precise "
                            "proposal, if enough information was supplied. "
                            "Otherwise ask for the missing time or date."
                        ),
                    })
                    continue
                # Preserve an actual clarification, but never accept a false
                # success or bogus assertion that Calendar is unavailable.
                clarification = str(response.message.content or "").strip()
                if clarification.endswith("?") and not any(
                    marker in clarification.lower()
                    for marker in ("can't", "cannot", "don't have access", "not able")
                ):
                    working_conversation.append({
                        "role": "assistant", "content": clarification
                    })
                    return (clarification, working_conversation, None, None)
                fallback = (
                    "I couldn't prepare a reliable calendar-event approval "
                    "preview. No event was created. Please restate its "
                    "title, date, and start/end times."
                )
                working_conversation.append({
                    "role": "assistant", "content": fallback
                })
                return (fallback, working_conversation, None, None)

            response_content = str(
                response.message.content
                or ""
            ).strip()

            # Reasoning-only output is also empty for a known non-action
            # micro-act. Other tool/result lanes retain their existing handling.
            if (
                not any_tool_call_seen and not tools_used
                and build_empty_social_acknowledgement(
                    user_input=user_input, contract=core_answer_contract,
                ) is not None
            ):
                response_content = _strip_internal_reasoning_markup(response_content)

            if not response_content:
                empty_final_retries += 1

                working_conversation.append(
                    response.message
                )

                if (
                    empty_final_retries
                    <= max_empty_final_retries
                ):
                    print(
                        "[Core] Empty tool-loop response rejected; retrying."
                    )

                    working_conversation.append({
                        "role": "system",
                        "content": (
                            "Your previous response contained no user-visible answer "
                            "and no tool call. That is invalid. Complete Oliver's "
                            "original request now. If authoritative external/private "
                            "data is required, call the appropriate available tool. "
                            "Otherwise provide a non-empty final answer."
                        ),
                    })

                    continue

                fallback = (
                    build_empty_social_acknowledgement(
                        user_input=user_input, contract=core_answer_contract,
                    )
                    if not any_tool_call_seen and not tools_used else None
                )
                if fallback is None:
                    fallback = (
                        "I couldn't produce a usable answer for that request. "
                        "I rejected repeated empty model responses rather than "
                        "pretending the request was completed."
                    )

                working_conversation.append({
                    "role": "assistant",
                    "content": fallback,
                })

                return (
                    fallback,
                    working_conversation,
                    None,
                    None,
                )

            # ==============================================
            # Webpage read enforcement
            # ==============================================

            web_search_was_used = (
                "web_search" in tools_used
            )

            web_read_was_used = (
                "web_read" in tools_used
            )

            missing_required_web_read = (
                require_web_read
                and web_search_was_used
                and not web_read_was_used
            )

            if missing_required_web_read:

                if not web_read_reminder_sent:
                    working_conversation.append(
                        response.message
                    )

                    working_conversation.append({
                        "role": "system",
                        "content": (
                            "Oliver explicitly required you to read an actual "
                            "source before answering. You searched the web but "
                            "have not used web_read. Do not answer yet. "
                            "Choose the most relevant authoritative URL and "
                            "call web_read."
                        )
                    })

                    web_read_reminder_sent = True

                    continue

                if not core_web_read_performed:
                    candidate_url = (
                        get_best_search_url(
                            last_web_search_result
                        )
                    )

                    if candidate_url:
                        print(
                            "[Tool] Mairon Core required: web_read"
                        )

                        read_result = execute_tool(
                            "web_read",
                            {
                                "url": candidate_url,
                                "focus": user_input
                            }
                        )

                        tools_used.append(
                            "web_read"
                        )

                        core_web_read_performed = True

                        working_conversation.append({
                            "role": "system",
                            "content": (
                                "Mairon Core enforced Oliver's requirement "
                                "to read a source before answering.\n\n"
                                f"Source:\n{candidate_url}\n\n"
                                "Extracted content:\n"
                                f"{json.dumps(read_result)}\n\n"
                                "Answer the original question using the "
                                "content that was actually read."
                            )
                        })

                        continue

            # ==============================================
            # Gmail read enforcement
            # ==============================================

            email_search_was_used = (
                "find_emails" in tools_used
                or "get_recent_emails" in tools_used
            )

            email_read_was_used = (
                "read_email" in tools_used
            )

            missing_required_email_read = (
                require_email_read
                and email_search_was_used
                and not email_read_was_used
            )

            if missing_required_email_read:

                message_ids = get_email_message_ids(
                    last_email_search_result
                )

                if (
                    len(message_ids) == 1
                    and not core_email_read_performed
                ):
                    message_id = message_ids[0]

                    print(
                        "[Tool] Mairon Core required: read_email"
                    )

                    read_result = execute_tool(
                        "read_email",
                        {
                            "message_id": message_id
                        }
                    )

                    tools_used.append(
                        "read_email"
                    )

                    core_email_read_performed = True

                    working_conversation.append({
                        "role": "system",
                        "content": (
                            "Mairon Core enforced Oliver's requirement "
                            "to inspect the contents of the relevant email "
                            "before answering.\n\n"
                            "The selected email was read and returned:\n"
                            f"{json.dumps(read_result)}\n\n"
                            "Now answer Oliver's original question using "
                            "the actual email contents. Do not ask Oliver "
                            "whether you should read the email: it has "
                            "already been read."
                        )
                    })

                    continue

                if (
                    len(message_ids) > 1
                    and not email_read_reminder_sent
                ):
                    working_conversation.append(
                        response.message
                    )

                    working_conversation.append({
                        "role": "system",
                        "content": (
                            "Oliver's question requires information from "
                            "inside one of the matching emails. You have "
                            "only searched Gmail and have not used read_email. "
                            "Do not answer yet. Select the most relevant "
                            "message_id from the Gmail results and call "
                            "read_email."
                        )
                    })

                    email_read_reminder_sent = True

                    continue

                if (
                    len(message_ids) > 1
                    and not core_email_read_performed
                ):
                    message_id = message_ids[0]

                    print(
                        "[Tool] Mairon Core required: read_email"
                    )

                    read_result = execute_tool(
                        "read_email",
                        {
                            "message_id": message_id
                        }
                    )

                    tools_used.append(
                        "read_email"
                    )

                    core_email_read_performed = True

                    working_conversation.append({
                        "role": "system",
                        "content": (
                            "Mairon Core enforced the required Gmail read. "
                            "The most relevant available matching message "
                            "was read.\n\n"
                            f"{json.dumps(read_result)}\n\n"
                            "Answer Oliver using the contents that were "
                            "actually retrieved."
                        )
                    })

                    continue

            # ==============================================
            # Requirements satisfied
            # ==============================================

            working_conversation.append(
                response.message
            )

            return (
                response.message.content,
                working_conversation,
                None,
                None
            )

        # --------------------------------------------------
        # Execute normal model-requested tools
        # --------------------------------------------------

        working_conversation.append(
            response.message
        )

        for tool_call in tool_calls:
            tool_name = (
                tool_call.function.name
            )

            if tool_name in (
                "request_cloud_escalation",
                "request_calendar_event_creation",
            ):
                continue

            # Validate the original untrusted payload BEFORE any legacy
            # normaliser converts malformed JSON or lists into {}.
            arguments, argument_error = validate_tool_arguments(
                tool_name, tool_call.function.arguments
            )
            if argument_error is None:
                # Relative dates are resolved by Core, not model knowledge.
                arguments = enforce_core_date_for_tool(
                    tool_name=tool_name,
                    arguments=arguments,
                    user_input=user_input
                )

            print(
                f"[Tool] Mairon requested: {tool_name}"
            )

            advertised_names = [
                tool.get("function", {}).get("name") for tool in tools
            ]
            scope = provider_tool_scope(
                "local", current_turn_authority(), advertised_names,
            )
            with admitted_tools(scope):
                tool_result = (
                    {"success": False, "message": argument_error}
                    if argument_error is not None
                    else execute_tool(tool_name, arguments)
                )

            tools_used.append(
                tool_name
            )

            if tool_name == "web_search":
                last_web_search_result = (
                    tool_result
                )

            if tool_name in (
                "find_emails",
                "get_recent_emails",
            ):
                last_email_search_result = (
                    tool_result
                )

            working_conversation.append({
                "role": "tool",
                "tool_name": tool_name,
                "content": json.dumps(
                    tool_result
                )
            })

            if tool_name == "set_work_location":
                relative_date_instruction = ""

                if "tomorrow" in user_input.lower():
                    relative_date_instruction = (
                        " Oliver explicitly described this work-location "
                        "override as applying tomorrow. Preserve that "
                        "relative date correctly and do not call it today."
                    )

                working_conversation.append({
                    "role": "system",
                    "content": (
                        "The requested work-location update has now been processed. "
                        "Finish Oliver's original request immediately using the "
                        "set_work_location result already returned. Do not start a new "
                        "task and do not inspect Gmail, Calendar, weather, routes, memory, "
                        "the web, or any other source. The result includes alarm_sync. "
                        "If alarm_sync.action is routine_alarm_synchronised and its alarm "
                        "is enabled, you may say Mairon's stored wake alarm was updated to "
                        "that actual alarm time. If alarm_sync.action is preserved_manual, "
                        "state the actual manual alarm time instead of the routine "
                        "recommendation. If alarm_sync.action is preserved_disabled, do "
                        "not claim an alarm is active. Never confuse recommended_wake_time "
                        "with an actual alarm record. Also remember that the current build "
                        "does not yet have audible speaker/OS alarm playback attached, so "
                        "do not promise that it will physically ring. Keep the confirmation "
                        "brief and conversational, and do not mention tools, JSON, or "
                        "implementation details."
                        + relative_date_instruction
                    )
                })

                # Use a clean generation context so a stale date from an
                # earlier turn cannot override the fresh tool result.
                final_messages = get_isolated_system_context(
                    base_conversation
                )

                final_messages.append({
                    "role": "system",
                    "content": get_runtime_context()
                })

                final_messages.append({
                    "role": "user",
                    "content": user_input
                })

                final_messages.append({
                    "role": "system",
                    "content": (
                        "AUTHORITATIVE set_work_location result:\n"
                        f"{json.dumps(tool_result, ensure_ascii=False)}\n\n"
                        f"AUTHORITATIVE target date: {arguments.get('date')}. "
                        "Use only this date and this result when confirming the change. "
                        "Ignore any different date mentioned in prior dialogue. "
                        "The result includes alarm_sync. If alarm_sync.action is "
                        "routine_alarm_synchronised and its alarm is enabled, you may say "
                        "Mairon's stored wake alarm was updated to that actual alarm time. "
                        "If alarm_sync.action is preserved_manual, state the actual manual "
                        "alarm time instead of the routine recommendation. If it is "
                        "preserved_disabled, do not claim an alarm is active. The current "
                        "development build has no audible alarm playback yet. Keep the "
                        "confirmation brief, conversational, and grounded only in this result."
                        + relative_date_instruction
                    )
                })

                final_response = client.chat(
                    model=get_local_model_name(),
                    messages=final_messages
                )

                # Preserve normal conversation history even though generation
                # itself used the isolated authoritative context.
                working_conversation.append(
                    final_response.message
                )

                return (
                    final_response.message.content,
                    working_conversation,
                    None,
                    None
                )

            if tool_name in (
                "get_wake_alarm",
                "set_wake_alarm",
                "disable_wake_alarm",
                "get_routine_context",
            ):
                relative_date_instruction = ""

                if "tomorrow" in user_input.lower():
                    relative_date_instruction = (
                        " Oliver explicitly referred to tomorrow. Preserve that relative "
                        "date correctly and do not call it today."
                    )

                final_messages = get_isolated_system_context(
                    base_conversation
                )

                final_messages.append({
                    "role": "system",
                    "content": get_runtime_context()
                })

                final_messages.append({
                    "role": "user",
                    "content": user_input
                })

                final_messages.append({
                    "role": "system",
                    "content": (
                        f"AUTHORITATIVE {tool_name} result:\n"
                        f"{json.dumps(tool_result, ensure_ascii=False)}\n\n"
                        f"AUTHORITATIVE target date: {arguments.get('date')}. "
                        "Use only this date and this result. Ignore any different date "
                        "mentioned in prior dialogue. Do not start another task or inspect "
                        "anything else. For get_wake_alarm, answer whether the stored alarm "
                        "exists, whether it is enabled, and its actual time when relevant. "
                        "For set_wake_alarm, confirm the stored date and time. For "
                        "disable_wake_alarm, confirm the alarm is disabled. For "
                        "get_routine_context, answer from the returned routine/daily context. "
                        "Never turn a recommended wake time into an actual alarm unless the "
                        "result contains an enabled alarm record. The current development "
                        "build has no audible speaker/OS playback yet. Keep the response "
                        "brief and conversational, and do not mention JSON, tools, function "
                        "calls, or implementation details."
                        + relative_date_instruction
                    )
                })

                final_response = client.chat(
                    model=get_local_model_name(),
                    messages=final_messages
                )

                working_conversation.append(
                    final_response.message
                )

                return (
                    final_response.message.content,
                    working_conversation,
                    None,
                    None
                )


def _instruction_proposal(client, user_input, conversation, core_answer_contract):
    """Generate only public example operands. Core validates them before publication."""
    from core.cloud_obligations import INSTRUCTION_VERSION, require_compatible
    from core.instructional_answer import local_reference_example, public_instructions

    authority = current_turn_authority()
    if authority is None or authority.runtime is not core_answer_contract:
        raise ValueError("Local instructional request lacks its active Core contract.")
    decision = require_compatible(authority, user_input)
    if decision.profile != INSTRUCTION_VERSION or decision.allowed_tools:
        raise ValueError("Unsupported local instructional plan.")
    messages = [
        {"role": "system", "content": public_instructions(decision.request)},
        {"role": "user", "content": user_input},
    ]
    try:
        response = client.chat(model=get_local_model_name(), messages=messages,
                               stream=False, options={"num_predict": 512})
    except Exception:
        raise ValueError("The local instructional candidate could not be generated.") from None
    message = getattr(response, "message", None)
    text = getattr(message, "content", None)
    if (getattr(response, "done", None) is not True
            or getattr(response, "done_reason", None) not in (None, "stop")
            or getattr(response, "error", None) is not None
            or getattr(message, "role", None) != "assistant"
            or getattr(message, "tool_calls", None) or getattr(message, "images", None)
            or type(text) is not str or not text.strip() or len(text) > 4096
            or require_compatible(authority, user_input) is not decision):
        raise ValueError("The local instructional candidate was incomplete or ineligible.")
    # A prose-only local model needs no JSON transport support. Discard its
    # prose and compute an example from the same independently reviewed record.
    # The router still checks the complete candidate before publishing it.
    if not text.lstrip().startswith(("{", "[")):
        text = local_reference_example(decision.request)
    return text, conversation, None, None


def get_response(
    client,
    user_input,
    instructions,
    conversation=None,
    allow_cloud_escalation=False,
    core_answer_contract=None,
):
    """Provider-wide final safety boundary and foreground-interaction lease.

    The implementation is free to return a pending permission request. An
    unapproved calendar action is NEVER reported as completed here. A visible
    answer is checked once at the outermost provider boundary so specialised
    paths cannot bypass instruction-leak and false-completion protection.
    """
    begin_interactive_turn()
    try:
        active_runtime = getattr(current_turn_authority(), "runtime", None)
        if (getattr(active_runtime, "epistemic_mode", None) == "bounded_instructional_explanation"
                or getattr(core_answer_contract, "epistemic_mode", None) == "bounded_instructional_explanation"):
            return _instruction_proposal(client, user_input, conversation, core_answer_contract)
        with admitted_tools(
            internal_scope("local.specialised")
            if current_turn_authority() is not None
            else internal_scope("no_prepared_authority")
        ):
            result = _get_response_impl(
                client=client,
                user_input=user_input,
                instructions=instructions,
                conversation=conversation,
                allow_cloud_escalation=allow_cloud_escalation,
                core_answer_contract=core_answer_contract,
            )

        answer, updated_history, cloud_reason, pending_action = result
        # An approval request has no visible model answer to sanitise; Core
        # still owns the actual approval and execution flow.
        if not isinstance(answer, str) or not answer:
            return result

        # No Calendar write occurs inside this provider: it proposes only.
        safe_answer, violation = sanitise_visible_response(user_input, answer)
        if safe_answer != answer:
            updated_history = replace_visible_answer_in_history(
                updated_history, answer, safe_answer,
            )
            if violation:
                print("[Safety] Repaired final provider response: " + violation)

        return safe_answer, updated_history, cloud_reason, pending_action
    finally:
        end_interactive_turn()

