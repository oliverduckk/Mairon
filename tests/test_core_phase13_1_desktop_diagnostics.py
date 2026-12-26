"""Phase 13.1 desktop contract, including native Tk and paired lifecycle observations."""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
import phase13_1_fixtures as fx
import diagnostic_projection as d

M = fx.offline_modules()
ui, service = M.ui, M.app
App, Turn = ui.MaironDesktopApp, service.ApplicationTurn


def report(case, **data):
    print("PHASE13_1_UI " + json.dumps(dict(case=case, **data), separators=(",", ":")))


class Widget:
    def __init__(self):
        self.text = ""

    def insert(self, _, text):
        self.text = text

    def delete(self, *args):
        self.text = ""

    def config(self, **kw):
        if "text" in kw:
            self.text = kw["text"]


class Scheduler:
    def __init__(self):
        self.calls = self.peak = self.tick = 0
        self.jobs = {}

    def after(self, delay, callback):
        assert delay == 1
        self.calls += 1
        self.jobs[self.calls] = callback
        self.peak = max(self.peak, len(self.jobs))
        assert self.peak == 1
        return self.calls

    def after_cancel(self, handle):
        self.jobs.pop(handle, None)

    def once(self):
        self.jobs.pop(next(iter(self.jobs)))()

    def drain(self):
        for _ in range(120):
            if not self.jobs:
                return
            self.once()
        raise AssertionError("Unbounded work")


def fixture():
    app = App.__new__(App)
    app._init_diagnostics()
    app.root, app.timing_label, app.diagnostics_event_text = Scheduler(), Widget(), Widget()
    app.busy = app.pending_approval = app.voice_recording = app.speaking = False
    app.current_session_id = "deadbeef" + "1" * 24
    app.application = SimpleNamespace(session_id=app.current_session_id)
    app._bind_diagnostics(dict(local_model=d.DEFAULT_MODEL, cloud_available=False))
    return app


def result(value, channel="text"):
    return Turn(status="answered", answer="synthetic", response_seconds=value, channel=channel,
                _observation=d.Answer(d.now(), channel, "Core", value))


def fill(app):
    window = app._window
    for i in range(1001):
        stamp = d.now()
        assert window.admit(d.Answer(stamp, "text", "Core", float(i)), stamp)
        assert window.event(d.Event("response_admitted", stamp), stamp)
    assert len(window.timings) == 80 and len(window.events) == 10


def read_projection(app):
    cursor = app._snapshot()
    for _ in range(d.ROWS):
        if cursor.advance():
            break
    payload, text = cursor.finish(d.now())
    assert len(payload) <= d.MAX_BYTES
    return json.loads(payload), text


def projection_row(data, category):
    row, = (row for row in data["rows"] if row["category"] == category)
    return row


def transfer(app, packet):
    kind, turn, ticket, notices = packet
    assert kind == "turn_result"
    app._update_turn_diagnostics(turn, ticket, notices, None)


def event_packet(app, count, answered=False):
    app.events = ui.queue.Queue()
    def produce(text, channel):
        for i in range(count):
            stamp = d.Instant(1_735_689_600_000_000_000 + i * 1_000_000, i)
            app._capture_event(d.Event("journal_write_failed", stamp))
            assert len(app._request_events.buffer) == min(i + 1, d.EVENTS)
        app._capture_event("[Core] synthetic untrusted")
        return result(1.) if answered else Turn("error")
    app.application.submit_text = produce
    app._submit_worker("synthetic", "text", app._new_ticket())
    assert not hasattr(app._request_events, "buffer")
    return app.events.get_nowait()


def reviewed_findings():
    # Run all three reproductions before asserting, including on the reviewed base.
    app = fixture()
    expected = app._config_sample
    fill(app)
    ticket = app._new_ticket()
    app._revoke_diagnostics()
    app.application.session_id = app.current_session_id = "b" * 32
    app._bind_diagnostics()
    app._update_turn_diagnostics(result(22.), ticket, (), None)
    data, _ = read_projection(app)
    model = projection_row(data, "Local model")
    cloud = projection_row(data, "Cloud client")
    isolated = (not app._window.timings and not app._window.events and app._window.latest is None
                and app._ticket is None and not app.timing_label.text)
    same = app._config_sample is expected and model["observed_at_utc"] == cloud["observed_at_utc"] == expected[0].iso()
    report("F01", same_configuration_sample=same, local=model["value"], cloud=cloud["value"],
           visit_isolated=isolated)

    app = fixture()
    app.events = ui.queue.Queue()
    calls = []
    def uncertain(approved):
        calls.append(approved)
        raise RuntimeError("Synthetic failure")
    app.application.resolve_pending_approval = uncertain
    app._approval_worker(True, app._new_ticket(resolving=True))
    transfer(app, app.events.get_nowait())
    data, _ = read_projection(app)
    approval = projection_row(data, "Approval")
    report("F02", outcome=approval["value"], availability=approval["availability"],
           reason=approval["reason"], calls=len(calls))

    app = fixture()
    transfer(app, event_packet(app, 11))
    data, text = read_projection(app)
    cov = data["coverage"]
    shown = "Operational events · 10 · earlier omitted" in text
    report("F03", offered=11, retained=cov["event_count"], omitted=cov["events_truncated"],
           visible_omission=shown)

    assert same and isolated and model["value"] == d.DEFAULT_MODEL and cloud["value"] == "absent"
    assert calls == [True] and approval["value"] == "unknown" and approval["availability"] == "unavailable"
    assert approval["reason"] == "no_publication"
    assert shown and cov["event_count"] == 10 and cov["events_truncated"]


