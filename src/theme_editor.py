"""Local presentation only. The worker never receives a Tk object or an APP."""

from copy import deepcopy
from queue import Empty, Queue
import secrets
from threading import Thread
from time import monotonic
import tkinter as tk

from mairon_theme import (
    DEFAULT_ID, MAX_CUSTOM, PRESETS, PRESET_NAMES, TOKENS, hex_to_rgb,
    normalize_hex, normalize_name, resolve_palette, rgb_to_hex, validate_custom,
    validate_palette, validate_selection,
)
from theme_settings import Result, ThemeSettings


_WRITABLE = {"pristine", "ready", "committed"}


def _default():
    return dict(selected=dict(kind="preset", id=DEFAULT_ID), custom=[], revision=0)


def _entry(selected, custom):
    ident = selected["id"]
    if selected["kind"] == "preset":
        return dict(id=ident, name=PRESET_NAMES[ident], colours=PRESETS[ident])
    return next(row for row in custom if row["id"] == ident)


def _display(state):
    return resolve_palette(_entry(state["selected"], state["custom"])["colours"])


def _work(owner, inbox, replies):
    while True:
        request = inbox.get()
        if request is None:
            return
        action, args = request
        try:
            result = {"load": owner.load, "lookup": owner.lookup, "save": owner.save}[action](*args)
        except Exception:
            # The worker can never attest to a write after an unexpected owner failure.
            result = (Result("unavailable", "Presentation unavailable") if action == "load"
                      else Result("unknown", "Check outcome"))
        replies.put(result)
        del request, args, result


def _message(result):
    status = result.status
    if status == "committed" and result.receipt and result.state:
        r = result.receipt["revision"]
        if r != result.state["revision"]:
            return f"Saved at revision {r}. A later selection is now current."
        return f"Saved · revision {r}"
    if status == "pristine":
        return "Default · no saved theme"
    if status == "ready":
        return "Loaded from this device"
    if status == "unknown":
        return ("Save outcome unknown · Check outcome" if result.operation_id
                else "Save outcome unknown · Recovery required")
    if status == "conflict":
        current = f" · current revision {result.state['revision']}" if result.state else ""
        return f"Conflict{current} · Reload before saving"
    if status == "recovery":
        if result.state:
            current = f"Current r{result.state['revision']}"
            if result.receipt:
                return f"Committed r{result.receipt['revision']} · {current} · Recovery required"
            return f"{current} · Recovery required · Writes blocked"
        return "Recovery required · Writes blocked"
    if status == "rejected":
        return f"Rejected · {result.reason}"
    return "Unavailable · using fallback or last verified colours"


