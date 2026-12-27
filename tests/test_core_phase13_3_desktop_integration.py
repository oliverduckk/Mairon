"""Integrated Control Centre. Real Windows Tk, offline fixtures and measured v1 output."""
from contextlib import contextmanager
from dataclasses import replace
import gc
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / folder) for folder in ("src", "tests")]
import test_core_phase13_2_desktop_themes as native
import control_centre as cc

r = native.r2
ui, d, tk, fx = r.ui, r.d, r.ui.tk, native.fx
ROUTES = tuple(cc.TITLES)


def report(case, **data):
    print("INTEGRATED", json.dumps(dict(case=case, **data), separators=(",", ":")), flush=True)


def contents(widget):
    return widget.get("1.0", "end-1c")


def visit(app, dest):
    assert app.centre.select(dest)
    native.spin(app.root, lambda: not app._scheduled and not app.theme_paints.after_id)
    assert app._route == dest
    return contents(app.centre.overview_text if dest == "overview" else app.diagnostics_event_text)


def production_path():
    original = r.native_title_overlap

    def observe(root, app, tick):
        original(root, app, tick)
        answer, received = app._window.latest
        timer = d.seconds_text(answer.seconds)
        snapshot = []
        finish = d.Projection.finish

        def inspect(cursor, projected):
            payload, text = finish(cursor, projected)
            snapshot.append(json.loads(payload))
            return payload, text

        with patch.object(d.Projection, "finish", inspect):
            prior = app._visit, app._window, app._config_sample
            for dest in ("overview", "diagnostics", "chat"):
                text = visit(app, dest)
                body = snapshot[-1]
                last = body["rows"][9]
                assert last["seconds"] == answer.seconds and last["producer"] == "app_final_timer"
                assert last["observed_at_utc"] == received.iso() and last["channel"] == "text"
                assert body["projection_version"] == 1 and len(body["rows"]) <= 100
                assert prior == (app._visit, app._window, app._config_sample)
                for expected in ("Answered · Core", timer, "1/80 timings", d.DEFAULT_MODEL,
                                 answer.source.iso(), body["projected_at_utc"], body["sampled_at_utc"]):
                    assert expected in text, (dest, expected)
                assert "Synthetic" not in text and fx.CANARY not in text
                report("D01", target=dest, last=last, display=text, coverage=body["coverage"])
            assert len(snapshot) == 3

    with patch.object(r, "native_title_overlap", observe):
        trace = r.native(True)
    assert trace.count("title") == trace.count("apply_semantic_chat_title") == 1
    report("C07", effects=trace)


@contextmanager
def desktop():
    gc.collect()
    temp = Path(os.environ["TEMP"]) / ("interaction-" + os.urandom(6).hex())
    temp.mkdir()
    with patch.dict(os.environ, LOCALAPPDATA=str(temp)):
        with native.desktop(Path(temp)) as (app, rows, trace):
            native.spin(app.root, lambda: app.centre._pending is None)
            yield app, rows, trace
    gc.collect()