def correction_edges():
    for loss in ("replace", "disconnect"):
        app = fixture()
        app._revoke_diagnostics()
        app._set_diagnostics_visible(True)
        app.root.once()
        app.application = None if loss == "disconnect" else SimpleNamespace(session_id=app.current_session_id)
        app.root.drain()
        assert app._config_sample is None and not app.diagnostics_event_text.text
        app.application = SimpleNamespace(session_id=app.current_session_id)
        app._bind_diagnostics()
        app.root.drain()
        assert d.DEFAULT_MODEL not in app.diagnostics_event_text.text
    app = fixture()
    app._closing_diagnostics = True
    app._revoke_diagnostics()
    assert app._config_sample is None

    app = fixture()
    checks = []
    critical = Turn("answered", answer="Synthetic", channel="text", response_seconds=1.,
                    _observation=d.Answer(d.now(), "text", "Core", 1., True))
    for turn, resolving, expected in (
            (Turn("cloud_approval_required"), False, "cloud"),
            (Turn("action_approval_required"), True, "action"),
            (Turn("pending_approval_exists", approval_kind="action"), False, "action"),
            (Turn("error"), True, "unknown"),
            (Turn("pending_approval_exists", approval_kind="cloud"), False, "cloud"),
            (critical, False, "unknown"),
            (Turn("pending_approval_exists", approval_kind="invalid"), False, "unknown"),
            (result(1.), True, "none"),
            (Turn("error"), False, "unknown"),
            (Turn("answered", answer="Synthetic"), True, "unknown"),
            (result(1.), False, "none"),
            (Turn("system", answer="Timing"), False, "none")):
        token = app._new_ticket(resolving=resolving)
        if resolving:
            assert app._approval_kind == "resolving"
        app._update_turn_diagnostics(turn, token, (), None)
        data, _ = read_projection(app)
        row = projection_row(data, "Approval")
        assert row["value"] == expected and (row["availability"] == "available") == (expected != "unknown")
        checks.append([turn.status, resolving, expected])
    report("F02", outcomes=checks)

    variants = []
    for offered, answered in ((0, False), (10, False), (11, False), (1001, False),
                              (9, True), (10, True), (11, True), (1001, True)):
        app = fixture()
        transfer(app, event_packet(app, offered, answered))
        data, text = read_projection(app)
        count = min(10, offered + int(answered))
        dropped = offered + int(answered) > 10
        assert data["coverage"]["event_count"] == count == len(app._window.events)
        assert app._window.events_dropped is data["coverage"]["events_truncated"] is dropped
        assert (f"Operational events · {count} · earlier omitted" in text) is dropped
        ticks = [event.source.tick for event, _ in app._window.events if event.category == "journal_write_failed"]
        assert ticks == list(range(max(0, offered + int(answered) - 10), offered))
        variants.append([offered, answered, count, dropped])
        if dropped:
            transfer(app, event_packet(app, 0))
            assert app._window.events_dropped
    app = fixture()
    late = event_packet(app, 11)
    current = event_packet(app, 10)
    transfer(app, late)
    assert not app._window.events and not app._window.events_dropped
    transfer(app, current)
    transfer(app, late)
    assert len(app._window.events) == 10 and not app._window.events_dropped
    app._revoke_diagnostics()
    app._bind_diagnostics()
    transfer(app, late)
    assert not app._window.events and not app._window.events_dropped
    report("F03", offered_answered_retained_omitted=variants, obsolete_ignored=True,
           sticky_within_visit=True, reset_on_rebind=True)





