from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field

import diagnostic_projection as diagnostics
from pathlib import Path
from typing import Any, Callable, Optional

from dotenv import load_dotenv

from ai.provider import create_provider
from core.action_manager import (
    describe_action,
)
from core import acceptance_shadow as _shadow
from core import acceptance_publication as _publication
from core.critical_response_safety import (
    deterministic_critical_response,
    replace_visible_answer_in_history,
    sanitise_visible_response,
)

from core.provider_state import bounded_local_history
from core.workflow_continuity import WorkflowState, preparing
from core.history_projection import ActionProjection
from core.conversation_state import (
    ConversationState,
    append_visible_turn_to_model_history,
    build_live_user_continuity_instruction,
)
from core.conversation_claim_boundary import (
    apply_conversational_claim_boundary,
    build_conversational_claim_boundary_instruction,
)
from core.orchestrator import (
    MaironCore,
)
from core.authority_handoff import (
    CORE_UNAVAILABLE_MESSAGE,
    prepare_core_turn,
    seal_prepared_turn,
)
from core.response_timer import (
    ResponseTimer,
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
from continuity.chat_session_store import (
    apply_semantic_chat_title,
    delete_chat_session,
    list_chat_sessions,
    load_chat_session,
    new_session_id,
    record_chat_turn,
    rename_chat_session,
    restore_conversation_state,
)
from continuity.chat_title_generator import (
    generate_semantic_chat_title,
)
from mairon_identity import (
    build_mairon_instructions,
)
from memory.preference_store import (
    build_user_preference_recall_response,
    capture_user_preference,
)
from research.research_delivery import (
    append_research_delivery_to_model_history,
    build_research_delivery_text,
    is_research_delivery_turn,
    research_delivery_turn_marker,
)
from research.research_jobs import (
    claim_next_research_delivery,
    complete_research_delivery,
    release_research_delivery,
    research_request_context,
)


PROJECT_ROOT = Path(
    __file__
).resolve().parents[1]

def _core_receiver(sink, expected=None):
    """Only the scoped Core emitters receive this callback, never the debug queue."""
    def receive(line):
        event = diagnostics.decode_core_line(line)
        if event is not None and (expected is None or event.category == expected):
            sink(event)
    return receive


def emit_shadow_record(record, sink):
    if type(record) is _shadow.AcceptanceShadowRecord:
        _shadow.emit_shadow_record(record, _core_receiver(sink, "shadow"))


def emit_publication_record(record, sink):
    if type(record) is _publication.AcceptancePublicationRecord:
        _publication.emit_publication_record(record, _core_receiver(sink, "enforced"))


def acceptance_shadow_events(sink):
    # Both enforcement and shadow producers use Core's request-local emitter.
    return _shadow.acceptance_shadow_events(_core_receiver(sink))


@dataclass
class ApplicationTurn:
    """
    One UI-neutral Mairon application result.

    `status` is one of:
      - answered
      - system
      - cloud_approval_required
      - action_approval_required
      - pending_approval_exists
      - research_delivery
      - error
    """

    status: str
    user_text: str = ""
    answer: Optional[str] = None
    response_seconds: Optional[float] = None

    intent: Optional[str] = None
    authority: Optional[str] = None

    approval_kind: Optional[str] = None
    approval_title: Optional[str] = None
    approval_detail: Optional[str] = None
    reason: Optional[str] = None

    channel: str = "text"
    diagnostics: Optional[dict[str, Any]] = None
    _observation: Optional[diagnostics.Answer] = field(
        default=None, kw_only=True, repr=False, compare=False,
    )

@dataclass
class _PendingApproval:
    kind: str
    router_result: Any
    user_text: str
    instructions: str
    response_timer: ResponseTimer
    channel: str
    intent: Optional[str] = None
    authority: Optional[str] = None
    route_mode: Optional[str] = None
    workflow: Optional[str] = None
    agent_action: Optional[str] = None
    core_authority: Any = None


class MaironApplication:
    """
    UI-neutral Mairon session.

    This is the boundary desktop/mobile/terminal clients should call.
    The UI never gets to bypass Core, router permissions, or provider state.
    """

    def __init__(
        self,
        user_name: Optional[str] = None,
        *,
        local_ai=None,
        cloud_ai=None,
        core: Optional[MaironCore] = None,
        create_providers: bool = True,
        event_sink: Optional[
            Callable[
                [
                    str | diagnostics.Event,
                ],
                None,
            ]
        ] = None,
        title_applied: Optional[Callable[[], None]] = None,
    ):
        self._title_applied = title_applied
        load_dotenv(
            PROJECT_ROOT
            / ".env"
        )

        configured_name = str(
            user_name
            or os.getenv(
                "MAIRON_USER_NAME",
                "",
            )
            or os.getenv(
                "USERNAME",
                "",
            )
            or "User"
        ).strip()

        self.user_name = (
            configured_name
            or "User"
        )

        self.local_model_name = str(
            os.getenv(
                "MAIRON_LOCAL_MODEL",
                "qwen3.5:9b",
            )
            or "qwen3.5:9b"
        ).strip()

        self.event_sink = (
            event_sink
            or (
                lambda message: None
            )
        )

        self._configured_backend = "unknown"
        self.local_ai = local_ai
        self.cloud_ai = cloud_ai

        if create_providers:
            if self.local_ai is None:
                try:
                    self.local_ai = (
                        create_provider(
                            "ollama"
                        )
                    )
                    self._configured_backend = "ollama"

                except Exception as exc:
                    raise RuntimeError(
                        "Failed to start the local AI provider: "
                        + str(
                            exc
                        )
                    ) from exc

            if self.cloud_ai is None:
                api_key = os.getenv(
                    "OPENAI_API_KEY"
                )

                if api_key:
                    try:
                        self.cloud_ai = (
                            create_provider(
                                "openai",
                                api_key,
                            )
                        )

                    except Exception as exc:
                        self._emit_event("Cloud AI provider unavailable.")

        self.core = (
            core
            or MaironCore()
        )

        self.instructions = (
            build_mairon_instructions(
                self.user_name
            )
        )

        self.local_state = None
        self.cloud_state = None

        self.last_user_input = None
        self.last_assistant_answer = None

        self.session_id = (
            new_session_id()
        )

        self.workflow_state = WorkflowState(self.session_id)
        self._delivery_projected = set()
        self._delivery_notified = set()

        self._research_delivery_consumer_id = (
            "application-"
            + str(
                os.getpid()
            )
            + "-"
            + self.session_id
        )

        self._pending_history_records = {}

        self._pending: Optional[
            _PendingApproval
        ] = None

    # --------------------------------------------------
    # Public status
    # --------------------------------------------------

    @property
    def cloud_available(
        self,
    ) -> bool:
        return (
            self.cloud_ai
            is not None
        )

    @property
    def has_pending_approval(
        self,
    ) -> bool:
        return (
            self._pending
            is not None
        )

    def session_status(
        self,
    ) -> dict:
        return {
            "user_name": self.user_name,
            "local_backend": getattr(self, "_configured_backend", "unknown"),
            "local_model": (
                self.local_model_name
            ),
            "cloud_available": (
                self.cloud_available
            ),
            "pending_approval": (
                self._pending.kind
                if self._pending
                else None
            ),
            "session_id": (
                self.session_id
            ),
        }

    def poll_research_delivery(
        self,
    ) -> Optional[ApplicationTurn]:
        """
        Claim and persist at most one verified background-research report.

        The delivery claim is durable and separate from the research-worker
        lease. A hidden per-job marker in the chat store makes retry after a
        process crash idempotent: if the message was already persisted before
        the research DB could be marked delivered, the retry does not add it
        twice.
        """

        if self._pending is not None:
            return None

        if not self.retry_pending_history():
            return None

        consumer_id = (
            self._research_delivery_consumer_id
        )

        job = claim_next_research_delivery(
            consumer_id=consumer_id,
            lease_seconds=120,
        )

        if job is None:
            return None

        try:
            answer = build_research_delivery_text(
                job
            )

            if not answer:
                release_research_delivery(
                    job[
                        "id"
                    ],
                    consumer_id=consumer_id,
                )
                return None

            marker = research_delivery_turn_marker(
                job[
                    "id"
                ]
            )

            existing_session = load_chat_session(
                self.session_id
            )

            existing_turns = (
                existing_session.get(
                    "turns",
                    [],
                )
                if isinstance(
                    existing_session,
                    dict,
                )
                else []
            )

            already_persisted = bool(
                any(
                    str(
                        turn.get(
                            "user_text",
                            "",
                        )
                        or ""
                    )
                    == marker
                    for turn in existing_turns
                    if is_research_delivery_turn(turn)
                )
            )

            if already_persisted:
                persisted = [t for t in existing_turns if is_research_delivery_turn(t) and t.get('user_text') == marker]
                if len(persisted) != 1 or persisted[0].get('assistant_text') != answer:
                    raise RuntimeError("Persisted research delivery does not match the verified report.")
                answer = persisted[0]['assistant_text']

            session_was_empty = (
                len(
                    existing_turns
                )
                == 0
            )

            if not already_persisted:
                record_chat_turn(
                    session_id=self.session_id,
                    user_text=marker,
                    operation_id=marker,
                    assistant_text=answer,
                    channel="research",
                    response_seconds=0.0,
                    core_state=(
                        self.core
                        .conversation_state
                    ),
                )

                if session_was_empty:
                    topic = str(
                        job.get(
                            "topic"
                        )
                        or "Background research"
                    ).strip()

                    rename_chat_session(
                        self.session_id,
                        (
                            "Research: "
                            + topic
                        )[
                            :72
                        ],
                    )

            if marker not in self._delivery_projected or self.local_state is None:
                self.local_state = (
                    append_research_delivery_to_model_history(
                        current_state=self.local_state,
                        assistant_text=answer,
                        system_instructions=self.instructions,
                    )
                )
                self._delivery_projected.add(marker)

            # A proactive local research delivery is not a cloud Responses
            # completion. It invalidates any earlier ephemeral cloud handle.
            self.cloud_state = None

            completed = complete_research_delivery(
                job[
                    "id"
                ],
                consumer_id=consumer_id,
                delivered_session_id=(
                    self.session_id
                ),
            )

            # A nonthrowing trusted completion call is the incumbent commit
            # contract. Legacy adapters return only presentation metadata; if
            # lifecycle fields are supplied, they must agree with this claim.
            if (not isinstance(completed, dict)
                    or ('id' in completed and completed['id'] != job['id'])
                    or ('delivery_status' in completed and completed['delivery_status'] != 'delivered')
                    or ('delivered_session_id' in completed and completed['delivered_session_id'] != self.session_id)):
                raise RuntimeError("Research delivery acknowledgement could not be confirmed.")
            self.last_assistant_answer = answer
            if marker in self._delivery_notified:
                return None
            # Set immediately before publication. An interrupted UI return can
            # be recovered from the durable transcript, never re-notified twice.
            self._delivery_notified.add(marker)

            self._emit_event("[Research] Verified report delivered.")

            return ApplicationTurn(
                status="research_delivery",
                user_text="",
                answer=answer,
                response_seconds=0.0,
                intent="background_research_delivery",
                authority="research",
                channel="research",
                diagnostics=self._build_turn_diagnostics(
                    intent="background_research_delivery",
                    authority="research",
                    route_mode="delivery",
                    workflow="background_research",
                    model_used="Core verified report",
                    status="research_delivery",
                    channel="research",
                    response_seconds=0.0,
                ),
            )

        except Exception:
            try:
                release_research_delivery(
                    job[
                        "id"
                    ],
                    consumer_id=consumer_id,
                )

            except Exception:
                pass

            raise

    # --------------------------------------------------
    # Chat sessions
    # --------------------------------------------------

    def retry_pending_history(self):
        """Retry persistence only, never Calendar insertion or visible projection."""
        for operation, payload in list(self._pending_history_records.items()):
            try:
                record_chat_turn(**payload)
            except Exception:
                continue
            self._pending_history_records.pop(operation, None)
        return not self._pending_history_records

    def new_chat(
        self,
    ) -> dict:
        """
        Start a clean short-term conversation without touching durable memory.

        Preferences, long-term memory, account connections and the persistent
        conversation journal remain available. Only live conversational/model
        state is reset.
        """

        if self._pending is not None:
            raise RuntimeError(
                "Resolve the pending approval before starting a new chat."
            )

        if not self.retry_pending_history():
            raise RuntimeError("A visible calendar outcome is not saved yet. Retry before switching chats.")
        self.core.reset_conversation_state()

        self.local_state = None
        self.cloud_state = None

        self.last_user_input = None
        self.last_assistant_answer = None

        self.session_id = (
            new_session_id()
        )

        self.workflow_state = WorkflowState(self.session_id)
        self._delivery_projected = set()
        self._delivery_notified = set()

        self._research_delivery_consumer_id = (
            "application-"
            + str(
                os.getpid()
            )
            + "-"
            + self.session_id
        )

        self._emit_event("[Session] Started new chat.")

        return {
            "session_id": (
                self.session_id
            ),
            "title": "New Chat",
            "turns": [],
        }

    def recent_chats(
        self,
        *,
        limit: int = 10,
        query: str | None = None,
    ) -> list[dict]:
        """
        Return recent persisted chats, optionally filtering the local saved
        titles and transcript text. Search remains entirely local.
        """

        return list_chat_sessions(
            limit=limit,
            query=query,
        )

    def rename_chat(
        self,
        session_id: str,
        title: str,
    ) -> dict:
        session_value = str(
            session_id
            or ""
        ).strip()

        if not session_value:
            raise ValueError(
                "session_id is required"
            )

        changed = rename_chat_session(
            session_value,
            title,
        )

        if not changed:
            raise ValueError(
                "That chat session could not be found."
            )

        session = load_chat_session(
            session_value
        )

        if session is None:
            raise ValueError(
                "That chat session could not be found."
            )

        self._emit_event("[Session] Renamed chat.")

        return session

    def delete_chat(
        self,
        session_id: str,
    ) -> dict:
        session_value = str(
            session_id
            or ""
        ).strip()

        if not session_value:
            raise ValueError(
                "session_id is required"
            )

        is_current = (
            session_value
            == self.session_id
        )

        if not self.retry_pending_history():
            raise RuntimeError("The previous action outcome must be saved before deleting a chat.")

        deleted = delete_chat_session(
            session_value
        )

        if not deleted:
            raise ValueError(
                "That chat session could not be found."
            )

        replacement = None

        if is_current:
            replacement = self.new_chat()

        self._emit_event("[Session] Deleted chat.")

        return {
            "deleted_session_id": (
                session_value
            ),
            "replacement": (
                replacement
            ),
        }

    def open_chat(
        self,
        session_id: str,
    ) -> dict:
        """
        Restore a persisted chat without replaying any historical actions.

        Visible dialogue is reconstructed directly from the local session
        store. Core's authoritative working state is restored from its stored
        snapshot, and model-visible history is rebuilt from the transcript.
        """

        if self._pending is not None:
            raise RuntimeError(
                "Resolve the pending approval before switching chats."
            )

        if not self.retry_pending_history():
            raise RuntimeError("A visible calendar outcome is not saved yet. Retry before switching chats.")
        session = load_chat_session(
            session_id
        )

        if session is None:
            raise ValueError(
                "That chat session could not be found."
            )

        restored_core_state = (
            restore_conversation_state(
                ConversationState,
                session.get(
                    "core_state"
                ),
            )
        )

        self.core.conversation_state = (
            restored_core_state
        )

        rebuilt_state = None

        for turn in session.get(
            "turns",
            [],
        ):
            if is_research_delivery_turn(
                turn
            ):
                rebuilt_state = (
                    append_research_delivery_to_model_history(
                        current_state=rebuilt_state,
                        assistant_text=turn.get(
                            "assistant_text",
                            "",
                        ),
                        system_instructions=(
                            self.instructions
                        ),
                    )
                )
                continue

            rebuilt_state = (
                append_visible_turn_to_model_history(
                    current_state=rebuilt_state,
                    user_input=turn.get(
                        "user_text",
                        "",
                    ),
                    assistant_text=turn.get(
                        "assistant_text",
                        "",
                    ),
                    system_instructions=(
                        self.instructions
                    ),
                )
            )

        self.local_state = bounded_local_history(rebuilt_state)

        # Reopening a saved chat never revives a cloud response handle. Its
        # provenance, consent, session ownership and expiry are not stored.
        # The visible transcript is projected locally, not silently exported.
        self.cloud_state = None

        turns = session.get(
            "turns",
            [],
        )

        if turns:
            last_turn = turns[
                -1
            ]

            self.last_assistant_answer = str(
                last_turn.get(
                    "assistant_text",
                    "",
                )
                or ""
            )

            self.last_user_input = None

            for prior_turn in reversed(
                turns
            ):
                if is_research_delivery_turn(
                    prior_turn
                ):
                    continue

                candidate_user = str(
                    prior_turn.get(
                        "user_text",
                        "",
                    )
                    or ""
                ).strip()

                if candidate_user:
                    self.last_user_input = (
                        candidate_user
                    )
                    break

        else:
            self.last_user_input = None
            self.last_assistant_answer = None

        self.session_id = str(
            session[
                "session_id"
            ]
        )

        self.workflow_state = WorkflowState(self.session_id)
        self._delivery_projected = {turn['user_text'] for turn in turns if is_research_delivery_turn(turn)}
        self._delivery_notified = set(self._delivery_projected)

        self._research_delivery_consumer_id = (
            "application-"
            + str(
                os.getpid()
            )
            + "-"
            + self.session_id
        )

        self._emit_event("[Session] Opened chat.")

        return session

    # --------------------------------------------------
    # Core turn entrypoint
    # --------------------------------------------------

    def submit_text(
        self,
        user_text: str,
        *,
        channel: str = "text",
    ) -> ApplicationTurn:
        text = str(
            user_text
            or ""
        ).strip()

        channel_value = (
            "voice"
            if str(
                channel
                or ""
            ).strip().lower()
            == "voice"
            else "text"
        )

        if not text:
            return ApplicationTurn(
                status="error",
                user_text="",
                answer=(
                    "There isn't anything to send."
                ),
                channel=channel_value,
            )

        if not self.retry_pending_history():
            return ApplicationTurn(status="error", user_text=text,
                answer="The previous action outcome is still waiting to be saved. Please retry before continuing this chat.",
                channel=channel_value)
        self.workflow_state.begin(text, self.session_id)

        # P0: Do not fetch the web or ask the model to decide whether to
        # ignore an explicit spoiler boundary, suggest destructive recovery
        # commands, or triage unambiguous emergency warning signs. This
        # checks only clear safety patterns; all other questions keep Core's
        # ordinary intelligence pipeline.
        critical_response = deterministic_critical_response(
            text,
            getattr(
                getattr(self.core, "conversation_state", None),
                "recent_user_turns",
                (),
            ),
        )
        if critical_response is not None:
            self._emit_event("[Safety] Critical direct response.")
            return self._finalize_direct_response(
                user_text=text,
                answer=critical_response,
                timer=ResponseTimer(),
                finalisation_only=True,
                channel=channel_value,
                intent="critical_safety_response",
                authority="user_turn_safety",
                route_mode="deterministic_critical_safety",
                workflow="critical_safety",
            )

        if self._pending is not None:
            return ApplicationTurn(
                status="pending_approval_exists",
                user_text=text,
                answer=(
                    "Resolve the pending approval before sending another request."
                ),
                approval_kind=(
                    self._pending.kind
                ),
                channel=channel_value,
            )

        if text.lower() == "/timing":
            return ApplicationTurn(
                status="system",
                user_text=text,
                answer=(
                    self._build_timing_report()
                ),
                channel=channel_value,
            )

        response_timer = (
            ResponseTimer()
        )

        # --------------------------------------------------
        # Typed preference capture
        # --------------------------------------------------

        try:
            preference_result = (
                None if parse_cloud_command(text)[0] else capture_user_preference(
                    user_text=text,
                    previous_assistant_text=(
                        self.last_assistant_answer
                    ),
                    previous_user_text=(
                        self.last_user_input
                    ),
                )
            )

            if (
                preference_result
                and preference_result.get(
                    "changed"
                )
            ):
                self._emit_event("[Preference] Updated.")

        except Exception as exc:
            self._emit_event("[Preference] Capture failed.")

        try:
            preference_answer = (
                None if parse_cloud_command(text)[0] else build_user_preference_recall_response(
                    user_text=text,
                    user_name=self.user_name,
                )
            )

        except Exception as exc:
            self._emit_event("[Preference] Recall failed.")

            preference_answer = None

        if preference_answer is not None:
            self._emit_event(
                "[Preference] Core-owned preference recall."
            )

            return self._finalize_direct_response(
                user_text=text,
                answer=preference_answer,
                timer=response_timer,
                channel=channel_value,
                intent="preference_recall",
                authority="memory",
            )

        # --------------------------------------------------
        # Core routing/workflows
        # --------------------------------------------------

        with preparing(self.workflow_state, self.session_id, text):
            preparation = prepare_core_turn(self.core, text, cloud_available=self.cloud_ai is not None)
        if preparation.status == "unavailable":
            self._emit_event("[Core] Preparation unavailable; provider continuation blocked.")
            return self._finalize_error(
                user_text=text,
                answer=CORE_UNAVAILABLE_MESSAGE,
                timer=response_timer,
                channel=channel_value,
            )
        core_decision = preparation.decision
        core_authority = None

        intent = None
        authority = None
        route_mode = None
        workflow = None
        agent_action = None

        if core_decision is not None:
            turn = (
                core_decision.turn
            )

            route = (
                core_decision.epistemic_route
            )

            intent = str(
                getattr(
                    turn,
                    "intent",
                    "",
                )
                or ""
            ).strip() or None

            authority = str(
                getattr(
                    route,
                    "authority",
                    "",
                )
                or ""
            ).strip() or None

            route_mode = str(
                getattr(
                    route,
                    "mode",
                    "",
                )
                or ""
            ).strip() or None

            if getattr(
                core_decision,
                "workflow_result",
                None,
            ) is not None:
                workflow = intent

                if authority == "desktop":
                    agent_action = intent
            else:
                workflow = route_mode

            if (
                intent
                not in {
                    "casual_conversation",
                    "factual_question",
                }
                or str(
                    getattr(
                        route,
                        "mode",
                        "",
                    )
                    or ""
                )
                not in {
                    "conversation",
                    "classify_then_verify",
                }
            ):
                self._emit_event("[Core] Turn prepared.")

            if core_decision.needs_clarification:
                answer = (
                    core_decision.clarification_question
                    or (
                        "I need a little more information "
                        "before I can do that."
                    )
                )

                return self._finalize_direct_response(
                    user_text=text,
                    answer=answer,
                    timer=response_timer,
                    channel=channel_value,
                    intent=intent,
                    authority=authority,
                    route_mode=route_mode,
                    workflow=workflow,
                    agent_action=agent_action,
                )

            if (
                core_decision.direct_response
                is not None
            ):
                emit_shadow_record(
                    getattr(core_decision, "acceptance_shadow", None),
                    self._emit_event,
                )
                emit_publication_record(
                    getattr(core_decision, "acceptance_publication", None),
                    self._emit_event,
                )
                return self._finalize_direct_response(
                    user_text=text,
                    answer=(
                        core_decision.direct_response
                    ),
                    timer=response_timer,
                    channel=channel_value,
                    intent=intent,
                    authority=authority,
                    route_mode=route_mode,
                    workflow=workflow,
                    agent_action=agent_action,
                )

            try:
                conversational_claim_mode = (
                    apply_conversational_claim_boundary(
                        turn=turn,
                        route=route,
                        contract=(
                            core_decision
                            .answer_contract
                        ),
                    )
                )

                if conversational_claim_mode:
                    label = (
                        "social claim ceiling"
                        if conversational_claim_mode
                        == "social_claim_ceiling"
                        else "recommendation detail ceiling"
                    )

                    self._emit_event(
                        "[Grounding] Conversational "
                        + label
                        + " active."
                    )

                core_authority = seal_prepared_turn(core_decision)
                turn_instructions = (
                    self.instructions
                    + "\n\n"
                    + core_authority.runtime.model_instruction
                )

                claim_boundary_instruction = (
                    build_conversational_claim_boundary_instruction(
                        turn=turn,
                        route=route,
                        mode=conversational_claim_mode,
                    )
                )

                if claim_boundary_instruction:
                    turn_instructions += (
                        "\n\n"
                        + claim_boundary_instruction
                    )

                continuity_instruction = (
                    build_live_user_continuity_instruction(
                        turn
                    )
                )

                if continuity_instruction:
                    turn_instructions += (
                        "\n\n"
                        + continuity_instruction
                    )

                    self._emit_event(
                        "[Context] Immediate prior turn supplied for live continuity."
                    )

            except Exception:
                self._emit_event("[Core] Contract preparation unavailable; provider continuation blocked.")
                return self._finalize_error(
                    user_text=text,
                    answer=CORE_UNAVAILABLE_MESSAGE,
                    timer=response_timer,
                    channel=channel_value,
                    intent=intent,
                    authority=authority,
                    route_mode=route_mode,
                    workflow=workflow,
                )

        # --------------------------------------------------
        # Provider/router
        # --------------------------------------------------

        if self.local_ai is None:
            return self._finalize_error(
                user_text=text,
                answer=(
                    "The local AI provider isn't available."
                ),
                timer=response_timer,
                channel=channel_value,
                intent=intent,
                authority=authority,
                route_mode=route_mode,
                workflow=workflow,
            )

        try:
            with research_request_context(
                session_id=self.session_id,
                channel=channel_value,
                client="application",
            ), acceptance_shadow_events(self._emit_event):
                result = route_message(
                    self.local_ai,
                    self.cloud_ai,
                    text,
                    turn_instructions,
                    self.local_state,
                    self.cloud_state,
                    core_authority=core_authority,
                    state_owner_id=self.session_id,
                    workflow_state=getattr(self, 'workflow_state', None),
                )

        except Exception as exc:
            return self._finalize_error(
                user_text=text,
                answer=(
                    "Mairon's response pipeline failed: "
                    + str(
                        exc
                    )
                ),
                timer=response_timer,
                channel=channel_value,
                intent=intent,
                authority=authority,
                route_mode=route_mode,
                workflow=workflow,
            )

        self.local_state = (
            result.history_projection.base if result.status == "action_approval_required" and isinstance(result.history_projection, ActionProjection)
            else result.local_state
        )

        self.cloud_state = (
            result.cloud_state
        )

        if result.status == (
            "cloud_approval_required"
        ):
            response_timer.pause()

            self._pending = (
                _PendingApproval(
                    kind="cloud",
                    router_result=result,
                    user_text=text,
                    instructions=turn_instructions,
                    core_authority=core_authority,
                    response_timer=response_timer,
                    channel=channel_value,
                    intent=intent,
                    authority=authority,
                    route_mode=route_mode,
                    workflow=workflow,
                )
            )

            return ApplicationTurn(
                status="cloud_approval_required",
                user_text=text,
                reason=(
                    str(
                        result.reason
                        or ""
                    ).strip()
                    or None
                ),
                approval_kind="cloud",
                approval_title=(
                    "Use GPT-5.6 Luna?"
                ),
                approval_detail=(
                    str(
                        result.reason
                        or ""
                    ).strip()
                    or (
                        "Mairon recommends cloud processing for this request."
                    )
                ),
                intent=intent,
                authority=authority,
                channel=channel_value,
                diagnostics=self._optional_diagnostics(
                    intent=intent,
                    authority=authority,
                    route_mode=route_mode,
                    workflow=workflow,
                    model_used="Pending cloud approval",
                    status="cloud_approval_required",
                    channel=channel_value,
                ),
            )

        if result.status == (
            "action_approval_required"
        ):
            response_timer.pause()

            self._pending = (
                _PendingApproval(
                    kind="action",
                    router_result=result,
                    user_text=text,
                    instructions=turn_instructions,
                    core_authority=core_authority,
                    response_timer=response_timer,
                    channel=channel_value,
                    intent=intent,
                    authority=authority,
                    route_mode=route_mode,
                    workflow=workflow,
                    agent_action=str(
                        (result.pending_action or {}).get(
                            "type",
                            "",
                        )
                        or ""
                    ).strip() or None,
                )
            )

            return ApplicationTurn(
                status="action_approval_required",
                user_text=text,
                approval_kind="action",
                approval_title=(
                    "Approve calendar change?"
                ),
                approval_detail=(
                    self._describe_pending_action(
                        result.pending_action
                    )
                ),
                intent=intent,
                authority=authority,
                channel=channel_value,
                diagnostics=self._optional_diagnostics(
                    intent=intent,
                    authority=authority,
                    route_mode=route_mode,
                    workflow=workflow,
                    model_used=self.local_model_name,
                    agent_action=str(
                        (result.pending_action or {}).get(
                            "type",
                            "",
                        )
                        or ""
                    ).strip() or None,
                    status="action_approval_required",
                    channel=channel_value,
                ),
            )

        return self._finalize_router_response(
            user_text=text,
            result=result,
            timer=response_timer,
            channel=channel_value,
            intent=intent,
            authority=authority,
            route_mode=route_mode,
            workflow=workflow,
            model_used=(
                "GPT-5.6 Luna"
                if text.lower() == "/cloud"
                or text.lower().startswith("/cloud ")
                else self.local_model_name
            ),
        )

    # --------------------------------------------------
    # Approval continuation
    # --------------------------------------------------

    def resolve_pending_approval(
        self,
        approved: bool,
    ) -> ApplicationTurn:
        pending = (
            self._pending
        )

        if pending is None:
            return ApplicationTurn(
                status="error",
                answer=(
                    "There isn't a pending approval."
                ),
            )

        self._pending = None

        pending.response_timer.resume()

        result = (
            pending.router_result
        )
        if isinstance(result.history_projection, ActionProjection):
            result.history_projection.base = bounded_local_history(self.local_state)
        if pending.kind == "cloud" and approved:
            self.workflow_state.clear()

        try:
            if pending.kind == "cloud":
                if approved:
                    result = (
                        approve_cloud_escalation(
                            self.cloud_ai,
                            result.pending_prompt,
                            pending.instructions,
                            self.local_state,
                            self.cloud_state,
                            core_authority=pending.core_authority,
                            state_owner_id=self.session_id,
                            workflow_state=getattr(self, 'workflow_state', None),
                            local_ai=self.local_ai,
                        )
                    )

                else:
                    result = (
                        decline_cloud_escalation(
                            self.local_ai,
                            result.pending_prompt,
                            pending.instructions,
                            self.local_state,
                            self.cloud_state,
                            core_authority=pending.core_authority,
                            state_owner_id=self.session_id,
                            workflow_state=getattr(self, 'workflow_state', None),
                        )
                    )

            elif pending.kind == "action":
                if approved:
                    result = (
                        approve_pending_action(
                            result
                        )
                    )

                else:
                    result = (
                        decline_pending_action(
                            result
                        )
                    )

            else:
                return self._finalize_error(
                    user_text=pending.user_text,
                    answer=(
                        "The pending approval type is invalid."
                    ),
                    timer=pending.response_timer,
                    channel=pending.channel,
                )

        except Exception as exc:
            return self._finalize_error(
                user_text=pending.user_text,
                answer=(
                    "The approval action failed: "
                    + str(
                        exc
                    )
                ),
                timer=pending.response_timer,
                channel=pending.channel,
            )

        self.local_state = (
            result.history_projection.base if result.status == "action_approval_required" and isinstance(result.history_projection, ActionProjection)
            else result.local_state
        )

        self.cloud_state = (
            result.cloud_state
        )

        # Declining cloud can legitimately fall back to local generation,
        # which may itself request a permission-gated action.
        if result.status == (
            "action_approval_required"
        ):
            pending.response_timer.pause()

            self._pending = (
                _PendingApproval(
                    kind="action",
                    router_result=result,
                    user_text=(
                        pending.user_text
                    ),
                    instructions=(
                        pending.instructions
                    ),
                    core_authority=pending.core_authority,
                    response_timer=(
                        pending.response_timer
                    ),
                    channel=pending.channel,
                    intent=pending.intent,
                    authority=pending.authority,
                    route_mode=pending.route_mode,
                    workflow=pending.workflow,
                    agent_action=str(
                        (result.pending_action or {}).get(
                            "type",
                            "",
                        )
                        or ""
                    ).strip() or None,
                )
            )

            return ApplicationTurn(
                status="action_approval_required",
                user_text=(
                    pending.user_text
                ),
                approval_kind="action",
                approval_title=(
                    "Approve calendar change?"
                ),
                approval_detail=(
                    self._describe_pending_action(
                        result.pending_action
                    )
                ),
                intent=pending.intent,
                authority=pending.authority,
                channel=pending.channel,
                diagnostics=self._optional_diagnostics(
                    intent=pending.intent,
                    authority=pending.authority,
                    route_mode=pending.route_mode,
                    workflow=pending.workflow,
                    model_used=self.local_model_name,
                    agent_action=str(
                        (result.pending_action or {}).get(
                            "type",
                            "",
                        )
                        or ""
                    ).strip() or None,
                    status="action_approval_required",
                    channel=pending.channel,
                ),
            )

        return self._finalize_router_response(
            user_text=pending.user_text,
            result=result,
            timer=pending.response_timer,
            channel=pending.channel,
            intent=pending.intent,
            authority=pending.authority,
            route_mode=pending.route_mode,
            workflow=pending.workflow,
            model_used=(
                "GPT-5.6 Luna"
                if pending.kind == "cloud" and approved
                else (
                    self.local_model_name
                    if pending.kind == "cloud"
                    else "Core action"
                )
            ),
            agent_action=pending.agent_action,
            action_confirmed=bool(
                pending.kind == "action" and approved
                and result.action_outcome == "confirmed_created"
            ),
        )

    # --------------------------------------------------
    # Finalisation
    # --------------------------------------------------

    def _finalize_direct_response(
        self,
        *,
        user_text: str,
        answer: str,
        timer: ResponseTimer,
        channel: str,
        intent: Optional[str],
        authority: Optional[str],
        route_mode: Optional[str] = None,
        workflow: Optional[str] = None,
        agent_action: Optional[str] = None,
        finalisation_only: bool = False,
    ) -> ApplicationTurn:
        answer_value = str(
            answer
            or ""
        )

        self.local_state = (
            append_visible_turn_to_model_history(
                current_state=(
                    self.local_state
                ),
                user_input=user_text,
                assistant_text=answer_value,
                system_instructions=(
                    self.instructions
                ),
            )
        )

        return self._record_final_turn(
            user_text=user_text,
            answer=answer_value,
            timer=timer,
            channel=channel,
            intent=intent,
            authority=authority,
            status="answered",
            route_mode=route_mode,
            workflow=workflow,
            model_used="Core",
            diagnostic_label="Core",
            finalisation_only=finalisation_only,
            agent_action=agent_action,
        )

    def _finalize_router_response(
        self,
        *,
        user_text: str,
        result,
        timer: ResponseTimer,
        channel: str,
        intent: Optional[str] = None,
        authority: Optional[str] = None,
        route_mode: Optional[str] = None,
        workflow: Optional[str] = None,
        model_used: Optional[str] = None,
        agent_action: Optional[str] = None,
        action_confirmed: bool = False,
    ) -> ApplicationTurn:
        if getattr(result, "provider_kind", None) == "local_fallback":
            model_used = self.local_model_name
            self._emit_event("[Router] Local fallback.")
        elif getattr(result, "provider_kind", None) == "core_restatement":
            model_used = "Core"
        answer = str(
            getattr(
                result,
                "answer",
                "",
            )
            or ""
        )

        if not answer:
            answer = (
                "I couldn't produce a response."
            )

        try:
            label = self._application_label(result, model_used)
        except Exception:
            label = "unknown"

        return self._record_final_turn(
            user_text=user_text,
            answer=answer,
            timer=timer,
            channel=channel,
            intent=intent,
            authority=authority,
            status="answered",
            route_mode=route_mode,
            workflow=workflow,
            model_used=(
                model_used
                or self.local_model_name
            ),
            diagnostic_label=label,
            agent_action=agent_action,
            action_confirmed=action_confirmed,
            provider_kind=getattr(result, "provider_kind", None),
            candidate_result=result if getattr(result, "provider_kind", None) in {"local_instruction", "cloud"} else None,
            history_projection=getattr(result, "history_projection", None),
        )

    def _finalize_error(
        self,
        *,
        user_text: str,
        answer: str,
        timer: ResponseTimer,
        channel: str,
        intent: Optional[str] = None,
        authority: Optional[str] = None,
        route_mode: Optional[str] = None,
        workflow: Optional[str] = None,
        model_used: Optional[str] = None,
        agent_action: Optional[str] = None,
    ) -> ApplicationTurn:
        return self._record_final_turn(
            user_text=user_text,
            answer=answer,
            timer=timer,
            channel=channel,
            intent=intent,
            authority=authority,
            status="error",
            route_mode=route_mode,
            workflow=workflow,
            model_used=model_used,
            agent_action=agent_action,
        )

    def _generate_semantic_title_for_first_turn(
        self,
        *,
        session_id: str,
        user_text: str,
        assistant_text: str,
    ) -> None:
        """
        Generate low-risk presentation metadata in a completely isolated local
        model call. This never mutates Core/model conversation state.
        """

        self._emit_event(
            "[Session] Semantic title generation started."
        )

        title = generate_semantic_chat_title(
            local_ai=self.local_ai,
            model_name=(
                self.local_model_name
            ),
            user_text=user_text,
            assistant_text=assistant_text,
        )

        if not title:
            self._emit_event(
                "[Session] Semantic title generation returned no usable title."
            )
            return

        changed = apply_semantic_chat_title(
            session_id,
            title,
        )

        if changed:
            self._emit_event("[Session] Semantic title: applied.")
            if self._title_applied is not None:
                try:
                    self._title_applied()
                except Exception:
                    # Applying the title has already succeeded. Never retry it here.
                    pass
            return

        self._emit_event(
            "[Session] Semantic title was generated but not applied; "
            "the session is no longer eligible for an automatic title upgrade."
        )

    def _schedule_semantic_title_if_first_turn(
        self,
        *,
        session_id: str,
        user_text: str,
        assistant_text: str,
    ) -> None:
        if self.local_ai is None:
            return

        try:
            session = load_chat_session(
                session_id
            )

        except Exception:
            return

        if (
            session is None
            or len(
                session.get(
                    "turns",
                    [],
                )
            )
            != 1
            or str(
                session.get(
                    "title_origin",
                    "",
                )
                or ""
            )
            != "auto"
        ):
            return

        self._emit_event(
            "[Session] Semantic title queued."
        )

        worker = threading.Thread(
            target=(
                self._generate_semantic_title_for_first_turn
            ),
            kwargs={
                "session_id": session_id,
                "user_text": user_text,
                "assistant_text": assistant_text,
            },
            name=(
                "MaironChatTitle-"
                + str(
                    session_id
                )[
                    :8
                ]
            ),
            daemon=True,
        )

        worker.start()

    def _record_final_turn(
        self,
        *,
        user_text: str,
        answer: str,
        timer: ResponseTimer,
        channel: str,
        intent: Optional[str],
        authority: Optional[str],
        status: str,
        route_mode: Optional[str] = None,
        workflow: Optional[str] = None,
        model_used: Optional[str] = None,
        agent_action: Optional[str] = None,
        action_confirmed: bool = False,
        provider_kind: Optional[str] = None,
        history_projection=None,
        candidate_result=None,
        diagnostic_label: str = "unknown",
        finalisation_only: bool = False,
    ) -> ApplicationTurn:
        safe_answer, violation = sanitise_visible_response(
            user_text,
            answer,
            action_confirmed=action_confirmed,
        )
        if candidate_result is not None:
            from core.candidate_presentation import check_candidate_presentation
            safe_answer, rejected = check_candidate_presentation(
                candidate_result, user_text, self.session_id, safe_answer)
            if rejected:
                violation = rejected
                status = "error"
        if violation:
            self._emit_event("[Safety] Rejected unsafe final answer.")
            self.local_state = replace_visible_answer_in_history(
                self.local_state, str(answer), safe_answer,
            )
            # A sanitised answer diverges from remote provider history.
            # A cloud handle cannot be edited like a list of messages.
            self.cloud_state = None
            answer = safe_answer

        if isinstance(history_projection, ActionProjection):
            self.local_state = history_projection.project(user_text, safe_answer, self.instructions)
            answer = safe_answer
            self.cloud_state = None

        if provider_kind in {"cloud", "local_instruction", "core_restatement"}:
            # Project only the final, sanitised visible exchange into local
            # conversation. No model/tool invocation or historical replay.
            self.local_state = append_visible_turn_to_model_history(
                current_state=self.local_state,
                user_input=user_text,
                assistant_text=answer,
                system_instructions=self.instructions,
            )
            self.local_state = bounded_local_history(self.local_state)
        else:
            # Local, deterministic, approval and error turns all interrupt
            # the remote continuation chain; they are never cloud context.
            self.cloud_state = None

        response_seconds = (
            timer.stop()
        )
        observation = None
        if status == "answered":
            try:
                observation = diagnostics.Answer(
                    diagnostics.now(), channel, diagnostic_label,
                    diagnostics.duration(response_seconds), finalisation_only,
                )
            except Exception:
                # An unavailable clock must not bypass either persistence attempt.
                observation = None
        try:
            record_conversation_turn(
                user_text=user_text,
                assistant_text=answer,
                channel=channel,
                response_seconds=(
                    response_seconds
                ),
            )

        except Exception as exc:
            self._emit_event("[Context] Conversation journal write failed.")

        operation = history_projection.operation_id if isinstance(history_projection, ActionProjection) else None
        if operation:
            self._pending_history_records[operation] = dict(session_id=self.session_id, user_text=user_text,
                assistant_text=answer, channel=channel, response_seconds=response_seconds,
                core_state=self.core.conversation_state, operation_id=operation)
        try:
            record_chat_turn(
                **({"operation_id": operation} if operation else {}),
                session_id=(
                    self.session_id
                ),
                user_text=user_text,
                assistant_text=answer,
                channel=channel,
                response_seconds=(
                    response_seconds
                ),
                core_state=(
                    self.core
                    .conversation_state
                ),
            )

            if operation:
                self._pending_history_records.pop(operation, None)
            # Even first-turn title generation would dispatch a local model.
            if provider_kind != "core_restatement":
                self._schedule_semantic_title_if_first_turn(
                    session_id=self.session_id,
                    user_text=user_text,
                    assistant_text=answer,
                )

        except Exception as exc:
            self._emit_event("[Session] Chat persistence failed.")

        self.last_user_input = (
            str(
                user_text
                or ""
            )
        )

        self.last_assistant_answer = (
            str(
                answer
                or ""
            )
        )

        return ApplicationTurn(
            status=status,
            user_text=user_text,
            answer=answer,
            response_seconds=(
                response_seconds
            ),
            intent=intent,
            authority=authority,
            channel=channel,
            _observation=observation,
            diagnostics=self._optional_diagnostics(
                intent=intent,
                authority=authority,
                route_mode=route_mode,
                workflow=workflow,
                model_used=diagnostic_label,
                agent_action=agent_action,
                status=status,
                channel=channel,
                response_seconds=response_seconds,
            ),
        )

    # --------------------------------------------------
    # Helpers
    # --------------------------------------------------

    def _application_label(self, result, model_used):
        kind = diagnostics.known(getattr(result, "provider_kind", None),
                                 ("core_restatement", "cloud", "local_fallback", "local_instruction"))
        if kind == "core_restatement":
            return "Core"
        if kind == "cloud":
            return "cloud-labelled"
        if kind in ("local_fallback", "local_instruction"):
            return "configured local"
        name = diagnostics.known(model_used, ("GPT-5.6 Luna", "Core action"))
        if name and name != self.local_model_name:
            return "cloud-labelled" if name == "GPT-5.6 Luna" else "Core action"
        if (type(model_used) is str and len(model_used) <= 64 and model_used
                and model_used == self.local_model_name and not name):
            return "configured local"
        return "unknown"

    def _optional_diagnostics(self, **fields):
        # Only auxiliary metadata is optional. Delivery retains its own failure contract.
        try:
            return self._build_turn_diagnostics(**fields)
        except Exception:
            return None

    def _build_turn_diagnostics(
        self,
        *,
        intent: Optional[str],
        authority: Optional[str],
        route_mode: Optional[str],
        workflow: Optional[str],
        model_used: Optional[str],
        status: str,
        channel: str,
        agent_action: Optional[str] = None,
        response_seconds: Optional[float] = None,
    ) -> dict[str, Any]:
        """Compatibility metadata. The desktop admits only a bound final observation."""
        return {
            "intent": None,
            "authority": None,
            "route_mode": None,
            "workflow": None,
            "model": diagnostics.known(model_used, diagnostics.LABELS, "unknown"),
            "agent_action": None,
            "status": diagnostics.known(status, (
                "answered", "error", "cloud_approval_required",
                "action_approval_required", "research_delivery",
            )),
            "channel": diagnostics.known(channel, ("text", "voice", "research")),
            "response_seconds": (
                diagnostics.duration(response_seconds)
                if diagnostics.known(status, ("answered",)) else None
            ),
            "session_id": None,
        }

    def _describe_pending_action(
        self,
        action,
    ) -> str:
        try:
            return str(
                describe_action(
                    action
                )
            )

        except Exception:
            return (
                "Mairon is requesting permission "
                "for a calendar write."
            )

    def _emit_event(self, message: str | diagnostics.Event) -> None:
        try:
            if type(message) is diagnostics.Event:
                if message.valid():
                    self.event_sink(message)
            elif type(message) is str and len(message) <= 180:
                self.event_sink(message)
        except Exception:
            # Diagnostics cannot change an authorised application operation.
            pass

    def _build_timing_report(
        self,
    ) -> str:
        try:
            report = (
                get_response_timing_report(
                    recent_limit=20
                )
            )

        except Exception as exc:
            return (
                "Could not read timing statistics: "
                + str(
                    exc
                )
            )

        lines = [
            "Response-ready statistics",
            "Only turns recorded since timing was enabled are included.",
        ]

        for label, key in (
            (
                "This session",
                "session",
            ),
            (
                "Last 20",
                "recent",
            ),
            (
                "Lifetime",
                "lifetime",
            ),
        ):
            stats = (
                report[
                    key
                ]
            )

            count = int(
                stats.get(
                    "count",
                    0,
                )
                or 0
            )

            if count == 0:
                lines.append(
                    f"{label}: no measured turns yet"
                )

                continue

            lines.append(
                f"{label}: "
                f"{count} turns | "
                "avg "
                + self._format_seconds(
                    stats.get(
                        "average_seconds"
                    )
                )
                + " | median "
                + self._format_seconds(
                    stats.get(
                        "median_seconds"
                    )
                )
                + " | p95 "
                + self._format_seconds(
                    stats.get(
                        "p95_seconds"
                    )
                )
                + " | fastest "
                + self._format_seconds(
                    stats.get(
                        "fastest_seconds"
                    )
                )
                + " | slowest "
                + self._format_seconds(
                    stats.get(
                        "slowest_seconds"
                    )
                )
            )

        return "\n".join(
            lines
        )

    @staticmethod
    def _format_seconds(
        value,
    ) -> str:
        if value is None:
            return "-"

        return (
            f"{float(value):.2f}s"
        )
