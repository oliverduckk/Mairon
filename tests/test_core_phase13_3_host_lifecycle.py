"""H01-H08. Real host, Agent manager and APP. Synthetic boundaries only."""
from contextlib import contextmanager, ExitStack
import gc
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
# Retain only the attested synthetic root before SEC-02 redirects TEMP.
# Its nested SQLite fixture remains the only database boundary.
PROFILE_ROOT = Path(os.environ["TEMP"]).resolve()
assert PROFILE_ROOT == Path(os.environ["MAIRON_PROJECT_ROOT"]).resolve()
assert PROFILE_ROOT == Path(os.environ["LOCALAPPDATA"]).resolve()
assert PROFILE_ROOT == Path(os.environ["USERPROFILE"]).resolve()
assert PROFILE_ROOT.name.startswith("trial-")
# Establish the independent SEC-02 synthetic profile first. Keep its audit hook
# and SQLite scope, even when running from the guarded Windows test launcher.
import test_core_int01_research_delivery_idempotence as delivery
import test_core_phase13_2_desktop_themes as native

ui, App, diag = native.ui, native.App, native.r2.d
service, store = delivery.service, delivery.fixtures.store
SETUP = App._bootstrap


def record(case, **fields):
    print("HOST", json.dumps(dict(case=case, tick=time.monotonic_ns(), **fields),
                             separators=(",", ":")), flush=True)


@contextmanager
def job():
    owner = delivery.DeliveryTests()
    owner.setUp()
    try:
        # Desktop reads its own list through the application_service alias.
        owner.f.f.stack.enter_context(patch.object(store, "CHAT_SESSION_DB_PATH", owner.f.db))
        owner.f.f.stack.enter_context(patch.object(
            service, "list_chat_sessions",
            side_effect=lambda **kw: store.list_chat_sessions(db_path=owner.f.db, **kw)))
        item = owner.add()
        app = owner.f.app()
        app.cloud_state = object()
        assert owner.f.db.is_relative_to(tempfile.gettempdir())
        yield owner, app, item
    finally:
        owner.doCleanups()


def saved(owner, sid):
    row = store.load_chat_session(sid, db_path=owner.f.db) or {}
    return [t for t in row.get("turns", []) if delivery.is_research_delivery_turn(t)]


@contextmanager
def desktop(initial="overview"):
    gc.collect()
    with ExitStack() as stack:
        # Use the accepted 13.2 desktop fixture directory pattern. Keep
        # actual ACL, SID, path validation and the worker intact.
        profile = PROFILE_ROOT / ("host-" + os.urandom(6).hex())
        profile.mkdir()
        assert profile.resolve() == profile and profile.parent == PROFILE_ROOT
        stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=str(profile)))
        layout = profile / "desktop_ui_state.json"
        actions, errors = [], []
        root = ui.tk.Tk()
        root.report_callback_exception = lambda kind, *_: errors.append(kind.__name__)
        save = ui._save_sidebar_width

        def width(value):
            actions.append("width")
            save(value, layout)

        def unexpected(*args, **kw):
            actions.append("unexpected")
            raise AssertionError("Host setup escaped its synthetic boundary")

        for obj, name, value in (
            (ui, "_load_sidebar_width", lambda: 220),
            (ui, "_save_sidebar_width", width),
            (ui, "VoiceRuntime", lambda **kw: SimpleNamespace(
                cancel_recording=lambda: actions.append("cancel_recording"))),
            (ui, "ping_desktop_agent", unexpected),
            (ui, "MaironApplication", unexpected),
            (ui, "subprocess", SimpleNamespace(Popen=unexpected, DEVNULL=-3)),
            (App, "_bootstrap", lambda self: None),
            (App, "_poll_events", lambda self: None),
        ):
            stack.enter_context(patch.object(obj, name, value))
        app = App(root, initial_destination=initial)
        app._fixture_errors = errors
        try:
            native.delay(root, 140)
            native.settle(app)
            yield app, actions, layout
        finally:
            if not app._closing_diagnostics:
                app._on_close()
            app.theme_controller._thread.join(4)
            assert not app.theme_controller._thread.is_alive()
            if app.centre.worker is not None:
                app.centre.worker._thread.join(4)
                assert not app.centre.worker._thread.is_alive()
            assert app._sidebar_width_save_after_id is None
            assert app._research_delivery_after_id is None
            assert app._scheduled is None and app.theme_paints.closed
            assert not errors and "unexpected" not in actions, (errors, actions)