def identity():
    app = fixture()
    first = app._new_ticket()
    second = app._new_ticket()
    app._update_turn_diagnostics(result(91.), first, (), None)
    assert not app._window.timings
    app._update_turn_diagnostics(result(2.), second, (), None)
    app._update_turn_diagnostics(result(88.), second, (), None)
    assert len(app._window.timings) == 1 and app._window.latest[0].seconds == 2.
    app._set_diagnostics_visible(True)
    app.root.drain()
    assert "2.00 s" in app.diagnostics_event_text.text
    original = app.current_session_id
    late = app._new_ticket()
    for sid in (original, "deadbeef" + "2" * 24, original):
        app._revoke_diagnostics()
        assert not app.diagnostics_event_text.text and not app.timing_label.text
        app.application.session_id = app.current_session_id = sid
        app._bind_diagnostics()
        app._update_turn_diagnostics(result(99.), late, (), None)
        app.root.drain()
        assert not app._window.latest and "99.00" not in app.diagnostics_event_text.text
    for change in ("replace", "mismatch", "disconnect"):
        app._bind_diagnostics()
        fill(app)
        app._render_diagnostics_panel()
        app.root.once()
        if change == "replace":
            app.application = SimpleNamespace(session_id=original)
        elif change == "mismatch":
            app.application.session_id = original + "x"
        else:
            app.application = None
        app.root.drain()
        assert app._window is None and not app.diagnostics_event_text.text and not app._ticket
        app.application = SimpleNamespace(session_id=original)
    app._bind_diagnostics()
    ticket = app._new_ticket()
    app._update_turn_diagnostics(result(3., "voice"), ticket, (), None)
    app.root.drain()
    assert app._window.latest[0].seconds == 3. and len(app._window.timings) == 1
    report("U03", same_id=True, prefix_collision=True, aba=True, withheld=["replace","mismatch","disconnect"])
    report("U04", out_of_order_dropped=True, duplicate_dropped=True, fresh_voice_admissions=1)


def cancellation():
    app = fixture()
    fill(app)
    q = app.root
    display = app.diagnostics_event_text
    clock = SimpleNamespace(monotonic_ns=lambda: q.tick)
    with patch.object(ui, "time", clock):
        app._set_diagnostics_visible(True)
        q.once()
        first_deadline = app._deadline
        for _ in range(1001):
            q.tick += 1000
            app._render_diagnostics_panel()
        assert first_deadline == app._deadline and q.peak == 1
        q.drain()
        assert "1000.00 s" in display.text
        app._render_diagnostics_panel()
        q.once()
        late = next(iter(q.jobs.values()))
        app._set_diagnostics_visible(False)
        assert not display.text and not q.jobs
        token = app._new_ticket()
        app._update_turn_diagnostics(result(17.), token, (), None)
        assert not q.jobs and not display.text
        app._set_diagnostics_visible(True)
        marker = app._scheduled
        late()
        assert app._scheduled is marker and len(q.jobs) == 1
        q.drain()
        assert "17.00 s" in display.text
        app._render_diagnostics_panel()
        q.once()
        app._window.event(d.Event("chat_write_failed", d.now()), d.now())
        q.drain()
        assert "changed" in display.text
        for _ in range(20):
            app._render_diagnostics_panel()
            q.once()
            app._window.event(d.Event("delivery_failed", d.now()), d.now())
            q.drain()
            assert "changed" in display.text
        app._render_diagnostics_panel()
        q.once()
        app.busy = True
        q.drain()
        assert "changed" in display.text
        report("U05", burst=1001, peak=q.peak, changed=22, deadline_preserved=True)

        outcomes = {}
        for ms in (999, 1000, 1001):
            app._render_diagnostics_panel()
            q.tick += ms * 1_000_000
            q.drain()
            outcomes[ms] = "timed out" in display.text
            assert outcomes[ms] == (ms >= 1000)
            assert not q.jobs and app._cursor is None
        assert "17.00 s" not in display.text
        counts = Counter()
        for name in ("advance", "finish"):
            original = getattr(d.Projection, name)
            def expire(self, *args):
                item = original(self, *args)
                counts[name] += 1
                q.tick = app._deadline
                return item
            with patch.object(d.Projection, name, expire):
                app._render_diagnostics_panel()
                q.drain()
                q.drain()
                assert "timed out" in display.text and not q.jobs
            assert counts[name] == 1

        finish = d.Projection.finish
        def revoke(self, *args):
            item = finish(self, *args)
            app.application = None
            return item
        with patch.object(d.Projection, "finish", revoke):
            app._render_diagnostics_panel()
            q.drain()
            assert not display.text and not q.jobs
        report("U06", timeout_at_ms=outcomes, calls_before_stop=dict(counts),
               prepaint_revoked=True, obsolete_work=0)
        app.application = SimpleNamespace(session_id=app.current_session_id)
        app._bind_diagnostics()
        q.drain()
        for _ in range(100):
            with patch.object(app, "_snapshot", side_effect=RuntimeError("synthetic-private")):
                app._render_diagnostics_panel()
                q.drain()
                assert display.text == "Unavailable" and not q.jobs
        app._panel_mapped(False)
        app._render_diagnostics_panel()
        assert not display.text and not q.jobs
        app._panel_mapped(True)
        q.once()
        app._closing_diagnostics = True
        app._revoke_diagnostics()
        q.drain()
        assert not q.jobs and not app._window
        report("U07", repeated_errors=100, hidden_refreshes=0, pending_on_disposal=0)