def footer_evidence(app):
    """D02. Compare native wording and effective roles against admitted evidence."""
    root, owner, body = app.root, app.application, app.centre.overview_text
    owner.session_status = lambda: dict(session_id=owner.session_id, user_name="Fixture",
                                        local_model=d.DEFAULT_MODEL, cloud_available=False)
    root.geometry("860x600")
    app._revoke_diagnostics()
    app.application = None
    visit(app, "overview")
    source = d.Instant(1_700_000_000_000_000_000, 1_000_000_000)
    receipt = d.Instant(source.utc_ns + 40_000_000, source.tick + 40_000_000)
    later = d.Instant(source.utc_ns + d.AGENT_NS + 1, source.tick + d.AGENT_NS + 1)

    def check(stage, result=None, pending=False, stale=False):
        role = ("muted" if result is None else "success_text" if result else "danger_text")
        word = ("unknown" if result is None else "succeeded" if result else "unavailable")
        if pending:
            labels = ("Checking Agent", "●  Desktop Agent: checking")
        elif result is None:
            labels = ("Agent unknown", "●  Agent startup: unknown")
        elif result:
            labels = ("Boot ping · yes", "●  Agent startup: reached")
        else:
            labels = ("Boot ping · no", "●  Agent startup: unavailable")
        for width, label in zip((165, 320), labels):
            app.sidebar_panes.sash_place(0, width, 0)
            native.spin(root)
            assert app._current_sidebar_sash_width() == width
            app._render_diagnostics_panel()
            native.settle(app)
            w = app.agent_label
            assert w.winfo_viewable() and w["text"] == label, (stage, width, w["text"])
            assert w._paint_binding.roles["fg"] == role and native.attr(w, "fg") == app.theme[role]
            assert w.winfo_height() >= w.winfo_reqheight()
            text = contents(body)
            assert "Agent at startup · " + word in text and "no continuing health check" in text
            assert "Build unavailable · no verified publication" in text
            assert "v0.2-dev is historical UI text. It does not identify the running build." in text
            assert len(text.encode("utf8")) <= 8192 and int(body["takefocus"])
            if result is None:
                assert app._agent_sample is None and "Source unavailable · observed unavailable" in text
            else:
                assert app._agent_sample == (result, source, receipt)
                assert f"Source {source.iso()} · observed {receipt.iso()}" in text
                assert f"{word} · {'stale' if stale else 'recorded'}" in text
            report("D02.footer", stage=stage, width=width, role=role, label=label,
                   state=word, pending=pending, stale=stale, tick=app._agent_sample[1].tick if result is not None else None)

    with patch.object(ui, "ping_desktop_agent", side_effect=AssertionError) as ping, \
         patch.object(app.agent_manager, "ensure_running", side_effect=AssertionError) as start:
        assert app._agent_check_pending
        check("pending", pending=True)
        app._handle_event(("agent_status", True, None))
        assert not app._agent_check_pending
        check("invalid_before_ready")
        app._handle_event(("application_ready", owner))
        root.after_cancel(app._research_delivery_after_id)
        app._research_delivery_after_id = None
        check("ready_without_sample")
        visit_id = app._visit
        for result in (True, False):
            with patch.object(d, "now", return_value=receipt):
                app._handle_event(("agent_status", result, source))
                check("recorded", result)
            with patch.object(d, "now", return_value=later):
                visit(app, "devices")
                visit(app, "overview")
                check("revisited", result, stale=True)
        for stage, value, stamp in (
                ("missing_clock", True, None), ("wrong_clock", False, object()),
                ("wrong_result", "yes", source),
                ("future_utc", True, d.Instant(receipt.utc_ns + 1, source.tick)),
                ("future_tick", False, d.Instant(source.utc_ns, receipt.tick + 1))):
            with patch.object(d, "now", return_value=receipt):
                app._handle_event(("agent_status", value, stamp))
                check(stage)
        app._handle_event(("agent_status", True, source))
        with patch.object(d, "now", side_effect=OSError("clock unavailable")):
            app._handle_event(("agent_status", True, source))
        check("receipt_failed")
        assert app._visit is visit_id
        with patch.object(ui.messagebox, "showerror") as notice:
            app._handle_event(("bootstrap_error", "Synthetic"))
            notice.assert_called_once()
        check("startup_failed")
        assert not ping.called and not start.called