def bind(app, owner):
    app.application = owner
    app.current_session_id = owner.session_id
    app._bind_diagnostics(dict(local_model=diag.DEFAULT_MODEL, cloud_available=False))


def tick(app):
    app._poll_research_deliveries()
    assert app._research_delivery_after_id is not None
    app.root.after_cancel(app._research_delivery_after_id)
    app._research_delivery_after_id = None


@contextmanager
def simulate_agent(case, calls, during_launch=None):
    # Substitute imports on the UI module only. Never patch the process guard.
    class Clock:
        current = 0.

        def monotonic(self):
            return self.current

        def sleep(self, seconds):
            self.current += seconds

    class Child:
        def poll(self):
            calls.append("poll")
            return 7 if case == "exited" else None

        def terminate(self):
            calls.append("terminate")
            if case == "terminate":
                raise OSError("Synthetic termination error")

        def wait(self, timeout):
            calls.append(["wait", timeout])
            if case in {"timeout", "kill"}:
                raise TimeoutError

        def kill(self):
            calls.append("kill")
            if case == "kill":
                raise OSError("Synthetic kill error")

    def launch(*args, **kw):
        calls.append("launch")
        if during_launch:
            during_launch()
        if case == "failed":
            raise OSError("Synthetic start failure")
        return Child()

    def ping(timeout):
        calls.append(["ping", timeout])
        return {"success": case == "reused" or
                ("launch" in calls and case not in {"exited", "unavailable"})}

    with patch.object(ui, "subprocess", SimpleNamespace(Popen=launch, DEVNULL=-3)), \
         patch.object(ui, "AGENT_SCRIPT", SimpleNamespace(is_file=lambda: case != "missing")), \
         patch.object(ui, "time", Clock()), patch.object(ui, "ping_desktop_agent", ping), \
         patch.object(ui, "MaironApplication", return_value=object()):
        yield


