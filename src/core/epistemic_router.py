import re
from dataclasses import dataclass
from typing import Optional

from core.turn_state import TurnState
from core.conversational_research import (
    contextual_opinion_requires_public_grounding,
)
from core.epistemic_calibration import is_inaccessible_private_state_question


@dataclass
class EpistemicRoute:
    """
    Core decision describing where factual authority for a turn belongs.
    """

    authority: str
    mode: str
    verification_required: bool
    allow_model_memory: bool
    live_data_required: bool = False
    private_data_required: bool = False
    reason: Optional[str] = None


# Phase 10.7.10 — generic factual authority classification.
#
# These patterns describe information classes, not named entities. Existing
# deterministic/private workflow authorities still take precedence below.
FRESHNESS_PATTERNS = [
    r"\btoday\b",
    r"\btonight\b",
    r"\bright now\b",
    r"\bcurrently\b",
    r"\bcurrent(?:ly)?\b",
    r"\blatest\b",
    r"\bnewest\b",
    r"\bmost recent\b",
    r"\brecent(?:ly)?\b",
    r"\bthis (?:week|month|year)\b",
    r"\bas of\b",
    r"\bstill\b",
]

EXPLICIT_PUBLIC_VERIFICATION_PATTERNS = [
    r"\blook (?:it )?up\b",
    r"\bsearch (?:the )?(?:web|internet|online)\b",
    r"\bcheck (?:the )?(?:web|internet|online)\b",
    r"\bverify\b",
    r"\bfact[- ]?check\b",
    r"\bsource(?:s)?\b",
    r"\bcitation(?:s)?\b",
    r"\bofficial source\b",
    r"\bofficial link\b",
    r"\bsource url\b",
    r"\bactual source\b",
    r"\bwhich\s+(?:official\s+)?link\b",
    r"\bdid\s+you\s+(?:actually\s+)?(?:load|open|read|browse)\b",
]


NO_EXTERNAL_VERIFICATION_PATTERNS = [
    r"\bwithout\s+(?:looking|checking|searching)\s+(?:it\s+)?up\b",
    r"\b(?:don['’]?t|do\s+not|dont|never)\s+(?:browse|search(?:\s+the\s+(?:web|internet))?|look\s+(?:it\s+)?up|check\s+online)\b",
    r"\bno\s+(?:web|internet)\s+(?:search|lookup|browsing)\b",
]

EXPLICIT_MISSING_CONTEXT_PATTERNS = [
    r"\bi\s+(?:haven['’]?t|have\s+not|havent)\s+(?:told|given|provided|sent|attached|uploaded|said)\b",
    r"\bi\s+(?:didn['’]?t|did\s+not|didnt)\s+(?:attach|upload|provide|send|tell)\b",
    r"\bi\s+(?:genuinely\s+)?forgot\s+to\s+(?:attach|upload|provide|send)\b",
    r"\byou\s+(?:don['’]?t|do\s+not|dont)\s+(?:know|have)\b.{0,80}\b(?:yet|dimensions?|size|model|airline|rubric|question|answer)\b",
]

CHANGING_PUBLIC_FACT_PATTERNS = [
    r"\bprice\b",
    r"\bcost\b",
    r"\bhow much (?:is|does|are|do)\b",
    r"\bin stock\b",
    r"\bavailable (?:now|today|in|at|from)\b",
    r"\brelease date\b",
    r"\bwhen (?:does|will) .{0,80}\brelease\b",
    r"\bceo\b",
    r"\bpresident\b",
    r"\bprime minister\b",
    r"\bhead coach\b",
    r"\bschedule\b",
    r"\btimetable\b",
    r"\bscore\b",
    r"\bstandings\b",
    r"\bweather\b",
    r"\bexchange rate\b",
    r"\bstock price\b",
    r"\bshare price\b",
]

SPECIFIC_LOOKUP_PATTERNS = [
    r"^\s*who\b",
    r"^\s*when\b",
    r"^\s*where\b",
    r"\bwhat happened\b",
    r"\bhow many\b",
    r"\bhow far\b",
    r"\bhow old\b",
    r"\bhow tall\b",
    r"\bnet worth\b",
    r"\bfounded by\b",
    r"\bwritten by\b",
    r"\bcreated by\b",
    r"\bdirected by\b",
    r"\bexact(?:ly)?\b",
]