def inspect_projection(app):
    shell = app.centre
    visit(app, "overview")
    instant = d.Instant(1_700_000_000_000_000_000, 100)
    for delta in (d.AGENT_NS-1, d.AGENT_NS, d.AGENT_NS+1):
        sample = d.Instant(instant.utc_ns+delta, instant.tick+delta)
        for value in (True, False, None):
            with patch.object(d, "now", return_value=sample):
                app._observe_agent(value, instant)
                native.settle(app)
                text = contents(shell.overview_text)
                if value is None:
                    assert "Agent at startup · unknown" in text
                else:
                    assert ("succeeded" if value else "unavailable") in text
                    assert ("stale" in text) == (delta > d.AGENT_NS)
                    assert instant.iso() in text
                assert "Build unavailable" in text and "not instrumented" in text
                report("D02", age_ns=delta, state=value, stale="stale" in text)
    app._observe_agent(True, object())
    native.settle(app)
    assert "Agent at startup · unknown" in contents(shell.overview_text)
    app._revoke_diagnostics()
    app._render_diagnostics_panel()
    native.settle(app)
    assert "Events unavailable" in contents(shell.overview_text)
    app._bind_diagnostics()
    native.settle(app)
    assert "0/80 timings · empty" in contents(shell.overview_text)
    for sec, final, expected in [(None, False, "not measured"), (0., False, "0 s · active"),
                                 (4., True, "4.00 s · finalisation only")]:
        result = r.result(sec)
        result = replace(result, _observation=replace(result._observation, finalisation_only=final))
        app._update_turn_diagnostics(result, app._new_ticket(), (), None)
        native.settle(app)
        assert expected in contents(shell.overview_text)
    app._update_turn_diagnostics(r.result(1., "not_a_channel"), app._new_ticket(), (), None)
    native.settle(app)
    assert "Answered ·" not in contents(shell.overview_text)
    report("D03", zero=True, attribution=True, invalid_cleared=True)
    attack = "[Core] Acceptance shadow: ACCEPTED; origin=generated; path=private; invariants=none"
    for prefix in ("[Core]", "[Session] Semantic title: applied.", "[Research]", "[Memory]",
                   "[Provider]", "[Timing]", "[APP]", "[Chat]", "[Voice]", "[Agent]"):
        app._handle_event(("debug", prefix + fx.CANARY + " https://invalid.invalid/" + "x"*4096))
    app._handle_event(("debug", attack))
    app._handle_event(("debug", "[Theme] PrivateThemeSentinel"))
    for target in ("diagnostics", "overview"):
        text = visit(app, target)
        shown = text + str(app.status_label["text"])
        assert text and "Unavailable" != text
        assert all(secret not in shown for secret in
                   (fx.CANARY, "PrivateThemeSentinel", attack, "https://invalid.invalid/"))
        report("D04", before_rebind=True, target=target, sentinel_hits=0)
    app._bind_diagnostics()
    for n in (10, 11, 104):
        for answered in (False, True):
            app._bind_diagnostics()
            r.transfer(app, r.event_packet(app, n, answered))
            native.settle(app)
            text = contents(shell.overview_text)
            assert "10/10 operational events" in text
            assert ("earlier events omitted" in text) == (n > 10 or answered)
            report("D05", count=n, answered=answered, overflow=app._window.events_dropped)
    r.fill(app)
    app._render_diagnostics_panel()
    native.settle(app)
    text = contents(shell.overview_text)
    assert "80/80 timings" in text and "earlier timings omitted" in text
    assert "earlier events omitted" in text and len(text.encode()) <= 8192
    cursor = app._snapshot()
    while not cursor.advance():
        pass
    now = d.now()
    payload, _ = cursor.finish(now)
    assert len(payload) <= 262144 and len(cursor.parts) == 100 and max(map(len, cursor.parts)) <= 2048
    assert len(payload) - sum(map(len, cursor.parts)) <= 8192
    for malformed in (payload.replace(b'"projection_version":1', b'"projection_version":2'),
                      payload.replace(b'"app_status"', b'"raw_secret"'), payload[:100],
                      b"x" * 262145):
        try:
            ui._compact_overview(malformed, cursor, now)
        except ValueError:
            pass
        else:
            raise AssertionError("Accepted wrong compact schema")
    assert fx.CANARY not in text and attack not in text
    report("D04/D05", rows=len(cursor.parts), projection=len(payload), compact=len(text.encode()),
           malformed_rejected=4, forged=0, private=0)