class ThemeController:
    """Keep confirmed state, painted state and the outstanding operation distinct."""

    def __init__(self, root, paint, owner=None):
        self.root = root
        self.paint = paint
        self.cancel_paint = lambda: None
        self.on_status = lambda: None
        self.editor = None
        self.closed = False
        self.state = _default()
        self.roles = resolve_palette()
        self.last_result = Result("unavailable", "Read pending")
        self.operation_id = ""
        self.writable = False
        self._pending = None
        self._timer = None
        self._generation = 0
        self._style_timer = None
        self._returning = False
        self._reload_required = False
        # One admitted operation and one reserved shutdown sentinel.
        self._requests = Queue(maxsize=2)
        self._replies = Queue(maxsize=1)
        self._owner = ThemeSettings() if owner is None else owner
        self._thread = Thread(target=_work, args=(self._owner, self._requests, self._replies),
                              name="Local theme settings", daemon=True)
        self._thread.start()
        self._requests.put_nowait(("load", ()))
        try:
            self._observe(self._replies.get(timeout=.75))
        except Empty:
            self._pending = ("startup", monotonic(), None)
            self._timer = root.after(25, self._poll)
        self.roles = _display(self.state)

    @property
    def busy(self):
        return self._pending is not None

    @property
    def window(self):
        return self.editor.window if self.editor else None

    @property
    def summary(self):
        if self._reload_required:
            return "Reload"
        return {"recovery": "Recovery", "unknown": "Unknown", "unavailable": "Fallback",
                "conflict": "Conflict"}.get(self.last_result.status, "")

    def notice(self):
        if self._reload_required:
            return "Earlier operation finished · Reload before saving"
        if self.busy:
            return "Pending · waiting for the local settings owner"
        return _message(self.last_result)

    def _observe(self, result, *, detached=False):
        if result.status == "committed" and not (result.receipt and result.state):
            result = Result("unknown", "Check outcome", operation_id=result.operation_id)
        self.last_result = result
        self._reload_required = detached and result.status in _WRITABLE
        if result.status in _WRITABLE and result.state:
            if not detached:
                self.state = deepcopy(result.state)
            self.operation_id = ""
            self.writable = not detached
        elif result.status != "rejected":
            self.writable = False
            if result.status in ("unknown", "recovery"):
                self.operation_id = result.operation_id or self.operation_id
                if result.state:
                    self.state = deepcopy(result.state)
        self.on_status()

    def open(self):
        if not self.closed:
            if self.editor is None:
                self.editor = ThemeEditor(self)
                if self._returning:
                    # A close and reopen can land in the same event dispatch.
                    # Supersede the detached paint and finish against the new window.
                    self._returning = False
                    self.editor._preview(self.notice())
            self.window.deiconify()
            self.window.lift()
            self.window.focus_set()
            return self.editor

    def _request(self, editor, action, *args):
        if self.busy or self.closed or self.editor is not editor:
            return
        self._pending = (action, monotonic(), editor)
        self._requests.put_nowait((action, deepcopy(args)))
        editor.status.set({"save": "Saving…", "load": "Loading…",
                           "lookup": "Checking outcome…"}[action])
        editor._controls()
        self._timer = self.root.after(15, self._poll)

    def _poll(self):
        self._timer = None
        if self.closed:
            return
        action, started, editor = self._pending
        try:
            result = self._replies.get_nowait()
        except Empty:
            if editor and self.editor is editor and monotonic() - started >= 1:
                editor.status.set("Still pending · waiting for the local settings owner")
            self._timer = self.root.after(25, self._poll)
            return
        self._pending = None
        if action == "startup":
            # A late initial read cannot silently replace a visible palette.
            if self.editor:
                self.editor.status.set("Startup read delayed · Reload before saving")
                self.editor._controls()
            return
        self._observe(result, detached=self.editor is not editor)
        if self.editor is editor:
            editor._completed(self.last_result)
        elif self.editor:
            self.editor.status.set(self.notice())
            self.editor._controls()

    def _cancel(self):
        self._generation += 1
        if self._style_timer is not None:
            self.root.after_cancel(self._style_timer)
            self._style_timer = None
        self.cancel_paint()

    def present(self, roles, callback, delay=0):
        """Sequence editor and desktop updates. Retire stale callbacks at both boundaries."""
        self._cancel()
        generation, editor = self._generation, self.editor
        rows = editor._styles(roles) if editor else iter(())

        def current():
            return not self.closed and generation == self._generation and self.editor is editor

        def done(success):
            if current():
                if success:
                    self.roles = roles.copy()
                callback(success)

        def step():
            if not current():
                return
            self._style_timer = None
            started = monotonic()
            try:
                for _ in range(32):
                    if next(rows, None) is None:
                        self.paint(roles.copy(), done)
                        return
                    if monotonic() - started >= .004:
                        break
            except tk.TclError:
                done(False)
                return
            self._style_timer = self.root.after(1, step)

        self._style_timer = self.root.after(delay, step)

    def restore_after_close(self):
        self._returning = True

        def restored(ok):
            self._returning = not ok
            if not ok:
                self._reload_required = True
                self.writable = False
                self.on_status()

        self.present(_display(self.state), restored)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self._cancel()
        if self._timer is not None:
            self.root.after_cancel(self._timer)
            self._timer = None
        if self.editor:
            self.editor._dispose()
        # A prior authorized request remains eligible to complete once.
        self._pending = None
        self._requests.put_nowait(None)