class Core:
    def __init__(self):
        self.conversation_state = service.ConversationState()

    def reset_conversation_state(self):
        self.conversation_state = service.ConversationState()

    def prepare_turn(self, text):
        return SimpleNamespace(
            turn=SimpleNamespace(intent="casual_conversation"),
            epistemic_route=SimpleNamespace(authority="conversation", mode="conversation"),
            needs_clarification=False, direct_response="Synthetic reply.",
        )


def settle(root, app):
    deadline = time.monotonic() + 3
    root.update()
    while app._scheduled is not None:
        assert time.monotonic() < deadline
        root.update()
        time.sleep(.0005)
    root.update_idletasks()
    return app.diagnostics_event_text.get("1.0", "end-1c")


def native_title_overlap(root, app, tick):
    """Dispatch the genuine worker result and title completion between Tk slices."""
    # Finish any busy-state display. The harness still holds the 75 ms event poll.
    settle(root, app)
    assert app.busy and not app._window.timings and app.events.qsize() == 2
    step, handle, paint = app._project_slice, app._handle_event, app._paint_diagnostics
    pending, slices, title_effects, publications = [], [], [], []

    def dispatch(event):
        if event[0] != "debug" or event[1] is not ui._TITLE_APPLIED:
            return handle(event)
        assert event[2] is app._title_owner and app._scheduled is not None
        with patch.object(app, "_refresh_current_chat_title", wraps=app._refresh_current_chat_title) as title, \
                patch.object(app, "_refresh_recent_chats", wraps=app._refresh_recent_chats) as recent:
            handle(event)
            title_effects.append((title.call_count, recent.call_count))
        assert app.chat_title_label.cget("text") == "Synthetic title"
        assert any(isinstance(label, ui.tk.Label) and label.cget("text") == "Synthetic title"
                   for row in app.recent_chats_frame.winfo_children() for label in row.winfo_children())

    def interleave(marker):
        slices.append(marker)
        assert len(slices) <= 100
        step(marker)
        cursor = app._cursor
        if not pending and cursor is not None and cursor.count:
            assert 0 < cursor.count <= d.SLICE_ROWS < len(cursor.items)
            next_marker, after_id, deadline = app._scheduled, app._after_id, app._deadline
            assert next_marker is not None and after_id in root.tk.call("after", "info")
            pending.append(cursor.count)
            tick(75)
            assert app.events.empty() and len(app._window.timings) == 1
            assert app._cursor is None and app._deadline == deadline
            assert app._scheduled is next_marker and app._after_id == after_id
            assert not publications

    def observe(text):
        publications.append((time.monotonic_ns(), text))
        paint(text)

    with patch.object(app, "_project_slice", interleave), patch.object(app, "_handle_event", dispatch), \
            patch.object(app, "_paint_diagnostics", observe):
        start = time.monotonic_ns()
        app._render_diagnostics_panel()
        deadline = app._deadline
        panel = settle(root, app)
    assert pending and title_effects == [(1, 1)] and len(publications) == 1
    assert app._scheduled is app._after_id is app._cursor is app._deadline is None
    published, text = publications[0]
    assert published < deadline and panel == text and "Synthetic" not in panel
    assert "1/80 timings" in panel and "Answered · Core" in panel
    assert d.seconds_text(app._window.latest[0].seconds) in panel
    report("U09", title_callbacks=1, title_updates=1, list_updates=1, title_widgets_verified=True,
           superseded_rows=pending[0], stale_publications=0, scheduled_handle_retained=True,
           deadline_retained=True, slices=len(slices), publications=1,
           request_to_paint_ms=round((published-start)/1e6, 4), outstanding=0)




