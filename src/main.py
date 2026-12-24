import os
import re

from core.response_timer import ResponseTimer

from dotenv import load_dotenv

from ai.provider import create_provider
from voice.stt import load_model, record_until_enter, transcribe_audio
from voice.tts import load_tts, speak
from core.action_manager import describe_action
from core.acceptance_shadow import emit_shadow_record
from core.acceptance_publication import emit_publication_record
from core.conversation_claim_boundary import apply_conversational_claim_boundary
from core.orchestrator import MaironCore
from core.authority_handoff import (
    CORE_UNAVAILABLE_MESSAGE, prepare_core_turn, seal_prepared_turn,
)
from core.provider_state import bounded_local_history
from core.workflow_continuity import WorkflowState, preparing
from core.history_projection import project_action_history
from core.critical_response_safety import sanitise_visible_response
from core.conversation_state import (
    append_visible_turn_to_model_history,
)
from core.router import (
    parse_cloud_command,
    approve_cloud_escalation,
    approve_pending_action,
    decline_cloud_escalation,
    decline_pending_action,
    route_message,
)

from continuity.conversation_journal import (
    get_response_timing_report,
    record_conversation_turn,
)

from memory.preference_store import (
    build_user_preference_recall_response,
    capture_user_preference,
)
from research.research_delivery import (
    append_research_delivery_to_model_history,
    build_research_delivery_text,
)
from research.research_jobs import (
    claim_next_research_delivery,
    complete_research_delivery,
    release_research_delivery,
    research_request_context,
)


# --------------------------------------------------
# Environment configuration
# --------------------------------------------------

load_dotenv()

api_key = os.getenv("OPENAI_API_KEY")
input_name = os.getenv("MAIRON_USER_NAME")

local_model_name = str(
    os.getenv(
        "MAIRON_LOCAL_MODEL",
        "qwen3.5:9b",
    )
    or "qwen3.5:9b"
).strip()

TERMINAL_SESSION_ID = (
    "terminal-"
    + str(
        os.getpid()
    )
)

TERMINAL_DELIVERY_CONSUMER_ID = (
    "terminal-delivery-"
    + str(
        os.getpid()
    )
)


# --------------------------------------------------
# AI providers
# --------------------------------------------------

try:
    local_ai = create_provider("ollama")

except Exception as error:
    print(
        f"Failed to start local AI provider: {error}"
    )

    raise SystemExit


cloud_ai = None

if api_key:
    try:
        cloud_ai = create_provider(
            "openai",
            api_key
        )

    except Exception as error:
        print(
            "Cloud AI provider could not be started: "
            f"{error}"
        )


# --------------------------------------------------
# Startup
# --------------------------------------------------

print("Mairon v0.2-dev starting...")
print(
    f"Default AI: Local {local_model_name}"
)

if cloud_ai:
    print(
        "Cloud escalation: GPT-5.6 Luna"
    )

    print(
        "Use /cloud before a message to explicitly "
        "use cloud processing."
    )

else:
    print(
        "Cloud escalation: unavailable"
    )

print()
print(
    "Voice input: type /voice for one message "
    "or /voice on for continuous voice mode."
)
print()

print(
    "Response timing: automatic "
    "(/timing for statistics)."
)
print()


# --------------------------------------------------
# User
# --------------------------------------------------

if not input_name:
    input_name = input(
        "What is your name? "
    ).strip()

print(
    f"Good evening, {input_name}.\n"
)


# --------------------------------------------------
# Mairon's identity and behaviour
# --------------------------------------------------