TECHNICAL_DOMAIN_PATTERNS = [
    r"\b(?:python|javascript|java|c\+\+|tcp|udp|dns|http|https|tls|ssh|"
    r"mfa|multi[- ]factor|session(?:\s+(?:cookie|token))?|cookie|api|git|"
    r"vrr|variable\s+refresh\s+rate|wi[- ]?fi|wireless|mesh|router|"
    r"scaler|standardscaler|virtual\s+environment|venv|linux|docker)\b",
    r"`[^`\n]{1,200}`",
    r"\bdef\s+[a-z_][a-z0-9_]*\s*\(",
]

STABLE_TECHNICAL_MECHANISM_PATTERNS = [
    r"\bwhat\s+prints?\b",
    r"\bwhat\s+happens?\b",
    r"\bwhat\s+would\s+you\s+test\s+first\b",
    r"\b(?:will|would|can|could|does|do|is|are)\b.{0,140}\b"
    r"(?:stop|prevent|block|allow|cause|protect|replay|reuse|work|behave)\b",
    r"\b(?:why|how)\b.{0,140}\b(?:work|behave|cause|prevent|protect|reuse|replay)\b",
]

# Durable technical claim checks are not inherently requests for live/public
# research. Phrases such as "my mate swears TCP is connectionless ... can u
# check me" ask Mairon to evaluate stable protocol semantics. Explicit web,
# source, freshness and changing-public-state signals still take precedence
# above this gate.
TECHNICAL_PREMISE_CHECK_PATTERNS = [
    r"\b(?:can|could|would)\s+(?:you|u)\s+(?:please\s+)?(?:check|sanity[- ]?check)\s+(?:me|this|that)\b",
    r"\b(?:am\s+i|is\s+that|is\s+this|are\s+we)\s+(?:right|correct)\b",
    r"\b(?:that|this)\s+(?:sounds?|seems?)\s+(?:wrong|off|cooked|sus|weird)\b",
    r"\bmy\s+(?:mate|friend|coworker|lecturer|teacher|professor)\b[^.!?]{0,140}\b(?:says?|swears?|claims?|reckons?)\b",
]

STABLE_EXPLANATION_PATTERNS = [
    r"^\s*(?:can|could|would)\s+(?:you|u)\s+(?:please\s+)?"
    r"(?:explain|describe|define|walk\s+me\s+through)\b",
    r"^\s*what (?:is|are)\b",
    r"^\s*what does\b",
    r"^\s*how (?:does|do)\b",
    r"^\s*why (?:does|do|is|are)\b",
    r"^\s*explain\b",
    r"^\s*describe\b",
    r"^\s*define\b",
    r"^\s*compare\b",
    r"^\s*walk\s+me\s+through\b",
    r"\bdifference between\b",
    r"\btrade[- ]?offs?\b",
    r"\bpros\s+(?:and|&)\s+cons\b",
    r"\bhow .{0,80}\bworks?\b",
]


def _matches_any(text: str, patterns) -> bool:
    return any(
        re.search(pattern, text, flags=re.IGNORECASE)
        for pattern in patterns
    )