def native(measured):
    trace = []
    root = ui.tk.Tk()
    root.attributes("-alpha", 0)
    errors = []
    root.report_callback_exception = lambda exc, value, tb: errors.append(exc.__name__)
    pending = {}
    after, cancel = root.after, root.after_cancel
    def schedule(ms, callback=None, *args):
        if ms in (75, 350, 1000, 1200, 3500) and callback:
            key = object()
            pending[key] = (ms, callback)
            return key
        return after(ms, callback, *args)
    def cancel_one(key):
        if key in pending:
            del pending[key]
        else:
            cancel(key)
    def tick(ms):
        key = next(k for k, (delay, cb) in pending.items() if delay == ms)
        _, cb = pending.pop(key)
        trace.append("tick-" + str(ms))
        cb()
    workers = []
    class Worker:
        def __init__(self, **kwargs):
            self.thread = threading.Thread(**kwargs)
        def start(self):
            self.thread.start()
            workers.append(self.thread)
    def join():
        while workers:
            th = workers.pop()
            th.join(5)
            assert not th.is_alive()

    with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
        stack.enter_context(fx.redirect(M, Path(temp)))
        def replace(obj, name, value):
            stack.enter_context(patch.object(obj, name, value))
        app_calls = []
        def construct(**kwargs):
            trace.append("construct")
            obj = service.MaironApplication(user_name="Fixture", local_ai=object(),
                                             create_providers=False, core=Core(), **kwargs)
            app_calls.append(obj)
            return obj
        replace(ui, "threading", SimpleNamespace(Thread=Worker, local=threading.local))
        replace(ui, "MaironApplication", construct)
        replace(ui, "VoiceRuntime", lambda **kw: SimpleNamespace(cancel_recording=lambda: trace.append("voice-close")))
        replace(ui.DesktopAgentProcessManager, "ensure_running", lambda self: trace.append("startup") or True)
        replace(ui.DesktopAgentProcessManager, "stop_if_owned", lambda self: trace.append("agent-close"))
        replace(ui, "_load_sidebar_width", lambda: 220)
        replace(ui, "_save_sidebar_width", lambda n: trace.append("sidebar-save"))
        replace(App, "_apply_windows_titlebar_theme", lambda self: None)
        replace(service, "generate_semantic_chat_title", lambda **kw: trace.append("title") or "Synthetic title")
        replace(service, "capture_user_preference", lambda **kw: None)
        replace(service, "build_user_preference_recall_response", lambda **kw: None)
        for name in ("record_conversation_turn", "record_chat_turn", "apply_semantic_chat_title"):
            original = getattr(service, name)
            def log(*args, _fn=original, _name=name, **kwargs):
                trace.append(_name)
                return _fn(*args, **kwargs)
            replace(service, name, log)
        job = dict(id="fixture-job", topic="Synthetic topic", status="completed",
                   result=dict(user_ready=True, final_report_verified=True,
                               final_report_text="Fixture report."))
        def claim(**kwargs):
            trace.append("claim")
            return job if trace.count("claim") == 1 else None
        replace(service, "claim_next_research_delivery", claim)
        replace(service, "complete_research_delivery",
                lambda *a, **kw: trace.append("ack") or {"id": job["id"], "delivery_status": "delivered"})
        replace(service, "release_research_delivery", lambda *a, **kw: trace.append("release"))
        replace(root, "after", schedule)
        replace(root, "after_cancel", cancel_one)
        app = App(root)
        join()
        tick(75)
        assert len(app_calls) == 1 and app.application is app_calls[0]
        root.update()
        if measured:
            app._toggle_diagnostics()
            initial = settle(root, app)
            assert "Overview" in initial and "qwen3.5:9b" in initial and "succeeded" in initial
            assert "No measured answers this visit" in initial
        app.input.insert("1.0", "Synthetic private prompt")
        app._send()
        join()
        # Wait for the real daemon to apply the stubbed title before the paired ticks.
        end = time.monotonic() + 5
        while app.events.qsize() < 2:
            assert time.monotonic() < end
            time.sleep(.002)
        assert not app._window.timings
        if measured:
            native_title_overlap(root, app, tick)
        else:
            tick(75)
        assert app.chat_title_label.cget("text") == "Synthetic title"
        assert len(app._window.timings) == 1 and app._window.latest[0].label == "Core"
        answer, receipt = app._window.latest
        assert answer.source.tick <= receipt.tick and answer.seconds >= 0
        if measured:
            panel = settle(root, app)
            assert d.seconds_text(answer.seconds) in panel and "Answered · Core" in panel
            assert "1/80 timings" in panel and "Synthetic" not in panel
            app._toggle_diagnostics()
            assert not settle(root, app)
            app._toggle_diagnostics()
            assert "1/80 timings" in settle(root, app)
            report("U01", producer="MaironApplication.submit_text", timer=answer.seconds,
                   source=answer.source.iso(), observed=receipt.iso(), widget=panel,
                   after_reopen=len(app._window.timings), tk=root.tk.call("info", "patchlevel"))
        for i, flag in enumerate(("busy", "pending_approval", "voice_recording", "speaking")):
            setattr(app, flag, True)
            if measured:
                for _ in range(20):
                    app._render_diagnostics_panel()
                settle(root, app)
            tick(350 if i == 0 else 1000)
            setattr(app, flag, False)
        assert "claim" not in trace
        tick(1000)
        assert "ack" in trace and "release" not in trace
        assert app.timing_label.cget("text") == "Delivery · not measured"
        assert len(app._window.timings) == 1
        tick(1000)
        if measured:
            assert "Delivery · not measured" in settle(root, app)
        for ms in (1200, 3500):
            for _ in range(4):
                tick(ms)
        assert app._window.latest[0] is answer
        app._handle_event(("debug", "[Session] Semantic title: applied."))
        assert len(app._window.timings) == 1
        assert not errors
        # Let existing title-bar and layout callbacks finish in this interpreter.
        # Leave only the single diagnostic callback outstanding for the close test.
        end = time.monotonic() + 2
        while root.tk.call("after", "info"):
            assert time.monotonic() < end
            root.update()
            time.sleep(.001)
        if measured:
            app._render_diagnostics_panel()
            assert len(root.tk.call("after", "info")) == 1
        app._on_close()
        assert not root.tk.call("after", "info")
        assert not any(ms in (350, 1000) for ms, fn in pending.values())
        assert not app._scheduled and not errors
    return trace