def retarget(app):
    centre = app.centre
    visit(app, "chat")
    app._set_diagnostics_visible(True)
    native.settle(app)
    window, owner, config = app._window, app._visit, app._config_sample
    app._render_diagnostics_panel()
    first = app._deadline
    for dest in ("overview", "diagnostics", "chat") * 4:
        old = app._scheduled
        centre.select(dest)
        assert app._deadline == first and app._scheduled is not old
        app._project_slice(old)
        assert app._deadline == first and app._scheduled and app._cursor is None
    centre.select("intake")
    assert app._deadline is app._scheduled is app._after_id is None
    assert not contents(centre.overview_text) and not contents(app.diagnostics_event_text)
    assert (window, owner, config) == (app._window, app._visit, app._config_sample)
    for i in range(1, 13):
        centre.select("overview")
        frozen = time.monotonic_ns()
        with patch.object(ui, "time", SimpleNamespace(monotonic_ns=lambda: frozen)):
            for _ in range(i):
                app.root.after_cancel(app._after_id)
                app._project_slice(app._scheduled)
        assert app._cursor.count == i*8, (i, app._cursor.count)
        deadline, stale = app._deadline, app._scheduled
        centre.select("diagnostics")
        app._project_slice(stale)
        assert app._scheduled is not stale and app._deadline == deadline
        centre.select("memory")
        assert app._scheduled is None
    visit(app, "overview")
    original = ui._compact_overview

    def switch(*args):
        centre.select("diagnostics")
        return original(*args)
    with patch.object(ui, "_compact_overview", switch):
        app._render_diagnostics_panel()
        native.settle(app)
    assert "80/80 timings" in contents(app.diagnostics_event_text) and not contents(centre.overview_text)
    report("D06", superseded=24, marker_checks=True, final_target=app._route)
    visit(app, "overview")
    for offset in (999, 1000, 1001):
        app._render_diagnostics_panel()
        deadline = app._deadline
        fake = SimpleNamespace(monotonic_ns=lambda: deadline-(1000-offset)*1000000)
        with patch.object(ui, "time", fake):
            native.settle(app)
        text = contents(centre.overview_text)
        assert ("80/80 timings" in text) == (offset < 1000)
        assert ("refresh timed out" in text) == (offset >= 1000)
        report("D07", injected_offset_ms=offset, publication=text[:60], pending=bool(app._scheduled))
    with patch.object(ui, "_compact_overview", side_effect=ValueError(fx.CANARY)):
        app._render_diagnostics_panel()
        native.settle(app)
        assert contents(centre.overview_text) == "Unavailable"
        assert (window, owner, config) == (app._window, app._visit, app._config_sample)
    for dest in ROUTES:
        visit(app, dest)
        assert app._visit is owner and app._window is window and app._eligible()
    visit(app, "overview")
    ticket = app._new_ticket()
    app.application = SimpleNamespace(session_id=app.current_session_id)
    native.settle(app)
    assert app._visit is app._config_sample is None and not contents(centre.overview_text)
    app._update_turn_diagnostics(r.result(123.), ticket, (), None)
    assert "123.00" not in contents(centre.overview_text)
    report("D08", retained=len(ROUTES), app_replacement="cleared")