class HostLifecycle(unittest.TestCase):
    def test_manager_and_close(self):
        with desktop() as (app, _, _):
            for case in ("reused", "missing", "failed", "owned", "unavailable", "exited",
                         "terminate", "timeout", "kill"):
                with self.subTest(case=case):
                    calls = []
                    manager = app.agent_manager = ui.DesktopAgentProcessManager()
                    with simulate_agent(case, calls):
                        SETUP(app)
                    status = app.events.get_nowait()
                    self.assertEqual(app.events.get_nowait()[0], "application_ready")
                    self.assertEqual(status[:2], ("agent_status",
                        case not in {"missing", "failed", "unavailable", "exited"}))
                    app._handle_event(status)
                    self.assertEqual(app._agent_sample[:2], status[1:])
                    snapshot = calls.copy()
                    for route in ("diagnostics", "chat", "activity", "overview"):
                        app.centre.select(route)
                        native.settle(app)
                    self.assertEqual(snapshot, calls)
                    self.assertEqual(manager.started_by_app, case not in {"reused", "missing", "failed"})
                    self.assertEqual(calls[0], ["ping", .5])
                    self.assertEqual(calls.count("launch"), int(case not in {"reused", "missing"}))
                    if case == "unavailable":
                        self.assertGreater(calls.count(["ping", .35]), 30)
                    record("H01", variant=case, startup=status[1], launched=manager.started_by_app,
                           startup_age_ns=diag.now().tick-status[2].tick, trace=calls)
                    manager.stop_if_owned()
                    finish = calls[len(snapshot):]
                    expected = []
                    if manager.started_by_app:
                        expected.append("poll")
                        if case != "exited":
                            expected.append("terminate")
                            if case != "terminate":
                                expected.append(["wait", 2.0])
                            if case in {"terminate", "timeout", "kill"}:
                                expected.append("kill")
                    record("H02", variant=case, stop=finish, uncertain=case == "kill")
                    self.assertEqual(finish, expected)
            app.agent_manager = ui.DesktopAgentProcessManager()
            app.agent_manager.started_by_app = True
            app.agent_manager.stop_if_owned()
            self.assertIsNone(app.agent_manager.process)

    def test_launch_in_progress_at_close(self):
        calls = []
        entered, resume = threading.Event(), threading.Event()

        def hold():
            entered.set()
            assert resume.wait(6)

        with desktop() as (app, actions, _):
            with simulate_agent("owned", calls, hold):
                worker = threading.Thread(target=SETUP, args=(app,))
                worker.start()
                try:
                    self.assertTrue(entered.wait(3))
                    app._on_close()
                    self.assertIsNone(app.agent_manager.process)
                    self.assertTrue(worker.is_alive())
                finally:
                    resume.set()
                    worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertTrue(app.agent_manager.started_by_app)
            self.assertEqual(app.events.qsize(), 2)
            self.assertNotIn("terminate", calls)
            record("H02", variant="late_handle", actions=actions, trace=calls,
                   queued=app.events.qsize(), cleanup_guaranteed=False)

    def test_close_pending(self):
        entered, resume = threading.Event(), threading.Event()
        saves = []
        worker_done = threading.Event()

        def delayed(*args):
            saves.append(1)
            entered.set()
            assert resume.wait(6)
            return native.store.Result("rejected", "Synthetic owner failure")

        def work():
            if resume.wait(6):
                worker_done.set()

        with job() as (owner, active, item), desktop() as (app, actions, layout):
            bind(app, active)
            app.input.insert("1.0", "SYNTHETIC-DRAFT")
            app.pending_approval = app.busy = app.voice_recording = app.speaking = True
            app._show_approval(title="Synthetic approval", detail="Pending")
            decision = Mock()
            active.resolve_pending_approval = decision
            e = native.open_editor(app)
            native.choose(app, native.PAPER)
            ctl = app.theme_controller
            worker = threading.Thread(target=work)
            worker.start()
            try:
                with patch.object(ctl._owner, "save", delayed):
                    record("H03", admission=ctl.last_result.status, reason=ctl.last_result.reason,
                           changed=e.dirty, enabled=str(e.save_button["state"]), preview_failed=e._failed,
                           synthetic_child=layout.parent.parent == PROFILE_ROOT,
                           sqlite_separate=not owner.f.db.is_relative_to(layout.parent),
                           writable=ctl.writable, result_pending=ctl.busy, acl_checked=True)
                    self.assertEqual(ctl.last_result.status, "pristine", ctl.last_result.reason)
                    self.assertTrue(ctl.writable and layout.parent.parent == PROFILE_ROOT)
                    self.assertFalse(owner.f.db.is_relative_to(layout.parent))
                    self.assertEqual(str(e.save_button["state"]), "normal", e.status.get())
                    self.assertTrue(e.dirty)
                    e.save_button.invoke()
                    native.spin(app.root, entered.is_set)
                    self.assertTrue(ctl.busy)
                    actions.clear()
                    app._on_close()
                    self.assertTrue(worker.is_alive())
                    self.assertTrue(ctl.closed)
                    self.assertIsNone(ctl._timer)
            finally:
                resume.set()
                worker.join(3)
                ctl._thread.join(4)
            self.assertEqual(actions, ["width", "cancel_recording"])
            self.assertTrue(worker_done.is_set())
            self.assertEqual(saves, [1])
            self.assertEqual(json.loads(layout.read_bytes())["sidebar_width"], app.sidebar_width)
            self.assertEqual(item["delivery_status"], "pending")
            self.assertFalse(owner.acks or owner.claims or owner.releases or decision.called)
            self.assertFalse((layout.parent/"Mairon/presentation/navigation.json").exists())
            record("H03", shutdown_order=actions, admitted_save=len(saves), decisions=0, job="pending",
                   worker_alive_at_close=True, worker_completed_after_release=True, forced_writes=0)

    def test_delivery_schedule_and_passive_results(self):
        for switch in (False, True):
            with job() as (owner, active, item), desktop() as (app, _, _):
                original_after = app.root.after
                delays = []

                def schedule(ms, command=None, *args):
                    if command == app._poll_research_deliveries:
                        delays.append(ms)
                    return original_after(ms, command, *args)

                with patch.object(app.root, "after", schedule), \
                     patch.object(active, "session_status", return_value=dict(
                         session_id=active.session_id, user_name="Fixture", local_model=diag.DEFAULT_MODEL,
                         cloud_available=False)), \
                     patch.object(active, "poll_research_delivery", wraps=active.poll_research_delivery) as polls:
                    app._handle_event(("application_ready", active))
                    app.root.after_cancel(app._research_delivery_after_id)
                    app._research_delivery_after_id = None
                    self.assertEqual(delays, [350])
                    for gate in ("busy", "pending_approval", "voice_recording", "speaking", "application"):
                        with patch.object(app, gate, None if gate == "application" else True):
                            if switch:
                                app.centre.select("activity")
                                app.centre.select("chat")
                                app.centre.select("overview")
                            tick(app)
                            self.assertFalse(polls.called or owner.claims)
                    if switch:
                        app.centre.select("chat")
                    bind(app, active)
                    with patch.object(active, "_pending", object()):
                        tick(app)
                    self.assertFalse(owner.claims)
                    with patch.object(active, "retry_pending_history", return_value=False):
                        tick(app)
                    self.assertFalse(owner.claims)
                    tick(app)
                    self.assertEqual(delays, [350]+[1000]*8)
                    self.assertEqual(polls.call_count, 3)
                    owner.assert_one(active)
                    self.assertEqual(item["delivery_status"], "delivered")
                    self.assertEqual(len(owner.acks), 1)
                    self.assertFalse(app._window.timings)
                    record("H04", switched=switch, delays=delays, polls=polls.call_count,
                           claims=len(owner.claims), acknowledgements=len(owner.acks))
                    before = (service.claim_next_research_delivery.call_count,
                              service.complete_research_delivery.call_count,
                              service.release_research_delivery.call_count)
                    app.busy = True
                    for route in ("diagnostics", "activity", "overview", "chat", "overview",
                                  "activity", "diagnostics"):
                        app.centre.select(route)
                        app._render_diagnostics_panel()
                        native.settle(app)
                        if route == "diagnostics":
                            panel = app.diagnostics_event_text.get("1.0", "end-1c")
                            self.assertIn("Delivery · not measured", panel)
                            self.assertNotIn("Penguin", panel)
                        elif route == "overview":
                            overview = app.centre.overview_text
                            self.assertTrue(overview.winfo_ismapped())
                            self.assertIn("Closing Mairon closes this desktop.", overview.get("1.0", "end-1c"))
                        elif route == "activity":
                            self.assertTrue(app.centre.deferred_text.winfo_ismapped())
                    after = (service.claim_next_research_delivery.call_count,
                             service.complete_research_delivery.call_count,
                             service.release_research_delivery.call_count)
                    self.assertEqual(before, after)
                    self.assertEqual(polls.call_count, 3)
                    self.assertEqual(delays, [350]+[1000]*8)
                    record("H08", switched=switch, claim_complete_release_before=before,
                           claim_complete_release_after=after, closure_visible=True)
                    native.delay(app.root, 3600)  # Legitimate deferred title/list work before Tk reuse.
                    self.assertFalse(app._fixture_errors)

    def test_claim_persistence_and_acknowledgement_cuts(self):
        for cut in ("claimed", "saved", "projection", "before", "after", "malformed", "unverified"):
            with self.subTest(cut=cut), job() as (owner, app, item):
                interrupt = RuntimeError("Synthetic delivery interruption")
                claim = service.claim_next_research_delivery
                complete = service.complete_research_delivery
                release = service.release_research_delivery
                writes = []
                persist = service.record_chat_turn

                def writing(**kwargs):
                    writes.append("attempt")
                    value = persist(**kwargs)
                    writes.append("committed")
                    if cut == "saved":
                        raise interrupt
                    return value

                with ExitStack() as stack:
                    stack.enter_context(patch.object(service, "record_chat_turn", writing))
                    if cut == "claimed":
                        stack.enter_context(patch.object(service, "build_research_delivery_text",
                                                         side_effect=interrupt))
                    if cut == "projection":
                        stack.enter_context(patch.object(service, "append_research_delivery_to_model_history",
                                                         side_effect=interrupt))
                    if cut == "malformed":
                        stack.enter_context(patch.object(service, "complete_research_delivery",
                                                         return_value={"id": "foreign", "delivery_status": "claimed"}))
                    if cut == "unverified":
                        item["result"]["final_report_verified"] = False
                        self.assertIsNone(app.poll_research_delivery())
                    else:
                        if cut in {"before", "after"}:
                            owner.failure = cut
                        with self.assertRaises(RuntimeError):
                            app.poll_research_delivery()
                head = item["delivery_status"]
                self.assertEqual(head, "delivered" if cut == "after" else "pending")
                self.assertEqual(len(owner.claims), 1)
                self.assertEqual(len(owner.releases), 1)
                self.assertEqual(claim.call_args.kwargs, dict(
                    consumer_id=app._research_delivery_consumer_id, lease_seconds=120))
                self.assertEqual(release.call_args.kwargs["consumer_id"], app._research_delivery_consumer_id)
                persisted = len(saved(owner, app.session_id))
                self.assertEqual(persisted, int(cut not in ("claimed", "unverified")))
                self.assertEqual(writes, ["attempt", "committed"] * persisted)
                self.assertFalse(app._delivery_notified)
                self.assertEqual(complete.call_count, int(cut in ("before", "after")))
                self.assertEqual(bool(app.local_state), cut in ("before", "after", "malformed"))
                if app.local_state:
                    self.assertIsNone(app.cloud_state)
                at_cut = writes.copy()
                emitted = app.poll_research_delivery()
                self.assertEqual(emitted is not None, cut not in ("after", "unverified"))
                if cut != "unverified":
                    owner.assert_one(app)
                    self.assertEqual(item["delivery_status"], "delivered")
                    self.assertIsNone(app.poll_research_delivery())
                else:
                    self.assertFalse(owner.acks or saved(owner, app.session_id))
                record("H05", cut=cut, persisted_at_cut=persisted, writes_at_cut=at_cut, writes_total=writes,
                       status_at_cut=head, lease=120, claims=len(owner.claims),
                       valid_adapter_attempts=len(owner.acks), releases=len(owner.releases),
                       retry_published=emitted is not None, final=item["delivery_status"])

    def test_completion_before_visibility(self):
        for initial in ("chat", "overview"):
            for cut in ("before_dispatch", "append_failed", "invalid_ack"):
                with self.subTest(initial=initial, cut=cut), job() as (owner, active, item):
                    sid = active.session_id
                    with desktop(initial) as (app, _, _):
                        bind(app, active)
                        visible = initial == "chat"
                        record("H06", initial=initial, cut=cut, input_mapped=app.input.winfo_ismapped(),
                               input_viewable=app.input.winfo_viewable(), shell_mapped=app.composer_shell.winfo_ismapped(),
                               manager=app.composer_shell.winfo_manager())
                        self.assertEqual(bool(app.input.winfo_viewable()), visible)
                        self.assertEqual(bool(app.composer_shell.winfo_ismapped()), visible)
                        self.assertEqual(app.composer_shell.winfo_manager(), "grid" if visible else "")
                        with ExitStack() as stack:
                            if cut == "before_dispatch":
                                stack.enter_context(patch.object(app, "_handle_turn_result",
                                    side_effect=RuntimeError("Interrupted before UI")))
                            if cut == "invalid_ack":
                                stack.enter_context(patch.object(service, "complete_research_delivery",
                                    return_value={"id": "foreign", "delivery_status": "claimed"}))
                            append = stack.enter_context(patch.object(app, "_append_mairon_message",
                                side_effect=RuntimeError("Interrupted append")))
                            tick(app)
                            self.assertEqual(append.call_count, int(cut == "append_failed"))
                            self.assertEqual(len(saved(owner, sid)), 1)
                            self.assertEqual(len(owner.acks), int(cut != "invalid_ack"))
                            self.assertEqual(bool(active._delivery_notified), cut != "invalid_ack")
                            self.assertFalse(app._window.timings)
                            self.assertIn("delivery_failed", [obj.category for obj, _ in app._window.events])
                    if cut == "invalid_ack":
                        self.assertEqual(item["delivery_status"], "pending")
                        record("H06", cut=cut, initial=initial, painted=0, job="pending")
                        continue
                    self.assertEqual(item["delivery_status"], "delivered")
                    settled = (owner.claims.copy(), owner.acks.copy(), owner.releases.copy())
                    with desktop() as (new, _, _):
                        next_owner = owner.f.app()
                        bind(new, next_owner)
                        self.assertTrue(new.centre.overview_text.winfo_ismapped())
                        with patch.object(new, "_append_mairon_message", wraps=new._append_mairon_message) as painted:
                            new.centre.select("chat")
                            native.settle(new)
                            self.assertFalse(painted.called or next_owner.local_state)
                            self.assertEqual(settled, (owner.claims, owner.acks, owner.releases))
                            new._open_chat(sid)
                            native.settle(new)
                            self.assertEqual(painted.call_count, 1)
                            self.assertEqual(painted.call_args.args[0], saved(owner, sid)[0]["assistant_text"])
                            owner.assert_one(next_owner)
                            self.assertEqual(settled, (owner.claims, owner.acks, owner.releases))
                            self.assertEqual(new.current_session_id, sid)
                            record("H06", cut=cut, initial=initial, delivered_before_close=True,
                                   presented_before_close=False, rows=1, automatic_replays=0, explicit_restore=1)

    def test_reused_fixture_drains_real_title_callbacks(self):
        with desktop("chat") as (app, _, _):
            calls, timers = [], []
            bind(app, SimpleNamespace(session_id="a"*32,
                                      recent_chats=lambda **kw: calls.append(kw["limit"]) or []))
            native_after = app.root.after

            def track(ms, command=None, *args):
                handle = native_after(ms, command, *args)
                if getattr(command, "__name__", "") in {"_refresh_current_chat_title", "_refresh_recent_chats"}:
                    timers.append((handle, ms, command.__name__))
                return handle

            with patch.object(app.root, "after", track):
                for _ in range(2):
                    app._handle_turn_result(native.r2.result(.25), ticket=app._new_ticket())
                app.centre.select("overview")
                native.delay(app.root, 3750)
                pending = app.root.tk.call("after", "info")
                record("H07", mode="fixture_drain", timers=timers, calls=calls,
                       pending=[h for h, _, _ in timers if h in pending], errors=app._fixture_errors)
                self.assertEqual(calls, [12, 100]*6)
                self.assertEqual([ms for _, ms, _ in timers], [1200, 1200, 3500, 3500]*2)
                self.assertFalse(any(h in pending for h, _, _ in timers))
                self.assertFalse(app._fixture_errors)


if __name__ == "__main__":
    unittest.main(verbosity=2)
