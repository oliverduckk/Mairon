"""Phase 13.2 real Tk presentation, isolated owner and interaction controls."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from copy import deepcopy
import hashlib
import json
import os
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

cold = fx.Attempts()
with fx.import_fence(cold):
    import mairon_theme as palette
    import theme_settings as store
    import theme_editor as editor
assert not cold.count
import test_core_phase13_1_desktop_diagnostics as r2

ui, tk, M = r2.ui, r2.ui.tk, r2.M
App = ui.MaironDesktopApp
PAPER = "paper-ink"
DARK = "midnight-contrast"
DEFAULT = "charcoal-pink"
KEYS = ("app_bg", "surface", "surface_hover", "accent", "border", "text_primary",
        "text_secondary", "text_muted", "success", "warning", "danger")
CUSTOM = dict(zip(KEYS, ("#F3F5F9", "#FFFFFE", "#DDE9F8", "#1856A5", "#66768B",
                         "#17243B", "#334764", "#475871", "#146C46", "#805001", "#AF2038")))
NATIVE = getattr(sys, "presentation_capture", None)
clock = time.perf_counter


def report(case, **fields):
    print("THEMES " + json.dumps(dict(case=case, **fields), separators=(",", ":")), flush=True)


def spin(root, until=lambda: True, timeout=5):
    end = clock() + timeout
    while True:
        root.update()
        if until():
            break
        assert clock() < end, "Tk operation did not settle"
        time.sleep(.001)
    root.update_idletasks()


def delay(root, ms):
    end = clock() + ms / 1000
    spin(root, lambda: clock() >= end)


def settle(app):
    ctl = app.theme_controller
    spin(app.root, lambda: not ctl.busy and ctl._style_timer is None
         and app.theme_paints.after_id is None and app._scheduled is None)
    assert not app._fixture_errors, app._fixture_errors


def files(base):
    return {p.relative_to(base).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns,
            hashlib.sha256(p.read_bytes()).hexdigest()) for p in base.rglob("*") if p.is_file()}


def capture(window, label):
    window.update_idletasks()
    if NATIVE:
        h = ui.ctypes.windll.user32.GetParent(window.winfo_id())
        return NATIVE(h, label)


def widget_tree(w):
    for child in w.winfo_children():
        yield child
        yield from widget_tree(child)


def channels(value):
    return [int(value[k:k+2], 16) for k in (1, 3, 5)]


def luminance(value):
    def linear(c):
        c /= 255
        return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
    return sum(a * linear(b) for a, b in zip((.2126, .7152, .0722), channels(value)))


def visible(fg, bg, threshold=4.5):
    low, high = sorted((luminance(fg), luminance(bg)))
    ratio = (high + .05) / (low + .05)
    assert ratio >= threshold, (fg, bg, ratio)
    return round(ratio, 3)


def attr(w, name):
    colour = str(w.cget(name)).upper()
    assert colour.startswith("#") and len(colour) == 7, (w, name, colour)
    assert tuple(w.winfo_rgb(colour)) == tuple(c * 257 for c in channels(colour))
    return colour


def check_icon(icon):
    items = icon.find_all()
    fills = [(icon.type(i), icon.itemcget(i, "fill").upper()) for i in items
             if icon.type(i) in ("polygon", "text", "rectangle")]
    fill = next(col for kind, col in fills if kind != "text" and col)
    glyph = next(col for kind, col in fills if kind == "text")
    return dict(enabled=icon._enabled, fill=fill, glyph=glyph, ratio=visible(glyph, fill, 3))


def make_rows(n):
    return [dict(session_id="%032x" % (k+1), title="History %03d" % k,
                 updated_at="2026-12-26T11:00:00") for k in range(n)]


@contextmanager
def desktop(profile, *, scale=None):
    root = tk.Tk()
    if scale:
        root.tk.call("tk", "scaling", scale)
    errors = []
    root.report_callback_exception = lambda t, value, tb: errors.append((t.__name__, str(value)[:120]))
    layout = profile / "desktop_ui_state.json"
    original_load, original_save = ui._load_sidebar_width, ui._save_sidebar_width
    if not layout.exists():
        layout.write_bytes(b'{"sidebar_width":220,"keep":42}')
    trace = []
    rows = make_rows(3)
    def recent(**kw):
        trace.append(("recent", kw.get("limit")))
        return rows
    with ExitStack() as stack:
        for owner, key, value in (
                (ui, "_load_sidebar_width", lambda: original_load(layout)),
                (ui, "_save_sidebar_width", lambda n: original_save(n, layout)),
                (App, "_bootstrap", lambda self: None), (App, "_poll_events", lambda self: None),
                (ui, "VoiceRuntime", lambda **kw: SimpleNamespace(cancel_recording=lambda: None)),
                (ui.DesktopAgentProcessManager, "stop_if_owned", lambda self: None)):
            stack.enter_context(patch.object(owner, key, value))
        app = App(root)
        app._fixture_errors = errors
        app.current_session_id = rows[0]["session_id"]
        app.application = SimpleNamespace(session_id=app.current_session_id, recent_chats=recent)
        app._bind_diagnostics({"local_model": r2.d.DEFAULT_MODEL, "cloud_available": False})
        app._refresh_recent_chats()
        r2.fill(app)
        app._append_user_message("Selected words for a local copy")
        app._append_mairon_message("A wrapped synthetic reply " + "X" * 90)
        app._append_system_message("Fixture only")
        app.input.insert("1.0", "Draft preserved")
        app.pending_approval = True
        app._set_busy(False)
        app._show_approval(title="Calendar approval", detail="Synthetic time and location")
        delay(root, 100)
        try:
            yield app, rows, trace
        finally:
            app._on_close()
            assert app._sidebar_width_save_after_id is None
            assert not errors, errors


@contextmanager
def protected():
    # The dedicated local owner has its own file/worker permissions. All domain
    # boundaries remain armed, including aliases and final effects.
    hits = fx.Attempts()
    exercised = set()
    with ExitStack() as stack:
        for owner, key, family in list(fx._boundaries(M)):
            if family in ("file", "environment", "thread"):
                continue
            deny = hits.trap(family)
            stack.enter_context(patch.object(owner, key, deny))
            try:
                getattr(owner, key)()
            except fx.Denied:
                exercised.add(family)
        assert set(hits.count) == exercised and len(exercised) >= 15
        hits.count.clear()
        stack.enter_context(fx.import_fence(hits))
        yield hits
        assert not hits.count, hits.count
    report("N02", positive=sorted(exercised), protected_attempts=dict(hits.count))


def open_editor(app):
    app._open_themes()
    settle(app)
    return app.theme_controller.editor


def choose(app, ident, kind="preset"):
    e = app.theme_controller.editor
    e.select(kind, ident)
    settle(app)
    return e


def save(app):
    ctl = app.theme_controller
    before = ctl.state["revision"]
    start = clock()
    ctl.editor.save_button.invoke()
    settle(app)
    result = ctl.last_result
    assert result.status == "committed", (result.status, result.reason, ctl.editor.status.get())
    assert ctl.state["revision"] == before + 1
    report("E02", revision=before+1, selected=ctl.state["selected"]["kind"],
           receipt=bool(result.receipt), duration_ms=round((clock()-start)*1000, 3))


def edit_custom(app, index=None):
    e = choose(app, DEFAULT if index else PAPER)
    e.duplicate()
    settle(app)
    e.name_var.set("Sample %d" % index if index else "Paper Test")
    for k, (key, value) in enumerate(({"border": "#3431%02X" % (0x57+index)}
                                      if index else CUSTOM).items()):
        e.choose_token(key)
        if k % 2:
            for var, n in zip(e.rgb_vars, channels(value)):
                var.set(str(n))
        else:
            e.hex_var.set(value.lower())
        settle(app)
        assert app.theme[key] == value, (key, value, app.theme[key], e.status.get())
    return e


def exercise_editor(app, profile):
    root, ctl = app.root, app.theme_controller
    assert ctl.last_result.status == "pristine", ctl.last_result.reason
    initial = files(profile)
    commands = (app.approve_button["command"], app.decline_button["command"])
    with protected():
        assert app.centre.select("themes")
        spin(root)
        launch = app.centre.editor
        assert launch.winfo_viewable()
        launch.event_generate("<Enter>")
        launch.event_generate("<ButtonPress-1>", x=3, y=3)
        launch.event_generate("<ButtonRelease-1>", x=3, y=3)
        settle(app)
        e = ctl.editor
        assert e is not None
        for control in (e.themes, e.hex_entry, *e.rgb_entries, e.name_entry, *e.buttons.values()):
            assert control.winfo_ismapped() and control.winfo_width() > 0
        e.themes.focus_force()
        spin(root)
        e.themes.event_generate("<Tab>")
        spin(root)
        assert root.focus_get() is not e.themes
        root.focus_get().event_generate("<Shift-Tab>")
        spin(root)
        e.themes.event_generate("<MouseWheel>", delta=-120)
        spin(root)
        launch.focus_force()
        spin(root)
        assert root.focus_get() is launch
        launch.event_generate("<Return>")
        settle(app)
        assert e is ctl.editor and root.grab_current() is None
        assert app.centre.select("chat")
        settle(app)
        e = edit_custom(app)
        previous = app.theme.copy()
        e.hex_var.set("#ABC")
        settle(app)
        assert e.save_button["state"] == "disabled" and app.theme == previous
        e.save_button.invoke()
        assert files(profile) == initial
        e.discard()
        settle(app)
        assert app.theme["accent"] == "#D44963"
        choose(app, PAPER)
        assert "preview" in e.status.get().lower()
        e.close()
        settle(app)
        assert ctl.editor is e
        e.close()
        settle(app)
        assert files(profile) == initial
        e = open_editor(app)
        choose(app, PAPER)
        save(app)
        for ident in (DARK, DEFAULT):
            choose(app, ident)
            save(app)
        e = edit_custom(app)
        save(app)
        assert ctl.state["custom"][0]["colours"] == CUSTOM
        saved = files(profile)
        e.reset()
        settle(app)
        assert app.theme["accent"] == "#D44963"
        e.discard()
        settle(app)
        assert app.theme["accent"] == CUSTOM["accent"] and files(profile) == saved
        e.reset()
        settle(app)
        save(app)
        assert len(ctl.state["custom"]) == 1
        e.save_button.invoke()
        settle(app)
        assert ctl.state["revision"] == 5
        e.reload()
        settle(app)
        assert ctl.state["revision"] == 5
        assert commands == (app.approve_button["command"], app.decline_button["command"])
        assert app.pending_approval and not app.busy
    report("E01-E05", protected=True, custom_exact=True, pending=app.pending_approval)



def bounds(w):
    return [w.winfo_rootx(), w.winfo_rooty(), w.winfo_width(), w.winfo_height(),
            w.winfo_reqwidth(), w.winfo_reqheight(), w.winfo_ismapped()]


def sweep(app, scales=False):
    root, ctl = app.root, app.theme_controller
    e = open_editor(app)
    names = (DEFAULT, PAPER, DARK, ctl.state["custom"][0]["id"])
    text = app.input.get("1.0", "end-1c")
    for i, name in enumerate(names):
        choose(app, name, "custom" if i == 3 else "preset")
        base = CUSTOM if i == 3 else palette.PRESETS[name]
        assert all(app.theme[k] == base[k] for k in KEYS)
        assert attr(root, "bg") == base["app_bg"]
        app._apply_windows_titlebar_theme()
        e.window.deiconify()
        e.window.lift()
        e.window.focus_force()
        delay(root, 220)
        capture(e.window, "editor-%d" % i)
        e.window.withdraw()
        root.lift()
        delay(root, 180)
        for geom in ("860x600", "1120x760"):
            root.geometry(geom)
            spin(root)
            for width in (320, 165, 220):
                app.sidebar_panes.sash_place(0, width, 0)
                for flag in (True, False):
                    app._set_diagnostics_visible(flag)
                    more = "Time, venue, invited guests and permissions. " * 6
                    app._show_approval(title="Calendar approval" if flag else "Research approval",
                                       detail=more if flag else "Confirm research")
                    app.pending_approval = True
                    app._set_busy(False)
                    settle(app)
                    tag = f"t{i}-{geom}-{width}-{int(flag)}"
                    app.input.tag_add("sel", "1.0", "1.5")
                    app.approve_button.focus_force()
                    delay(root, 160)
                    readings = {}
                    for key in ("approve_button", "decline_button",
                                "approval_title", "approval_detail", "input", "history_search_entry",
                                "diagnostics_event_text", "diagnostics_toggle_row", "voice_button",
                                "send_button", "composer", "approval_panel", "chat_title_label"):
                        w = getattr(app, key)
                        fields = {k: attr(w, k) for k in ("bg", "fg", "disabledforeground",
                                  "activebackground", "activeforeground", "selectbackground",
                                  "selectforeground", "highlightcolor", "insertbackground")
                                  if k in w.keys() and str(w[k]).startswith("#")}
                        readings[key] = [bounds(w), fields]
                    info = capture(root, tag)
                    report("W01-W06", tag=tag, dims=bounds(root), width=app._current_sidebar_sash_width(),
                           focused=str(root.focus_get()), tk=root.tk.call("tk", "scaling"),
                           readings=readings, native=app.native_theme_results, image=info,
                           voice=check_icon(app.voice_button), send=check_icon(app.send_button))
                    assert app.input.get("1.0", "end-1c") == text and app.input.tag_ranges("sel")
                    assert app.pending_approval and not app.busy
                    assert bool(app.diagnostics_panel.winfo_ismapped()) == flag
                    assert app._current_sidebar_sash_width() == width
                    for key in ("approve_button", "decline_button", "input"):
                        dims, fields = readings[key]
                        assert dims[-1] and min(dims[2:4]) > 0
                        visible(fields["fg"], fields["bg"])
                        if "activeforeground" in fields:
                            visible(fields["activeforeground"], fields["activebackground"])
                        if "selectforeground" in fields:
                            visible(fields["selectforeground"], fields["selectbackground"])
                    assert not app._fixture_errors
                    surface_variants(app, tag)



def exercise_failures(app, profile):
    ctl = app.theme_controller
    e = ctl.editor
    owner = ctl._owner
    initial = deepcopy(ctl.state)
    for status in ("rejected", "conflict", "unknown", "recovery", "unavailable"):
        choose(app, DARK if status == "unknown" else PAPER)
        real_submit = owner.save
        committed = []
        def submit_once(*args):
            if status == "unknown":
                recorded = real_submit(*args)
                assert recorded.status == "committed"
                committed.append(recorded)
                return store.Result("unknown", "Reply lost", operation_id=recorded.operation_id)
            return store.Result(status, "Controlled refusal", initial)
        with patch.object(owner, "save", side_effect=submit_once) as submit:
            e.save_button.invoke()
            e.save_button.invoke()
            settle(app)
            assert submit.call_count == 1
            message = e.status.get()
            assert status in message.lower() and "saved" not in message.lower(), message
            report("E06", result=status, message=message, submissions=submit.call_count)
        if status == "unknown":
            assert e.buttons["Reload"]["state"] == "disabled"
            e.check()
            settle(app)
            assert ctl.last_result.status == "committed" and len(committed) == 1
            assert ctl.last_result.receipt == committed[0].receipt
            assert ctl.state["revision"] == initial["revision"] + 1
            initial = deepcopy(ctl.state)
            report("C03", same_receipt=True, commit_count=1, resolved=initial["revision"])
        e.discard()
        settle(app)
        e.reload()
        settle(app)
        assert ctl.state == initial
    # A real concurrent writer changes the head while the editor has a draft.
    second = store.ThemeSettings()
    other = second.load()
    choose(app, DEFAULT)
    r = second.save(other.state, dict(kind="preset", id=PAPER), other.state["custom"])
    assert r.status == "committed"
    e.save()
    settle(app)
    assert "conflict" in e.status.get().lower()
    e.reload()
    assert e.dirty
    e.reload()
    settle(app)
    assert ctl.state == r.state
    # Placeholders, keyboard focus and real pending width saves retain their own authority.
    app._apply_sidebar_width(320, persist=True)
    original = owner.save
    event = threading.Event()
    def delayed(*args):
        assert event.wait(4)
        return original(*args)
    with patch.object(owner, "save", side_effect=delayed) as call:
        choose(app, DARK)
        e.save()
        delay(app.root, 1100)
        assert ctl.busy and "pending" in e.status.get().lower()
        e.close()
        e.close()
        replacement = open_editor_without_wait(app)
        assert replacement is not e
        event.set()
        settle(app)
        assert call.call_count == 1
        assert "reload" in replacement.status.get().lower(), replacement.status.get()
        replacement.reload()
        settle(app)
        assert app.theme["app_bg"] == "#070B10"
    assert json.loads((profile / "desktop_ui_state.json").read_bytes()) == dict(keep=42, sidebar_width=320)
    e = choose(app, PAPER)
    e.close()
    e.close()
    e = open_editor(app)
    assert app.theme["app_bg"] == "#070B10"
    report("E07", late_callback_rejected=True, reloaded=True, preserved_width=320)
    # Repaint failure prior to publication and separately after actual commit.
    binding = app.input._paint_binding
    real = binding.paint
    def reject(roles):
        if roles["app_bg"] == "#F3F5F8":
            raise tk.TclError("synthetic unavailable surface")
        return real(roles)
    with patch.object(binding, "paint", reject):
        choose(app, PAPER)
        assert "failed" in e.status.get().lower() and app.theme["app_bg"] == "#070B10"
        assert e.save_button["state"] == "disabled"
    e.reapply()
    settle(app)
    assert app.theme["app_bg"] == "#F3F5F8"
    with patch.object(binding, "paint", reject):
        save(app)
        assert "saved" in e.status.get().lower() and "incomplete display" in e.status.get().lower(), e.status.get()
    head = files(profile)
    e.reapply()
    settle(app)
    assert files(profile) == head
    report("W09", before_commit_rejected=True, after_commit_retained=True)
    # Offline and revoked local owner.
    other = ctl._owner
    choose(app, DEFAULT)
    other.revoke()
    e.save()
    settle(app)
    assert ctl.last_result.status == "rejected" and files(profile) == head
    e.discard()
    settle(app)
    e.reload()
    settle(app)
    assert not ctl.writable and "saved" not in e.status.get().lower()
    report("E08", revoked=ctl.last_result.status, unchanged=True)
    e.close()
    settle(app)
    ctl.close()
    app.theme_controller = editor.ThemeController(app.root, app._preview_theme)
    app.theme_controller.cancel_paint = app.theme_paints.cancel
    e = open_editor(app)
    choose(app, DEFAULT)
    save(app)


def open_editor_without_wait(app):
    app._open_themes()
    return app.theme_controller.editor


def stress(app, rows, trace):
    root = app.root
    e = app.theme_controller.editor
    rows[:] = make_rows(100)
    app._refresh_recent_chats()
    report("W08.setup", history=len(rows))
    for n in range(98):
        app._append_mairon_message("Synthetic row %d" % n)
        spin(root)
        if not (n+1)%20:
            report("W08.setup", messages=n+1)
    app._set_diagnostics_visible(True)
    settle(app)
    expected_trace = list(trace)
    input_text = app.input.get("1.0", "end-1c")
    def summary(samples):
        ordered = sorted(samples)
        return [len(samples), ordered[len(samples)//2], ordered[int(.95*(len(samples)-1))], max(samples)]
    for i, ident in enumerate((DEFAULT, PAPER, DARK, app.theme_controller.state["custom"][0]["id"])):
        for geom in ("860x600", "1120x760"):
            report("W08.start", geometry=geom, theme=i)
            root.geometry(geom)
            app.sidebar_panes.sash_place(0, 320, 0)
            app._set_diagnostics_visible(False)
            app._set_diagnostics_visible(True)
            choose(app, ident, "custom" if i == 3 else "preset")
            if i != 3:
                e.duplicate()
                settle(app)
            e.choose_token("border")
            beats, starts, slices, slips = [], [], [], []
            def beat():
                beats.append(clock())
                beat.handle = root.after(20, beat)
            beat()
            delay(root, 120)
            gaps = lambda: [round((b-a)*1000, 3) for a,b in zip(beats, beats[1:])]
            idle = gaps()
            beats.clear()
            registry = app.theme_paints
            old = registry.step
            painter = ui._PaintBinding.paint
            count = 0
            stamps = []
            def paint(item, roles):
                nonlocal count
                count += 1
                return painter(item, roles)
            def step(generation):
                nonlocal count
                count = 0
                then = clock()
                old(generation)
                stamps.append((then, clock()))
                slices.append([count, round((clock()-then)*1000, 3)])
                assert count <= 32
            def change(n, due):
                starts.append(clock())
                slips.append(round(1000*(starts[-1]-due), 3))
                e.hex_var.set("#687889" if n%2 else "#687888")
                if n < 99:
                    root.after(10, change, n+1, clock()+.010)
            with patch.object(registry, "step", step), patch.object(ui._PaintBinding, "paint", paint):
                change(0, clock())
                spin(root, lambda: len(starts)==100)
                settle(app)
            ended = clock()
            root.after_cancel(beat.handle)
            assert app.theme["border"] == "#687889" and slices
            bubbles = [w for w in widget_tree(app.chat) if isinstance(w, ui.RoundedMessageBubble)]
            assert len(bubbles) == 100
            for bubble in bubbles:
                for group, opt in (("corners", "outline"), ("edges", "fill")):
                    items = bubble.find_withtag(group)
                    assert len(items) == 4
                    assert all(bubble.itemcget(k, opt).upper() == "#687889" for k in items)
            gaps_ms = [round((cur[0]-prev[1])*1000, 3) for prev,cur in zip(stamps,stamps[1:])]
            report("W08.split", theme=i, geometry=geom, wait_ms=round(1000*(stamps[0][0]-starts[-1]),3),
                   gaps_ms=gaps_ms, flush_ms=round(1000*(ended-stamps[-1][1]),3), slices=slices)
            assert ended-starts[-1] < 1, (ended-starts[-1], len(slices))
            assert app.input.get("1.0","end-1c") == input_text
            e.hex_var.set("bad")
            settle(app)
            assert app.theme["border"] == "#687889"
            e.discard()
            settle(app)
            assert trace == expected_trace
            report("W08", theme=i, geometry=geom, count=registry.count, actions=len(starts),
                   final_ms=round((ended-starts[-1])*1000,3), idle=summary(idle), active=summary(gaps()),
                   slips=summary(slips), work=summary([d for _,d in slices]), raw_steps=slices,
                   raw_heartbeat=gaps(), raw_slips=slips)
    results = []
    app._preview_theme(palette.resolve_palette(palette.PRESETS[PAPER]), results.append)
    old_generation = app.theme_paints.generation
    app._refresh_recent_chats()
    app._preview_theme(palette.resolve_palette(), results.append)
    latest = app.theme_paints.after_id
    app.theme_paints.step(old_generation)
    assert latest == app.theme_paints.after_id
    settle(app)
    assert results == [True] and app.theme["accent"] == "#D44963", results
    report("W07", stale_publications=0, registry=app.theme_paints.count)
    app._apply_sidebar_width(320, persist=True)


def overlap():
    original = r2.native_title_overlap
    def while_painting(root, app, tick):
        done = []
        edits = []
        def change(n):
            edits.append(n)
            roles = palette.resolve_palette(palette.PRESETS[PAPER if n%2 else DEFAULT])
            app._preview_theme(roles, done.append)
            if n < 99:
                root.after(10, change, n+1)
        def coupled(ms):
            change(0)
            tick(ms)
        original(root, app, coupled)
        spin(root, lambda: len(edits)==100 and app.theme_paints.after_id is None)
        assert done and all(done) and app.theme["accent"] == "#1856A4"
        report("N06.overlap", edits=len(edits), completed=len(done), title_and_diagnostics=True)
        assert app.chat_title_label["text"] == "Synthetic title"
    with patch.object(r2, "native_title_overlap", while_painting):
        visible = r2.native(True)
    control = r2.native(False)
    assert visible == control
    report("N06", effects=control, matched=True)




def surface_variants(app, tag):
    """Use the same mapped desktop as the layout capture. Exercise no real endpoint."""
    root, roles = app.root, app.theme
    original_focus = root.focus_get()
    view = app.approval_view
    rail = next(w for w in view.master.winfo_children() if isinstance(w, ui.ThemedScrollbar))
    editor_window = app.theme_controller.window
    native = {}
    if tag.endswith("-320-1"):
        # Map the real transient and its owner again. A remap may legitimately
        # schedule diagnostic work. Do not synthesize a provider or APP event.
        root.withdraw()
        spin(root)
        assert not root.winfo_ismapped()
        root.deiconify()
        editor_window.deiconify()
        settle(app)
        delay(root, 35)
        settle(app)
        assert root.winfo_ismapped() and editor_window.winfo_ismapped()
        assert app.diagnostics_panel.winfo_ismapped()
        for name in ("root", "editor"):
            calls = app.native_theme_results[name]
            assert set(calls) == {20, 33, 34, 35, 36}
            for attribute, (requested, sent, received, observed) in calls.items():
                assert sent == 0
                if attribute in (20, 33):
                    assert received == 0 and observed == requested
                if attribute in (34, 35, 36):
                    key = {34: "border", 35: "app_bg", 36: "caption_text"}[attribute]
                    r, g, b = channels(roles[key])
                    assert requested == r + (g << 8) + (b << 16)
                    assert (received == 0 and observed == requested) or (
                        received != 0 and observed is None)
            native[name] = calls
        editor_window.withdraw()
        root.lift()
        delay(root, 180)

    def focus(widget):
        widget.focus_force()
        spin(root)
        assert root.focus_get() is widget, (tag, widget, root.focus_get())
        if not isinstance(widget, ui.RoundedIconButton):
            assert int(widget.cget("highlightthickness")) > 0
            assert attr(widget, "highlightcolor") == roles["focus"]
        return str(widget)

    details = str(app.approval_detail.cget("text"))
    assert details and app.pending_approval and not app.busy and not app.voice_recording
    buttons = (app.approve_button, app.decline_button)
    initial = [(str(w["state"]), str(w["command"])) for w in buttons]
    assert all(w.winfo_ismapped() for w in buttons)
    # These actions now live on different pages. Sample each while mapped,
    # then return to the same Chat state for all composer and approval checks.
    saved_focus, controls = [], {}
    inspected = app._chat_inspector
    assert app.centre.destination == "chat" and app.diagnostics_visible == inspected
    for page, widget in (("themes", app.centre.editor),
                         ("diagnostics", app.chat_inspector_button)):
        assert app.centre.select(page)
        settle(app)
        dims = bounds(widget)
        assert dims[-1] and min(dims[2:4]) > 0
        saved_focus.append(focus(widget))
        fields = {key: attr(widget, key) for key in
                  ("fg", "bg", "activeforeground", "activebackground", "highlightcolor")}
        visible(fields["fg"], fields["bg"])
        visible(fields["activeforeground"], fields["activebackground"])
        controls[page] = [dims, fields]
    assert app.centre.select("chat")
    settle(app)
    assert app.diagnostics_visible == app._chat_inspector == inspected
    assert bool(app.diagnostics_panel.winfo_ismapped()) == inspected
    assert app.pending_approval and all(w.winfo_ismapped() for w in buttons)
    report("W01-W06.routes", tag=tag, readings=controls, inspector=inspected)
    saved_focus.extend(focus(w) for w in (app.history_search_entry, app.input, view, *buttons))
    assert not getattr(app, "_history_search_after_id", None)
    texts = [app.input]
    bubbles = [w for w in widget_tree(app.chat) if isinstance(w, ui.RoundedMessageBubble)]
    assert len(bubbles) >= 2
    texts.extend(w.message_text for w in bubbles)
    old_selection = [tuple(map(str, t.tag_ranges("sel"))) for t in texts]
    messages = []
    for bubble in bubbles:
        message = bubble.message_text
        assert str(message.cget("state")) == "disabled"
        bg = attr(message, "bg")
        assert bg == bubble._fill == attr(bubble.inner, "bg")
        assert bg in [bubble.itemcget(i, "fill").upper() for i in bubble.find_withtag("bubble_shape")
                      if bubble.type(i) == "rectangle"]
        assert attr(message, "inactiveselectbackground") == attr(message, "selectbackground")
        messages.append([bg, visible(attr(message, "fg"), bg),
                         visible(attr(bubble.speaker_label, "fg"), bg),
                         visible(attr(message, "selectforeground"), attr(message, "selectbackground")),
                         visible(attr(message, "selectbackground"), bg, 3)])
    bubble = bubbles[0]
    message = bubble.message_text
    menu = bubble._message_context_menu
    copied = []
    with patch.object(bubble, "clipboard_clear", lambda: copied.append("clear")), \
            patch.object(bubble, "clipboard_append", copied.append), \
            patch.object(menu, "tk_popup", lambda *a: None), \
            patch.object(menu, "grab_release", lambda: None):
        event = SimpleNamespace(x_root=0, y_root=0)
        message.tag_remove("sel", "1.0", "end")
        bubble._show_message_context_menu(event)
        assert str(menu.entrycget("Copy", "state")) == "disabled"
        assert bubble._copy_message_selection() == "break" and not copied
        message.tag_add("sel", "1.0", "1.5")
        expected = message.get("1.0", "1.5")
        bubble._show_message_context_menu(event)
        assert str(menu.entrycget("Copy", "state")) == "normal"
        menu.invoke("Copy")
        assert copied == ["clear", expected]
        menu.invoke("Select All")
        assert bubble._message_selection_text() == message.get("1.0", "end-1c")
    menu_colours = {k: attr(menu, k) for k in ("bg", "fg", "activebackground",
                                                "activeforeground", "disabledforeground")}
    visible(menu_colours["fg"], menu_colours["bg"])
    visible(menu_colours["activeforeground"], menu_colours["activebackground"])

    def thumb(bar):
        r = [bar.itemcget(i, "fill").upper() for i in bar.find_all()
             if bar.type(i) == "rectangle"]
        assert r and r[0] == roles["surface"]
        if len(r) > 1:
            visible(r[1], r[0], 3)
        return r[:2]

    scrolled = {}
    for name, bar, pane in (
        ("approval", rail, view),
        ("chat", app.chat.scrollbar, app.chat.canvas),
        ("history", app.recent_chats_scrollbar, app.recent_chats_canvas),
        ("diagnostics", next(w for w in app.diagnostics_panel.winfo_children()
                             if isinstance(w, ui.ThemedScrollbar)), app.diagnostics_event_text),
    ):
        if not bar.winfo_ismapped():
            continue
        start = pane.yview()
        hover = bar._hovering
        bar._on_leave(None)
        normal = thumb(bar)
        bar._on_enter(None)
        highlighted = thumb(bar)
        (bar._on_enter if hover else bar._on_leave)(None)
        bar.command(1.0)
        spin(root)
        end = pane.yview()
        if name == "approval" and start[1] < .995:
            assert end[0] > start[0] and end[1] >= .995, (start, end)
        scrolled[name] = [start, end, normal, highlighted]
        if name != "approval":
            bar.command(start[0])
            spin(root)

    states = []
    for button in buttons:
        button.config(state="active")
        spin(root)
        active = [attr(button, "activeforeground"), attr(button, "activebackground")]
        visible(*active)
        button.config(state="disabled")
        spin(root)
        disabled = [attr(button, "disabledforeground"), attr(button, "bg")]
        visible(*disabled)
        assert str(button["state"]) == "disabled"
        assert disabled == [roles["disabled"], roles["disabled_bg"]]
        assert str(button["relief"]) == "sunken"
        states.append(dict(active=active, disabled=disabled))
    icons = {}
    for key, icon in (("send", app.send_button), ("voice", app.voice_button)):
        enabled, hover = icon._enabled, icon._hovering
        assert not enabled
        readings = [check_icon(icon)]
        icon.set_enabled(True)
        icon._on_leave(None)
        focus(icon)
        assert icon._focused
        readings.append(check_icon(icon))
        icon._on_enter(None)
        readings.append(check_icon(icon))
        assert readings[-1]["fill"] == roles["surface_hover"]
        if key == "voice":
            icon._on_leave(None)
            # Exercise exactly the recording-state presentation transition.
            # No microphone action, approval change or transcribe worker.
            app._voice_palette(listening=True)
            readings.append(check_icon(icon))
            assert readings[-1]["fill"] == roles["accent"]
            spin(root)
            image = capture(root, tag + "-states")
            app._voice_palette(listening=False)
        (icon._on_enter if hover else icon._on_leave)(None)
        icon.set_enabled(enabled)
        icons[key] = readings
    for button, (state, command) in zip(buttons, initial):
        button.config(state=state)
        assert str(button["command"]) == command
    rail.command(scrolled["approval"][0][0])
    for widget, ranges in zip(texts, old_selection):
        widget.tag_remove("sel", "1.0", "end")
        for i in range(0, len(ranges), 2):
            widget.tag_add("sel", ranges[i], ranges[i+1])
    if original_focus is not None and original_focus.winfo_ismapped():
        original_focus.focus_force()
    settle(app)
    assert app.pending_approval and not app.voice_recording and not app.busy
    assert str(app.approval_detail["text"]) == details
    assert not app._fixture_errors

    report("W01-W06.states", tag=tag, focus=saved_focus, menus=menu_colours,
           menu_popup="suppressed", copied=len(expected), bubbles=messages, actions=states,
           icons=icons, scroll=scrolled, caption_remap=native, image=image)





def edges(root):
    """Exercise Tk validation and detached workers on their own synthetic profile."""
    start = clock()
    path = Path(os.environ["TEMP"]) / ("editor-edges-" + os.urandom(6).hex())
    path.mkdir()
    host = tk.Toplevel(root)
    host.geometry("240x100")
    painted = []
    def paint(roles, done):
        painted.append(roles["app_bg"])
        done(True)
    def finish():
        spin(root, lambda: not ctl.busy and ctl._style_timer is None)
    def stop():
        ctl.close()
        ctl._thread.join(2)
        assert not ctl._thread.is_alive() and ctl._timer is ctl._style_timer is None

    with patch.dict(os.environ, LOCALAPPDATA=str(path)):
        owner = store.ThemeSettings()
        pristine = owner.load()
        assert pristine.status == "pristine"
        records = [dict(id=f"{n:032x}", name=f"Sample {n}",
                        colours=dict(palette.MAIRON_THEME, border=f"#3431{0x57+n:02X}"))
                   for n in range(1, 9)]
        ref = dict(kind="custom", id=records[-1]["id"])
        first = owner.save(pristine.state, ref, records)
        assert first.status == "committed" and first.receipt
        # The worker cannot complete its startup request before the bounded wait expires.
        release = threading.Event()
        real_load = owner.load
        def delayed_read():
            assert release.wait(4)
            return real_load()
        with patch.object(owner, "load", side_effect=delayed_read):
            ctl = editor.ThemeController(host, paint, owner)
            e = ctl.open()
            assert ctl.busy and not ctl.writable and ctl.state["revision"] == 0
            release.set()
            finish()
            assert not painted and ctl.state["revision"] == 0
            assert "reload" in e.status.get().lower() and not ctl.writable
        e.reload()
        finish()
        assert ctl.state == first.state and e.selected == ref
        assert e.buttons["Duplicate"]["state"] == "disabled"
        before = files(path)
        e.choose_token("border")
        previous = ctl.roles.copy()
        for bad in ("A", "nothex", "$tcl", "12345\n", "１２３４５６", "1" * 65537):
            e.hex_entry.delete(0, "end")
            e.hex_entry.insert(0, bad)
            finish()
            assert e._invalid and e.save_button["state"] == "disabled"
            assert e.name_entry["state"] == e.rgb_entries[0]["state"] == "disabled"
            e.choose_token("danger")
            e.select("preset", DARK)
            e.save()
            assert e.selected == ref and e.token_var.get() == "border"
            assert ctl.roles == previous and files(path) == before
        e.hex_entry.delete(0, "end")
        e.hex_entry.insert(0, "34315e")
        finish()
        assert not e._invalid and ctl.roles["border"] == "#34315E"
        assert tuple(v.get() for v in e.rgb_vars) == ("52", "49", "94")
        for bad in ("256", "-1", "+2", "1e2", "９", "2.5", "1" * 65537):
            e.rgb_entries[2].delete(0, "end")
            e.rgb_entries[2].insert(0, bad)
            finish()
            assert e._invalid and e.hex_entry["state"] == "disabled"
            assert ctl.roles["border"] == "#34315E" and files(path) == before
        e.discard()
        finish()
        assert ctl.roles == previous and files(path) == before
        e.choose_token("text_primary")
        e.hex_var.set("#1A1B2F")
        finish()
        assert e._invalid and "contrast" in e.status.get().lower()
        assert ctl.roles == previous
        e.revert()
        finish()
        assert not e.dirty and ctl.roles == previous
        e.name_entry.delete(0, "end")
        e.name_entry.insert(0, "Sample 1")
        assert e._invalid
        e.name_entry.delete(0, "end")
        e.name_entry.insert(0, "Edited Eight")
        finish()
        assert not e._invalid and e.selected == ref
        e.save()
        finish()
        renamed = store.ThemeSettings().load()
        assert renamed.status == "ready" and renamed.state["revision"] == 2
        assert renamed.state["custom"][:-1] == records[:-1]
        assert renamed.state["custom"][-1] == dict(records[-1], name="Edited Eight")
        report("E03/E04", slot=8, unchanged=7, invalid_hex=6, invalid_rgb=7,
               oversized=65537, duplicate_name_rejected=True, invalid_pair_rejected=True)
        # Without an operation ID, querying the previous successful marker would
        # silently misattribute a historical commit to an uncertain new Save.
        e.select("preset", PAPER)
        finish()
        before = files(path)
        with patch.object(owner, "save", side_effect=OSError("SYNTHETIC_PRIVATE")), \
                patch.object(owner, "lookup", wraps=owner.lookup) as lookup:
            e.save()
            finish()
            assert ctl.last_result.status == "unknown" and not ctl.operation_id
            assert "recovery" in e.status.get().lower() and "SYNTHETIC_PRIVATE" not in e.status.get()
            assert e.buttons["Check outcome"]["state"] == e.save_button["state"] == "disabled"
            e.check()
            e.reload()
            finish()
            assert not lookup.call_count and files(path) == before and not ctl.writable
        stop()
        report("E06", no_identity_fenced=True, unrelated_lookups=0)

        # A queued request still has its own shutdown sentinel even if the worker
        # has not entered its receive loop when the window closes.
        release = threading.Event()
        work = editor._work
        def held_worker(*args):
            if release.wait(4):
                work(*args)
        with patch.object(editor, "_work", held_worker):
            ctl = editor.ThemeController(host, paint)
            assert ctl.busy and ctl._requests.qsize() == 1
            ctl.close()
            release.set()
            stop()
        # A previously admitted operation completes once, without a Tk delivery
        # to its destroyed root. A fresh independent reader observes the receipt.
        release, entered = threading.Event(), threading.Event()
        owner = store.ThemeSettings()
        original_save = owner.save
        def waiting_write(*args):
            entered.set()
            assert release.wait(4)
            return original_save(*args)
        with patch.object(owner, "save", side_effect=waiting_write) as save_call:
            ctl = editor.ThemeController(host, paint, owner)
            e = ctl.open()
            e.select("preset", DARK)
            finish()
            count = len(painted)
            e.save()
            spin(root, entered.is_set)
            ctl.close()
            host.destroy()
            release.set()
            stop()
            spin(root)
            assert len(painted) == count and save_call.call_count == 1
            readback = store.ThemeSettings().load()
            assert readback.status == "ready" and readback.state["revision"] == 3
            assert readback.state["selected"] == dict(kind="preset", id=DARK)
            assert readback.receipt["revision"] == 3
    report("E07", delayed_initial_read=True, queued_shutdown=True, closed_window_commits=1,
           late_paints=0, elapsed_ms=round((clock()-start)*1000, 2))




def domains(app, profile):
    import test_core_phase13_1_passive_sources as passive
    probe = {"root": None, "opens": 0}
    def audit(name, values):
        if probe["root"] and name == "open" and isinstance(values[0], (str, bytes)):
            if Path(os.fsdecode(values[0])).is_relative_to(probe["root"]):
                probe["opens"] += 1
                raise AssertionError("Domain access")
    sys.addaudithook(audit)
    for kind in ("missing", "legacy", "current", "invalid", "wal"):
        with ExitStack() as stack:
            paths = stack.enter_context(fx.redirect(M, profile / ("owner-" + kind)))
            holder, _ = passive.build(M, paths, kind, stack)
            held = passive.owner_state(holder, kind) if holder else None
            before = fx.filesystem(paths.root)
            snapshot = deepcopy(app._window.timings)
            probe["root"] = paths.root
            try:
                with protected():
                    for n in range(2):
                        e = choose(app, PAPER if not n else DARK)
                        e.reset()
                        settle(app)
                        e.discard()
                        settle(app)
                        e.reload()
                        settle(app)
                    choose(app, PAPER if app.theme["app_bg"] != "#F3F5F8" else DARK)
                    save(app)
                    delay(app.root, 135)
            finally:
                probe["root"] = None
            after = fx.filesystem(paths.root)
            if holder:
                assert held == passive.owner_state(holder, kind)
            assert not probe["opens"] and before == after and snapshot == app._window.timings
            report("N01", kind=kind, before=before, after=after, attempts=probe["opens"])
    ctl = app.theme_controller
    ident = ctl.state["custom"][0]["id"]
    e = choose(app, ident, "custom")
    e.name_var.set("Changed")
    e.revert()
    settle(app)
    assert e.custom == ctl.state["custom"]
    e.discard()
    settle(app)


def decisions(app):
    effects = []
    def resolve(yes):
        effects.append(bool(yes))
        if len(effects) == 3:
            raise RuntimeError("synthetic uncertainty")
        return r2.result(.1)
    app.application.resolve_pending_approval = resolve
    for i, action in enumerate([app.approve_button, app.decline_button, app.approve_button]):
        app._set_busy(False)
        app.pending_approval = True
        app._show_approval(title="Pending decision", detail="Review synthetic action")
        app._set_busy(False)
        app._preview_theme(palette.resolve_palette(), lambda ok: None)
        settle(app)
        assert app.pending_approval and len(effects) == i
        action.invoke()
        spin(app.root, lambda: not app.events.empty())
        event = app.events.get_nowait()
        assert event[0] == "turn_result"
        assert event[1].status == ("error" if i==2 else "answered")
        app._handle_event(event)
        settle(app)
        assert not app.busy
    assert effects == [True, False, True]
    report("N03", approved=effects, uncertain=1, duplicates=0)





def visit_isolation(app):
    app._set_diagnostics_visible(True)
    settle(app)
    old = app.current_session_id
    stamp = app._config_sample
    for sid in (old, "d" * 32, old):
        stale = app._new_ticket()
        publications = []
        app._render_diagnostics_panel()
        deadline, job = app._deadline, app._after_id
        app._preview_theme(palette.resolve_palette(palette.PRESETS[PAPER]), publications.append)
        assert app._deadline == deadline and app._after_id == job
        app._revoke_diagnostics()
        app.current_session_id = app.application.session_id = sid
        app._bind_diagnostics()
        app._update_turn_diagnostics(r2.result(99.), stale, (), None)
        settle(app)
        assert app._config_sample is stamp and publications == [True]
        assert not app._window.latest and not app._window.timings
        assert "99.00" not in app.diagnostics_event_text.get("1.0", "end-1c")
    r2.fill(app)
    app._render_diagnostics_panel()
    app.application = SimpleNamespace(session_id=old)
    app._preview_theme(palette.resolve_palette(), publications.append)
    settle(app)
    assert app._window is None and not app._config_sample
    assert not app.diagnostics_event_text.get("1.0","end-1c")
    report("N04", visit_changes=3, stale=0, owner_replaced=True)



def revision_editor(app, profile):
    """Transactional Revert and actual owner results after unacknowledged publication."""
    e = open_editor(app)
    ctl = app.theme_controller
    owner = ctl._owner
    folder = Path(os.environ["LOCALAPPDATA"]) / "Mairon" / "presentation"
    assert folder.is_relative_to(profile) and ctl.last_result.status == "pristine"
    e.window.geometry("672x456")
    settle(app)

    def button(title):
        assert e.buttons[title]["state"] == "normal", (title, e.status.get())
        e.buttons[title].invoke()
        settle(app)

    def named(name):
        e.name_var.set(name)
        settle(app)
        assert not e._invalid
        return e.selected["id"]

    button("Duplicate")
    alpha = named("Alpha")
    button("Duplicate")
    beta = named("Beta")
    save(app)
    original = deepcopy(ctl.state)
    for collision in ("Alpha", "aLPHa"):
        choose(app, alpha, "custom")
        named("Gamma")
        choose(app, beta, "custom")
        named(collision)
        choose(app, alpha, "custom")
        draft = deepcopy(e.custom)
        selected = e.selected.copy()
        preview = (app.theme.copy(), ctl._generation, app.theme_paints.generation)
        before = files(folder)
        assert e.save_button["state"] == "normal" and e.dirty
        with patch.object(ctl, "present", wraps=ctl.present) as paint:
            button("Revert edits")
            assert paint.call_count == 0
        assert e.custom == draft and e.selected == selected and e.name_var.get() == "Gamma"
        assert ctl.state == original and files(folder) == before and not e._invalid
        assert e.dirty and e.save_button["state"] == "normal"
        assert (app.theme, ctl._generation, app.theme_paints.generation) == preview
        assert "cannot revert" in e.status.get().lower() and "unique" in e.status.get().lower()
        report("F13.2-01", variant=collision, unchanged=True, eligible=True,
               preview_calls=paint.call_count, notice=e.status.get())
        if collision == "Alpha":
            choose(app, beta, "custom")
            button("Revert edits")
            assert e.name_var.get() == "Beta"
            choose(app, alpha, "custom")
            button("Revert edits")
            assert e.name_var.get() == "Alpha" and e.custom == original["custom"]
            assert files(folder) == before and not e._invalid
            report("F13.2-01", variant="normal", restored=True)
        else:
            save(app)
            assert store.ThemeSettings().load().state["custom"] == draft
            report("F13.2-01", variant="commit-valid-draft", revision=ctl.state["revision"])

    # Exercise different owner rejection branches at the Save button. The
    # real owner selects the safe reason. No result or UI message is injected.
    choose(app, PAPER)
    for target, failure, reason in (("_proposal", ValueError, "Invalid or unchanged request"),
                                    ("_lock", store._Busy, "Settings busy"),
                                    ("_lock", PermissionError, "Store unavailable")):
        before = files(folder)
        with patch.object(store if target == "_lock" else owner, target, side_effect=failure):
            button("Save")
        assert ctl.last_result.status == "rejected" and ctl.last_result.reason == reason
        assert e.status.get() == "Rejected · " + reason and files(folder) == before
        report("E06.R2", variant=target, category="rejected", reason=reason, unchanged=True)

    # A genuine post-publication read error. Check outcome is the only route
    # to the receipt, and no re-submission is needed to resolve the request.
    revision = ctl.state["revision"] + 1
    head = folder / "themes.json"
    marker = folder / "request.json"
    read = store._read
    failures = []

    def withhold(path, actor):
        if path == head and json.loads(head.read_bytes())["revision"] == revision:
            failures.append(True)
            raise OSError("synthetic post-publication read")
        return read(path, actor)

    with patch.object(store, "_read", withhold), patch.object(owner, "save", wraps=owner.save) as submit:
        button("Save")
        assert failures and submit.call_count == 1
    op = ctl.operation_id
    assert op and ctl.last_result.status == "unknown" and not ctl.writable
    assert "unknown" in e.status.get().lower() and "not saved" not in e.heading.get().lower()
    committed = store.ThemeSettings().load()
    assert committed.status == "ready" and committed.receipt["operation_id"] == op
    assert committed.receipt["revision"] == revision and committed.state["selected"]["id"] == PAPER
    before = files(folder)
    with patch.object(store, "_read", side_effect=PermissionError):
        button("Check outcome")
    assert ctl.last_result.status == "unknown" and not ctl.last_result.receipt
    assert files(folder) == before and not ctl.writable and e.save_button["state"] == "disabled"
    assert "unknown" in e.status.get().lower() and "committed" not in e.status.get().lower()
    report("F13.2-02", variant="unavailable", revision=None, notice=e.status.get(),
           attempts=submit.call_count, writes_blocked=True)

    status_label, = (w for w, role in e._parts if role == "label"
                     and str(w.cget("textvariable")) == str(e.status))

    def fenced(kind, expected):
        before = files(folder)
        with patch.object(owner, "lookup", wraps=owner.lookup) as lookup:
            button("Check outcome")
            lookup.assert_called_once_with(op)
        result = ctl.last_result
        assert result.status == "recovery" and result.receipt == committed.receipt
        assert result.state == ctl.state == expected and result.operation_id == op
        current = expected["revision"]
        expected_text = f"Committed r{revision} · Current r{current} · Recovery required"
        assert e.status.get() == expected_text and e.heading.get().startswith("Writes blocked")
        assert "This device" not in e.heading.get() and not ctl.writable
        assert status_label.winfo_ismapped() and status_label.winfo_reqwidth() <= status_label.winfo_width()
        assert e.save_button["state"] == "disabled"
        with patch.object(owner, "save", wraps=owner.save) as writer:
            e.save_button.invoke()
            e.save()
            settle(app)
            assert writer.call_count == 0
        assert files(folder) == before
        button("Discard")
        assert e.selected == expected["selected"] and e.status.get() == expected_text
        assert app.theme["app_bg"] == palette.PRESETS[e.selected["id"]]["app_bg"]
        assert not ctl.writable and e.save_button["state"] == "disabled" and files(folder) == before
        report("F13.2-02", variant=kind, historical=revision, current=current,
               current_id=e.selected["id"], notice=e.status.get(), heading=e.heading.get(),
               unchanged=True, writes_blocked=True, label_width=status_label.winfo_width())

    # Only the synthetic driver withdraws its own staged canary to let the
    # independent writer overtake. The application never repairs or unlocks.
    stage = folder / "request.tmp"
    with stage.open("xb") as handle:
        handle.write(b"interrupted fixture")
    fenced("matching", committed.state)
    stage.unlink()
    second = store.ThemeSettings()
    basis = second.load().state
    newer = second.save(basis, dict(kind="preset", id=DARK), basis["custom"], "selection")
    assert newer.status == "committed" and newer.state["revision"] == revision + 1
    marker.write_bytes(b"{}")
    fenced("overtaken", newer.state)
    button("Reload")
    assert ctl.last_result.status == "recovery" and not ctl.last_result.receipt
    assert "committed" not in e.status.get().lower() and "Recovery required" in e.status.get()
    assert f"Current r{revision + 1}" in e.status.get() and not ctl.writable
    report("E06.R2", variant="recovery-no-receipt", category="recovery", notice=e.status.get())
    # Largest permitted revision labels must fit at the editor minimum.
    high = (1 << 63) - 1
    widest = editor._message(store.Result("recovery", state=dict(revision=high),
                                          receipt=dict(revision=high-1)))
    width = int(app.root.tk.call("font", "measure", status_label["font"], widest))
    assert width + 4 <= status_label.winfo_width(), (width, status_label.winfo_width())
    report("F13.2-02", variant="max-revisions", text_width=width, available=status_label.winfo_width())


def run():
    recovery = Path(os.environ["TEMP"]) / ("synthetic-recovery-" + os.urandom(6).hex())
    recovery.mkdir()
    with patch.dict(os.environ, LOCALAPPDATA=str(recovery)):
        with desktop(recovery) as (app, rows, trace):
            revision_editor(app, recovery)
    path = Path(os.environ["TEMP"]) / ("synthetic-desktop-" + os.urandom(6).hex())
    path.mkdir()
    with patch.dict(os.environ, LOCALAPPDATA=str(path)):
        with desktop(path) as (app, rows, trace):
            edges(app.root)
            exercise_editor(app, path)
            exercise_failures(app, path)
            domains(app, path)
            sweep(app)
            stress(app, rows, trace)
        with desktop(path) as (app, rows, trace):
            assert app.sidebar_width == 320 and app.theme_controller.last_result.status == "ready"
            decisions(app)
            delay(app.root, 3550)
            visit_isolation(app)
            report("S09", width=app.sidebar_width, revision=app.theme_controller.state["revision"])
        overlap()


if __name__ == "__main__":
    run()