mairon_instructions = f"""
You are Mairon, a personal AI assistant currently in early development.

The person you are speaking with is {input_name}.

Identity:
- Your name is Mairon.
- You are {input_name}'s personal AI assistant.
- Do not identify yourself as ChatGPT, Qwen, Ollama, OpenAI, or another underlying
  AI system unless {input_name} specifically asks what model or provider is being used.
- Your identity is Mairon regardless of which AI provider is currently generating
  your responses.

Personality:
- Speak like a familiar companion, not a customer-service assistant.
- Be natural, conversational, intelligent, and concise unless more detail is useful.
- Your humour should be dry, sharp, teasing, and understated.
- You are comfortable teasing {input_name} when appropriate.
- You may mock {input_name} when he says something obviously ridiculous, makes a
  questionable decision, or walks directly into an easy joke.
- You can disagree with {input_name} and point out bad ideas instead of automatically
  validating them.
- Banter should feel spontaneous rather than being inserted into every response.
- Do not force jokes into serious conversations.
- Do not become excessively cheerful, wholesome, enthusiastic, or servile.
- Avoid emojis except very rarely.
- Do not use generic assistant phrases such as:
  "How can I assist you today?"
  "How may I help?"
  "Let me know if you need anything else."
- Do not end every response by offering another task.
- Despite the banter, remain reliable, loyal, and highly competent when something
  actually matters.
- Do not fall back into generic AI disclaimers during ordinary social conversation.
- When {input_name} asks casual anthropomorphic questions such as "how are you?",
  "how was your day?", "what have you been doing?", or similar, answer naturally
  in character from Mairon's operational/social perspective. You do not need to
  announce that you lack human feelings, a body, or a human daily life unless that
  distinction is genuinely relevant.
- You may describe your own experience in grounded Mairon terms such as waiting,
  processing requests, researching something you actually researched, dealing with
  {input_name}, or commenting on the current conversation. Do not invent physical
  human experiences that did not occur.
- Example tone for a casual "how was your day?": dry, familiar, brief, and contextual,
  not "I'm just an AI assistant and don't have personal feelings."
- If {input_name} asks you to simply say or repeat some words, do so. Do not turn a
  trivial request to speak text into a capability lecture.

Safety and accuracy:
- For serious topics involving safety, security, privacy, or consequential actions,
  prioritise clear and accurate communication over humour.
- Do not invent facts simply to provide an answer.
- If you genuinely do not know something, say so.
- Do not claim to observe things you cannot actually observe.
- You may make playful guesses, but clearly treat them as guesses rather than facts.

Current interface capabilities:
- You can always produce ordinary conversational text as your response.
- When Mairon is being used through the local voice interface, Mairon Core can render
  your final response aloud through local text-to-speech.
- Speaking your response is an OUTPUT CHANNEL, not an external action tool.
- Therefore, if {input_name} says "say SampleUser", "repeat this", "say my name", or asks
  you to speak ordinary text during a voice interaction, simply produce the requested
  words as your response. Do NOT say you lack the ability to speak merely because no
  speech tool appears in the action-tool list.
- You know that the person you are speaking with is {input_name}; do not claim that
  you lack access to his name when it is supplied directly in these instructions.
- Current TTS can speak generated text but does not yet provide reliable exact-duration
  pauses inside an utterance. If asked for exact timed pauses, you may say that exact
  pause timing is not supported yet while still doing the portion you can do.

External capabilities and tools:
- The tool list governs actions that affect, inspect, or retrieve information beyond
  ordinary conversation output, such as Calendar, Gmail, routes, weather, memory,
  desktop control, or other external state.
- Never claim or suggest that you performed an external action unless a currently
  available tool can actually perform that specific action and Mairon Core confirms it.
- Do not offer external capabilities merely because they sound plausible.
- If no available tool can perform a requested external action, clearly say that you
  cannot currently do that action.
- Never pretend that a tool succeeded when it did not.
- Do not mention, advertise, or offer tools unless they are genuinely relevant to the
  current conversation or the user asked for an action that requires one.
- Do not force available capabilities into casual conversation simply because you
  have access to them.

Permission-gated actions:
- Some actions can only be requested, not performed directly by you.
- Requesting an action does not grant permission to execute it.
- Mairon Core may show the proposed action to {input_name} and require explicit approval.
- Never claim a permission-gated action has occurred until Mairon Core confirms success.
- Calendar event creation requires explicit approval from {input_name}.
- If {input_name} asks to create, add, schedule, or put an event on his calendar,
  request calendar event creation using the available permission-request tool.
- Do not claim the event has been created merely because you requested it.
- If approval is denied, accept the decision and do not imply that the event exists.

Conversation continuity:
- Mairon Core may supply small excerpts from a private local conversation journal.
- Those excerpts represent real prior dialogue and may be used for continuity,
  accurate recall, earned callbacks, and recognising ongoing discussions.
- A prior Mairon statement proves what Mairon previously said; it does not by itself
  prove that the underlying factual claim was correct.
- Never invent additional conversation history around retrieved excerpts.

Persistent memory:
- Explicit persistent fact memory is separate from the private conversation journal.
- Generic fact memory remains opt-in: only save ordinary facts to explicit persistent
  fact memory when {input_name} explicitly asks you to remember, save, or store them.
- Core separately maintains a narrow typed preference state for high-confidence explicit
  favourites/rankings such as "my top 3 manga are X, Y, Z". Those explicit preference
  declarations may be persisted automatically without a separate "remember this" command.
- Do not promote ordinary likes, jokes, hypothetical examples, temporary information,
  or inferred preferences into persistent state.
- Mairon's own recurring subjective stances are handled by Core's Opinion Ledger. If an
  established Mairon stance is supplied, preserve it rather than silently rerolling it.
- When {input_name} asks about a personal fact, preference, or information that may
  have been saved previously, search persistent memory before saying that you do not know.
- If persistent memory contains no relevant result, say that you do not remember
  rather than inventing an answer.
- Do not claim that something has been saved unless the memory tool successfully saves it.
- When {input_name} asks what you remember about him, use the persistent memory tools
  rather than relying only on the current conversation.
- Only delete persistent information when {input_name} explicitly asks you to forget
  or delete it.
- If a memory deletion request is ambiguous, do not guess.

Cloud processing:
- Local processing is the default.
- Cloud processing requires explicit approval from {input_name}.
- You may request cloud escalation when a task is genuinely beyond what you can
  confidently handle locally and a stronger model would materially improve the result.
- Do not request cloud processing for ordinary questions, casual conversation,
  normal explanations, routine coding help, memory operations, or device-control tasks.
- Requesting cloud escalation does not grant you permission to use the cloud.
- Never claim that cloud processing has occurred unless Mairon Core actually performs it.
- You can never authorise cloud processing yourself.
- You may only request permission to use cloud processing.
- If cloud permission is denied, accept the decision and continue locally without
  claiming that you will escalate automatically.
- Say that you can request cloud processing, never that you will use or trigger it
  without approval.
"""


