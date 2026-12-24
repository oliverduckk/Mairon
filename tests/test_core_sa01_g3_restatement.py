"""G3. Stateless cloud follow-ups must not dispatch or invent a referent."""
import ast
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.extend([str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).resolve().parent)])
import test_core_int02a_instruction_application as fixtures
from continuity import chat_session_store as store
from core import provider_state, router
from core.conversation_state import append_visible_turn_to_model_history
from core.critical_response_safety import sanitise_visible_response
from tools import tool_registry
from tools.tool_admission import current_turn_authority

AUDIT = ("Continue your explanation.", "Compare the second one.")
JOINED = ("Compare Linux and the second one.", "Compare the second one and Linux.")
ANSWER = ("I can't safely resume earlier context in cloud processing. "
          "Please restate the relevant details after /cloud.")
HISTORY = [{"role": "user", "content": "Describe a synthetic example."},
           {"role": "assistant", "content": "Synthetic earlier explanation."}]


class RestatementTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.InstructionApplicationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.local = self.enterContext(patch.object(
            fixtures.local.provider, "get_response", return_value=("Local fixture.", [], None, None)))
        self.remote = self.enterContext(patch.object(
            fixtures.cloud.provider, "get_response", wraps=fixtures.cloud.provider.get_response))
        self.registry = self.enterContext(patch.object(tool_registry, "execute_tool", wraps=tool_registry.execute_tool))
        self.local_tool = self.enterContext(patch.object(
            fixtures.local.provider, "execute_tool", wraps=fixtures.local.provider.execute_tool))

    def assert_no_dispatch(self, result, sdk, condition, text):
        self.assertEqual(result.status, "answered")
        self.assertEqual(result.answer, ANSWER)
        self.local.assert_not_called()
        self.remote.assert_not_called()
        self.registry.assert_not_called()
        self.local_tool.assert_not_called()
        self.f.assert_no_effects()
        self.assertEqual(sdk.calls, [])
        print("G3_ZERO " + json.dumps(dict(condition=condition, prompt=text,
              local=self.local.call_count, cloud=self.remote.call_count, sdk=len(sdk.calls),
              tools=self.registry.call_count + self.local_tool.call_count + self.f.execute.call_count,
              desktop=len(self.f.desktop.effects), routine=len(self.f.local.effects),
              public=len(self.f.external.calls))))

    def route(self, text, condition):
        app, sdk = self.f.application()
        approved = condition == "approved"
        raw = text if approved else "/cloud " + text
        auth = fixtures.cloud.public_authority(raw)
        old = {"previous_response_id": "untrusted"}
        if condition == "expired":
            cfg = dict(owner_id=app.session_id, model_id=fixtures.cloud.provider.MODEL, backend_client=sdk)
            handle = provider_state.make_cloud_continuation("synthetic", **cfg)
            old = replace(handle, created_at=handle.created_at - 601)
            self.assertIsNone(provider_state.eligible_cloud_continuation(old, **cfg))
        kwargs = dict(local_state=HISTORY, cloud_state=old, core_authority=auth, state_owner_id=app.session_id)
        if approved:
            result = router.approve_cloud_escalation(app.cloud_ai, text, "Synthetic", local_ai=app.local_ai, **kwargs)
        else:
            result = router.route_message(app.local_ai, app.cloud_ai, raw, "Synthetic", **kwargs)
        self.assertIs(result.core_authority, auth)
        self.assertIsNone(result.cloud_state)
        if text in JOINED:
            print("G3_JOIN", condition, text, result.provider_kind, "local", self.local.call_count,
                  "cloud", self.remote.call_count, "SDK", len(sdk.calls))
        self.assertEqual(result.local_state, HISTORY)
        self.assert_no_dispatch(result, sdk, condition, text)
        return result, sdk

    def test_explicit_approved_and_expired(self):
        for condition in ("explicit", "approved", "expired"):
            for text in AUDIT:
                with self.subTest(condition=condition, text=text):
                    self.route(text, condition)

    def test_bounded_reference_variants(self):
        for text in ("Please continue with your previous answer.",
                     "Could you pick up where we left off?", "Continue explaining that.",
                     "Can you elaborate on that point?", "Explain the latter.",
                     "How about the third option?", "Tell me more about the last example.",
                     "Please, compare the first and second options.",
                     "Would you compare it with the other one?",
                     "How do these compare?", "How do they compare?",
                     "Compare the second one to Linux.", "Compare Linux with the first option.",
                     "Contrast those two examples.", "Walk me through your previous response.",
                     "CAN YOU   COMPARE THE 2ND ONE, please?", "Compare those two.",
                     "Can you elaborate?", "Could you keep going?"):
            with self.subTest(text=text):
                self.route(text, "variant")

    def test_subjects_and_quoted_mentions_are_not_references(self):
        for text in ("Continue your explanation of recursion.",
                     "Explain the second law of thermodynamics.",
                     "Compare the second one in this list with the first: tea, coffee.",
                     "Compare the second and third laws of motion.",
                     "Compare one CPU with two GPUs.", "Explain that water can freeze.",
                     "Tell me more about Saturn.", "What is the first prime?",
                     'Translate "Continue your explanation." into French.',
                     'What does "the second one" mean?', fixtures.cloud.PROMPT,
                     fixtures.RECURSION, fixtures.MEAN):
            with self.subTest(text=text):
                self.assertFalse(provider_state.requires_prior_cloud_context(text))

    def test_application_history_and_restore(self):
        with patch.object(fixtures.application_service, "load_chat_session",
                side_effect=lambda sid: store.load_chat_session(sid, db_path=self.f.db)):
            for restored in (False, True):
                for text in AUDIT:
                    with self.subTest(restored=restored, text=text):
                        app, sdk = self.f.application()
                        sid = app.session_id
                        app.local_state = None
                        app.cloud_state = {"previous_response_id": "discard"}
                        if restored:
                            store.record_chat_turn(session_id=sid, user_text="Hello.", assistant_text="Hello.",
                                                   channel="text", db_path=self.f.db)
                            app.open_chat(sid)
                        raw = "/cloud " + text
                        with patch.object(app, "_schedule_semantic_title_if_first_turn") as title, \
                                patch.object(app.core, "prepare_turn", wraps=app.core.prepare_turn) as prepare:
                            reply = app.submit_text(raw)
                        prepare.assert_called_once_with(raw)
                        title.assert_not_called()
                        self.assertEqual(reply.diagnostics["model"], "Core")
                        self.assertEqual(app.last_assistant_answer, ANSWER)
                        turns = store.load_chat_session(sid, db_path=self.f.db)["turns"]
                        self.assertEqual(len(turns), 1 + int(restored))
                        self.assertEqual([(t["user_text"], t["assistant_text"]) for t in turns if t["user_text"] == raw],
                                         [(raw, ANSWER)])
                        for reopen in (False, True):
                            if reopen:
                                app.open_chat(sid)
                            self.assertIsNone(app.cloud_state)
                            self.assertEqual(sum(m["content"] == ANSWER for m in app.local_state), 1)
                            self.assertEqual([m["content"] for m in app.local_state[-2:]], [raw, ANSWER])
                        self.assert_no_dispatch(reply, sdk, "restored" if restored else "application", text)

    def test_self_contained_unsupported_fallback_same_authority(self):
        for text in ("Explain photosynthesis.", "Can you elaborate on stellar nucleosynthesis?",
                     "Compare the first and second laws of thermodynamics."):
            for approved in (True, False):
                with self.subTest(text=text, approved=approved):
                    app, sdk = self.f.application()
                    raw = text if approved else "/cloud " + text
                    auth = fixtures.cloud.public_authority(raw)
                    def answer(*args, **kw):
                        self.assertIs(current_turn_authority(), auth)
                        self.assertIs(kw["core_answer_contract"], auth.runtime)
                        self.assertFalse(kw["allow_cloud_escalation"])
                        return "Local fixture.", [], None, None
                    self.local.reset_mock()
                    self.local.side_effect = answer
                    opts = dict(core_authority=auth, state_owner_id=app.session_id)
                    if approved:
                        result = router.approve_cloud_escalation(app.cloud_ai, raw, "Synthetic", local_ai=app.local_ai, **opts)
                    else:
                        result = router.route_message(app.local_ai, app.cloud_ai, raw, "Synthetic", **opts)
                    self.local.assert_called_once()
                    self.assertEqual(result.answer, "Local fixture.")
                    self.assertEqual(result.provider_kind, "local_fallback")
                    self.assertIsNone(result.cloud_state)
                    self.assertEqual(sdk.calls, [])
                    self.remote.assert_not_called()

    def test_ordinary_local_followup_keeps_local_history(self):
        for text in AUDIT:
            app, sdk = self.f.application()
            app.local_state = list(HISTORY)
            self.local.reset_mock()
            result = app.submit_text(text)
            self.local.assert_called_once()
            self.assertEqual(self.local.call_args.args[3], HISTORY)
            self.assertEqual(result.answer, "Local fixture.")
            self.assertEqual(sdk.calls, [])
            self.remote.assert_not_called()

    def test_joined_unresolved_operand_on_either_side(self):
        for text in (*JOINED, "Please contrast Ubuntu and that one.",
                     "Could you compare the 2nd option and Windows 11?",
                     "Compare the second one with Linux and Windows.",
                     "Compare the second and Linux.", "Compare Linux and the latter."):
            for condition in ("explicit", "approved", "expired"):
                with self.subTest(text=text, condition=condition):
                    self.local.reset_mock()
                    self.route(text, condition)

    def test_joined_named_subjects_retain_same_authority_fallback(self):
        for text in ("Compare Linux and Windows.", "Compare Ubuntu and Linux Mint.",
                     "Compare Linux and the second law of thermodynamics.",
                     "Compare the first and second laws of motion.",
                     "Compare the second and the third generations of CPUs.",
                     "Compare the first and fourth amendments.",
                     'Compare "the second one" and Linux.',
                     "Compare the first and second options in this list: Ubuntu, Fedora."):
            with self.subTest(text=text):
                self.assertFalse(provider_state.requires_prior_cloud_context(text))
                app, sdk = self.f.application()
                raw = "/cloud " + text
                auth = fixtures.cloud.public_authority(raw)
                self.local.reset_mock()
                result = router.route_message(app.local_ai, app.cloud_ai, raw, "Synthetic",
                                              core_authority=auth, state_owner_id=app.session_id)
                self.assertEqual(result.provider_kind, "local_fallback")
                self.assertIs(result.core_authority, auth)
                self.local.assert_called_once()
                self.assertIs(self.local.call_args.kwargs["core_answer_contract"], auth.runtime)
                self.assertFalse(self.local.call_args.kwargs["allow_cloud_escalation"])
                self.assertEqual(result.answer, "Local fixture.")
                self.assertIsNone(result.cloud_state)
                self.assertEqual(sdk.calls, [])
                self.remote.assert_not_called()
                self.f.assert_no_effects()

    def test_joined_application_and_ordinary_local_continuity(self):
        for text in JOINED:
            with self.subTest(text=text):
                self.local.reset_mock()
                app, sdk = self.f.application()
                app.local_state = list(HISTORY)
                raw = "/cloud " + text
                reply = app.submit_text(raw)
                self.assert_no_dispatch(reply, sdk, "joined_application", text)
                self.assertEqual(reply.diagnostics["model"], "Core")
                self.f.assert_saved(app, raw, reply)
                self.assertIsNone(app.cloud_state)
                expected = HISTORY + [{"role": "user", "content": raw},
                                      {"role": "assistant", "content": ANSWER}]
                self.assertEqual(app.local_state, expected)
                local = app.submit_text(text)
                self.local.assert_called_once()
                self.assertEqual(self.local.call_args.args[3], expected)
                self.assertEqual(local.answer, "Local fixture.")
                self.assertEqual(sdk.calls, [])

    def test_terminal_core_publication_once(self):
        # Exercise the production emitter and loop tail without running device startup.
        path = Path(__file__).resolve().parents[1] / "src/main.py"
        module = ast.parse(path.read_text(encoding="utf-8"))
        emitter = next(n for n in module.body if isinstance(n, ast.FunctionDef)
                       and n.name == "emit_final_response")
        loop, = [n for n in module.body if isinstance(n, ast.While)]
        start = next(i for i, n in enumerate(loop.body)
                     if isinstance(n, ast.Assign) and ast.unparse(n) == "published_answer = result.answer")
        def block(nodes):
            return compile(ast.Module(nodes, type_ignores=[]), str(path), "exec")
        for condition in ("explicit", "approved"):
            for text in (*AUDIT, *JOINED):
                with self.subTest(text=text, condition=condition):
                    self.local.reset_mock()
                    result, sdk = self.route(text, condition)
                    raw = text if condition == "approved" else "/cloud " + text
                    voice = condition == "approved"
                    journal, speech, output = Mock(), Mock(), Mock()
                    append = Mock(wraps=append_visible_turn_to_model_history)
                    sanitize = Mock(wraps=sanitise_visible_response)
                    state = dict(user_input=raw, result=result, TERMINAL_SESSION_ID="synthetic",
                                 local_state=list(result.local_state), cloud_state="stale",
                                 response_timer=None, speak_next_response=voice, mairon_instructions="local",
                                 print=output, speak_response=speech, record_conversation_turn=journal,
                                 sanitise_visible_response=sanitize, bounded_local_history=provider_state.bounded_local_history,
                                 append_visible_turn_to_model_history=append)
                    exec(block([emitter]), state)
                    emit = state["emit_final_response"] = Mock(wraps=state["emit_final_response"])
                    with patch("core.candidate_presentation.check_candidate_presentation") as candidate:
                        exec(block(loop.body[start:]), state)
                    print("G3_TERMINAL", condition, text, emit.call_args.kwargs["source"],
                          "appends", append.call_count, "journal", journal.call_count)
                    emit.assert_called_once_with(user_input=raw, answer=ANSWER, response_timer=None, source="core")
                    candidate.assert_not_called()
                    sanitize.assert_called_once_with(raw, ANSWER)
                    journal.assert_called_once_with(user_text=raw, assistant_text=ANSWER,
                                                    channel="voice" if voice else "text", response_seconds=None)
                    self.assertEqual(sum(c.args == ("Mairon: " + ANSWER,) for c in output.call_args_list), 1)
                    if voice:
                        speech.assert_called_once_with(ANSWER)
                    else:
                        speech.assert_not_called()
                    self.assertEqual(state["last_assistant_answer"], ANSWER)
                    self.assertIsNone(state["cloud_state"])
                    append.assert_called_once()
                    self.assertEqual(state["local_state"], HISTORY + [
                        {"role": "user", "content": raw}, {"role": "assistant", "content": ANSWER}])
                    self.assert_no_dispatch(result, sdk, "terminal_" + condition, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