class ThemeEditor:
    """One nonmodal draft. Only Save submits a mutation to the profile owner."""

    def __init__(self, controller):
        self.controller = controller
        self.window = win = tk.Toplevel(controller.root)
        win.withdraw()
        win.title("Mairon · Themes")
        win.transient(controller.root)
        win.geometry("704x464")
        win.minsize(672, 456)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda event: (self.close(), "break")[-1])
        win.bind("<Return>", lambda event: "break")
        win.bind("<MouseWheel>", lambda event: "break")
        self._painting = self._writing = self._invalid = self._failed = False
        self._confirm = ""
        self._reason = "selection"
        self._editable = []
        self._traces = []
        self.buttons = {}
        self.status = tk.StringVar(win)
        self.heading = tk.StringVar(win)
        self.summary = tk.StringVar(win)
        self.name_var = tk.StringVar(win)
        self.token_var = tk.StringVar(win, TOKENS[0])
        self.hex_var = tk.StringVar(win)
        self.rgb_vars = [tk.StringVar(win) for _ in range(3)]
        self._build()
        self._restore()
        self._fields()
        for variable, field in [(self.hex_var, "hex"), (self.name_var, "name"),
                                *((v, "rgb") for v in self.rgb_vars)]:
            ident = variable.trace_add("write", lambda *_, f=field: self._changed(f))
            self._traces.append((variable, ident))
        self.status.set(controller.notice())
        self._controls()
        for _ in self._styles(controller.roles):
            pass

    def _build(self):
        win = self.window
        face = ("Segoe UI", -14)
        bold = (*face, "bold")
        self._parts = [(win, "frame")]

        def make(cls, parent, role, **kw):
            widget = cls(parent, **kw)
            self._parts.append((widget, role))
            return widget

        def label(parent, **kw):
            return make(tk.Label, parent, "label", font=kw.pop("font", face),
                        anchor="w", **kw)

        def button(parent, title, command):
            btn = make(tk.Button, parent, "button", text=title, command=command,
                       font=face, relief="flat", bd=0, highlightthickness=2,
                       pady=4, padx=8, takefocus=True)
            btn.bind("<Return>", lambda event: (btn.invoke(), "break")[-1])
            self.buttons[title] = btn
            return btn

        def entry(parent, variable, maximum, field):
            def bound(value):
                if len(value) <= maximum:
                    return True
                if self._writing:
                    return False
                self._invalid = field
                self._confirm = ""
                self.status.set("Input too long · correct the field or discard")
                self._controls()
                return False

            widget = make(tk.Entry, parent, "entry", textvariable=variable, width=4,
                          font=face, relief="flat", bd=3, highlightthickness=2,
                          exportselection=False, validate="key",
                          validatecommand=(win.register(bound), "%P"))
            widget.bind("<FocusOut>", self._normalize_fields)
            self._editable.append((widget, field))
            return widget

        panel = make(tk.Frame, win, "frame")
        panel.pack(fill="both", expand=True, padx=14, pady=10)
        label(panel, textvariable=self.heading, font=bold).pack(fill="x")
        body = make(tk.Frame, panel, "frame")
        body.pack(fill="both", expand=True, pady=5)
        for col, width in enumerate((188, 190, 216)):
            body.columnconfigure(col, weight=1, minsize=width)
        body.rowconfigure(1, weight=1)
        for col, title in enumerate(("Themes", "Palette", "Selected colour")):
            label(body, text=title, font=bold).grid(row=0, column=col, sticky="ew")
        self.themes = make(tk.Listbox, body, "list", height=11, width=15, font=face,
                           exportselection=False, activestyle="underline", relief="flat",
                           selectborderwidth=0, highlightthickness=2, bd=0)
        self.themes.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
        self.themes.bind("<<ListboxSelect>>", self._list_select)
        self.swatches = make(tk.Canvas, body, "swatches", height=233, width=168,
                             highlightthickness=2, bd=0, takefocus=True)
        self.swatches.grid(row=1, column=1, sticky="nsew", padx=(0, 8))
        self.swatches.bind("<Button-1>", self._click_swatch)
        for key, delta in (("Up", -1), ("Down", 1)):
            self.swatches.bind(f"<{key}>", lambda event, d=delta: self._move(d))
        self.swatches.bind("<Configure>", lambda event: self._draw(self._colours))
        side = make(tk.Frame, body, "frame")
        side.grid(row=1, column=2, sticky="nsew")
        self.name_entry = entry(side, self.name_var, 80, "name")
        self.name_entry.pack(fill="x")
        label(side, text="Name · duplicate to edit a preset").pack(fill="x")
        label(side, text="HEX").pack(fill="x", pady=(4, 0))
        self.hex_entry = entry(side, self.hex_var, 7, "hex")
        self.hex_entry.pack(fill="x")
        label(side, text="Red              Green           Blue").pack(fill="x", pady=(4, 0))
        rgb = make(tk.Frame, side, "frame")
        rgb.pack(fill="x")
        self.rgb_entries = [entry(rgb, var, 3, "rgb") for var in self.rgb_vars]
        for widget in self.rgb_entries:
            widget.pack(side="left", fill="x", expand=True)
        self.sample = make(tk.Label, side, "sample", text="Approve · sample only",
                           font=bold, pady=4)
        self.sample.pack(fill="x", pady=(8, 3))
        make(tk.Label, side, "inactive", text="Disabled · focus edge", font=face,
             highlightthickness=2, pady=2).pack(fill="x")
        button(body, "Duplicate", self.duplicate).grid(row=2, column=0, sticky="ew", padx=(0, 8))
        button(body, "Revert edits", self.revert).grid(row=2, column=1, sticky="ew", padx=(0, 8))
        button(body, "Check outcome", self.check).grid(row=2, column=2, sticky="ew")
        label(panel, textvariable=self.summary).pack(fill="x")
        label(panel, textvariable=self.status, font=bold).pack(fill="x", pady=(0, 4))
        actions = make(tk.Frame, panel, "frame")
        actions.pack(fill="x")
        for title, fn in (("Save", self.save), ("Discard", self.discard), ("Reset", self.reset),
                          ("Reload", self.reload), ("Reapply", self.reapply), ("Close", self.close)):
            button(actions, title, fn).pack(side="left", fill="x", expand=True, padx=2)
        self.save_button = self.buttons["Save"]

    def _styles(self, roles):
        self._colours = roles
        p = roles
        base, text = p["app_bg"], p["text_primary"]
        focus = dict(highlightbackground=p["edge"], highlightcolor=p["focus"])
        selection = dict(selectbackground=p["selection"], selectforeground=p["selection_text"])
        styles = {
            "frame": dict(bg=base),
            "label": dict(bg=base, fg=text),
            "button": dict(bg=p["surface"], fg=text, activebackground=p["surface_hover"],
                           activeforeground=text, disabledforeground=p["disabled"], **focus),
            "entry": dict(bg=p["surface"], fg=text, insertbackground=p["caret"],
                          disabledbackground=p["disabled_bg"], disabledforeground=p["disabled"],
                          **focus, **selection),
            "list": dict(bg=p["surface"], fg=text, disabledforeground=p["disabled"],
                         **focus, **selection),
            "swatches": dict(bg=p["surface"], **focus),
            "sample": dict(bg=p["accent"], fg=p["on_accent"]),
            "inactive": dict(bg=p["disabled_bg"], fg=p["disabled"],
                             highlightbackground=p["focus"]),
        }
        for widget, role in self._parts:
            widget.configure(**styles[role])
            yield True
        self._draw(roles)
        self.summary.set(f"Effective colours · On accent {p['on_accent']}    "
                         f"Selection {p['selection']}    Focus {p['focus']}    Muted {p['muted']}")
        yield True

    def _draw(self, p):
        canvas = self.swatches
        height = max(1, (canvas.winfo_height() - 4) / len(TOKENS))
        canvas.delete("sample")
        for n, key in enumerate(TOKENS):
            y = 2 + height * n
            chosen = key == self.token_var.get()
            if chosen:
                canvas.create_rectangle(2, y, canvas.winfo_width() - 2, y + height,
                                        fill=p["selection"], outline="", tags="sample")
            canvas.create_rectangle(9, y + 3, 32, y + height - 3, fill=p[key],
                                    outline=p["edge"], tags="sample")
            canvas.create_text(40, y + height / 2, text=key.replace("_", " ").title(),
                               font=("Segoe UI", -14), anchor="w", tags="sample",
                               fill=p["selection_text"] if chosen else p["text_primary"])

    def _click_swatch(self, event):
        self.swatches.focus_set()
        index = int((event.y - 2) * len(TOKENS) / max(1, self.swatches.winfo_height() - 4))
        if 0 <= index < len(TOKENS):
            self.choose_token(TOKENS[index])
        return "break"

    def _move(self, delta):
        key = TOKENS[(TOKENS.index(self.token_var.get()) + delta) % len(TOKENS)]
        self.choose_token(key)
        return "break"

    @property
    def dirty(self):
        return self._invalid or self.selected != self.base["selected"] or self.custom != self.base["custom"]

    def _restore(self):
        self.base = deepcopy(self.controller.state)
        self.selected = self.base["selected"].copy()
        self.custom = deepcopy(self.base["custom"])
        self._invalid = False
        self._confirm = ""
        self._reason = "selection"

    def _controls(self):
        c = self.controller
        idle = not c.busy
        custom = self.selected["kind"] == "custom"
        can_edit = idle and custom
        self._writing = True
        try:
            for widget, field in self._editable:
                allowed = can_edit and (not self._invalid or self._invalid == field)
                state = "normal" if allowed else "disabled"
                if str(widget["state"]) != state:
                    widget.configure(state=state)
            for title, allowed in {
                "Save": (idle and c.writable and self.base == c.state
                         and not (self._invalid or self._painting or self._failed)),
                "Discard": idle,
                "Duplicate": idle and not self._invalid and len(self.custom) < MAX_CUSTOM,
                "Revert edits": can_edit and any(x["id"] == self.selected["id"]
                                                for x in self.base["custom"]),
                "Check outcome": idle and bool(c.operation_id)
                                 and c.last_result.status in ("unknown", "recovery"),
                "Reset": idle and not self._invalid,
                "Reapply": idle and not self._invalid,
                "Reload": idle and c.last_result.status != "unknown",
            }.items():
                self.buttons[title].configure(state="normal" if allowed else "disabled")
        finally:
            self._writing = False
        if c.last_result.status in ("recovery", "unknown"):
            # A lookup can verify a newer head while the draft still uses its old base.
            reason = "pending recovery" if c.last_result.status == "recovery" else "until verified"
            suffix = " · Temporary preview" if self.dirty or self.base != c.state else ""
            self.heading.set(f"Writes blocked {reason}{suffix}")
            return
        current = _entry(self.base["selected"], self.base["custom"])["name"]
        current = current[:23] + ("…" if len(current) > 23 else "")
        suffix = "   ·   Temporary preview · not saved" if self.dirty else ""
        self.heading.set(f"This device · {current} · revision {self.base['revision']}{suffix}")

    def _pick_list_row(self):
        self.themes.selection_clear(0, "end")
        n = self._refs.index(self.selected)
        self.themes.selection_set(n)
        self.themes.activate(n)
        self.themes.see(n)

    def _list_select(self, event):
        pick = self.themes.curselection()
        if pick:
            ref = self._refs[pick[0]]
            if ref != self.selected:
                self.select(ref["kind"], ref["id"])
            self._pick_list_row()

    def _set_values(self, colour, preserve=""):
        self._writing = True
        try:
            if preserve != "hex":
                self.hex_var.set(colour)
            if preserve != "rgb":
                for var, v in zip(self.rgb_vars, hex_to_rgb(colour)):
                    var.set(str(v))
        finally:
            self._writing = False

    def _list(self):
        self._refs = [dict(kind="preset", id=k) for k in PRESETS]
        self._refs.extend(dict(kind="custom", id=x["id"]) for x in self.custom)
        self.themes.delete(0, "end")
        for ref in self._refs:
            self.themes.insert("end", _entry(ref, self.custom)["name"])
        self._pick_list_row()

    def _fields(self):
        self._list()
        record = _entry(self.selected, self.custom)
        self._writing = True
        try:
            self.name_var.set(record["name"])
        finally:
            self._writing = False
        self._set_values(record["colours"][self.token_var.get()])

    def _normalize_fields(self, event=None):
        if self._invalid or self._writing or self.controller.busy:
            return
        record = _entry(self.selected, self.custom)
        self._writing = True
        try:
            self.name_var.set(record["name"])
        finally:
            self._writing = False
        self._set_values(record["colours"][self.token_var.get()])

    def _changed(self, field):
        if self._writing or self.controller.busy or self.selected["kind"] != "custom":
            return
        self._confirm = ""
        if self._invalid and self._invalid != field:
            record = _entry(self.selected, self.custom)
            if field == "name":
                self._writing = True
                try:
                    self.name_var.set(record["name"])
                finally:
                    self._writing = False
            else:
                self._set_values(record["colours"][self.token_var.get()], self._invalid)
            self.status.set("Finish the invalid field first or discard")
            return
        draft = deepcopy(self.custom)
        row = _entry(self.selected, draft)
        try:
            if field == "name":
                row["name"] = normalize_name(self.name_var.get())
            else:
                value = (normalize_hex(self.hex_var.get()) if field == "hex"
                         else rgb_to_hex(*(v.get() for v in self.rgb_vars)))
                row["colours"][self.token_var.get()] = value
                validate_palette(row["colours"])
            self.custom = validate_custom(draft)
        except ValueError as exc:
            self._invalid = field
            self.status.set("Invalid character" if isinstance(exc, UnicodeError) else str(exc))
            self._controls()
            return
        self._invalid = False
        if field == "name":
            self._list()
        else:
            self._set_values(value, field)
        self._reason = "edit"
        self._preview(delay=40)

    def _preview(self, message="Temporary preview · not saved", delay=0):
        old_roles = self.controller.roles.copy()
        roles = resolve_palette(_entry(self.selected, self.custom)["colours"])
        self._failed = False
        self._painting = True
        self.status.set(message)
        self._controls()

        def finish(ok):
            self._painting = False
            if not ok:
                self._failed = True
                self.status.set(message + " · Paint failed · Reapply")
                self.controller.present(old_roles, rollback)
            self._controls()

        def rollback(ok):
            if not ok:
                self.status.set(message + " · Incomplete display · Reapply")

        self.controller.present(roles, finish, delay)

    def choose_token(self, key):
        if self._invalid or self.controller.busy or key not in TOKENS:
            return
        self.token_var.set(key)
        self._normalize_fields()
        self._draw(self._colours)

    def select(self, kind, ident):
        if self._invalid or self.controller.busy:
            return
        self.selected = validate_selection(dict(kind=kind, id=ident), self.custom)
        self._confirm = ""
        self._reason = "selection" if self.custom == self.base["custom"] else "edit"
        self._fields()
        self._preview()

    def duplicate(self):
        if self._invalid or self.controller.busy or len(self.custom) >= MAX_CUSTOM:
            return
        names = {row["name"].casefold() for row in self.custom}
        name = next(f"Custom {i}" for i in range(1, MAX_CUSTOM + 1) if f"custom {i}" not in names)
        ident = secrets.token_hex(16)
        record = _entry(self.selected, self.custom)
        self.custom.append(dict(id=ident, name=name, colours=dict(record["colours"])))
        self.custom.sort(key=lambda row: row["id"])
        self.select("custom", ident)
        self.name_entry.focus_set()
        self.name_entry.selection_range(0, "end")

    def reset(self):
        if not self._invalid and not self.controller.busy:
            self.select("preset", DEFAULT_ID)
            self._reason = "reset"

    def revert(self):
        if self.controller.busy or self.selected["kind"] != "custom":
            return
        for row in self.base["custom"]:
            if row["id"] == self.selected["id"]:
                draft = deepcopy(self.custom)
                _entry(self.selected, draft).update(deepcopy(row))
                try:
                    self.custom = validate_custom(draft)
                except ValueError as exc:
                    self._confirm = ""
                    self.status.set(f"Cannot revert · {exc}")
                    return
                self._invalid = False
                self.select("custom", row["id"])
                return

    def reapply(self):
        if not self.controller.busy and not self._invalid:
            self._preview("Temporary preview · not saved" if self.dirty
                          else self.controller.notice())

    def discard(self):
        if not self.controller.busy:
            self._restore()
            self._fields()
            self._preview(self.controller.notice())

    def save(self):
        c = self.controller
        if (self._invalid or self._painting or self._failed or c.busy or not c.writable
                or self.base != c.state or c.editor is not self):
            return
        if not self.dirty:
            self.status.set("No changes")
            return
        self._normalize_fields()
        self._confirm = ""
        c._request(self, "save", self.base, self.selected, self.custom, self._reason)

    def _confirmed(self, action):
        if self.dirty and self._confirm != action:
            self._confirm = action
            self.status.set(f"Discard this draft? Choose {action} again or keep editing.")
            return False
        self._confirm = ""
        return True

    def reload(self):
        c = self.controller
        if c.busy or c.last_result.status == "unknown":
            return
        if self._confirmed("Reload"):
            c._request(self, "load")

    def check(self):
        c = self.controller
        if c.last_result.status in ("unknown", "recovery") and c.operation_id:
            c._request(self, "lookup", c.operation_id)

    def _completed(self, result):
        if result.status in _WRITABLE:
            self._restore()
            self._fields()
            self._preview(_message(result))
        else:
            self.status.set(_message(result))
            self._controls()

    def close(self):
        if self.controller.editor is not self or not self._confirmed("Close"):
            return
        self._dispose()
        self.controller.restore_after_close()

    def _dispose(self):
        self.controller.editor = None
        for variable, ident in self._traces:
            variable.trace_remove("write", ident)
        self._traces.clear()
        self.window.destroy()