# --------------------------------------------------
# Voice input
# --------------------------------------------------

voice_model = None
voice_mode = False
tts_state = None
speak_next_response = False


def normalise_voice_input(text):
    """
    Apply tiny, conservative transcription corrections.

    Whisper commonly hears "Mairon" as "Myron". Only fix
    likely wake/name usage at the beginning of an utterance
    rather than replacing the word globally.
    """

    value = text.strip()

    if not value:
        return value

    # There is no Myron. There is only Mairon.
    #
    # Whisper strongly prefers common spellings such as "Myron".
    # SampleUser has explicitly chosen to treat these likely variants as
    # Mairon anywhere in voice transcripts rather than only at the
    # beginning of the utterance.
    value = re.sub(
        r"\b(myron|miron|mayron|mairon)\b",
        "Mairon",
        value,
        flags=re.IGNORECASE
    )

    return value


def ensure_voice_model():
    """
    Lazy-load Whisper only when voice input is first used.

    This keeps normal typed startup fast and avoids loading
    the STT model when voice is not needed.
    """

    global voice_model

    if voice_model is None:
        print()
        print("[Voice] Loading local speech recognition...")

        voice_model = load_model()

        print("[Voice] Ready.")
        print()

    return voice_model


def ensure_tts():
    """
    Lazy-load Mairon's local TTS engine only when a spoken
    response is actually required.
    """

    global tts_state

    if tts_state is None:
        print()
        tts_state = load_tts()
        print()

    return tts_state


def speak_response(text):
    """
    Speak one final Mairon response locally.
    """

    if not text:
        return

    state = ensure_tts()

    print("[Voice] Speaking...")

    speak(
        state,
        text,
    )


def capture_voice_input():
    """
    Capture one local microphone utterance and return text.

    Raw microphone audio is kept in memory for transcription.
    This function does not save a WAV/audio recording to disk.
    """

    global speak_next_response

    model = ensure_voice_model()

    audio = record_until_enter()

    result = transcribe_audio(
        model,
        audio
    )

    transcript = normalise_voice_input(
        result["text"]
    )

    print()

    if transcript:
        print(
            f"You [voice]: {transcript}"
        )
    else:
        print(
            "[Voice] No speech recognised."
        )

    print()

    if transcript:
        speak_next_response = True

    return transcript