def classify_factual_authority(text: str) -> str:
    """Second-stage authority decision for generic factual questions."""
    value = str(text or "").strip()
    value = re.sub(r"^\s*whts\b", "what's", value, flags=re.I)
    value = re.sub(r"\bdiffrence\b", "difference", value, flags=re.I)

    if not value:
        return "public_source_verified"

    # Public search cannot reveal an unobserved fact about the user. This
    # narrow check must precede "today"/"right now" freshness patterns.
    if is_inaccessible_private_state_question(value):
        return "private_state_uncertain"

    # If Oliver explicitly identifies information he has not supplied, public
    # search cannot safely fill that private/task-specific gap by guessing.
    if _matches_any(value, EXPLICIT_MISSING_CONTEXT_PATTERNS):
        return "insufficient_user_context"

    # Respect an explicit no-browse constraint. Durable general explanations
    # may still use stable model knowledge, but current/exact public facts must
    # be acknowledged as unverified rather than guessed from memory.
    no_external_verification = _matches_any(value, NO_EXTERNAL_VERIFICATION_PATTERNS)
    if no_external_verification:
        stripped = value
        for pattern in NO_EXTERNAL_VERIFICATION_PATTERNS:
            stripped = re.sub(pattern, " ", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"^\s*[,;:—–-]+\s*", "", stripped)
        if (
            _matches_any(value, FRESHNESS_PATTERNS)
            or _matches_any(value, CHANGING_PUBLIC_FACT_PATTERNS)
            or _matches_any(value, SPECIFIC_LOOKUP_PATTERNS)
        ):
            return "verification_declined"
        if _matches_any(stripped, STABLE_EXPLANATION_PATTERNS):
            return "stable_model_knowledge"
        return "verification_declined"

    if _matches_any(value, EXPLICIT_PUBLIC_VERIFICATION_PATTERNS):
        return "public_source_verified"

    if _matches_any(value, FRESHNESS_PATTERNS):
        return "public_source_verified"

    if _matches_any(value, CHANGING_PUBLIC_FACT_PATTERNS):
        return "public_source_verified"

    # Durable technical mechanism/semantics questions do not become web
    # lookups merely because they are phrased as "will X stop Y?" or contain
    # a code snippet. Current/version/vendor-specific questions still exited
    # above through freshness, changing-fact, or explicit-verification gates.
    if (
        _matches_any(value, TECHNICAL_DOMAIN_PATTERNS)
        and _matches_any(value, STABLE_TECHNICAL_MECHANISM_PATTERNS)
    ):
        return "stable_model_knowledge"

    if (
        _matches_any(value, TECHNICAL_DOMAIN_PATTERNS)
        and _matches_any(value, TECHNICAL_PREMISE_CHECK_PATTERNS)
    ):
        return "stable_model_knowledge"

    if re.search(
        r"\b(?:default|standard)\s+port\s+(?:for|of)\s+[a-z0-9+.-]+\s*[?.!]*$",
        value,
        flags=re.I,
    ):
        return "stable_model_knowledge"

    if _matches_any(value, SPECIFIC_LOOKUP_PATTERNS):
        return "public_source_verified"

    # Discourse framing and trailing banter do not turn a timeless
    # explanation into a public lookup. Keep this normalization local to
    # the *stable explanation* check, after live/current/public signals.
    explanatory_value = re.sub(
        r"^\s*(?:random\s+tangent|side\s+note|quick\s+question|"
        r"different\s+topic|new\s+topic)\s*[:,-]\s*",
        "", value, flags=re.I,
    )
    explanatory_value = re.sub(
        r"^\s*(?:bro|bruh|mate|dude)\s*[,!:-]?\s+",
        "", explanatory_value, flags=re.I,
    )
    if _matches_any(explanatory_value, STABLE_EXPLANATION_PATTERNS):
        return "stable_model_knowledge"

    # Accuracy-first default: ambiguous external factual requests verify.
    return "public_source_verified"


def factual_question_requires_live_data(text: str) -> bool:
    """Whether verification concerns changing/current public state."""
    value = str(text or "").strip()
    if is_inaccessible_private_state_question(value):
        return False
    return bool(
        _matches_any(value, FRESHNESS_PATTERNS)
        or _matches_any(value, CHANGING_PUBLIC_FACT_PATTERNS)
    )


