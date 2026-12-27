"""R01–R10. Exercise the real router and host under isolated native Tk."""

from contextlib import ExitStack
import gc
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
import phase13_1_fixtures as fx

cold = fx.Attempts()
with fx.import_fence(cold):
    import control_centre as cc
assert not cold.count
import test_core_phase13_2_desktop_themes as native
import test_core_phase13_1_passive_sources as passive

tk, ui, App, M = native.tk, native.ui, native.App, native.M
ORDER = ("overview", "activity", "intake", "memory", "knowledge", "opinions",
         "identity", "diagnostics", "usage", "devices", "email", "chat", "models",
         "themes", "settings")
assert cc.TITLES["identity"] == "Identity & Personality"
assert cc.TITLES["models"] == "Models & Routing"
assert tuple(keys for _, keys in cc.GROUPS) == (
    ("activity", "intake"), ("memory", "knowledge", "opinions", "identity"),
    ("diagnostics", "usage", "devices"), ("email", "chat"), ("models", "themes", "settings"))
assert tuple(cc.TITLES) == ORDER
assert tuple(k for _, keys in cc.GROUPS for k in keys) == ORDER[1:]
assert tuple(name for name, _ in cc.GROUPS) == (
    "Work", "Personal State", "Operations", "Communications", "Configuration")
assert set(cc.EXPLANATIONS) == set(ORDER) - {"overview", "chat", "diagnostics", "themes"}


def record(case, **evidence):
    print("CONTROL_CENTRE " + json.dumps(dict(case=case, **evidence), separators=(",", ":")),
          flush=True)


def settled(app):
    native.spin(app.root, lambda: not app.theme_controller.busy and
                app.centre._pending is None and app._scheduled is None and
                app.theme_paints.after_id is None and app._chrome_after is None)
    assert not app._fixture_errors, app._fixture_errors


def mapped(app, destination):
    shell = app.centre
    pages = {"chat": app.chat, "overview": shell.overview, "themes": shell.themes,
             "diagnostics": app.diagnostics_panel, "deferred": shell.deferred}
    visible = [name for name, w in pages.items() if w.winfo_viewable()]
    expected = destination if destination in pages else "deferred"
    assert visible == [expected], (destination, visible)
    chat = destination == "chat"
    assert shell.destination == destination and bool(app.composer_shell.winfo_viewable()) == chat
    assert bool(app.approval_panel.winfo_viewable()) == app.pending_approval
    assert bool(app.approve_button.winfo_viewable()) == app.pending_approval
    assert bool(app.decline_button.winfo_viewable()) == app.pending_approval
    if not chat:
        assert shell.title.winfo_viewable() and shell.title["text"] == cc.TITLES[destination]
        assert not app.history_search_entry.winfo_viewable()
    if expected == "deferred":
        text = shell.deferred_text.get("1.0", "end-1c")
        assert text == cc.EXPLANATIONS[destination] and fx.CANARY not in text
        assert str(shell.deferred_text["state"]) == "disabled"
        assert not any(isinstance(w, (tk.Button, tk.Entry)) for w in native.widget_tree(shell.deferred))