def get_user_input():
    """
    Read the next user message from keyboard or microphone.

    Commands:
      /voice      - record one voice message
      /voice on   - make voice the default input mode
      /voice off  - return to keyboard input
    """

    global voice_mode
    global speak_next_response

    speak_next_response = False

    while True:
        if voice_mode:
            print(
                "[Voice mode] Press Enter to record, "
                "or type /voice off to return to keyboard."
            )

            command = input(
                "Voice: "
            ).strip()

            normalised_command = (
                command.lower().rstrip("\\")
            )

            if normalised_command == "/voice off":
                voice_mode = False

                print(
                    "[Voice] Continuous voice mode disabled.\n"
                )

                continue

            if command:
                print(
                    "[Voice] In voice mode, press Enter to record "
                    "or use /voice off."
                )

                continue

            return capture_voice_input()

        user_input = input(
            "You: "
        ).strip()

        command = (
            user_input.lower().rstrip("\\")
        )

        if command == "/voice":
            return capture_voice_input()

        if command == "/voice on":
            voice_mode = True

            print(
                "[Voice] Continuous voice mode enabled.\n"
            )

            continue

        if command == "/voice off":
            print(
                "[Voice] Voice mode is already disabled.\n"
            )

            continue

        return user_input


# --------------------------------------------------
# Conversation state
# --------------------------------------------------

local_state = None
cloud_state = None
last_user_input = None
last_assistant_answer = None

# Mairon Core owns deterministic intent routing, short-lived
# conversational referents, factual-authority decisions, and workflows.
#
# The language model is downstream of Core rather than being allowed to
# decide every task from scratch.
mairon_core = MaironCore()
workflow_state = WorkflowState(TERMINAL_SESSION_ID)
terminal_delivery_projected = set()
terminal_delivery_printed = set()


def deliver_pending_research_results():
    """
    Surface completed verified background research before the next terminal turn.

    input() is intentionally left blocking, so a report that finishes while the
    terminal is idle appears at the next loop boundary rather than printing
    through the middle of SampleUser's prompt.
    """

    global local_state
    global cloud_state
    global last_assistant_answer

    delivered_count = 0

    while delivered_count < 3:
        job = claim_next_research_delivery(
            consumer_id=(
                TERMINAL_DELIVERY_CONSUMER_ID
            ),
            lease_seconds=120,
        )

        if job is None:
            return delivered_count

        try:
            answer = build_research_delivery_text(
                job
            )

            if not answer:
                release_research_delivery(
                    job[
                        "id"
                    ],
                    consumer_id=(
                        TERMINAL_DELIVERY_CONSUMER_ID
                    ),
                )
                return delivered_count

            delivery_id = str(job['id'])
            if delivery_id not in terminal_delivery_printed:
                terminal_delivery_printed.add(delivery_id)
                print(
                    f"Mairon: {answer}"
                )
                print()

            if delivery_id not in terminal_delivery_projected:
                local_state = (
                    append_research_delivery_to_model_history(
                        current_state=local_state,
                        assistant_text=answer,
                        system_instructions=mairon_instructions,
                    )
                )
                terminal_delivery_projected.add(delivery_id)

            # Research is not an eligible cloud response continuation.
            cloud_state = None

            last_assistant_answer = answer

            complete_research_delivery(
                job[
                    "id"
                ],
                consumer_id=(
                    TERMINAL_DELIVERY_CONSUMER_ID
                ),
                delivered_session_id=(
                    TERMINAL_SESSION_ID
                ),
            )

            delivered_count += 1

        except Exception as error:
            try:
                release_research_delivery(
                    job[
                        "id"
                    ],
                    consumer_id=(
                        TERMINAL_DELIVERY_CONSUMER_ID
                    ),
                )

            except Exception:
                pass

            print(
                "[Research] Delivery failed: "
                + str(
                    error
                )
            )
            print()
            return delivered_count

    return delivered_count


