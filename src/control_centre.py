"""Retained Tk destinations. Only explicit host commands can leave presentation."""

import tkinter as tk
from types import MappingProxyType

from navigation_preferences import NavigationWorker


# A closed catalogue. IDs are compared as plain strings, never interpreted as
# commands, module names, paths or text to display.
GROUPS = (
    ("Work", ("activity", "intake")),
    ("Personal State", ("memory", "knowledge", "opinions", "identity")),
    ("Operations", ("diagnostics", "usage", "devices")),
    ("Communications", ("email", "chat")),
    ("Configuration", ("models", "themes", "settings")),
)
TITLES = MappingProxyType({
    "overview": "Overview", "activity": "Activity Centre", "intake": "Intake",
    "memory": "Memory", "knowledge": "Knowledge", "opinions": "Opinions",
    "identity": "Identity & Personality",
    "diagnostics": "Diagnostics", "usage": "Usage & Cost", "devices": "Devices",
    "email": "Email", "chat": "Chat & History",
    "models": "Models & Routing", "themes": "Themes", "settings": "Settings",
})
EXPLANATIONS = MappingProxyType({
    "activity": "Queue status and progress are unavailable. Task controls require "
                "verified job records and permissions.\n\nClosing Mairon closes this desktop. "
                "Work may stop or may already have taken effect. Closing does not cancel "
                "a task or confirm that you saw a result.",
    "intake": "File intake is unavailable. This page cannot open or process files.",
    "memory": "Memory review and corrections require verified ownership and history.",
    "knowledge": "Knowledge sources and revision history are unavailable here.",
    "opinions": "Opinion history and revisions are unavailable here.",
    "identity": "Mairon keeps his identity across models. "
                "His Regis-inspired style adapts humour, wit and sarcasm to the social "
                "context while respecting behavioural boundaries. Grounded callbacks "
                "to shared history help sustain a long-term relationship.\n\n"
                "Future controls will allow review and authorised adjustments to how "
                "Mairon interacts. No inspection or editing is available here. Opinions "
                "covers his evolving preferences, rankings, viewpoints and commitments.",
    "usage": "Tokens, quotas and cost are not instrumented.",
    "devices": "Device inventory, pairing and current health are unavailable.",
    "email": "Mail access is unavailable in this view. Connecting a mailbox requires "
             "separate permission.",
    "models": "Model controls are planned. This page cannot inspect or run models.\n\n"
              "The planned primary host is Mairon’s dedicated always-on device. The gaming PC "
              "with an RTX 5080 can supplement it for heavier work. A future library "
              "will show qualified models on both devices and explicitly approved cloud "
              "providers, with capabilities, availability, performance evidence and "
              "resource needs.\n\n"
              "Plans include local-only operation, automatic model choice by task, "
              "manual choice per prompt or conversation and reasoning-effort preferences where supported. "
              "Chat has no model selector yet.\n\n"
              "Waking the PC or using PC or cloud inference requires explicit permission for "
              "that use. Installation or availability grants no permission. Core retains "
              "Mairon’s identity, personality, memories, opinions, security policies "
              "and conversational continuity across models.",
    "settings": "General configuration is unavailable here. Themes and navigation layout "
                "have separate controls.",
})
DEFAULT_MASK = 4


def _known(key):
    return type(key) is str and len(key) <= 16 and key in TITLES


def _display(widget, message):
    widget.configure(state="normal")
    try:
        widget.delete("1.0", "end")
        widget.insert("1.0", message)
    finally:
        widget.configure(state="disabled")