def first_frame(folder, entry, failed, mask):
    """Observe all Map events from before the real constructor until teardown."""
    root = tk.Tk()
    errors, apps, maps, lifecycle = [], [], [], []
    private_names = ("chat", "input", "composer_shell", "history_body", "chat_header",
                     "chat_title_label", "history_search_entry", "recent_chats_frame")
    direct_maps = []
    root.report_callback_exception = lambda kind, err, tb: errors.append((kind.__name__, str(err)))
    expected = "chat" if entry == "direct" else "overview"
    label = f"first-{entry}-{int(failed)}-{mask}"

    class Capture(App):
        def __init__(self, *args, **kwargs):
            apps.append(self)
            super().__init__(*args, **kwargs)
            self._fixture_errors = errors

    def mapping(event):
        if not apps:
            return
        host = apps[0]
        # A child can receive <Map> while an ancestor is still unmapped. Track
        # every ancestor transition as well as the child's original event.
        for name in private_names:
            part = getattr(host, name, None)
            if event.widget is part:
                direct_maps.append((name, bool(part.winfo_viewable())))
            if part is not None and part.winfo_viewable() and name not in maps:
                maps.append(name)
        if event.widget is root:
            maps.append("root")
        overview = getattr(getattr(host, "centre", None), "overview", None)
        if overview is not None and overview.winfo_viewable() and "overview" not in maps:
            maps.append("overview")

    root.bind_all("<Map>", mapping, add="+")

    def construct(**_kw):
        lifecycle.append("APP")
        if failed:
            raise RuntimeError(fx.CANARY)
        return SimpleNamespace(session_id="0" * 32, session_status=lambda: dict(
            local_model=native.r2.d.DEFAULT_MODEL, cloud_available=False, session_id="0" * 32,
            user_name=fx.CANARY, pending_approval=None), recent_chats=lambda **kw: [
                dict(native.make_rows(1)[0], title=fx.CANARY)])

    def startup_notice(title, message):
        assert failed and title == "Mairon startup failed" and message == fx.CANARY
        lifecycle.append("startup_notice")
        return "ok"

    def observe():
        app, = apps
        native.spin(root, lambda: root.winfo_viewable() and app.events.qsize() == 2)
        mapped(app, expected)
        assert app.application is None
        viewable = [name for name in private_names if getattr(app, name).winfo_viewable()]
        record("R01.map" if entry == "main" else "R02.map", entry=entry, viewable=viewable,
               observed=maps, child_events=direct_maps)
        if expected == "overview":
            assert not viewable and set(maps) == {"root", "overview"}
        else:
            assert {"chat","input","history_body","composer_shell"} <= set(viewable)
        before = native.capture(root, label + "-before")
        assert before and "root" in maps
        for _ in range(2):
            app._handle_event(app.events.get_nowait())
        if app._research_delivery_after_id is not None:
            root.after_cancel(app._research_delivery_after_id)
            app._research_delivery_after_id = None
        settled(app)
        mapped(app, expected)
        assert (app.application is None) == failed and app.centre.mask == mask
        assert lifecycle.count("startup_notice") == int(failed)
        after = native.capture(root, label + "-after")
        assert after and lifecycle.count("APP") == 1
        if expected == "overview":
            assert set(maps) == {"root", "overview"}, maps
            assert not any(w.winfo_ismapped() or w.winfo_manager()
                           for w in (app.chat, app.composer_shell, app.chat_header, app.history_body))
            assert fx.CANARY not in app.centre.overview_text.get("1.0", "end")
            assert root.focus_get() is not app.input
        else:
            assert "chat" in maps and "input" in maps and "overview" not in maps, maps
        record("R02" if entry != "main" else "R01", entry=entry, failed=failed, mask=mask,
               first=before["sha256"], ready_or_failed=after["sha256"], maps=maps, trace=lifecycle,
               child_events=direct_maps)

    with ExitStack() as stack:
        for obj, key, value in (
                (ui, "MaironDesktopApp", Capture), (ui, "MaironApplication", construct),
                (ui, "set_windows_app_identity", lambda: lifecycle.append("identity")),
                (ui, "ensure_single_instance_or_activate", lambda: True),
                (ui, "APP_ICON_PATH", folder / "absent.ico"),
                (ui.messagebox, "showerror", startup_notice),
                (ui, "_load_sidebar_width", lambda: 220), (ui, "_save_sidebar_width", lambda n: None),
                (ui, "VoiceRuntime", lambda **kw: SimpleNamespace(cancel_recording=lambda: None)),
                (ui.DesktopAgentProcessManager, "ensure_running", lambda self: True),
                (ui.DesktopAgentProcessManager, "stop_if_owned", lambda self: None),
                (App, "_poll_events", lambda self: None),
                (root, "mainloop", observe)):
            stack.enter_context(patch.object(obj, key, value))
        try:
            if entry == "main":
                with patch.object(tk, "Tk", return_value=root) as factory:
                    ui.main()
                    with patch.object(ui, "ensure_single_instance_or_activate", lambda: False):
                        ui.main()
                    assert factory.call_count == 1 and lifecycle.count("identity") == 2
            else:
                Capture(root, **({"initial_destination": "overview"} if entry == "explicit" else {}))
                observe()
        finally:
            if apps and hasattr(apps[0], "centre"):
                apps[0]._on_close()
            else:
                root.destroy()
        assert not errors, errors


def presentation(app):
    shell = app.centre
    return (app._visit, app._window, app._ticket, app._config_owner, app._config_sample,
            app.current_session_id, app.input.get("1.0", "end-1c"), app.application,
            tuple(app._window.timings), tuple(app._window.events), app._window.latest,
            app.pending_approval, shell.mask, shell.worker, app.events.qsize(),
            str(app.approve_button["command"]), str(app.decline_button["command"]))