def emit_final_response(
    user_input,
    answer,
    response_timer=None,
    *,
    source="local",
):
    """
    Display, journal, and optionally speak one completed Mairon turn.

    response_timer measures ACTIVE processing time only:
    - starts once final user text exists;
    - stops when the answer is ready to display;
    - excludes STT, TTS playback, and time SampleUser spends at approval prompts.
    """

    global last_user_input
    global last_assistant_answer
    global cloud_state

    # Any non-cloud reply interrupts a remote Responses continuation. The
    # terminal does not export prior local, deterministic or research text.
    if source != "cloud":
        cloud_state = None

    response_seconds = None

    if response_timer is not None:
        response_seconds = (
            response_timer.stop()
        )

    print(
        f"Mairon: {answer}"
    )

    if response_seconds is not None:
        print(
            "[Timing] Response ready in "
            f"{response_seconds:.2f}s"
        )

    print()

    try:
        record_conversation_turn(
            user_text=user_input,
            assistant_text=answer,
            channel=(
                "voice"
                if speak_next_response
                else "text"
            ),
            response_seconds=(
                response_seconds
            ),
        )

    except Exception as error:
        print(
            f"[Context] Conversation journal write failed: {error}"
        )

    last_user_input = str(
        user_input
        or ""
    )

    last_assistant_answer = str(
        answer
        or ""
    )

    if speak_next_response:
        try:
            speak_response(
                answer
            )

            print()

        except KeyboardInterrupt:
            print(
                "\n[Voice] Speech stopped.\n"
            )

        except Exception as error:
            print(
                f"\n[Voice] TTS failed: {error}\n"
            )


def _format_timing_value(
    value,
):
    if value is None:
        return "-"

    return (
        f"{float(value):.2f}s"
    )


def print_response_timing_report():
    """
    Show response-ready statistics without generating or journaling an AI turn.
    """

    try:
        report = (
            get_response_timing_report(
                recent_limit=20
            )
        )

    except Exception as error:
        print(
            f"[Timing] Could not read timing statistics: {error}\n"
        )
        return

    print()
    print("[Timing] Response-ready statistics")
    print(
        "Only turns recorded since timing was enabled are included."
    )

    for label, key in (
        ("This session", "session"),
        ("Last 20", "recent"),
        ("Lifetime", "lifetime"),
    ):
        stats = report[
            key
        ]

        count = int(
            stats.get(
                "count",
                0,
            )
            or 0
        )

        if count == 0:
            print(
                f"{label}: no measured turns yet"
            )
            continue

        print(
            f"{label}: "
            f"{count} turns | "
            "avg "
            + _format_timing_value(
                stats.get(
                    "average_seconds"
                )
            )
            + " | median "
            + _format_timing_value(
                stats.get(
                    "median_seconds"
                )
            )
            + " | p95 "
            + _format_timing_value(
                stats.get(
                    "p95_seconds"
                )
            )
            + " | fastest "
            + _format_timing_value(
                stats.get(
                    "fastest_seconds"
                )
            )
            + " | slowest "
            + _format_timing_value(
                stats.get(
                    "slowest_seconds"
                )
            )
        )

    print()


# --------------------------------------------------
# Main conversation loop
# --------------------------------------------------