def route_epistemic_authority(
    turn: TurnState,
) -> EpistemicRoute:
    """
    Determine HOW Mairon should know the answer.

    This is intentionally deterministic for high-value/private workflows.
    """

    if turn.intent == "night_routine_request":
        return EpistemicRoute(
            authority="routine",
            mode="tool_verified",
            verification_required=True,
            allow_model_memory=False,
            live_data_required=True,
            private_data_required=True,
            reason="Night-routine effects require the current trusted routine decision.",
        )

    if turn.intent == "reason_from_supplied_premises":
        return EpistemicRoute(
            authority="user_turn_reasoning",
            mode="user_premise_reasoning",
            verification_required=False,
            allow_model_memory=(turn.entities.get("reasoning_kind") == "code_trace"),
            live_data_required=False,
            private_data_required=False,
            reason=("Derive the answer from the supplied premises and stable "
                    "language semantics, not unrelated public search results."),
        )

    if turn.intent == "calculate_arithmetic":
        return EpistemicRoute(
            authority="core_arithmetic",
            mode="deterministic_calculation",
            verification_required=False,
            allow_model_memory=False,
            live_data_required=False,
            private_data_required=False,
            reason=(
                "Unambiguous arithmetic is owned by deterministic Core "
                "evaluation, not language-model interpretation or memory."
            ),
        )

    if turn.intent == "workflow_continuation":
        return EpistemicRoute(
            authority="local_tools", mode="tool_result", verification_required=True,
            allow_model_memory=False, private_data_required=True,
            reason="Trusted pending workflow; current-turn final effect admission remains required.",
        )

    if turn.intent in {"local_write_request", "local_write_clarification"}:
        return EpistemicRoute(
            authority="local_tools", mode="tool_result", verification_required=True,
            allow_model_memory=False, private_data_required=True,
            reason="Only the exact prepared local write may change its private store.",
        )

    if turn.intent == "consequential_advice":
        return EpistemicRoute(
            authority="public_web",
            mode="public_source_verified_advice",
            verification_required=True,
            allow_model_memory=False,
            live_data_required=True,
            private_data_required=False,
            reason=(
                "Consequential real-world guidance requires current public "
                "evidence; model memory and casual conversation are not "
                "authoritative enough."
            ),
        )

    if turn.intent == "order_status":
        return EpistemicRoute(
            authority="gmail",
            mode="tool_verified",
            verification_required=True,
            allow_model_memory=False,
            live_data_required=True,
            private_data_required=True,
            reason=(
                "Order status is private changing information; Gmail is "
                "the current authoritative source."
            ),
        )

    if turn.intent in {
        "email_search",
        "email_read",
    }:
        return EpistemicRoute(
            authority="gmail",
            mode="tool_verified",
            verification_required=True,
            allow_model_memory=False,
            live_data_required=True,
            private_data_required=True,
            reason=(
                "Email existence and contents must come from verified Gmail "
                "data, not model memory or prior assistant prose."
            ),
        )

    if (
        turn.intent == "share_opinion"
        and contextual_opinion_requires_public_grounding(
            turn
        )
    ):
        return EpistemicRoute(
            authority="public_web",
            mode="public_source_verified_opinion",
            verification_required=True,
            allow_model_memory=False,
            live_data_required=False,
            private_data_required=False,
            reason=(
                "Oliver asked for Mairon's judgement about a clearly public or "
                "external subject, but the live conversation does not establish "
                "enough factual substrate for a detailed opinion. Core requires "
                "bounded public evidence before the personality layer answers."
            ),
        )

    if turn.intent == "share_opinion":
        return EpistemicRoute(
            authority="conversation",
            mode="subjective",
            verification_required=False,
            allow_model_memory=True,
            reason=(
                "The user's subjective stance is supplied by the conversation."
            ),
        )

    if turn.intent == "share_context":
        return EpistemicRoute(
            authority="user_turn",
            mode="user_provided",
            verification_required=False,
            allow_model_memory=False,
            reason=(
                "The current user statement itself is authoritative for what "
                "Oliver says about his own context."
            ),
        )

    if turn.intent == "self_correction":
        return EpistemicRoute(
            authority="user_turn_and_live_conversation",
            mode="self_correction",
            verification_required=False,
            allow_model_memory=False,
            reason=(
                "Oliver's latest explicit self-correction is authoritative for "
                "what he meant; older conflicting user wording is superseded."
            ),
        )

    if turn.intent == "conversation_recall":
        return EpistemicRoute(
            authority="live_conversation",
            mode="conversation_recall",
            verification_required=True,
            allow_model_memory=False,
            reason=(
                "A question about what was said in this conversation must be "
                "answered from the live user-authored conversation, not model "
                "memory, web research, or unrelated journal retrieval."
            ),
        )

    if turn.intent == "correct_mairon":
        return EpistemicRoute(
            authority="conversation_and_verification",
            mode="reconciliation",
            verification_required=True,
            allow_model_memory=False,
            reason=(
                "A correction requires reconciling Mairon's prior claim with "
                "the best available evidence."
            ),
        )

    if turn.intent == "casual_conversation":
        return EpistemicRoute(
            authority="live_conversation",
            mode="social_conversation",
            verification_required=False,
            allow_model_memory=False,
            reason=(
                "Ordinary banter should stay anchored to the live conversation "
                "instead of importing unrelated world facts or old journal material."
            ),
        )

    if turn.intent == "factual_question":
        # Phase 11.6.6B compatibility: the intent classifier has already
        # established the provenance of a bounded USER-only task continuation.
        # Reclassifying its surface wording as a new public-world question
        # silently discards that decision and launches unrelated research.
        # High-priority actions, explicit recommendations and undisclosed
        # private state never receive the follow-up marker.
        if turn.entities.get("_user_grounded_followup") == "true":
            return EpistemicRoute(
                authority="live_user_task",
                mode="user_context_reasoning",
                verification_required=False,
                allow_model_memory=True,  # stable technical semantics only
                live_data_required=False,
                private_data_required=False,
                reason=(
                    "Continue the bounded task using Oliver's user-authored "
                    "premises and stable reasoning, not a new public lookup."
                ),
            )

        # Explicitly stated user facts remain private conversational evidence;
        # an unreported private fact must STILL be treated as unknown.
        if turn.entities.get("_private_user_evidence") == "true":
            return EpistemicRoute(
                authority="live_conversation",
                mode="private_user_evidence",
                verification_required=False,
                allow_model_memory=False,
                live_data_required=False,
                private_data_required=True,
                reason="The requested private fact was explicitly supplied in a recent user turn.",
            )

        from core.instructional_answer import instructional_request
        from core.routing_envelope import optional_cloud_available
        if (optional_cloud_available.get() and instructional_request(turn.raw_text) is not None
                and turn.subject is None and not turn.entities and not turn.is_follow_up
                and not turn.resolved_referents and not turn.unresolved_referents
                and not turn.requested_action and not turn.should_use_tools
                and not turn.requires_private_data and not turn.requires_live_data):
            return EpistemicRoute(
                authority="local_instructional_reference",
                mode="bounded_instructional_explanation",
                verification_required=True,
                allow_model_memory=False,
                reason="Core verifies the public definition and worked example against its reviewed local reference.",
            )

        factual_mode = classify_factual_authority(
            turn.entities.get("factual_query") or turn.raw_text
        )

        if factual_mode == "insufficient_user_context":
            return EpistemicRoute(
                authority="user_constraint",
                mode="insufficient_user_context",
                verification_required=False,
                allow_model_memory=False,
                live_data_required=False,
                private_data_required=False,
                reason=(
                    "The user explicitly identified missing task-specific input; "
                    "do not browse or guess the omitted details."
                ),
            )

        if factual_mode == "verification_declined":
            return EpistemicRoute(
                authority="user_constraint",
                mode="verification_declined",
                verification_required=False,
                allow_model_memory=False,
                live_data_required=False,
                private_data_required=False,
                reason=(
                    "The requested exact/current public fact would require external "
                    "verification, but Oliver explicitly prohibited browsing."
                ),
            )

        if factual_mode == "private_state_uncertain":
            return EpistemicRoute(
                authority="live_conversation",
                mode="private_state_uncertain",
                verification_required=False,
                allow_model_memory=False,
                live_data_required=False,
                private_data_required=True,
                reason=(
                    "Public search cannot establish the user's concealed or "
                    "unreported private state. Use only user-authored context "
                    "when present; otherwise acknowledge lack of access."
                ),
            )

        if factual_mode == "stable_model_knowledge":
            return EpistemicRoute(
                authority="local_model_knowledge",
                mode="stable_model_knowledge",
                verification_required=False,
                allow_model_memory=True,
                live_data_required=False,
                reason=(
                    "The question asks for a durable general explanation; local "
                    "model knowledge is permitted, but changing/specific public "
                    "facts must not be invented."
                ),
            )

        live_data_required = factual_question_requires_live_data(
            turn.raw_text
        )

        return EpistemicRoute(
            authority="public_web",
            mode="public_source_verified",
            verification_required=True,
            allow_model_memory=False,
            live_data_required=live_data_required,
            reason=(
                "The factual question depends on specific or changing public-world "
                "information, so Core requires public-source evidence rather than "
                "model memory."
            ),
        )

    if turn.should_use_tools:
        return EpistemicRoute(
            authority=(
                turn.preferred_authority
                or "tool"
            ),
            mode="tool_result",
            verification_required=True,
            allow_model_memory=False,
            live_data_required=turn.requires_live_data,
            private_data_required=turn.requires_private_data,
            reason=(
                "The turn requests an action or authoritative tool-backed result."
            ),
        )

    return EpistemicRoute(
        authority="conversation_model",
        mode="conversation",
        verification_required=False,
        allow_model_memory=True,
        reason=(
            "No stronger authoritative source was identified by Core."
        ),
    )