def controls_and_measurements():
    root = ui.tk.Tk()
    root.attributes("-alpha", 0)
    errors = []
    root.report_callback_exception = lambda exc, value, tb: errors.append(exc.__name__)
    app = App.__new__(App)
    app.root = root
    app.theme = dict(ui.MAIRON_THEME)
    app.font_family = ui._pick_font_family(root)
    app.sidebar_width = 220
    app._sidebar_restore_after_id = app._sidebar_width_save_after_id = None
    app.busy = app.pending_approval = app.voice_recording = app.speaking = False
    app.thinking_visible = False
    app.thinking_step = 0
    app.thinking_after_id = None
    app._init_diagnostics()
    app.events = ui.queue.Queue()
    original_id = "abcdabcd" + "0" * 24
    app.current_session_id = original_id
    app.application = owner = SimpleNamespace(session_id=original_id)
    app._build_ui()
    app._bind_diagnostics(dict(local_model=d.DEFAULT_MODEL, local_backend="ollama",
                               cloud_available=True, pending_approval=None))
    original_config = app._config_sample
    root.geometry("1120x760")
    root.update()
    app._toggle_diagnostics()
    calls = []
    def select(sid):
        calls.append("open")
        owner.session_id = sid
        return {"session_id": sid, "title": "Test", "turns": []}
    owner.new_chat = lambda: select("b" * 32)
    owner.open_chat = select
    owner.delete_chat = lambda sid: {"replacement": owner.new_chat()} if sid == owner.session_id else {}
    owner.rename_chat = lambda sid, name: {"session_id": sid, "title": name}
    owner.recent_chats = lambda **kw: calls.append("recent") or []
    owner.resolve_pending_approval = lambda approved: calls.append(("resolve", approved)) or result(2.)
    owner.submit_text = lambda text, channel: calls.append(channel) or result(1., channel)
    with patch.object(ui.messagebox, "askyesno", return_value=True), \
            patch.object(ui.simpledialog, "askstring", return_value="Rename fixture"):
        for operation in (lambda: app._open_chat(original_id), app._new_chat,
                          lambda: app._open_chat(original_id),
                          lambda: app._delete_chat(app.current_session_id, "fixture")):
            fill(app)
            prior = app._visit
            late = app._new_ticket()
            operation()
            app._update_turn_diagnostics(result(48.), late, (), None)
            assert prior is not app._visit and app._visit and not app._window.timings
            panel = settle(root, app)
            assert "No measured answers this visit" in panel
            assert app._config_sample is original_config and panel.count(original_config[0].iso()) >= 2
            assert d.DEFAULT_MODEL in panel and "backend ollama" in panel and "present" in panel
            assert not app._window.events and not app._window.latest and not app._ticket
            assert not app.timing_label.cget("text") and "1000.00 s" not in panel and "48.00 s" not in panel
        report("F01", native_routes=["same_id", "new", "open", "active_delete_replacement"],
               sample_preserved=True, visit_carryover=0)
        visit = app._visit
        app._rename_chat(owner.session_id, "test")
        app._delete_chat("other", "unrelated")
        with patch.object(ui.messagebox, "askyesno", return_value=False):
            app._delete_chat(owner.session_id, "cancel")
        assert visit is app._visit
        with patch.object(owner, "open_chat", side_effect=RuntimeError("synthetic partial restore")):
            app._open_chat(original_id)
        assert app._window is None and not app.diagnostics_event_text.get("1.0", "end-1c")
        app._new_chat()
    assert app._visit

    # U02 and U04. Show the actual approval panel, and consume worker queue results once.
    t = app._new_ticket()
    app._handle_turn_result(Turn("action_approval_required", approval_detail="synthetic private"),
                            ticket=t)
    assert "action" in settle(root, app) and app.approval_panel.winfo_ismapped()
    assert not app._window.timings
    app._handle_turn_result(Turn("pending_approval_exists", approval_kind="action"), ticket=app._new_ticket())
    assert app._approval_kind == "action"
    app._resolve_approval(False)
    event = app.events.get(timeout=3)
    app._handle_event(event)
    assert calls.count(("resolve", False)) == 1 and len(app._window.timings) == 1
    assert app._approval_kind == "none" and "Approval · current\nnone" in settle(root, app)
    app._handle_event(event)
    assert len(app._window.timings) == 1 and calls.count(("resolve", False)) == 1
    t = app._new_ticket()
    app._submit_worker("fake", "voice", t)
    late = app.events.get_nowait()
    root.update_idletasks()
    app._open_chat(owner.session_id)
    with patch.object(app, "_start_speaking") as speech:
        app._handle_event(late)
        assert speech.call_count == 1 and not app._window.timings
    for status in ("pending_approval_exists", "system", "error"):
        app._handle_turn_result(Turn(status, answer="private", response_seconds=0.),
                                ticket=app._new_ticket())
    app._handle_turn_result(Turn("answered", answer=""), ticket=app._new_ticket())
    assert not app._window.latest
    with patch.object(app, "_append_mairon_message", side_effect=ValueError("failed append")):
        try:
            failed = app._new_ticket()
            app._handle_turn_result(result(88.), ticket=failed)
        except ValueError:
            pass
        else:
            raise AssertionError("Interaction exception swallowed")
    assert app._ticket is None
    app._update_turn_diagnostics(result(88.), failed, (), None)
    assert not app._window.timings
    app._handle_turn_result(result(.001), ticket=app._new_ticket())
    assert "<0.01 s" in app.timing_label.cget("text")
    app._handle_turn_result(result(None), ticket=app._new_ticket())
    assert "not measured" in app.timing_label.cget("text")
    assert app._window.latest[0].seconds is None and len(app._window.timings) == 1
    before = len(calls)
    stdout = io.StringIO()
    with redirect_stdout(stdout):
        app._handle_event(("debug", "[Session] Semantic title: applied."))
        assert len(calls) == before
        app._title_owner = object()
        app._handle_event(("debug", ui._TITLE_APPLIED, object()))
        assert len(calls) == before
        app._handle_event(("debug", ui._TITLE_APPLIED, app._title_owner))
    assert len(calls) == before + 2 and stdout.getvalue().strip() == "[Session] Semantic title: applied."
    assert "private" not in settle(root, app)
    report("U02", measured_after_missing=1, empty_and_failed_append_excluded=True,
           stale_timing_inherited=False, approval_resolutions=1, typed_title_reads=2, forged_title_reads=0,
           late_voice_authorised_speech=1, late_voice_diagnostic_rows=0)

    # Finish the authorized delayed title callbacks from U02/U04. They should not
    # straddle only one arm of the matched heartbeat measurement or outlive Tk.
    end = time.monotonic() + 6
    prior_callbacks = len(root.tk.call("after", "info"))
    while root.tk.call("after", "info"):
        assert time.monotonic() < end
        root.update()
        time.sleep(.002)
    assert not errors
    # A 20 ms heartbeat and separate widget submission / idle-flush measurements.
    fill(app)
    app._show_approval(title="Approval", detail="Synthetic control")
    app.pending_approval = True
    app._approval_kind = "action"
    for _ in range(45):
        app._append_user_message("Synthetic history")
    root.update()
    beats, slices, paints, slips, latencies, flushes = [], [], [], [], [], []
    ns = time.perf_counter_ns
    pulse = [None]
    def beat():
        beats.append(ns())
        pulse[0] = root.after(20, beat)
    beat()
    until = time.monotonic() + .25
    while time.monotonic() < until:
        root.update()
        time.sleep(.001)
    def maxgap(ticks):
        return round(max((b-a for a,b in zip(ticks, ticks[1:])), default=0)/1e6, 3)
    idle_gap = maxgap(beats)
    beats.clear()
    paint, step, schedule = app._paint_diagnostics, app._project_slice, app._schedule_slice
    idle_paints = []
    def measure_paint(text):
        start = ns()
        paint(text)
        submitted = ns()
        paints.append(submitted-start)
        root.after_idle(lambda: idle_paints.append(ns()-submitted))
    def measure_step(marker):
        start = ns()
        slips.append(max(0, start - due[0]))
        step(marker)
        slices.append(ns()-start)
    due = [0]
    def measure_schedule():
        if app._scheduled is None:
            due[0] = ns() + 1_000_000
        schedule()
    geometry = []
    with patch.object(app, "_paint_diagnostics", measure_paint), \
            patch.object(app, "_project_slice", measure_step), \
            patch.object(app, "_schedule_slice", measure_schedule):
        for size in ("860x600", "1120x760"):
            root.geometry(size)
            root.update()
            assert all(w.winfo_ismapped() for w in
                       (app.input, app.approval_panel, app.diagnostics_panel, app.diagnostics_toggle_row))
            geometry.append([size, app.input.winfo_width(), app.approval_panel.winfo_width(),
                             app.diagnostics_event_text.winfo_height()])
            assert min(geometry[-1][1:]) > 0
            for _ in range(50):
                app.input.insert("end", "x")
                start = ns()
                app._render_diagnostics_panel()
                panel = settle(root, app)
                latencies.append(ns() - start)
                checks = ("80/80 timings" in panel, "1000.00 s" in panel, "action" in panel)
                assert all(checks), dict(checks=checks, refresh=len(latencies), size=size,
                                         elapsed_ms=latencies[-1]/1e6, mapped=app.diagnostics_panel.winfo_ismapped(),
                                         visible=app._can_display(), eligible=app._eligible(),
                                         timed_out="timed out" in panel, changed="observations changed" in panel,
                                         unavailable="Unavailable" in panel, empty=not panel,
                                         errors=len(errors), max_slip_ms=max(slips, default=0)/1e6)
                start = ns()
                root.update_idletasks()
                flushes.append(ns()-start)
    bar, = [w for w in app.diagnostics_panel.winfo_children() if isinstance(w, ui.ThemedScrollbar)]
    assert bar.winfo_ismapped()
    bar.command(1.0)
    root.update_idletasks()
    assert app.diagnostics_event_text.yview()[0] > 0 and bar._first > 0
    bar.command(0.0)
    root.update_idletasks()
    assert app.diagnostics_event_text.yview()[0] == bar._first == 0
    assert len(app.input.get("1.0", "end-1c")) == 100 and len(paints) >= 100
    assert len(idle_paints) == len(paints)
    assert not errors and len(beats) > 1
    def stats(values):
        values = sorted(values)
        return dict(count=len(values), median_ms=round(values[len(values)//2]/1e6,4),
                    p95_ms=round(values[int((len(values)-1)*.95)]/1e6,4), max_ms=round(values[-1]/1e6,4))
    report("U08", geometry=geometry, mapped=True, themed_scroll_roundtrip=True,
           prior_callbacks_drained=prior_callbacks, panel_refresh=stats(latencies),
           callback_including_commit=stats(slices), callback_slippage=stats(slips),
           tk_widget_commit=stats(paints), commit_to_tk_idle=stats(idle_paints),
           post_settle_idle_flush=stats(flushes),
           max_baseline_heartbeat_gap_ms=idle_gap, max_active_heartbeat_gap_ms=maxgap(beats),
           heartbeats=len(beats), typed_chars=100, callback_errors=len(errors))
    app._set_diagnostics_visible(False)
    root.update()
    assert not app.diagnostics_event_text.get("1.0", "end-1c")
    root.after_cancel(pulse[0])
    assert not app._scheduled and not root.tk.call("after", "info")
    root.destroy()


def persistence_faults():
    with tempfile.TemporaryDirectory() as td, fx.redirect(M, Path(td)):
        app = service.MaironApplication(user_name="Fixture", core=Core(), create_providers=False)
        with patch.object(service, "record_conversation_turn", side_effect=OSError("sentinel")) as j, \
                patch.object(service, "record_chat_turn", side_effect=OSError("sentinel")) as c, \
                patch.object(service, "capture_user_preference", return_value=None), \
                patch.object(service, "build_user_preference_recall_response", return_value=None), \
                patch.object(d, "now", side_effect=ValueError("clock")):
            turn = app.submit_text("Synthetic input")
            assert j.call_count == c.call_count == 1 and turn.answer == "Synthetic reply."
            assert turn._observation is None and turn.status == "answered"
        report("U02", write_attempts=[j.call_count,c.call_count], missing_clock_preserved_turn=True)


def run():
    reviewed_findings()
    correction_edges()
    identity()
    cancellation()
    persistence_faults()
    control = native(False)
    visible = native(True)
    assert control == visible
    assert control.count("ack") == control.count("startup") == control.count("sidebar-save") == 1
    report("S07", control=control, inspection=visible, delta=0)
    controls_and_measurements()
    print("PASS Phase 13.1 native desktop and paired lifecycle")


if __name__ == "__main__":
    run()