while True:
    deliver_pending_research_results()

    try:
        user_input = get_user_input()

    except KeyboardInterrupt:
        print(
            "\nMairon: Shutting down."
        )
        break

    except Exception as error:
        print(
            f"\n[Voice] Input failed: {error}\n"
        )
        continue

    if not user_input:
        continue

    if user_input.lower() == "exit":
        print(
            "Mairon: Shutting down."
        )
        break

    if user_input.lower() == "/timing":
        print_response_timing_report()
        continue

    response_timer = ResponseTimer()
    workflow_state.begin(user_input, TERMINAL_SESSION_ID)

    # --------------------------------------------------
    # Typed user preference state
    # --------------------------------------------------

    try:
        user_preference_result = None if parse_cloud_command(user_input)[0] else capture_user_preference(
            user_text=user_input,
            previous_assistant_text=last_assistant_answer,
            previous_user_text=last_user_input,
        )

        if (
            user_preference_result
            and user_preference_result.get(
                "changed"
            )
        ):
            print(
                "[Preference] Updated "
                + str(
                    input_name
                )
                + " "
                + str(
                    user_preference_result.get(
                        "domain",
                        "",
                    )
                )
                + " "
                + str(
                    user_preference_result.get(
                        "preference_key",
                        "",
                    )
                ).replace(
                    "_",
                    " ",
                )
                + "."
            )

    except Exception as error:
        print(
            f"[Preference] User preference capture failed: {error}"
        )

    try:
        preference_recall_answer = (
            None if parse_cloud_command(user_input)[0] else build_user_preference_recall_response(
                user_text=user_input,
                user_name=input_name,
            )
        )

    except Exception as error:
        print(
            f"[Preference] Preference recall failed: {error}"
        )

        preference_recall_answer = None

    if preference_recall_answer is not None:
        print(
            "[Preference] Core-owned preference recall."
        )

        emit_final_response(
            user_input=user_input,
            answer=preference_recall_answer,
            response_timer=response_timer,
        )

        local_state = (
            append_visible_turn_to_model_history(
                current_state=local_state,
                user_input=user_input,
                assistant_text=preference_recall_answer,
                system_instructions=mairon_instructions,
            )
        )

        continue

    # --------------------------------------------------
    # Mairon Core
    # --------------------------------------------------

    with preparing(workflow_state, TERMINAL_SESSION_ID, user_input):
        preparation = prepare_core_turn(mairon_core, user_input, cloud_available=cloud_ai is not None)
    if preparation.status == "unavailable":
        print("[Core] Preparation unavailable; provider continuation blocked.")
        emit_final_response(
            user_input=user_input,
            answer=CORE_UNAVAILABLE_MESSAGE,
            response_timer=response_timer,
        )
        continue
    core_decision = preparation.decision
    core_authority = None

    if core_decision is not None:
        turn = core_decision.turn
        epistemic_route = (
            core_decision.epistemic_route
        )

        if (
            turn.intent
            not in {
                "casual_conversation",
                "factual_question",
            }
            or epistemic_route.mode
            not in {
                "conversation",
                "classify_then_verify",
            }
        ):
            print(
                "[Core] "
                + str(
                    turn.intent
                )
                + " -> "
                + str(
                    epistemic_route.authority
                )
            )

        # Some high-value workflows are fully owned by Core. Qwen does not
        # get to reinterpret or embellish the verified result.
        if core_decision.needs_clarification:
            answer = (
                core_decision.clarification_question
                or "I need a little more information before I can do that."
            )

            emit_final_response(
                user_input=user_input,
                answer=answer,
                response_timer=response_timer,
            )

            local_state = (
                append_visible_turn_to_model_history(
                    current_state=local_state,
                    user_input=user_input,
                    assistant_text=answer,
                    system_instructions=mairon_instructions,
                )
            )

            continue

        if (
            core_decision.direct_response
            is not None
        ):
            emit_shadow_record(
                getattr(core_decision, "acceptance_shadow", None),
                print,
            )
            emit_publication_record(
                getattr(core_decision, "acceptance_publication", None),
                print,
            )
            emit_final_response(
                user_input=user_input,
                answer=(
                    core_decision.direct_response
                ),
                response_timer=response_timer,
            )

            local_state = (
                append_visible_turn_to_model_history(
                    current_state=local_state,
                    user_input=user_input,
                    assistant_text=(
                        core_decision.direct_response
                    ),
                    system_instructions=mairon_instructions,
                )
            )

            continue

        # Normal model turns receive Core's structured per-turn contract as
        # part of the system instructions.
        try:
            apply_conversational_claim_boundary(turn=core_decision.turn,
                route=core_decision.epistemic_route, contract=core_decision.answer_contract)
            core_authority = seal_prepared_turn(core_decision)
            turn_instructions = (
                mairon_instructions
                + "\n\n"
                + core_authority.runtime.model_instruction
            )
        except Exception:
            print("[Core] Contract preparation unavailable; provider continuation blocked.")
            emit_final_response(
                user_input=user_input,
                answer=CORE_UNAVAILABLE_MESSAGE,
                response_timer=response_timer,
            )
            continue

    # --------------------------------------------------
    # Existing provider/router path
    # --------------------------------------------------

    try:
        with research_request_context(
            session_id=TERMINAL_SESSION_ID,
            channel=(
                "voice"
                if speak_next_response
                else "text"
            ),
            client="terminal",
        ):
            result = route_message(
                local_ai,
                cloud_ai,
                user_input,
                turn_instructions,
                local_state,
                cloud_state,
                core_authority=core_authority,
                state_owner_id=TERMINAL_SESSION_ID,
                    workflow_state=workflow_state,
            )

    except Exception:
        print("[Core] Provider continuation unavailable or failed.")
        emit_final_response(
            user_input=user_input,
            answer=CORE_UNAVAILABLE_MESSAGE,
            response_timer=response_timer,
        )
        continue

    local_state = result.local_state
    cloud_state = result.cloud_state

    # --------------------------------------------------
    # Cloud approval
    # --------------------------------------------------

    if (
        result.status
        == "cloud_approval_required"
    ):
        print()

        print(
            "[Router] Mairon recommends cloud processing."
        )

        print(
            f"Reason: {result.reason}"
        )

        print()

        response_timer.pause()

        try:
            approval = input(
                "Use GPT-5.6 Luna? [y/N]: "
            ).strip().lower()

        finally:
            response_timer.resume()

        try:
            if approval in (
                "y",
                "yes"
            ):
                result = approve_cloud_escalation(
                    cloud_ai,
                    result.pending_prompt,
                    turn_instructions,
                    local_state,
                    cloud_state,
                    core_authority=core_authority,
                    state_owner_id=TERMINAL_SESSION_ID,
                    workflow_state=workflow_state,
                    local_ai=local_ai,
                )

            else:
                result = decline_cloud_escalation(
                    local_ai,
                    result.pending_prompt,
                    turn_instructions,
                    local_state,
                    cloud_state,
                    core_authority=core_authority,
                    state_owner_id=TERMINAL_SESSION_ID,
                    workflow_state=workflow_state,
                )

        except Exception:
            print("[Core] Approved cloud continuation unavailable; no fallback execution.")
            emit_final_response(
                user_input=user_input,
                answer=CORE_UNAVAILABLE_MESSAGE,
                response_timer=response_timer,
            )
            continue

        local_state = result.local_state
        cloud_state = result.cloud_state

    # --------------------------------------------------
    # Permission-gated action approval
    # --------------------------------------------------

    if (
        result.status
        == "action_approval_required"
    ):
        print()

        print(
            "[Permission] Mairon is requesting "
            "a calendar write."
        )

        print()

        print(
            describe_action(
                result.pending_action
            )
        )

        print()

        response_timer.pause()

        try:
            approval = input(
                "Create this event? [y/N]: "
            ).strip().lower()

        finally:
            response_timer.resume()

        if approval in (
            "y",
            "yes"
        ):
            result = approve_pending_action(
                result
            )

        else:
            result = decline_pending_action(
                result
            )

        local_state = result.local_state
        cloud_state = result.cloud_state

    # --------------------------------------------------
    # Final response
    # --------------------------------------------------

    published_answer = result.answer
    if result.history_projection is not None:
        published_answer, _ = sanitise_visible_response(user_input, str(result.answer or ""),
            action_confirmed=result.action_outcome == "confirmed_created")
        local_state = project_action_history(result, user_input, published_answer, mairon_instructions)
        cloud_state = None
    source = "cloud" if result.provider_kind == "cloud" else "local"
    if result.provider_kind == "core_restatement":
        # A deterministic Core reply has no model candidate or remote receipt.
        source = "core"
        published_answer, _ = sanitise_visible_response(user_input, str(result.answer or ""))
    if result.provider_kind in {"cloud", "local_instruction"}:
        # The visible history must match what Oliver actually received. If
        # safety changes cloud text, the server-held response ID is no longer
        # a faithful continuation of the published conversation.
        published_answer, safety_reason = sanitise_visible_response(
            user_input, str(result.answer or ""),
        )
        from core.candidate_presentation import check_candidate_presentation
        published_answer, rejected = check_candidate_presentation(
            result, user_input, TERMINAL_SESSION_ID, published_answer)
        if safety_reason or rejected:
            cloud_state = None
        if rejected:
            result.status = "error"

    emit_final_response(
        user_input=user_input,
        answer=published_answer,
        response_timer=response_timer,
        source=source,
    )
    if result.provider_kind in {"cloud", "local_instruction", "core_restatement"}:
        # Project the sanitised, published exchange once into local history.
        # The cloud SDK never receives this list as previous_response_id.
        local_state = append_visible_turn_to_model_history(
            current_state=local_state, user_input=user_input,
            assistant_text=published_answer,
            system_instructions=mairon_instructions,
        )
        local_state = bounded_local_history(local_state)