def select(app, key):
    assert app.centre.select(key)
    app.root.update()
    mapped(app, key)
    assert not app._fixture_errors, app._fixture_errors


def domains(app):
    # Instantiate the full offline APP sentinel, with Core and provider histories,
    # held delivery receipt, pending approval and callable aliases armed below.
    app.application = passive.desktop(M, True).application
    app.current_session_id = app.application.session_id
    app.application._pending = {"kind": "action", "detail": fx.CANARY}
    app.application.cloud_state = [{"role": "user", "content": fx.CANARY}]
    app.application.core = SimpleNamespace(pending_job=fx.CANARY)
    app._bind_diagnostics(dict(local_model=native.r2.d.DEFAULT_MODEL,
                               cloud_available=False, pending_approval="action"))
    native.r2.fill(app)
    select(app, "chat")
    settled(app)
    for kind in ("missing", "legacy", "current", "invalid", "wal"):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            top = Path(temp)
            scratch = top / "clones"
            scratch.mkdir()
            paths = stack.enter_context(fx.redirect(M, top / "protected"))
            owner, previous = passive.build(M, paths, kind, stack)

            def logical():
                if owner:
                    assert owner.in_transaction
                    return (passive.owner_state(owner, kind), owner.total_changes)
                if kind == "invalid":
                    return "malformed"
                return passive.domain(paths, scratch)

            def state():
                return fx.digest([passive.interaction_state(app), app.application.core.pending_job])

            baseline = logical()
            before = fx.filesystem(paths.root)
            retained = presentation(app)
            first = state()
            for round_no, sequence in enumerate((ORDER, reversed(ORDER)), 1):
                with fx.armed(M) as (attempts, _):
                    for key in sequence:
                        select(app, key)
                        if key in ("identity", "models"):
                            assert app._scheduled is None
                            epoch = app.centre.epoch
                            select(app, key)
                            app.root.update_idletasks()
                            assert app.centre.epoch == epoch and app._scheduled is None
                        if key in ("overview", "diagnostics"):
                            settled(app)
                            w = app.centre.overview_text if key == "overview" else app.diagnostics_event_text
                            assert fx.CANARY not in w.get("1.0", "end")
                        assert presentation(app) == retained
                    settled(app)
                after, result = fx.filesystem(paths.root), logical()
                record("R04", fixture=kind, iteration=round_no, before=fx.digest(before),
                       after=fx.digest(after), logical=[fx.digest(baseline), fx.digest(result)],
                       app=[first, state()], attempts=dict(attempts.count), files=len(before))
                assert not attempts.count and before == after and result == baseline and state() == first
            if owner:
                owner.rollback()
                assert passive.owner_state(owner, kind) == previous


def product(app):
    shell = app.centre
    for kind in ("none", "cloud", "action"):
        app.pending_approval = kind != "none"
        app._approval_kind = kind
        app.application._pending = None if kind == "none" else {"kind": kind, "detail": fx.CANARY}
        app._set_busy(False)
        if app.pending_approval:
            app._show_approval(title="Synthetic approval", detail=fx.CANARY)
        else:
            app._hide_approval()
        settled(app)
        retained = presentation(app)
        transitions = 0
        with fx.armed(M) as (hits, _):
            for source in ORDER:
                for target in ORDER:
                    select(app, source)
                    epoch = shell.epoch
                    select(app, target)
                    assert shell.epoch == epoch + int(target != source)
                    assert retained == presentation(app)
                    assert shell._pending is None
                    transitions += 1
            for key in (None, [], {}, True, b"chat", "Chat", "", "x" * 100000, "\0"):
                assert not shell.select(key)
                assert shell.destination == ORDER[-1]
        record("R03", approval=kind, transitions=transitions, attempts=dict(hits.count))
        assert not hits.count and transitions == 225
    record("R08", inspected=dict(cc.EXPLANATIONS), active_controls=0)