def workspace(app, rows, trace):
    app.pending_approval = False
    app._hide_approval()
    app._set_busy(False)
    root, shell, owner = app.root, app.centre, app.application
    app.input.insert("end", "\nSecond line")
    app.input.edit_separator()
    app.input.insert("end", " end")
    app.input.edit_separator()
    app.input.tag_add("sel", "1.2", "1.6")
    app.input.mark_set("insert", "2.3")
    bubble = next(w.message_text for w in native.widget_tree(app.chat)
                  if isinstance(w, ui.RoundedMessageBubble))
    bubble.tag_add("sel", "1.0", "1.3")
    for i in range(18):
        app._append_system_message("Scroll anchor " + str(i))
    native.delay(root, 100)
    app.chat.canvas.yview_moveto(.25)
    app.chat._update_stick_to_bottom()
    app._on_history_search_focus_in()
    app.history_search_entry.insert("end", "Synthetic")
    native.delay(root, 155)
    assert trace[-1] == ("recent", 100)
    before = len(trace)

    def state():
        return (contents(app.input), app.input.index("insert"), app.chat._stick_to_bottom,
                tuple(map(str, app.input.tag_ranges("sel"))), tuple(map(str, bubble.tag_ranges("sel"))),
                app._history_search_query(), app._visit, app.application, app.input, app.chat)
    snapshot = state()
    scroll = app.chat.canvas.canvasy(0)
    assert not snapshot[2] and all(snapshot[3:6])
    for edit in (False, True):
        if edit:
            app._preview_theme(native.palette.resolve_palette(native.palette.PRESETS[native.PAPER]),
                               lambda ok: None)
        for dest in ROUTES:
            shell.select(dest)
            root.update()
        visit(app, "chat")
        assert state() == snapshot and len(trace) == before
        assert abs(app.chat.canvas.canvasy(0) - scroll) <= 1
    app.input.edit_undo()
    assert contents(app.input) == snapshot[0][:-4]
    app.input.edit_redo()
    assert contents(app.input) == snapshot[0]
    report("C01", retained=True, scroll=scroll, measured=app.chat.canvas.canvasy(0))
    app.history_search_entry.delete(0, "end")
    key = app._history_search_after_id
    shell.select("knowledge")
    assert app._history_search_after_id == key
    native.delay(root, 160)
    visit(app, "chat")
    assert len(trace) == before+1 and not app._history_search_query()
    calls = []

    def restore(sid):
        calls.append(sid)
        owner.session_id = sid
        return dict(title="Synthetic", session_id=sid, turns=[])

    def menu():
        row = next(child for child in app.recent_chats_frame.winfo_children()
                   if getattr(child, "session_id", None) == rows[0]["session_id"])
        row.event_generate("<Button-1>")
        button = row.winfo_children()[0]
        with patch.object(tk.Menu, "tk_popup") as popup:
            app._history_menu(button, row.session_id, "Fixture")
            assert popup.call_count == 1
        result = app._history_popup
        assert result.entrycget(0, "label") == "Open chat"
        return result
    owner.open_chat = restore
    old = menu()
    assert not calls
    app._refresh_recent_chats()
    root.update()
    old.invoke(0)
    assert not calls
    live = menu()
    old_ticket = app._new_ticket()
    initial = app._visit
    config = app._config_sample
    live.invoke(0)
    assert calls == [rows[0]["session_id"]] and app._visit is not initial
    assert app._config_sample is config and not app._window.timings
    app._update_turn_diagnostics(r.result(400.), old_ticket, (), None)
    assert not app._window.timings
    native.settle(app)
    report("C02", stale=0, restores=len(calls))
    owner.rename_chat = Mock(return_value={"session_id": owner.session_id, "title": "Renamed"})
    owner.new_chat = lambda: restore("f"*32)
    owner.delete_chat = Mock(side_effect=lambda sid: {"replacement": restore("a"*32)}
                             if sid == owner.session_id else {})
    with patch.object(ui.simpledialog, "askstring", return_value="Renamed"), \
            patch.object(ui.messagebox, "askyesno", side_effect=[False, True, True]):
        app._rename_chat(owner.session_id, "Synthetic")
        assert owner.rename_chat.call_count == 1
        app._delete_chat(owner.session_id, "Fixture")
        assert not owner.delete_chat.called
        app._delete_chat("0"*32, "Other")
        app._delete_chat(owner.session_id, "Fixture")
        assert owner.delete_chat.call_count == 2
        app._new_chat()
        app.pending_approval = True
        app._new_chat()
        app._open_chat("f"*32)
        app._delete_chat(owner.session_id, "Fixture")
        assert len(calls) == 3 and owner.delete_chat.call_count == 2
    app.pending_approval = False
    assert app._config_sample == config and app._eligible()
    report("C03", debounce=1, confirmed_deletes=2, new=1, blocked=3)