class ControlCentre:
    """One router. The host grids pages and retains Chat, approvals and diagnostics."""

    def __init__(self, rail_parent, main_area, *, skin, font, scrollbar, transition,
                 refresh, open_editor, approval_focus, initial_destination="chat"):
        self._skin, self._font, self._scrollbar = skin, font, scrollbar
        self._transition = transition
        self.destination = initial_destination if _known(initial_destination) else "overview"
        self.history_visible = self.destination == "chat"
        self.epoch = 0
        self.closed = False
        self.mask = self._baseline = DEFAULT_MASK
        self.worker = self._pending = self._timer = None
        self._edit = 0
        self._can_save = self._can_check = self._confirm = False
        self._notice = "Group changes apply to this session."
        self._scroll = {}
        self._make_rail(rail_parent)
        self._make_pages(main_area, refresh, open_editor, approval_focus)
        self._present()

    @property
    def page(self):
        if self.destination == "overview":
            return self.overview
        if self.destination == "themes":
            return self.themes
        if self.destination in EXPLANATIONS:
            return self.deferred
        return None

    def _frame(self, parent, role="app_bg"):
        return self._skin(tk.Frame(parent), bg=role)

    def _button(self, parent, label, callback, *, rail=False, heading=False):
        def invoke():
            # A release delivered to an unmapped control cannot authorize an action.
            if not self.closed and button.winfo_viewable():
                callback()

        def activate(_event):
            button.invoke()
            return "break"

        button = tk.Button(parent, text=label, command=invoke, anchor="w" if rail else "center",
                           justify="left", cursor="hand2", bd=0, relief="flat", takefocus=True,
                           padx=4 if rail else 7, pady=3, font=(
                               self._font, 9 if rail else 8, "bold" if heading else "normal"))
        self._skin(button, bg="surface", fg="text_primary" if heading or not rail else "secondary")
        button.bind("<Return>", activate)
        button.bind("<space>", activate)
        if rail:
            button.bind("<MouseWheel>", self._wheel)
            button.bind("<FocusIn>", lambda _e: self._reveal(button))
            button.bind("<Up>", lambda _e: self._step(button, -1))
            button.bind("<Down>", lambda _e: self._step(button, 1))
            self._order.append(button)
        return button

    def _make_rail(self, parent):
        self.rail = self._frame(parent, "surface")
        self.rail.columnconfigure(0, weight=1)
        self.rail.rowconfigure(2, weight=1)
        self._order = []
        self.links = {"overview": self._button(self.rail, "Overview",
                                               lambda: self.select("overview"), rail=True)}
        self.links["overview"].grid(row=0, columnspan=2, sticky="ew", padx=4)
        self.back = self._button(self.rail, "Back to history", self.show_history, rail=True)
        self.back.grid(row=1, columnspan=2, sticky="ew", padx=4)
        self.canvas = self._skin(tk.Canvas(self.rail, bd=0, highlightthickness=0,
                                           width=1, height=1, takefocus=False), bg="surface")
        self.canvas.grid(row=2, column=0, sticky="nsew")
        self._track(self.canvas)
        self._list = self._frame(self.canvas, "surface")
        self._list.columnconfigure(0, weight=1)
        self._window = self.canvas.create_window(0, 0, window=self._list, anchor="nw")
        self._list.bind("<Configure>", self._extent)
        self.canvas.bind("<Configure>", self._resize)
        for widget in (self.canvas, self._list):
            widget.bind("<MouseWheel>", self._wheel)

        headings = []
        row = 0
        for i, (group, keys) in enumerate(GROUPS):
            head = self._button(self._list, group, lambda n=i: self.toggle(n),
                                rail=True, heading=True)
            head.grid(row=row, column=0, sticky="ew", padx=2, pady=(4, 0))
            head.bind("<Left>", lambda _e, n=i: self._expand(n, False))
            head.bind("<Right>", lambda _e, n=i: self._expand(n, True))
            headings.append(head)
            row += 1
            for key in keys:
                link = self._button(self._list, TITLES[key], lambda k=key: self.select(k), rail=True)
                link.grid(row=row, column=0, sticky="ew", padx=(12, 4))
                self.links[key] = link
                row += 1
        self.groups = tuple(headings)
        self.layout = self._button(self._list, "+ Group layout", self._layout, rail=True)
        self.layout.grid(row=row, column=0, sticky="ew", padx=4, pady=(8, 2))
        self.options = self._frame(self._list, "surface")
        self.options.grid(row=row + 1, column=0, sticky="ew")
        self.options.grid_remove()
        self.status = self._skin(tk.Label(self.options, anchor="w", justify="left",
                                         font=(self._font, 8)), bg="surface", fg="muted")
        self.status.pack(fill="x", padx=5, pady=3)
        self.status.bind("<MouseWheel>", self._wheel)
        self.actions = {}
        for code, label, callback in (
                ("save", "Save groups", lambda: self._submit("save")),
                ("reload", "Reload groups", self._reload),
                ("default", "Default groups", lambda: self._change(DEFAULT_MASK)),
                ("discard", "Discard edits", lambda: self._change(self._baseline)),
                ("check", "Check layout", lambda: self._submit("check"))):
            button = self._button(self.options, label, callback, rail=True)
            button.pack(fill="x", padx=4)
            self.actions[code] = button
        self._show_mask()
        self._status()

    def _track(self, view):
        bar = self._scrollbar(view.master, command=view.yview_moveto,
                              theme=view.winfo_toplevel()._theme_paints.palette)
        bar.grid(row=2 if view is self.canvas else 0, column=1, sticky="ns")
        view.configure(yscrollcommand=bar.set)

    def _resize(self, event):
        self.canvas.itemconfigure(self._window, width=event.width)
        # Preserve the word boundary on very narrow high-scale rails.
        family = self._font
        longest = max(self.rail.tk.call("font", "measure", (family, 9, "bold"), name)
                      for name, _ in GROUPS)
        size = 8 if longest > event.width - 20 else 9
        for widget in self._order:
            if widget in self.groups:
                widget.configure(font=(family, size, "bold"), padx=1,
                                 wraplength=max(48, event.width - 16))
            else:
                widget.configure(wraplength=max(48, event.width - 36))
        self.status.configure(wraplength=max(48, event.width - 18))

    def _extent(self, _event):
        self.canvas.configure(scrollregion=self.canvas.bbox(self._window))
        focused = self.rail.focus_get()
        if focused in self._order:
            self._reveal(focused)

    def _wheel(self, event):
        if event.delta and self.rail.winfo_viewable():
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _step(self, button, step):
        index = self._order.index(button)
        for n in range(index + step, len(self._order) if step > 0 else -1, step):
            target = self._order[n]
            if target.winfo_viewable() and target["state"] != "disabled":
                target.focus_set()
                break
        return "break"

    def _reveal(self, widget):
        if widget.master is self.rail or not widget.winfo_viewable():
            return
        offset = widget.winfo_rooty() - self._list.winfo_rooty()
        height = self.canvas.winfo_height()
        start = self.canvas.canvasy(0)
        end = offset + widget.winfo_height()
        if offset < start or end > start + height:
            y = offset if offset < start else max(0, end - height)
            self.canvas.yview_moveto(y / max(1, self._list.winfo_height()))

    def _make_pages(self, parent, refresh, open_editor, approval_focus):
        self.header = self._frame(parent)
        self.header.columnconfigure(0, weight=1)
        self.title = self._skin(tk.Label(self.header, anchor="w", justify="left",
                                          font=(self._font, 12, "bold")),
                                bg="app_bg", fg="text_primary")
        self.title.grid(row=0, column=0, sticky="ew", pady=4)
        self.title.bind("<Configure>", lambda e: self.title.configure(wraplength=max(64, e.width - 6)))
        self.microphone = self._button(self.header, "Return to microphone", lambda: self.select("chat"))
        self.approval = self._button(self.header, "Review approval", approval_focus)
        self.microphone.grid(row=0, column=1, padx=3)
        self.approval.grid(row=0, column=2, padx=3)
        self.set_activity(False, False)
        self.overview, self.overview_text = self._reader(parent)
        controls = self._frame(self.overview)
        controls.grid(row=1, column=0, sticky="w", pady=4)
        self.refresh = self._button(controls, "Refresh", refresh)
        self.refresh.pack(side="left")
        self.themes, self.theme_text = self._reader(parent)
        self.editor = self._button(self.themes, "Open theme editor", open_editor)
        self.editor.grid(row=1, column=0, sticky="w", pady=4)
        self.set_theme_notice("")
        self.deferred, self.deferred_text = self._reader(parent)

    def _reader(self, parent):
        page = self._frame(parent)
        page.rowconfigure(0, weight=1)
        page.columnconfigure(0, weight=1)
        body = self._skin(tk.Text(page, wrap="word", width=1, height=1, bd=0,
                                  state="disabled", exportselection=False, undo=False,
                                  font=(self._font, 10), padx=12, pady=8, spacing3=3),
                          bg="surface", fg="text_primary")
        body.grid(row=0, column=0, sticky="nsew")
        self._track(body)
        return page, body

    def set_theme_notice(self, text):
        notice = text[:320] if type(text) is str else ""
        _display(self.theme_text, "Themes apply on this device. Preview is temporary until saved."
                 + ("\n\n" + notice if notice else ""))

    def set_activity(self, recording, pending):
        for button, show in ((self.microphone, recording), (self.approval, pending)):
            if show:
                button.grid()
            else:
                button.grid_remove()

    def _mark(self, key, selected):
        button = self.links[key]
        button.configure(text=("• " if selected else "") + TITLES[key])
        style = button._paint_binding
        style.roles.update(bg="surface_hover" if selected else "surface",
                           fg="on_hover" if selected else "secondary")
        style.paint(button.winfo_toplevel()._theme_paints.palette)

    def _present(self):
        key = self.destination
        self._mark(key, True)
        self.title.configure(text=TITLES[key])
        if key == "chat":
            self.back.grid()
        else:
            self.back.grid_remove()
        if key in EXPLANATIONS:
            _display(self.deferred_text, EXPLANATIONS[key])
            self.deferred_text.yview_moveto(self._scroll.get(key, 0))

    def select(self, key):
        if self.closed or not _known(key):
            return False
        if key == self.destination:
            if key == "chat":
                self.show_history()
            return True
        if self.destination in EXPLANATIONS:
            self._scroll[self.destination] = self.deferred_text.yview()[0]
        self._mark(self.destination, False)
        self.destination = key
        self.history_visible = key == "chat"
        self.epoch += 1
        self._present()
        self._transition()
        return True

    def show_sections(self):
        if self.history_visible and not self.closed:
            self.history_visible = False
            self._transition()

    def show_history(self):
        if self.destination == "chat" and not self.history_visible and not self.closed:
            self.history_visible = True
            self._transition()

    def _show_mask(self):
        for i, (group, keys) in enumerate(GROUPS):
            expanded = bool(self.mask & (1 << i))
            self.groups[i].configure(text=("− " if expanded else "+ ") + group)
            for key in keys:
                item = self.links[key]
                if expanded:
                    item.grid()
                else:
                    if self.rail.focus_get() is item:
                        self.groups[i].focus_set()
                    item.grid_remove()

    def toggle(self, index):
        if not self.closed and type(index) is int and 0 <= index < len(GROUPS):
            self._change(self.mask ^ (1 << index))

    def _expand(self, index, expanded):
        if bool(self.mask & (1 << index)) != expanded:
            self.toggle(index)
        return "break"

    def _layout(self):
        self._confirm = False
        if self.options.winfo_manager():
            self.options.grid_remove()
            self.layout.configure(text="+ Group layout")
        else:
            self.options.grid()
            self.layout.configure(text="− Group layout")
        self._status()

    def _change(self, mask):
        self._edit += 1
        self._confirm = False
        self.mask = mask
        self._show_mask()
        self._status()

    def start(self):
        if not self.closed and self.worker is None:
            self.worker = NavigationWorker()
            self._submit("load")

    def _reload(self):
        if self.mask != self._baseline and not self._confirm:
            self._confirm = True
            self._status()
        else:
            self._submit("load")

    def _status(self):
        if self._pending:
            message = "Waiting for layout outcome…"
        elif self._confirm:
            message = "Reload and discard group edits?"
        else:
            message = self._notice
        if self.mask != self._baseline:
            message += " Current edits are temporary."
        self.status.configure(text=message)
        self.actions["reload"].configure(text="Confirm reload" if self._confirm else "Reload groups")
        for name, allowed in (("save", self._can_save), ("reload", True), ("check", self._can_check)):
            enabled = allowed and self.worker is not None and self._pending is None
            self.actions[name].configure(state="normal" if enabled else "disabled")

    def _submit(self, command):
        if self.closed or self.worker is None or self._pending:
            return
        if (command == "save" and not self._can_save) or (command == "check" and not self._can_check):
            return
        self._confirm = False
        if not self.worker.submit(command, self.mask if command == "save" else None):
            self._notice = "Layout command unavailable."
            self._status()
            return
        self._pending = command, self._edit
        self._timer = self.rail.after(20, self._receive)
        self._status()

    def _receive(self):
        self._timer = None
        if self.closed:
            return
        result = self.worker.poll()
        if result is None:
            self._timer = self.rail.after(50, self._receive)
            return
        command, edit = self._pending
        self._pending = None
        self._notice = result.message
        self._can_check, self._can_save = result.can_check, result.can_save
        if result.expanded is not None and result.status in ("default", "loaded", "saved", "unchanged"):
            self._baseline = result.expanded
            if command == "load" and edit == self._edit:
                self.mask = self._baseline
                self._show_mask()
        self._status()

    def close(self):
        if not self.closed:
            self.closed = True
            self.epoch += 1
            if self._timer is not None:
                self.rail.after_cancel(self._timer)
                self._timer = None
            if self.worker is not None:
                self.worker.close()