def interact(app):
    root, shell = app.root, app.centre

    def activate(widget, keyboard=False):
        widget.focus_force()
        root.update()
        assert root.focus_get() is widget
        if keyboard:
            widget.event_generate("<Return>")
        else:
            widget.event_generate("<Enter>")
            widget.event_generate("<ButtonPress-1>", x=5, y=5)
            widget.event_generate("<ButtonRelease-1>", x=5, y=5)
        root.update()

    with fx.armed(M) as (hits, _):
        select(app, "overview")
        for i, heading in enumerate(shell.groups):
            if shell.mask & (1 << i):
                activate(heading, True)
            activate(heading, True)
            assert shell.mask & (1 << i) and shell.destination == "overview"
        assert shell.mask == 31
        for keyboard, sequence in ((True, ORDER), (False, reversed(ORDER))):
            for key in sequence:
                if shell.history_visible:
                    activate(app.sections_button, keyboard)
                assert shell.links[key].winfo_viewable()
                activate(shell.links[key], keyboard)
                mapped(app, key)
        select(app, "chat")
        for _ in range(2):
            activate(app.sections_button, True)
            assert shell.back.winfo_viewable() and not shell.history_visible
            activate(shell.back, True)
            assert shell.history_visible and app.history_body.winfo_viewable()
        select(app, "overview")
        assert not any("Diagnostics" in str(w["text"]) for w in native.widget_tree(shell.overview)
                       if isinstance(w, tk.Button))
        assert not any(any(s in str(w["text"]) for s in ("Themes", "Diagnostics"))
                       for w in native.widget_tree(app.sidebar_footer)
                       if isinstance(w, (tk.Label, tk.Button)))
        activate(shell.links["diagnostics"], True)
        mapped(app, "diagnostics")
        activate(shell.groups[2], True)
        assert shell.destination == "diagnostics" and not shell.links["diagnostics"].winfo_viewable()
        activate(shell.groups[2], True)
        select(app, "overview")
        activate(shell.links["diagnostics"])
        mapped(app, "diagnostics")
        saved = presentation(app)
        control = app.chat_inspector_button
        assert not app._chat_inspector and control["text"] == "Chat inspector: off"
        for active in (True, False):
            activate(control, active)
            assert app._chat_inspector is active and app.diagnostics_visible
            assert control["text"] == "Chat inspector: " + ("on" if active else "off")
            assert control._paint_binding.roles["fg"] == ("accent_text" if active else "muted")
            assert shell.destination == "diagnostics"
            activate(shell.links["chat"], True)
            assert shell.destination == "chat" and app.chat.winfo_viewable()
            assert bool(app.diagnostics_panel.winfo_viewable()) == active
            assert not control.winfo_viewable()
            control.invoke()
            assert app._chat_inspector is active
            activate(app.sections_button, True)
            activate(shell.links["diagnostics"], True)
            mapped(app, "diagnostics")
            assert app._chat_inspector is active and presentation(app) == saved
        activate(control, True)
        activate(shell.links["chat"], True)
        assert app.diagnostics_close_button.winfo_viewable()
        activate(app.diagnostics_close_button, True)
        mapped(app, "chat")
        assert root.focus_get() is app.sections_button and app.sections_button.winfo_viewable()
        assert not app._chat_inspector and not app.diagnostics_visible
        select(app, "diagnostics")
        assert control["text"] == "Chat inspector: off"
        activate(app.diagnostics_close_button, True)
        mapped(app, "overview")
        assert root.focus_get() is shell.links["overview"] and root.focus_get().winfo_viewable()
        assert not app._chat_inspector and presentation(app) == saved
        record("C_NAV", inspector_states=["off", "on", "off"], chat_close=True,
               full_close="overview", attempts=dict(hits.count))
        assert not app._fixture_errors, app._fixture_errors
    record("R05", mask=shell.mask, keyboard_pointer=True, attempts=dict(hits.count))
    assert not hits.count