def decisions(app):
    shell = app.centre
    owner = app.application
    editor = native.open_editor(app)
    effects = []
    late = []
    after = app.root.after

    def hold(ms, callback=None, *args):
        if ms in (1200, 3500):
            late.append((ms, callback))
            return "held"
        return after(ms, callback, *args)

    def resolve(yes):
        effects.append(yes)
        if outcome == "exception":
            raise RuntimeError(fx.CANARY)
        if outcome == "pending":
            return r.Turn("action_approval_required", approval_title="Another decision")
        if outcome == "revoked":
            return r.Turn("error")
        return r.result(.5) if yes else r.Turn("system")
    owner.resolve_pending_approval = resolve
    with patch.object(app.root, "after", hold):
        for kind in ("calendar", "research", "cloud"):
            proposal = r.Turn("cloud_approval_required" if kind == "cloud" else "action_approval_required",
                              approval_title="Review " + kind, approval_detail=(fx.CANARY + "\n")*30)
            for choose in (False, True):
                app._handle_turn_result(proposal, ticket=app._new_ticket())
                app._set_busy(False)
                proposal_identity = app.approval_panel
                prior = len(effects)
                for dest in ROUTES:
                    text = visit(app, dest)
                    assert fx.CANARY not in text and app.pending_approval
                    assert app.approval_panel is proposal_identity and app.approval_detail.winfo_viewable()
                    assert app.approve_button.winfo_viewable() and app.decline_button.winfo_viewable()
                    assert editor is app.theme_controller.editor
                    if dest != "chat":
                        assert shell.approval.winfo_viewable()
                        shell.approval.invoke()
                    app.approval_view.yview_moveto(.35)
                assert len(effects) == prior
                outcome = "completed"
                action = app.approve_button if choose else app.decline_button
                action.invoke()
                action.invoke()
                native.spin(app.root, lambda: not app.events.empty())
                app._handle_event(app.events.get_nowait())
                assert effects[prior:] == [choose] and app.events.empty()
                assert not app.pending_approval
                report("C05/C06", kind=kind, choice=choose, proposals=1, destinations=len(ROUTES))
        for outcome in ("exception", "revoked", "pending"):
            app._handle_turn_result(proposal, ticket=app._new_ticket())
            app.approve_button.invoke()
            native.spin(app.root, lambda: not app.events.empty())
            app._handle_event(app.events.get_nowait())
            native.settle(app)
            assert app.pending_approval == (outcome == "pending")
            assert app._approval_kind == ("action" if outcome == "pending" else "unknown")
            report("C06", outcome=outcome, approval=app._approval_kind)
        assert len(effects) == 9 and app.approval_panel.winfo_viewable()
        visit(app, "overview")
        assert app.pending_approval and len(effects) == 9
        outcome = "completed"
        app.decline_button.invoke()
        app.decline_button.invoke()
        native.spin(app.root, lambda: not app.events.empty())
        app._handle_event(app.events.get_nowait())
        assert len(effects) == 10 and effects[-1] is False and app.events.empty()
        assert not app.pending_approval and app._approval_kind == "none"
        report("C06", renewed_decision="decline", explicit=1, duplicate=0)

    for ms, callback in late:
        callback()
    assert app.events.empty()


def interaction(app):
    shell, owner = app.centre, app.application
    app.pending_approval = False
    app._hide_approval()
    app._set_busy(False)
    submitted = []
    owner.submit_text = lambda text, channel: submitted.append((text, channel)) or r.Turn("system")
    for switch in (False, True):
        app.input.delete("1.0", "end")
        app._send()
        app.input.insert("1.0", "Fixture")
        for key in ("busy", "pending_approval"):
            setattr(app, key, True)
            app._send()
            setattr(app, key, False)
        if switch:
            visit(app, "usage")
            app._send()
            app._toggle_voice()
            visit(app, "chat")
        assert app._on_enter(SimpleNamespace(state=1)) is None and contents(app.input) == "Fixture"
        assert app._on_enter(SimpleNamespace(state=0)) == "break"
        native.spin(app.root, lambda: not app.events.empty())
        app._handle_event(app.events.get_nowait())
    assert submitted == [("Fixture", "text")]*2
    app.voice_recording = True
    with patch.object(app, "_stop_voice_recording") as stop:
        visit(app, "themes")
        assert shell.microphone.winfo_viewable()
        shell.microphone.invoke()
        native.settle(app)
        assert shell.destination == "chat" and not stop.called
        app._toggle_voice()
        stop.assert_called_once()
    app.voice_recording = False
    report("C04/C07", submissions=len(submitted), recording_cue=True)



def theme_routes(app):
    shell, ctl = app.centre, app.theme_controller
    visit(app, "themes")
    shell.editor.invoke()
    native.settle(app)
    editor = ctl.editor
    assert editor and not editor.dirty
    assert shell.editor.winfo_viewable()
    shell.editor.event_generate("<Enter>")
    shell.editor.event_generate("<ButtonPress-1>", x=3, y=3)
    shell.editor.event_generate("<ButtonRelease-1>", x=3, y=3)
    native.settle(app)
    assert ctl.editor is editor
    base = ctl.state
    for state in ("clean", "applying", "dirty", "invalid"):
        if state == "applying":
            editor.select("preset", native.PAPER)
            assert editor._painting
            shell.select("usage")
        elif state == "dirty":
            editor.duplicate()
        elif state == "invalid":
            editor.hex_var.set("#ZZZ")
            assert editor._invalid
        for dest in ROUTES:
            visit(app, dest)
            assert ctl.editor is editor and ctl.state is base and not ctl.busy
            assert app.pending_approval and app.approval_panel.winfo_viewable()
            if state != "clean":
                assert app.theme_notice["text"] == "Preview" and app.theme_notice.winfo_viewable()
                assert "Temporary preview" in contents(shell.theme_text)
        assert bool(editor.dirty) == (state != "clean")
        report("T01", stage=state, controller_retained=True, destinations=len(ROUTES))
    editor.discard()
    native.settle(app)
    assert not editor.dirty and not app.theme_notice.winfo_manager()


def fenced_theme():
    profile = Path(os.environ["TEMP"]) / ("fenced-" + os.urandom(6).hex())
    folder = profile / "Mairon" / "presentation"
    folder.mkdir(parents=True)
    (folder / "themes.json").write_bytes(b'{"schema":9001}')
    with patch.dict(os.environ, LOCALAPPDATA=str(profile)), native.desktop(profile) as (app, _, __):
        editor = native.open_editor(app)
        ctl = app.theme_controller
        assert ctl.last_result.status == "recovery" and not ctl.writable
        before = native.files(folder)
        for key in ROUTES:
            visit(app, key)
            assert ctl.editor is editor and editor.save_button["state"] == "disabled"
            assert app.theme_notice["text"] == "Recovery" and not ctl.busy
            assert "Recovery" in contents(app.centre.theme_text)
        assert native.files(folder) == before
        report("T01", stage="fenced", destinations=len(ROUTES), writes=0)


def visibility_failures(app):
    for target in ("overview", "diagnostics"):
        widget = app.centre.overview_text if target == "overview" else app.diagnostics_event_text
        for operation in ("config", "delete", "insert"):
            for revoke in (False, True):
                if revoke and operation == "insert":
                    continue
                app._bind_diagnostics()
                r.fill(app)
                app._render_diagnostics_panel()
                assert "80/80 timings" in visit(app, target)
                visit_id = app._visit
                original, calls = getattr(widget, operation), []

                def once(*args, **kwargs):
                    calls.append(True)
                    if len(calls) == 1:
                        raise tk.TclError("synthetic interruption")
                    return original(*args, **kwargs)

                with patch.object(widget, operation, once):
                    if revoke:
                        app._revoke_diagnostics()
                    elif operation == "insert":
                        app._render_diagnostics_panel()
                    else:
                        app.centre.select("email")
                    native.settle(app)
                assert calls and widget.winfo_exists() and str(widget["state"]) == "disabled"
                assert contents(widget) == ("Unavailable" if operation == "insert" else "")
                assert app._visit is (None if revoke else visit_id)
                report("D06/D08", widget=target, error=operation, revoke=revoke, prior_retained=False)


def run():
    with desktop() as (app, _, __):
        footer_evidence(app)
    fenced_theme()
    with desktop() as (app, _, __):
        visibility_failures(app)
    production_path()
    with desktop() as (app, _, __):
        inspect_projection(app)
        retarget(app)
    with desktop() as fixture:
        workspace(*fixture)
    with desktop() as (app, _, trace):
        original = app.root.after
        timers = {}
        start = len(trace)

        def observe(ms, callback=None, *args):
            handle = original(ms, callback, *args)
            if ms in (1200, 3500):
                timers[handle] = (ms, callback.__name__)
            return handle

        with patch.object(app.root, "after", observe):
            interaction(app)
        expected = [(ms, name) for ms in (1200, 3500)
                    for name in ("_refresh_current_chat_title", "_refresh_recent_chats")]
        assert list(timers.values()) == expected * 2
        # Drain genuine title/list work before another interpreter uses this UI thread.
        native.spin(app.root, lambda: not set(timers).intersection(
            app.root.tk.call("after", "info")), timeout=6)
        assert trace[start:] == [("recent", 12), ("recent", 100)] * 6
        assert not app._fixture_errors
        report("C07/H07", drained=timers, recent=trace[start:], callbacks_left=0)
        decisions(app)
    with desktop() as (app, _, __):
        theme_routes(app)


if __name__ == "__main__":
    run()