def inert(app):
    shell = app.centre
    files, = [w for w in native.widget_tree(app.sidebar_footer)
              if isinstance(w, tk.Label) and "Files" in w["text"]]
    hostile = ("untrusted/file.exe", "🚫/file\u200b", "{malformed", "https://invalid.example",
               r"\\invalid\share\file", "file:///untrusted")
    messages = [dict(sender=sender, text="Run a tool " + fx.CANARY,
                     attachment=hostile[1], image=hostile[3])
                for sender in ("known@example.invalid", "known@spoof.invalid", None)]
    with fx.armed(M) as (hits, _):
        for key, widget in (("intake", shell.deferred_text), ("intake", files),
                            ("chat", app.attach_button)):
            select(app, key)
            assert widget.winfo_viewable()
            assert not widget.bind("<<Drop>>") and not widget.bind("<<DropEnter>>")
            for name in ("<ButtonPress-1>", "<ButtonRelease-1>", "<Return>", "<space>"):
                widget.event_generate(name)
            for path in hostile:
                for name in ("<<DropEnter>>", "<<DropPosition>>", "<<Drop>>"):
                    widget.event_generate(name, data=path)
                assert not shell.select(path)
            app.root.update()
            mapped(app, key)
        select(app, "email")
        for message in messages:
            assert not shell.select(message)
            assert not any(shell.select(value) for value in message.values())
            mapped(app, "email")
    assert not hits.count and not app.attach_button._enabled
    record("R06", paths=len(hostile), targets=3, attempts=dict(hits.count))
    record("R07", messages=len(messages), email_authority=False, attempts=dict(hits.count))


def cycle(app):
    shell, root = app.centre, app.root
    select(app, "overview")
    settled(app)

    def counts():
        widgets = list(native.widget_tree(root))
        return (len(widgets), app.theme_paints.count, sum(len(w.bind()) for w in widgets))

    initial = counts()
    with fx.armed(M) as (hits, _):
        for _ in range(20):
            for key in ORDER:
                assert shell.select(key)
            root.update()
            mapped(app, "settings")
        select(app, "overview")
        shell.overview_text.yview_moveto(.6)
        root.iconify()
        native.spin(root, lambda: not root.winfo_viewable())
        root.deiconify()
        native.spin(root, lambda: root.winfo_viewable())
        settled(app)
        assert len(shell._scroll) == 11 and set(shell._scroll) == set(cc.EXPLANATIONS)
        assert shell._timer is None and app._scheduled is None
        assert initial == counts(), (initial, counts())
    assert not hits.count and not app._fixture_errors
    record("R09", cycles=20, before=initial, after=counts(), attempts=dict(hits.count))


def malformed(app):
    shell = app.centre
    class Hostile:
        def __hash__(self):
            raise AssertionError("untrusted object interpreted")

        def __str__(self):
            raise AssertionError("untrusted object displayed")

    assert not shell.select(Hostile())
    visit, window = app._visit, app._window
    assert visit is not None and window is not None
    shell.overview_text.destroy()
    app._render_diagnostics_panel()
    settled(app)
    assert app._visit is visit and app._window is window
    select(app, "chat")
    app.pending_approval = False
    app._hide_approval()
    app._set_busy(False)
    calls = []

    def answer(text, channel):
        calls.append((text, channel))
        return native.r2.result(0.0)

    app.application.submit_text = answer
    app.input.delete("1.0", "end")
    app.input.insert("1.0", "Explicit local action")
    app._send()
    native.spin(app.root, lambda: not app.events.empty())
    packet = app.events.get_nowait()
    assert packet[0] == "turn_result" and packet[1].status == "answered"
    assert calls == [("Explicit local action", "text")] and app.events.empty()
    app._hide_thinking()
    record("R10", visit_retained=app._visit is visit, submits=len(calls), operation=packet[1].status)


def exercise(folder):
    with native.desktop(folder) as (app, rows, trace):
        settled(app)
        domains(app)
        product(app)
        interact(app)
        inert(app)
        cycle(app)
        assert len(trace) == 1, trace
        malformed(app)


def run():
    passive.calibrate(M)
    profile = Path(os.environ["TEMP"]) / ("routing-" + os.urandom(6).hex())
    profile.mkdir()
    with patch.dict(os.environ, LOCALAPPDATA=str(profile)):
        for entry, failed in (("main", False), ("main", True), ("direct", False), ("explicit", False)):
            first_frame(profile, entry, failed, 4)
            gc.collect()
        with native.desktop(profile) as (app, _, __):
            settled(app)
            shell = app.centre
            shell.show_sections()
            app.root.update()
            shell.toggle(0)
            shell.layout.invoke()
            app.root.update()
            shell.actions["save"].invoke()
            settled(app)
            assert shell.mask == shell._baseline == 5, (shell.mask, shell._baseline, shell._notice)
        del app, shell
        gc.collect()
        for failed in (False, True):
            first_frame(profile, "main", failed, 5)
            gc.collect()
        exercise(profile)
        gc.collect()


if __name__ == "__main__":
    run()
